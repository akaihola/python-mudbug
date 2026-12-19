"""VBA extraction from public samples and generated storage pages."""

import logging
import os
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into
from unittest.mock import patch

import pytest

from mudbug import _access, vba

DATA = Path(os.environ["MDBTESTDATA"]) / "data"
NORTHWIND = DATA / "nwind.mdb"


def check_northwind(modules: dict[str, str]) -> None:
    assert len(modules) == 15
    assert {"Startup", "Form_Orders", "Report_Sales by Year"} <= modules.keys()
    for name, text in modules.items():
        assert text.startswith(f'Attribute VB_Name = "{name}"\r\n')
    source = "".join(modules[name] for name in sorted(modules))
    assert source.count("\r\n") == 1022
    assert sha256(source.encode()).hexdigest() == (
        "042b96ff4b2e9164bf8ff663e5cf711a9aabddcfac87a038cc00a6501c77e3d8"
    )


def test_jet3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("-North wind $HOME.mdb")
    original = NORTHWIND.read_bytes()
    path.write_bytes(original)
    handlers = logging.root.handlers.copy()
    level = logging.root.level
    check_northwind(vba.read_modules(str(path)))
    assert logging.root.handlers == handlers
    assert logging.root.level == level
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [tmp_path / path]


def jet4_page(index: int, data: bytes) -> bytes:
    page = bytearray(4096)
    page[0] = 1
    pack_into("<I", page, 4, 17)
    pack_into("<HH", page, 12, 1, 91)
    pack_into("<H", page, 91, 2)
    page[93:4085] = data.ljust(3992, b"\0")
    pack_into("<IHHHB", page, 4085, index, 3998, 3994, 1, 3)
    return bytes(page)


def test_jet4(tmp_path: Path) -> None:
    # Repack the public project's bytes into Jet 4 pages in reverse order.
    # Only the two metadata queries are simulated.
    blocks = _access.read_blocks(NORTHWIND, jet4=False)
    size = int.from_bytes(blocks[0][4:8], "little")
    storage = bytearray(size)
    for index, data in blocks.items():
        if index:
            start = (index - 1) * 241
            storage[start : start + 241] = data[: size - start]
    pages = [jet4_page(0, pack("<II", 5, size))]
    for start in range(0, size, 3992):
        pages.append(jet4_page(len(pages), bytes(storage[start : start + 3992])))
    header = b"\0\1\0\0Standard Jet DB\0\1"
    path = tmp_path / "sample.mdb"
    path.write_bytes(header.ljust(4096, b"\0") + b"".join(reversed(pages)))
    # The low 24 bits of the catalogue ID identify the table page.
    tables = [{"Type": "1", "Name": "MSysAccessObjects", "Id": str(0x1000011)}]
    catalogue = [{"ID": str(i)} for i in range(len(pages))]
    with patch.object(_access, "_records", side_effect=[tables, catalogue]):
        check_northwind(vba.read_modules(path))


def test_jet3_missing_data() -> None:
    # Block 61 is padding. Its neighbour contains stream data.
    blocks = _access.read_blocks(NORTHWIND, jet4=False)
    del blocks[60]
    with (
        pytest.raises(_access.StorageError, match="outside stream padding"),
        _access.open_storage(blocks, NORTHWIND.stat().st_size, jet4=False),
    ):
        pytest.fail("Expected a missing block to reject the storage")


def test_jet4_missing_data() -> None:
    blocks = {0: pack("<II", 5, 8192), 1: bytes(3992), 3: bytes(3992)}
    with (
        pytest.raises(_access.StorageError, match="Missing Jet 4"),
        _access.open_storage(blocks, 16384, jet4=True),
    ):
        pytest.fail("Expected a missing block to reject the storage")


def test_bad_row_flags() -> None:
    page = bytearray(jet4_page(1, b""))
    pack_into("<H", page, 14, 91 | 0x4000)
    with pytest.raises(_access.StorageError, match="row"):
        list(_access._page_blocks(bytes(page), jet4=True))


def test_duplicate_blocks(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.mdb"
    path.write_bytes(jet4_page(1, b"") * 2)
    tables = [{"Type": "1", "Name": "MSysAccessObjects", "Id": "17"}]
    with (
        patch.object(_access, "_records", side_effect=[tables, [{"ID": "1"}]]),
        pytest.raises(_access.StorageError, match="Duplicate"),
    ):
        _access.read_blocks(path, jet4=True)


def test_missing_mdbtools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(vba.VbaError, match="mdb-export"):
        vba.read_modules(NORTHWIND)


def test_other_storage() -> None:
    with pytest.raises(vba.VbaError, match="MSysAccessStorage"):
        vba.read_modules(DATA / "DateTestDatabase.mdb")


def test_accdb() -> None:
    with pytest.raises(vba.VbaError, match="Jet 3 or Jet 4"):
        vba.read_modules(DATA / "ASampleDatabase.accdb")
