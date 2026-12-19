"""Read embedded compound files from the MSysAccessObjects table."""

import csv
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from io import BytesIO, TextIOWrapper
from os import stat_result
from pathlib import Path
from struct import Struct, unpack_from
from subprocess import PIPE

import olefile

from mudbug.mdbreader import mdb_action


class StorageError(ValueError):
    """The embedded compound file cannot be read safely."""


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
        raise StorageError("Install mdb-tools and put mdb-export on PATH") from error
    return csv.DictReader(TextIOWrapper(data, encoding="utf-8", newline=""))


def _table_page(path: Path) -> int:
    page = None
    for row in _records(path, "MSysObjects"):
        if row["Type"] != "1":
            continue
        name = row["Name"].casefold()
        if name == "msysaccessstorage":
            raise StorageError("MSysAccessStorage databases are unsupported")
        if name == "msysaccessobjects":
            page = int(row["Id"]) & 0xFFFFFF
    if not page:
        raise StorageError("Missing MSysAccessObjects table")
    return page


def _page_blocks(page: bytes, jet4: bool) -> Iterator[tuple[int, bytes]]:
    count_at, layout = (12, _JET4) if jet4 else (8, _JET3)
    count = unpack_from("<H", page, count_at)[0]
    end = len(page)
    for i in range(count):
        # Rows grow backwards. Reject flags for deleted or indirect rows.
        start = unpack_from("<H", page, count_at + 2 + i * 2)[0]
        if start < count_at + 2 + 2 * count or end - start != layout.size:
            raise StorageError("Unsupported MSysAccessObjects row")
        columns, data, index, *trailer = layout.unpack_from(page, start)
        # End of fields, ID offset, variable field count and non-null mask.
        id_at = len(data) + (2 if jet4 else 1)
        if columns != 2 or trailer != [id_at + 4, id_at, 1, 3]:
            raise StorageError("Invalid MSysAccessObjects columns")
        yield index, data
        end = start


def read_blocks(path: Path, jet4: bool) -> dict[int, bytes]:
    # Even in hex mode mdb-export 1.0.1 truncates Jet 3 blocks and returns
    # empty Jet 4 blocks. Use it for IDs and read the payloads directly.
    table = _table_page(path)
    ids = [int(row["ID"]) for row in _records(path, "MSysAccessObjects")]
    page_size = 4096 if jet4 else 2048
    blocks = {}
    with path.open("rb") as database:
        while page := database.read(page_size):
            if len(page) != page_size:
                raise StorageError("Truncated Jet page")
            if page[0] != 1 or unpack_from("<I", page, 4)[0] != table:
                continue
            for index, data in _page_blocks(page, jet4):
                if index in blocks:
                    raise StorageError("Duplicate storage block")
                blocks[index] = data
    if (
        len(blocks) != len(ids)
        or blocks.keys() != set(ids)
        or not {0, 1} <= blocks.keys()
    ):
        raise StorageError("Storage blocks disagree with the catalogue")
    return blocks


def _check_padding(ole: olefile.OleFileIO, gaps: set[int], width: int) -> None:
    """Accept omitted blocks only in the unused tail of a stream's last sector."""
    # The first sector is the header. FAT sector numbers start after it.
    if ole.fat is None or ole.direntries is None:
        raise StorageError("Missing compound file directory")
    used = set()
    for first in (ole.first_dir_sector, ole.first_mini_fat_sector):
        if first is None:
            raise StorageError("Missing compound file directory sector")
        used.update(_fat_chain(ole.fat, first, used))
    padding = {}
    for entry in ole.direntries:
        if (
            not entry
            or entry.entry_type not in (olefile.STGTY_ROOT, olefile.STGTY_STREAM)
            or entry.size == 0
            or entry.is_minifat
        ):
            continue
        chain = _fat_chain(ole.fat, entry.isectStart, used)
        if len(chain) != (entry.size + 511) // 512:
            raise StorageError("Invalid stream chain")
        used.update(chain)
        padding[chain[-1] + 1] = (entry.size - 1) % 512 + 1
    for index in gaps:
        sector, offset = divmod((index - 1) * width, 512)
        end = min(index * width, (len(ole.fat) + 1) * 512)
        if offset < padding.get(sector, 512) or end > (sector + 1) * 512:
            raise StorageError("Missing block outside stream padding")


def _fat_chain(fat: Sequence[int] | None, sector: int, used: set[int]) -> list[int]:
    # Every allocated chain must end explicitly, even if its stream has
    # already reached the byte count declared in its directory entry.
    if fat is None:
        raise StorageError("Missing compound file allocation table")
    chain = []
    seen = set()
    while sector != olefile.ENDOFCHAIN:
        if sector >= len(fat) or sector in used or sector in seen:
            raise StorageError("Invalid or overlapping compound file chain")
        chain.append(sector)
        seen.add(sector)
        sector = fat[sector]
    return chain


def _check_chain_size(
    fat: Sequence[int] | None,
    first: int | None,
    size: int,
    sector_size: int | None,
) -> None:
    if first is None or not sector_size:
        raise StorageError("Missing compound file stream sector")
    if len(_fat_chain(fat, first, set())) != (size + sector_size - 1) // sector_size:
        raise StorageError("Invalid compound file stream length")


def read_stream(ole: olefile.OleFileIO, path: list[str]) -> bytes:
    """Return a stream after verifying the allocation of its sectors."""
    if ole.direntries is None:
        raise StorageError("Missing compound file directory")
    entry = ole.direntries[ole._find(path)]
    if entry is None or entry.entry_type != olefile.STGTY_STREAM:
        raise StorageError("Expected a compound file stream")
    if entry.size and entry.is_minifat and ole.minifat is None:
        # olefile loads both of these regular streams on the first mini-stream read.
        if ole.root is None:
            raise StorageError("Missing compound file root")
        _check_chain_size(ole.fat, ole.root.isectStart, ole.root.size, ole.sectorsize)
        size = ole.num_mini_fat_sectors * ole.sectorsize
        _check_chain_size(ole.fat, ole.first_mini_fat_sector, size, ole.sectorsize)
    with ole.openstream(path) as stream:
        if entry.size:
            fat = ole.minifat if entry.is_minifat else ole.fat
            width = ole.minisectorsize if entry.is_minifat else ole.sectorsize
            _check_chain_size(fat, entry.isectStart, entry.size, width)
        data = stream.read()
    if len(data) != entry.size:
        raise StorageError("Truncated compound file stream")
    return data


def is_jet4(path: Path) -> bool:
    with path.open("rb") as database:
        header = database.read(21)
    if len(header) != 21 or header[4:20] != b"Standard Jet DB\0" or header[20] > 1:
        raise StorageError("Expected a Jet 3 or Jet 4 database")
    return header[20] == 1


def check_unchanged(path: Path, before: stat_result) -> None:
    after = path.stat()
    if (
        before.st_mtime_ns != after.st_mtime_ns
        or before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
    ):
        raise StorageError("Database changed during extraction")


@contextmanager
def open_storage(
    blocks: dict[int, bytes],
    file_size: int,
    jet4: bool,
    *,
    allow_jet4_size_variants: bool = False,
) -> Generator[olefile.OleFileIO, None, None]:
    # Block zero declares the intended length, excluding final block padding.
    size = unpack_from("<I", blocks[0], 4)[0]
    width = len(blocks[1])
    count = (size + width - 1) // width
    if size > file_size or size % 512 or max(blocks) > count:
        raise StorageError("Invalid storage length")
    gaps = set(range(1, count + 1)).difference(blocks)
    if jet4 and gaps and not (allow_jet4_size_variants and gaps == {count}):
        raise StorageError("Missing Jet 4 storage block")
    empty = bytes(width)
    storage = b"".join(blocks.get(i, empty) for i in range(1, count + 1))
    if jet4 and allow_jet4_size_variants and not gaps:
        size = _allocated_size(storage, size, file_size)
    with olefile.OleFileIO(BytesIO(storage[:size])) as ole:
        if ole.sectorsize != 512 or not ole.fat or len(ole.fat) != size // 512 - 1:
            raise StorageError("Invalid compound file sectors")
        if gaps:
            _check_padding(ole, gaps, width)
        yield ole


def _allocated_size(storage: bytes, declared_size: int, file_size: int) -> int:
    # Some Jet 4 databases store more sectors than block zero declares.
    # Inspect only complete sectors already present in the last stored block.
    available_size = min(len(storage), file_size) // 512 * 512
    if available_size <= declared_size:
        return declared_size
    with olefile.OleFileIO(BytesIO(storage[:available_size])) as ole:
        if ole.sectorsize != 512 or not ole.fat:
            raise StorageError("Invalid compound file sectors")
        # FAT sector numbers start after the header. Bytes in free sectors can
        # contain stale data, so use allocation rather than their contents.
        declared_sectors = declared_size // 512 - 1
        for sector in range(len(ole.fat) - 1, declared_sectors - 1, -1):
            if ole.fat[sector] != olefile.FREESECT:
                return (sector + 2) * 512
    return declared_size
