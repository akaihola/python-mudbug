"""Read stored form and report layouts from Access 2000 databases."""

# The Blob format and property mappings are adapted from JetDB 0.4.0:
# https://github.com/dominion525/jetdb/blob/v0.4.0/crates/jetdb/src/form2000.rs
#
# MIT License
#
# Copyright (c) 2026 Dominion525
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import olefile

from mudbug import _access


class LayoutError(ValueError):
    """The database's layout storage cannot be read."""


_Kind = Literal["form", "report"]
_Properties = dict[str, int | str]
_Unmapped = dict[int, int | bytes | None]


@dataclass
class LayoutNode:
    """A section, control, control default, or report group level."""

    type_id: int
    type_name: str | None
    name: str | None
    properties: _Properties
    children: tuple["LayoutNode", ...] = ()
    unmapped_properties: _Unmapped = field(default_factory=dict, repr=False)


@dataclass
class Layout:
    """A named form or report, with its stored design and any extraction issues."""

    name: str
    kind: _Kind
    properties: _Properties = field(default_factory=dict)
    sections: tuple[LayoutNode, ...] = ()
    defaults: dict[int, LayoutNode] = field(default_factory=dict)
    group_levels: tuple[LayoutNode, ...] = ()
    other_nodes: tuple[LayoutNode, ...] = ()
    issues: tuple[str, ...] = ()
    unmapped_properties: _Unmapped = field(default_factory=dict, repr=False)


@dataclass
class Layouts:
    """The forms and reports in a database, in their stored directory order."""

    forms: dict[str, Layout]
    reports: dict[str, Layout]


_CONTROL_TYPES = {
    100: "Label",
    101: "Rectangle",
    102: "Line",
    103: "Image",
    104: "CommandButton",
    105: "OptionButton",
    106: "CheckBox",
    107: "OptionGroup",
    108: "BoundObjectFrame",
    109: "TextBox",
    110: "ListBox",
    111: "ComboBox",
    112: "Subform",
    114: "ObjectFrame",
    118: "PageBreak",
    119: "CustomControl",
    122: "ToggleButton",
    123: "TabControl",
    124: "Page",
    127: "EmptyCell",
}
_SECTION_TYPES = {
    152: "Detail",
    153: "Header",
    154: "Footer",
    155: "PageHeader",
    156: "PageFooter",
    157: "GroupHeader",
    158: "GroupFooter",
}
_GROUP_LEVEL = 159

# The ordinary geometry IDs are consecutive, beginning with Left. The public
# exports also confirm the shifted ListBox and ComboBox IDs and PageBreak Width.
_GEOMETRY = ("Left", "Top", "Width", "Height")
_GEOMETRY_START = {110: 0x61, 111: 0x63}
_BOX_TYPES = {*range(100, 113), 122, 123, 124}
_UNMAPPED_CONTROLS = {114, 119, 127}
_CONTROL_SOURCE_TYPES = {105, 106, 107, 108, 109, 110, 111, 122}
_CAPTION_IDS = {100: 0xDD, 104: 0xDD, 122: 0xE7, 124: 0xE8}
_OBJECT_PROPERTIES = {
    0x63: "Width",
    0x68: "Left",
    0x69: "Top",
    0xDC: "RecordSource",
    0xDD: "Caption",
}


def _property_names(type_id: int) -> dict[int, str]:
    if type_id in _SECTION_TYPES:
        # Group header/footer IDs are inferred from older reports.
        return {0x60: "Height", 0xDF: "Name"}
    if type_id == _GROUP_LEVEL:
        # The grouping expression uses this ID in older reports.
        return {0xDC: "ControlSource"}
    if type_id not in _CONTROL_TYPES or type_id in _UNMAPPED_CONTROLS:
        return {}
    names = {0xDC: "Name"}
    if type_id in _BOX_TYPES:
        names.update(enumerate(_GEOMETRY, _GEOMETRY_START.get(type_id, 0x60)))
    if type_id == 118:
        names.update({0x61: "Top", 0x62: "Width"})
    if type_id in _CONTROL_SOURCE_TYPES:
        names[0xDD] = "ControlSource"
    if type_id in _CAPTION_IDS:
        names[_CAPTION_IDS[type_id]] = "Caption"
    if type_id in (110, 111):
        names.update({0xDE: "RowSourceType", 0xDF: "RowSource"})
    if type_id == 112:
        names.update(
            {0xDD: "SourceObject", 0xDE: "LinkChildFields", 0xDF: "LinkMasterFields"}
        )
    return names


class _BlobReader:
    def __init__(self, data: bytes, kind: _Kind) -> None:
        self.data = memoryview(data)
        self.position = 0
        self.kind = kind
        self.issues: set[str] = set()

    def take(self, size: int) -> memoryview:
        end = self.position + size
        if end > len(self.data):
            raise LayoutError("Truncated design Blob")
        value = self.data[self.position : end]
        self.position = end
        return value

    def number(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little")

    def properties(self, names: dict[int, str]) -> tuple[_Properties, _Unmapped]:
        known: _Properties = {}
        unmapped: _Unmapped = {}
        while self.position < len(self.data) and self.data[self.position] < 0xFD:
            property_id = self.number(1)
            value = self.property_value(property_id)
            name = names.get(property_id)
            if name is None:
                if property_id in unmapped:
                    raise LayoutError("Duplicate property ID in design Blob")
                unmapped[property_id] = value
                continue
            if name in known:
                raise LayoutError("Duplicate property ID in design Blob")
            if isinstance(value, bytes):
                known[name] = value.decode("utf-16-le")
            elif value is not None:
                known[name] = value
        return known, unmapped

    def property_value(self, property_id: int) -> int | bytes | None:
        if property_id < 0x30:
            return None  # The boolean differs from its default.
        if property_id < 0x60:
            return self.number(1)
        if property_id < 0xBD:
            width = 2 if property_id < 0x80 else 4
            return int.from_bytes(self.take(width), "little", signed=True)
        length = self.number(1)
        if length == 0xFF:
            length = self.number(2)
        return bytes(self.take(length))

    def children(self, depth: int) -> tuple[LayoutNode, ...]:
        if depth == 64:
            raise LayoutError("Design Blob nests more than 64 levels")
        marker = self.number(1)
        if marker == 0xFE:
            count = 1
        elif marker == 0xFF:
            count = self.number(2)
        else:
            raise LayoutError("Invalid design Blob child list")
        return tuple(self.node(depth) for _ in range(count))

    def node(self, depth: int) -> LayoutNode:
        type_id = self.number(2)
        properties, unmapped = self.properties(_property_names(type_id))
        if self.position < len(self.data) and self.data[self.position] == 0xFD:
            self.position += 1
            children = ()
        else:
            children = self.children(depth + 1)
        type_name = _SECTION_TYPES.get(type_id) or _CONTROL_TYPES.get(type_id)
        if type_id in (153, 154):
            type_name = self.kind.title() + _SECTION_TYPES[type_id]
        if type_id == _GROUP_LEVEL:
            type_name = "GroupLevel"
        if type_name is None:
            self.issues.add(f"Unknown design node type {type_id}")
        elif type_id in _UNMAPPED_CONTROLS:
            self.issues.add(f"Name and geometry are unmapped for {type_name}")
        name = properties.pop("Name", None)
        return LayoutNode(
            type_id,
            type_name,
            name if isinstance(name, str) else None,
            properties,
            children,
            unmapped,
        )

    def layout(self, name: str) -> Layout:
        version = self.number(2)
        if version != 19:
            message = f"Unsupported design Blob version {version} (expected 19)"
            raise LayoutError(message)
        if self.take(6).tobytes() != b"\x13\0\0\0\0\0":
            raise LayoutError("Unrecognized Access 2000 design Blob header")
        expected_type = 150 if self.kind == "form" else 151
        if self.number(2) != expected_type:
            raise LayoutError("Design Blob kind disagrees with its directory")
        properties, unmapped = self.properties(_OBJECT_PROPERTIES)
        nodes = self.children(depth=0)
        if self.position != len(self.data):
            raise LayoutError("Unexpected bytes after the design tree")

        sections = []
        defaults = {}
        group_levels = []
        other_nodes = []
        for node in nodes:
            if node.type_id in _SECTION_TYPES:
                sections.append(node)
            elif self.kind == "report" and node.type_id == _GROUP_LEVEL:
                group_levels.append(node)
            elif node.type_id in _CONTROL_TYPES and not node.children:
                if node.type_id in defaults:
                    raise LayoutError("Duplicate control default in design Blob")
                defaults[node.type_id] = node
            else:
                other_nodes.append(node)
                if node.type_name is not None:
                    self.issues.add(f"Unexpected top-level node type {node.type_id}")
        return Layout(
            name=name,
            kind=self.kind,
            properties=properties,
            sections=tuple(sections),
            defaults=defaults,
            group_levels=tuple(group_levels),
            other_nodes=tuple(other_nodes),
            issues=tuple(sorted(self.issues)),
            unmapped_properties=unmapped,
        )


def _directory(data: bytes) -> dict[str, str]:
    """Map design names to numbered subfolders in a DirData stream."""
    if not data.startswith(bytes(4)):
        raise LayoutError("Invalid layout DirData header")
    offset = 4
    names = {}
    folded_names = set()
    storages = set()
    while offset < len(data):
        if data[offset] == 0 and not any(data[offset:]):
            break
        if data[offset] != 4 or offset + 2 > len(data):
            raise LayoutError("Invalid layout DirData entry")
        length = data[offset + 1]
        end = offset + 2 + length
        if (
            length < 6
            or length % 2
            or end > len(data)
            or data[end - 2 : end] != b"\0\0"
        ):
            raise LayoutError("Invalid layout DirData entry length")
        name = data[offset + 2 : end - 4].decode("utf-16-le")
        storage = str(int.from_bytes(data[end - 4 : end - 2], "little"))
        if "\0" in name or name.casefold() in folded_names or storage in storages:
            raise LayoutError("Invalid or duplicate layout DirData entry")
        names[name] = storage
        folded_names.add(name.casefold())
        storages.add(storage)
        offset = end
    return names


def _read_folder(ole: olefile.OleFileIO, folder: str, kind: _Kind) -> dict[str, Layout]:
    numbered = {
        parts[1]
        for parts in ole.listdir(streams=False, storages=True)
        if len(parts) == 2 and parts[0].lower() == folder.lower() and parts[1].isdigit()
    }
    dirs = [name for name in ("DirData", "\x03DirData") if ole.exists([folder, name])]
    if not dirs and not numbered:
        return {}
    if len(dirs) != 1:
        raise LayoutError("Missing or ambiguous layout DirData stream")
    names = _directory(_access.read_stream(ole, [folder, dirs[0]]))
    if set(names.values()) != numbered:
        raise LayoutError(
            "Layout DirData entries disagree with their numbered storages"
        )

    designs = {}
    for name, storage in names.items():
        try:
            data = _access.read_stream(ole, [folder, storage, "Blob"])
            designs[name] = _BlobReader(data, kind).layout(name)
        except (_access.StorageError, LayoutError) as error:
            designs[name] = Layout(name, kind, issues=(str(error),))
        except UnicodeDecodeError:
            designs[name] = Layout(
                name, kind, issues=("Invalid UTF-16LE in design Blob",)
            )
        except OSError:
            designs[name] = Layout(
                name, kind, issues=("Cannot read design Blob stream",)
            )
    return designs


def read_layouts(path: str | Path) -> Layouts:
    """Read stored Access 2000 form and report designs without opening Access.

    :param path: A local, unchanged Jet 4 database with MSysAccessObjects storage.
    :returns: The designs, with per-design issues for unsupported or damaged Blobs.
    :raises OSError: If the file metadata cannot be read.
    :raises LayoutError: If the database or its layout directory cannot be read.
    """
    path = Path(path).absolute()
    before = path.stat()
    try:
        if not _access.is_jet4(path):
            raise LayoutError(
                "Layout extraction requires an Access 2000 Jet 4 database"
            )
        blocks = _access.read_blocks(path, jet4=True)
        with _access.open_storage(
            blocks, before.st_size, jet4=True, allow_jet4_size_variants=True
        ) as ole:
            forms = _read_folder(ole, "Forms", "form")
            reports = _read_folder(ole, "Reports", "report")
            if ole.parsing_issues:
                raise LayoutError("Inconsistent layout compound file")
        _access.check_unchanged(path, before)
    except _access.StorageError as error:
        raise LayoutError(str(error)) from error
    except LayoutError:
        raise
    except UnicodeDecodeError as error:
        raise LayoutError("Invalid text in layout storage") from error
    except Exception as error:
        raise LayoutError("Cannot read layout storage") from error
    return Layouts(forms, reports)
