"""Read VBA source from Jet databases with MSysAccessObjects storage."""

import csv
from collections.abc import Iterator
from io import BytesIO, TextIOWrapper
from pathlib import Path
from struct import Struct, unpack_from
from subprocess import PIPE

import olefile
from oletools.olevba import VBA_Project

from mudbug.mdbreader import mdb_action


class VbaError(ValueError):
    """The database has no supported, intact VBA project."""


# Each row holds a column count, binary payload, block ID and column offsets.
# Jet 4 widened the count and offsets from one byte to two.
_JET3 = Struct("<B241sIBBBB")
_JET4 = Struct("<H3992sIHHHB")


def _records(path: Path, table: str) -> csv.DictReader:
    # Jet 4 emits one unsupported-column warning per block. Capture stderr
    # on the subprocess so failures retain their diagnostics.
    try:
        data = mdb_action("export", path, table, options=["-b", "strip"], stderr=PIPE)
    except FileNotFoundError as error:
        raise VbaError("Install mdb-tools and put mdb-export on PATH") from error
    return csv.DictReader(TextIOWrapper(data, encoding="utf-8", newline=""))


def _table_page(path: Path) -> int:
    page = None
    for row in _records(path, "MSysObjects"):
        if row["Type"] != "1":
            continue
        name = row["Name"].casefold()
        if name == "msysaccessstorage":
            raise VbaError("MSysAccessStorage databases are unsupported")
        if name == "msysaccessobjects":
            page = int(row["Id"]) & 0xFFFFFF
    if not page:
        raise VbaError("Missing MSysAccessObjects table")
    return page


def _page_blocks(page: bytes, jet4: bool) -> Iterator[tuple[int, bytes]]:
    count_at, layout = (12, _JET4) if jet4 else (8, _JET3)
    count = unpack_from("<H", page, count_at)[0]
    end = len(page)
    for i in range(count):
        # Rows grow backwards. Reject flags for deleted or indirect rows.
        start = unpack_from("<H", page, count_at + 2 + i * 2)[0]
        if start < count_at + 2 + 2 * count or end - start != layout.size:
            raise VbaError("Unsupported MSysAccessObjects row")
        columns, data, index, *trailer = layout.unpack_from(page, start)
        # End of fields, ID offset, variable field count and non-null mask.
        id_at = len(data) + (2 if jet4 else 1)
        if columns != 2 or trailer != [id_at + 4, id_at, 1, 3]:
            raise VbaError("Invalid MSysAccessObjects columns")
        yield index, data
        end = start


def _read_blocks(path: Path, jet4: bool) -> dict[int, bytes]:
    # Even in hex mode mdb-export 1.0.1 truncates Jet 3 blocks and returns
    # empty Jet 4 blocks. Use it for IDs and read the payloads directly.
    table = _table_page(path)
    ids = [int(row["ID"]) for row in _records(path, "MSysAccessObjects")]
    page_size = 4096 if jet4 else 2048
    blocks = {}
    with path.open("rb") as database:
        while page := database.read(page_size):
            if len(page) != page_size:
                raise VbaError("Truncated Jet page")
            if page[0] != 1 or unpack_from("<I", page, 4)[0] != table:
                continue
            for index, data in _page_blocks(page, jet4):
                if index in blocks:
                    raise VbaError("Duplicate storage block")
                blocks[index] = data
    if (
        len(blocks) != len(ids)
        or blocks.keys() != set(ids)
        or not {0, 1} <= blocks.keys()
    ):
        raise VbaError("Storage blocks disagree with the catalogue")
    return blocks


def _check_padding(ole: olefile.OleFileIO, gaps: set[int], width: int) -> None:
    """Accept omitted blocks only in the unused tail of a stream's last sector."""
    # The first sector is the header. FAT sector numbers start after it.
    if ole.fat is None or ole.direntries is None:
        raise VbaError("Missing compound file directory")
    padding = {}
    for entry in ole.direntries:
        if not entry or entry.size == 0 or entry.is_minifat:
            continue
        if entry.size > len(ole.fat) * 512:
            raise VbaError("Invalid stream size")
        sector = entry.isectStart
        for _ in range((entry.size - 1) // 512):
            sector = ole.fat[sector]
        if ole.fat[sector] != olefile.ENDOFCHAIN:
            raise VbaError("Invalid stream chain")
        if sector + 1 in padding:
            raise VbaError("Overlapping stream tails")
        padding[sector + 1] = (entry.size - 1) % 512 + 1
    for index in gaps:
        sector, offset = divmod((index - 1) * width, 512)
        end = min(index * width, (len(ole.fat) + 1) * 512)
        if offset < padding.get(sector, 512) or end > (sector + 1) * 512:
            raise VbaError("Missing block outside stream padding")


def _project(ole: olefile.OleFileIO) -> dict[str, str]:
    paths = ole.listdir()
    directories = [p for p in paths if p[-2:] == ["VBA", "dir"]]
    if len(directories) != 1:
        raise VbaError("Expected one VBA project")
    directory = directories[0]
    prefix = "/".join(directory[:-2]) + "/" if len(directory) > 2 else ""
    project = VBA_Project(
        ole, prefix, prefix + "PROJECT", "/".join(directory), relaxed=False
    )
    project.parse_project_stream()
    # parse_modules is a generator. Keep the raw bytes for strict decoding.
    list(project.parse_modules())
    modules = {}
    for module in project.modules:
        if not module.code_raw:
            raise VbaError("Missing VBA source")
        text = module.code_raw.decode(project.codec)
        header = f'Attribute VB_Name = "{module.name}"\r\n'
        if not text.startswith(header) or "\0" in text or not text.endswith("\r\n"):
            raise VbaError("Invalid VBA source or module name")
        modules[module.name] = text
    streams = {
        "/".join(p)
        for p in paths
        if p[:-1] == directory[:-1]
        and p[-1] not in {"dir", "_VBA_PROJECT"}
        and not p[-1].startswith("__SRP")
    }
    if len({name.casefold() for name in modules}) != project.modules_count:
        raise VbaError("Duplicate VBA module name")
    if streams != {m.code_path for m in project.modules} or ole.parsing_issues:
        raise VbaError("Inconsistent VBA project streams")
    return modules


def _unpack(blocks: dict[int, bytes], file_size: int, jet4: bool) -> dict[str, str]:
    # Block zero declares the exact length, excluding final block padding.
    size = unpack_from("<I", blocks[0], 4)[0]
    width = len(blocks[1])
    count = (size + width - 1) // width
    if size > file_size or size % 512 or max(blocks) > count:
        raise VbaError("Invalid storage length")
    gaps = set(range(1, count + 1)).difference(blocks)
    if jet4 and gaps:
        raise VbaError("Missing Jet 4 storage block")
    empty = bytes(width)
    storage = b"".join(blocks.get(i, empty) for i in range(1, count + 1))[:size]
    with olefile.OleFileIO(BytesIO(storage)) as ole:
        if ole.sectorsize != 512 or not ole.fat or len(ole.fat) != size // 512 - 1:
            raise VbaError("Invalid compound file sectors")
        if gaps:
            _check_padding(ole, gaps, width)
        return _project(ole)


def read_modules(path: str | Path) -> dict[str, str]:
    """Return original VBA module names and source text without running code.

    :param path: A local, unchanged Jet 3 or Jet 4 database.
    :raises VbaError: If the VBA storage is unsupported or incomplete.
    """
    # mdb-export 1.0.1 rejects relative names beginning with "-" even after "--".
    path = Path(path).absolute()
    before = path.stat()
    with path.open("rb") as database:
        header = database.read(21)
    if len(header) != 21 or header[4:20] != b"Standard Jet DB\0" or header[20] > 1:
        raise VbaError("Expected a Jet 3 or Jet 4 database")
    jet4 = header[20] == 1
    try:
        modules = _unpack(_read_blocks(path, jet4), before.st_size, jet4)
    except VbaError:
        raise
    except Exception as error:
        raise VbaError("Cannot read VBA project") from error
    after = path.stat()
    if (
        before.st_mtime_ns != after.st_mtime_ns
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
    ):
        raise VbaError("Database changed during extraction")
    return modules
