"""Read-only deployment discovery and workspace path validation."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import unicodedata
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .contract import Failure, display, invalid

REPO = Path(__file__).resolve().parents[2]
PROJECT_ID = re.compile(r"(?:main|p[0-9]{1,4})")
DEVICE = re.compile(r"(?i:CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])")


def relative_parts(value):
    parts = re.split(r"[/\\]", value)
    if any(
        not part or part in (".", "..") or part.endswith((" ", ".")) or len(part) > 120
        or DEVICE.fullmatch(part.split(".")[0].rstrip(" "))
        or any(unicodedata.category(ch).startswith("C") or ch in ':*?"<>|' for ch in part)
        for part in parts
    ) or len(parts) > 32 or len(value) > 240:
        raise invalid("unsafe_path")
    return tuple(parts)


def check_local(path):
    if not path.is_absolute() or (os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", path.drive)):
        raise invalid("unsafe_path")
    if ".." in path.parts or not path.anchor:
        raise invalid("unsafe_path")
    if os.name == "nt":
        import ctypes

        for part in path.parts[1:]:
            relative_parts(part)
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor))
        if drive_type not in (2, 3, 6):
            raise invalid("unsafe_path")
    elif path.anchor.startswith("//"):
        raise invalid("unsafe_path")
    return path


def _check_stat(info, directory):
    if info.st_mode and (stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )):
        raise invalid("unsafe_path")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise invalid("unsafe_path")


def check_path(path, *, directory=False):
    path = check_local(path)
    for parent in reversed(path.parents):
        _check_stat(parent.lstat(), True)
    info = path.lstat()
    _check_stat(info, directory)
    return info


@contextmanager
def _windows_handle(path, *, directory, read=False):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    final_path = kernel.GetFinalPathNameByHandleW
    final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    final_path.restype = wintypes.DWORD
    attributes = kernel.GetFileInformationByHandleEx
    attributes.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    attributes.restype = wintypes.BOOL
    file_type = kernel.GetFileType
    file_type.argtypes = [wintypes.HANDLE]
    file_type.restype = wintypes.DWORD
    before = path.lstat()
    _check_stat(before, directory)
    # Read attributes (or contents), share read and write only, OPEN_EXISTING.
    # OPEN_REPARSE_POINT makes the attributes describe the entry opened.
    flags = 0x00200000 | (0x02000000 if directory else 0)
    handle = create(str(path), 0x80000000 if read else 128, 1 if read else 3, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = final_path(handle, buf, len(buf), 0)
        tag_info = (wintypes.DWORD * 2)()
        after = path.lstat()
        _check_stat(after, directory)
        if (
            file_type(handle) != 1 or not attributes(handle, 9, tag_info, ctypes.sizeof(tag_info))
            or tag_info[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or bool(tag_info[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory
            or not 0 < size < len(buf)
            or os.path.normcase(buf.value.removeprefix("\\\\?\\").rstrip("\\"))
            != os.path.normcase(str(path).rstrip("\\"))
            or not os.path.samestat(before, after)
        ):
            raise invalid("unsafe_path")
        yield handle
    finally:
        close(handle)


@contextmanager
def hold_directories(path):
    check_local(path)
    if os.name != "nt":
        check_path(path, directory=True)
        yield
        return
    with ExitStack() as stack:
        for directory in [*reversed(path.parents), path]:
            stack.enter_context(_windows_handle(directory, directory=True))
        yield


@contextmanager
def hold_database(path):
    with hold_directories(path.parent):
        if os.name == "nt":
            with _windows_handle(path, directory=False):
                yield
        else:
            check_path(path)
            yield


@contextmanager
def _open_read(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            yield stream
        return
    import _winapi
    import msvcrt

    with _windows_handle(path, directory=False, read=True) as handle:
        process = _winapi.GetCurrentProcess()
        duplicate = _winapi.DuplicateHandle(process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
        try:
            fd = msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _winapi.CloseHandle(duplicate)
            raise
        with os.fdopen(fd, "rb") as stream:
            yield stream


def read_file(path, max_bytes):
    """Use a single verified file handle and bound bytes read from it."""
    with hold_directories(path.parent):
        before = path.lstat()
        _check_stat(before, False)
        with _open_read(path) as stream:
            actual = os.fstat(stream.fileno())
            after = path.lstat()
            _check_stat(after, False)
            if not os.path.samestat(before, actual) or not os.path.samestat(after, actual):
                raise invalid("unsafe_path")
            if actual.st_size > max_bytes:
                raise Failure("blocked", "input_budget_exceeded")
            raw = stream.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise Failure("blocked", "input_budget_exceeded")
            return raw


def workspace():
    root = Path.cwd()
    check_path(root, directory=True)
    return root


def read_txt(value, max_bytes):
    parts = relative_parts(value)
    if not parts[-1].lower().endswith(".txt"):
        raise invalid("invalid_txt")
    try:
        return read_file(workspace().joinpath(*parts), max_bytes)
    except OSError:
        raise invalid("input_unavailable") from None


@dataclass(frozen=True)
class DataSource:
    root: Path
    database: Path
    project_id: str | None = None
    projects: tuple = ()
    install_root: Path | None = None


def _database(root, project_id=None, projects=(), install_root=None):
    database = root / "data" / "vse_toolbox.db"
    try:
        check_path(database)
    except FileNotFoundError:
        raise Failure("db_unavailable", "db_missing") from None
    except OSError:
        raise Failure("db_unavailable", "open_failed") from None
    return DataSource(root, database, project_id, projects, install_root)


def _registration(install_root, requested):
    try:
        raw = json.loads(read_file(install_root / "state" / "projects.json", 256 * 1024).decode("utf-8-sig"))
        entries = raw["projects"]
        active = raw["active"]
        if not isinstance(entries, list):
            raise ValueError
        projects = {}
        for entry in entries:
            key = entry["id"]
            if not isinstance(key, str) or not PROJECT_ID.fullmatch(key) or key in projects:
                raise ValueError
            projects[key] = {"id": key, "name": display(entry.get("name"), 120), "active": key == active}
        if "main" not in projects or active not in projects:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, Failure, AttributeError):
        raise Failure("db_unavailable", "invalid_project_registry") from None
    selected = requested or active
    if selected not in projects:
        raise Failure("not_found", "workspace_project_absent")
    root = install_root if selected == "main" else install_root / "projects" / selected
    return _database(root, selected, tuple(projects.values()), install_root)


def is_bundled() -> bool:
    return (REPO / "_vse_agent_sign" / "contract.json").is_file()


def installation_root(exe_dir):
    return exe_dir.parent.parent if exe_dir.parent.name.lower() == "app" else None


def _portable_roots(exe_dir):
    yield exe_dir
    for name in ("LOCALAPPDATA", "APPDATA"):
        if os.environ.get(name):
            yield Path(os.environ[name]) / "VSE-Toolbox"
    yield Path.home() / "VSE-Toolbox"
    # tempfile.gettempdir() may probe for a writable directory.
    for name in ("TMPDIR", "TEMP", "TMP"):
        if os.environ.get(name):
            yield Path(os.environ[name]) / "VSE-Toolbox"
            break


def _bundled_source(root):
    v2_roots = []
    portable_roots = []
    seen = set()
    repo_norm = os.path.normcase(str(REPO.resolve()))
    for candidate in _portable_roots(REPO):
        try:
            key = os.path.normcase(str(candidate.resolve()))
        except OSError:
            continue
        if key == repo_norm or key in seen:
            continue
        seen.add(key)
        reg_file = candidate / "state" / "projects.json"
        if reg_file.is_file():
            v2_roots.append(candidate)
            continue
        try:
            portable_roots.append(_database(candidate))
        except Failure as failure:
            if failure.code != "db_missing":
                raise
    if v2_roots:
        if len(v2_roots) != 1:
            raise Failure("db_unavailable", "ambiguous_root")
        return _registration(v2_roots[0], root.workspace_project)
    if root.workspace_project is not None:
        raise Failure("not_found", "workspace_project_absent")
    if len(portable_roots) != 1:
        raise Failure("db_unavailable", "ambiguous_root" if portable_roots else "db_missing")
    return portable_roots[0]


def resolve_data_source(root):
    explicit = root.data_root if root.data_root is not None else os.environ.get("VSE_DATA_ROOT") or None
    frozen = bool(getattr(sys, "frozen", False))
    exe_dir = Path(sys.executable).parent if frozen else REPO
    install = installation_root(exe_dir) if frozen else None
    if explicit is not None:
        if root.workspace_project is not None:
            raise invalid("binding_conflict")
        explicit_path = check_local(Path(explicit))
        inferred_install = install
        if inferred_install is None:
            if (explicit_path / "state" / "projects.json").is_file():
                inferred_install = explicit_path
            elif (
                explicit_path.parent.name == "projects"
                and (explicit_path.parent.parent / "state" / "projects.json").is_file()
            ):
                inferred_install = explicit_path.parent.parent
        return _database(explicit_path, install_root=inferred_install)
    if install is not None:
        return _registration(install, root.workspace_project)
    if not frozen and is_bundled():
        return _bundled_source(root)
    if root.workspace_project is not None:
        raise Failure("not_found", "workspace_project_absent")
    if not frozen:
        return _database(REPO)

    found = {}
    for candidate in _portable_roots(exe_dir):
        try:
            source = _database(candidate)
        except Failure as failure:
            if failure.code != "db_missing":
                raise
        else:
            found[os.path.normcase(str(candidate.resolve()))] = source
    if len(found) != 1:
        raise Failure("db_unavailable", "ambiguous_root" if found else "db_missing")
    return next(iter(found.values()))
