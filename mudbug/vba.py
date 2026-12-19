"""Read VBA source from Jet databases with MSysAccessObjects storage."""

from pathlib import Path

import olefile
from oletools.olevba import VBA_Project

from mudbug import _access


class VbaError(ValueError):
    """The database has no supported, intact VBA project."""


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


def read_modules(path: str | Path) -> dict[str, str]:
    """Return original VBA module names and source text without running code.

    :param path: A local, unchanged Jet 3 or Jet 4 database.
    :raises VbaError: If the VBA storage is unsupported or incomplete.
    """
    # mdb-export 1.0.1 rejects relative names beginning with "-" even after "--".
    path = Path(path).absolute()
    before = path.stat()
    try:
        jet4 = _access.is_jet4(path)
        try:
            blocks = _access.read_blocks(path, jet4)
            with _access.open_storage(blocks, before.st_size, jet4) as ole:
                modules = _project(ole)
        except (_access.StorageError, VbaError):
            raise
        except Exception as error:
            raise VbaError("Cannot read VBA project") from error
        _access.check_unchanged(path, before)
    except _access.StorageError as error:
        raise VbaError(str(error)) from error
    return modules
