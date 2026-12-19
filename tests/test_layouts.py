"""Access layouts checked against public SaveAsText exports and generated Blobs."""

import os
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from struct import pack
from types import SimpleNamespace
from unittest.mock import Mock

import olefile
import pytest

from mudbug import _access, layouts


@dataclass
class ExportNode:
    type_name: str
    properties: dict[str, int | str] = field(default_factory=dict)
    children: list["ExportNode"] = field(default_factory=list)


_PROPERTIES = {
    "Name",
    "Left",
    "Top",
    "Width",
    "Height",
    "Caption",
    "RecordSource",
    "ControlSource",
    "RowSourceType",
    "RowSource",
    "SourceObject",
    "LinkChildFields",
    "LinkMasterFields",
}


def export_text(value: str) -> str:
    def unescape(match: re.Match[str]) -> str:
        text = match[1]
        if len(text) == 1:
            return text
        return chr(int(text, 8))

    return re.sub(r'\\([0-7]{3}|["\\])', unescape, value[1:-1])


def access_export(path: Path) -> ExportNode:
    """Read the layout subset of the public, version 19 SaveAsText files."""
    stack = [ExportNode("")]
    text_property = None
    for line in path.read_text(encoding="cp932").splitlines():
        line = line.strip()
        if line.startswith('"') and text_property is not None:
            previous = stack[-1].properties[text_property]
            stack[-1].properties[text_property] = str(previous) + export_text(line)
            continue
        text_property = None
        if line == "End":
            child = stack.pop()
            if child.type_name:
                stack[-1].children.append(child)
            else:
                stack[-1].children.extend(child.children)
        elif line == "Begin" or line.startswith("Begin "):
            stack.append(ExportNode(line[5:].strip()))
        elif line.endswith(" = Begin"):
            stack.append(ExportNode(""))
        else:
            key, _, value = line.partition(" =")
            if key in _PROPERTIES:
                if value.startswith('"'):
                    stack[-1].properties[key] = export_text(value)
                    text_property = key
                else:
                    stack[-1].properties[key] = int(value)
    assert len(stack) == 1
    (root,) = stack[0].children
    return root


def check_node(node: layouts.LayoutNode, exported: ExportNode, context: str) -> None:
    context = f"{context}/{node.name or node.type_name}"
    export_type = {"Tab": "TabControl", "Section": "Detail"}.get(
        exported.type_name, exported.type_name
    )
    assert node.type_name == export_type, context
    assert node.name == exported.properties.get("Name"), context
    expected = {
        key: value for key, value in exported.properties.items() if key != "Name"
    }
    assert node.properties == expected, context
    assert len(node.children) == len(exported.children), context
    for child, export_child in zip(node.children, exported.children, strict=True):
        check_node(child, export_child, context)


@pytest.fixture
def jetdb_data() -> Path:
    value = os.environ.get("JETDB_TESTDATA")
    if value is None:
        pytest.skip("Set JETDB_TESTDATA to JetDB v0.4.0's testdata directory")
    return Path(value) / "V2000"


@pytest.mark.kwparametrize(
    dict(basename="propertyIdTestV2000", counts=(87, 19)),
    dict(basename="controlPropertyTestV2000", counts=(48, 48)),
)
def test_access_exports(
    jetdb_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    basename: str,
    counts: tuple[int, int],
) -> None:
    original = (jetdb_data / f"{basename}.mdb").read_bytes()
    path = Path("-layout $HOME.mdb")
    monkeypatch.chdir(tmp_path)
    path.write_bytes(original)
    result = layouts.read_layouts(path)
    exports = jetdb_data / "saveastext" / basename
    assert (len(result.forms), len(result.reports)) == counts
    for folder, designs in (("forms", result.forms), ("reports", result.reports)):
        by_name = {path.stem: path for path in (exports / folder).glob("*.txt")}
        assert designs.keys() == by_name.keys()
        for name, design in designs.items():
            assert not design.issues, (name, design.issues)
            exported = access_export(by_name[name])
            assert exported.type_name.lower() == design.kind
            assert design.name == name
            assert design.properties == exported.properties, name
            actual = (*design.defaults.values(), *design.group_levels, *design.sections)
            assert len(actual) == len(exported.children), name
            for node, expected in zip(actual, exported.children, strict=True):
                check_node(node, expected, name)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [tmp_path / path]


def text_property(property_id: int, value: str) -> bytes:
    data = value.encode("utf-16-le")
    return bytes((property_id, len(data))) + data


def node(type_id: int, properties: bytes, *children: bytes) -> bytes:
    ending = b"\xfd"
    if children:
        ending = pack("<BH", 0xFF, len(children)) + b"".join(children)
    return pack("<H", type_id) + properties + ending


def test_group_levels_defaults_and_explicit_zero() -> None:
    textbox = node(109, b"\x60\0\0" + text_property(0xDC, "顧客"))
    detail = node(152, text_property(0xDF, "Detail"), textbox)
    header = node(157, b"\x60\xa0\x05" + text_property(0xDF, "GroupHeader0"))
    group = node(159, text_property(0xDC, "Region"))
    default = node(109, b"\x63\x2c\x01")
    report = b"\x13\0\x13\0\0\0\0\0\x97\0\xff\x04\0"
    design = layouts._BlobReader(report + default + group + header + detail, "report")
    result = design.layout("Customers")
    assert result.issues == ()
    assert result.group_levels[0].properties == {"ControlSource": "Region"}
    assert result.sections[0].type_name == "GroupHeader"
    assert result.sections[0].properties == {"Height": 1440}
    child = result.sections[1].children[0]
    assert child.name == "顧客"
    assert child.properties == {"Left": 0}
    assert result.defaults[child.type_id].properties == {"Height": 300}


def test_truncated_blob() -> None:
    data = b"\x13\0\x13\0\0\0\0\0\x96\0\xfe" + node(152, text_property(0xDF, "Detail"))
    for size in range(len(data)):
        with pytest.raises(layouts.LayoutError, match="Truncated"):
            layouts._BlobReader(data[:size], "form").layout("Test")
    with pytest.raises(layouts.LayoutError, match="Unexpected bytes"):
        layouts._BlobReader(data + b"\0", "form").layout("Test")


def test_depth_limit() -> None:
    detail = node(152, b"")
    for _ in range(65):
        detail = node(152, b"", detail)
    data = b"\x13\0\x13\0\0\0\0\0\x96\0\xfe" + detail
    with pytest.raises(layouts.LayoutError, match="nests more than"):
        layouts._BlobReader(data, "form").layout("Test")


def test_bad_blob_keeps_other_designs(
    jetdb_data: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_stream = _access.read_stream

    def corrupt(ole, path: list[str]) -> bytes:
        data = read_stream(ole, path)
        if path == ["Forms", "1", "Blob"]:
            return b"\x15\0" + data[2:]
        if path == ["Reports", "1", "Blob"]:
            return data[:10] + b"\xdd\x01x\xff\0\0"  # Odd-length Caption.
        return data

    monkeypatch.setattr(_access, "read_stream", corrupt)
    result = layouts.read_layouts(jetdb_data / "propertyIdTestV2000.mdb")
    assert [issue for form in result.forms.values() for issue in form.issues] == [
        "Unsupported design Blob version 21 (expected 19)"
    ]
    assert [issue for report in result.reports.values() for issue in report.issues] == [
        "Invalid UTF-16LE in design Blob"
    ]
    assert sum(bool(form.sections) for form in result.forms.values()) == 86
    assert sum(bool(report.sections) for report in result.reports.values()) == 18


def test_missing_layout_block(
    jetdb_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = jetdb_data / "controlPropertyTestV2000.mdb"
    blocks = _access.read_blocks(path, jet4=True)
    # The fixture already omits the final block. A second missing block
    # must cause a failure even when layout extraction allows final padding.
    del blocks[max(blocks)]
    monkeypatch.setattr(_access, "read_blocks", lambda path, jet4: blocks)
    with pytest.raises(layouts.LayoutError, match="Missing Jet 4"):
        layouts.read_layouts(path)


def test_jet3(tmp_path: Path) -> None:
    # Version check runs before storage access.
    path = tmp_path / "jet3.mdb"
    path.write_bytes(b"\0\1\0\0Standard Jet DB\0\0")
    with pytest.raises(layouts.LayoutError, match="Access 2000 Jet 4"):
        layouts.read_layouts(path)


def test_empty_and_shared_names(jetdb_data: Path) -> None:
    assert layouts.read_layouts(jetdb_data / "testV2000.mdb") == layouts.Layouts({}, {})
    result = layouts.read_layouts(jetdb_data / "sameNameTestV2000.mdb")
    assert list(result.forms) == list(result.reports) == ["Shared"]
    assert result.forms["Shared"].properties != result.reports["Shared"].properties
    assert result.forms["Shared"].issues == result.reports["Shared"].issues == ()


def test_final_missing_block_must_be_padding(
    jetdb_data: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = jetdb_data / "propertyIdTestV2000.mdb"
    blocks = _access.read_blocks(path, jet4=True)
    del blocks[max(blocks)]
    monkeypatch.setattr(_access, "read_blocks", lambda path, jet4: blocks)
    with pytest.raises(layouts.LayoutError):
        layouts.read_layouts(path)


def test_database_change_invalidates_layouts(
    jetdb_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "sample.mdb"
    path.write_bytes((jetdb_data / "sameNameTestV2000.mdb").read_bytes())
    read_stream = _access.read_stream

    def change_file(ole, stream_path: list[str]) -> bytes:
        data = read_stream(ole, stream_path)
        if stream_path[-1] == "Blob":
            with path.open("ab") as database:
                database.write(b"\0")
        return data

    monkeypatch.setattr(_access, "read_stream", change_file)
    with pytest.raises(layouts.LayoutError, match="Database changed"):
        layouts.read_layouts(path)


def test_other_nodes_and_unmapped_control() -> None:
    custom = node(119, b"\x60\x0c\0" + text_property(0xDC, "Custom"))
    detail = node(152, text_property(0xDF, "Detail"), custom)
    unknown = node(200, b"\x61\0\0", node(100, text_property(0xDC, "Label1")))
    malformed_default = node(107, b"", node(105, b""))
    header = b"\x13\0\x13\0\0\0\0\0\x96\0\xff\x03\0"
    result = layouts._BlobReader(header + unknown + detail + malformed_default, "form")
    form = result.layout("Test")
    assert form.issues == (
        "Name and geometry are unmapped for CustomControl",
        "Unexpected top-level node type 107",
        "Unknown design node type 200",
    )
    control = form.sections[0].children[0]
    assert control.name is None
    assert control.properties == {}
    assert control.unmapped_properties == {0x60: 12, 0xDC: "Custom".encode("utf-16-le")}
    assert [entry.type_id for entry in form.other_nodes] == [200, 107]
    assert form.other_nodes[0].unmapped_properties == {0x61: 0}
    assert form.other_nodes[0].children[0].name == "Label1"


def test_jetdb_storage_variants(jetdb_data: Path) -> None:
    # Five of these files store their final directory sector past the size
    # declared in block zero. Other files have free sectors in the same tail.
    populated = {
        "controlPropertyTestV2000": (48, 48),
        "macroGeneratedTestV2000": (1, 1),
        "macroTestV2000": (1, 0),
        "propertyIdTestV2000": (87, 19),
        "sameNameTestV2000": (1, 1),
    }
    paths = sorted(jetdb_data.glob("*.mdb"))
    assert len(paths) == 21
    for path in paths:
        data = layouts.read_layouts(path)
        assert (len(data.forms), len(data.reports)) == populated.get(path.stem, (0, 0))


def test_original_access_2000() -> None:
    path = os.environ.get("QBF2K_MDB")
    if path is None:
        pytest.skip("Set QBF2K_MDB to the MDB extracted from Microsoft's Qbf2k sample")
    read = layouts.read_layouts(path)
    assert read.forms.keys() == {"frmCreateQBF", "Customers"}
    form = read.forms["frmCreateQBF"]
    assert form.issues == ()
    assert form.properties["Caption"] == "Create QBF Forms"
    (detail,) = form.sections
    assert detail.name == "Detail0"
    control = next(child for child in detail.children if child.name == "lstFormsList")
    assert control.type_name == "ListBox"
    assert control.properties["Left"] == 180
    assert control.properties["RowSourceType"] == "ListForms"
    assert read.forms["Customers"].issues == (
        "Unsupported design Blob version 17 (expected 19)",
    )


def test_missing_database_path(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        layouts.read_layouts(tmp_path / "absent.mdb")


def test_layout_stream_requires_allocated_sector() -> None:
    ole = Mock(spec=olefile.OleFileIO)
    ole.direntries = [
        SimpleNamespace(
            entry_type=olefile.STGTY_STREAM, size=4096, is_minifat=False, isectStart=0
        ),
    ]
    ole._find.return_value = 0
    ole.fat = [olefile.FREESECT]
    ole.sectorsize = 512
    ole.openstream.return_value = BytesIO(bytes(4096))
    with pytest.raises(_access.StorageError, match="compound file chain"):
        _access.read_stream(ole, ["Forms", "0", "Blob"])
