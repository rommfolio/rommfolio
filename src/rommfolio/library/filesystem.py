"""Shared Linux filesystem primitives, independent of inventory and workflows."""
import ctypes
import errno
import fcntl
import os
import unicodedata
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from uuid import uuid4

_FLATPAK_INFO = Path("/.flatpak-info")
_PORTAL_ALIAS = Path("/run/user") / str(os.getuid()) / "doc"
_PORTAL_MOUNT = Path("/run/flatpak/doc")


def safe_path(value):
    if (not isinstance(value, str) or not value or "\\" in value
            or any(ord(c) < 32 for c in value)
            or any(p in ("", ".", "..") for p in value.split("/"))):
        raise ValueError("Unsafe or missing ROM path")
    return value


def path_key(value):
    return unicodedata.normalize("NFC", value).casefold()


class PathClaims:
    """Detect equal, nested and enclosing claims using normalized path keys."""

    def __init__(self, paths):
        self.paths = set()
        self.parents = set()
        self.add(paths)

    def add(self, paths):
        for path in paths:
            self.paths.add(path)
            self.parents.update(_parent_keys(path))

    def overlaps(self, paths):
        return any(path in self.paths or path in self.parents
                   or any(parent in self.paths for parent in _parent_keys(path)) for path in paths)


def _parent_keys(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def _flatpak_document_root(root, traversed, parent_fd):
    if traversed != _PORTAL_ALIAS.parts or not _FLATPAK_INFO.is_file():
        return None
    suffix = root.relative_to(_PORTAL_ALIAS)
    if ".." in suffix.parts:
        return None
    try:
        target = os.readlink(_PORTAL_ALIAS.name, dir_fd=parent_fd)
    except OSError:
        return None
    if target in ("../../flatpak/doc", str(_PORTAL_MOUNT)):
        return _PORTAL_MOUNT / suffix
    return None


@contextmanager
def open_root(root):
    # Keep no-follow traversal even when Flatpak's trusted doc alias redirects
    # us to its private Documents portal mount.
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("The library root must be absolute")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for end, part in enumerate(root.parts[1:], start=2):
            try:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except NotADirectoryError:
                portal_root = _flatpak_document_root(root, root.parts[:end], fd)
                if portal_root is None:
                    raise
                with open_root(portal_root) as portal_fd:
                    yield portal_fd
                return
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


@contextmanager
def operation_lock(lock_path):
    """Hold a nonblocking exclusive lock; all workflows must share the same path."""
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another library operation is in progress.") from None
        yield


def check_directory_writable(directory_fd):
    """Test writes on the already validated directory without reopening its path."""
    probe = f".rommfolio-write-check-{uuid4().hex}"
    fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
    try:
        os.close(fd)
    finally:
        os.unlink(probe, dir_fd=directory_fd)


def check_open_root(root, root_fd):
    try:
        with open_root(root) as current_fd:
            unchanged = os.path.samestat(os.fstat(root_fd), os.fstat(current_fd))
    except OSError as exc:
        raise ValueError(f"The ROM library folder could not be reopened ({root}): {exc}") from exc
    if not unchanged:
        raise ValueError(f"The ROM library folder changed during verification: {root}")


def library_accessible(root, *, writable=False):
    return root is not None and root.is_dir() and (not writable or os.access(root, os.W_OK))


def library_display_path(root):
    try:
        path = os.getxattr(root, "user.document-portal.host-path").rstrip(b"\0")
    except OSError:
        path = os.fsencode(root)
    return path.decode("utf-8", errors="replace")


def library_free_space(root):
    with open_root(root) as root_fd:
        return available_bytes(root_fd)


def library_disk_usage(root, cancel):
    """Allocated bytes under the selected folder, without following symlinks."""
    def failed(error):
        raise error

    blocks = 0
    links = set()
    try:
        with open_root(root) as root_fd:
            for _, _, files, fd in os.fwalk(".", dir_fd=root_fd, onerror=failed):
                if cancel.is_set():
                    return None
                blocks += os.fstat(fd).st_blocks
                for name in files:
                    if cancel.is_set():
                        return None
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if info.st_nlink > 1:
                        key = (info.st_dev, info.st_ino)
                        if key in links:
                            continue
                        links.add(key)
                    blocks += info.st_blocks
    except (OSError, ValueError):
        return None  # Don't present a partial count as the folder total.
    return blocks * 512


def inspect_library_folder(root, *, writable=False):
    """Return the display path, accessibility and optional free bytes for one folder."""
    available = library_accessible(root, writable=writable)
    display = library_display_path(root) if root else ""
    free = None
    if available:
        # Capacity is optional even for an accessible folder.
        with suppress(OSError, ValueError):
            free = library_free_space(root)
    return display, available, free


def available_bytes(directory_fd):
    info = os.fstatvfs(directory_fd)
    return info.f_bavail * info.f_frsize


class DirectoryIndex:
    """Name snapshot for one read-only pass. A None spelling denotes a normalized collision."""

    def __init__(self):
        self.directories = {}
        self.versions = {}

    def names(self, fd):
        info = os.fstat(fd)
        identity = (info.st_dev, info.st_ino)
        version = info.st_ctime_ns, info.st_mtime_ns
        if self.versions.get(identity) != version:
            names = {}
            for name in os.listdir(fd):
                key = path_key(name)
                names[key] = None if key in names else name
            self.directories[identity] = names
            self.versions[identity] = version
        return self.directories[identity]


def name_conflicts(fd, part, index=None):
    key = path_key(part)
    if index is not None:
        return index.names(fd).get(key, part) != part
    return any(path_key(name) == key and name != part for name in os.listdir(fd))


@contextmanager
def parent_directory(root_fd, path, create=False, *, missing_ok=False, index=None, created=None):
    """Open the parent of an already validated relative path without following symlinks."""
    fd = os.dup(root_fd)
    try:
        parts = PurePosixPath(path).parts
        for depth, part in enumerate(parts[:-1], 1):
            if name_conflicts(fd, part, index):
                raise ValueError("A differently cased directory already exists")
            if create:
                try:
                    os.mkdir(part, dir_fd=fd)
                    os.fsync(fd)
                    if created:
                        created("/".join(parts[:depth]))
                except FileExistsError:
                    pass
            try:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if not missing_ok:
                    raise
                yield None  # A missing component, not a failed directory listing.
                return
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def publish(parent_fd, temporary, name, destination_fd=None, *, exchange=False):
    # Linux RENAME_NOREPLACE is atomic and refuses an existing destination.
    # RENAME_EXCHANGE keeps a verified predecessor reachable until cleanup.
    flags = 2 if exchange else 1
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    target_fd = parent_fd if destination_fd is None else destination_fd
    if rename(parent_fd, os.fsencode(temporary), target_fd, os.fsencode(name), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), name)


def cleanup_directories(root_fd, directories):
    for path in sorted(directories, key=lambda p: len(PurePosixPath(p).parts), reverse=True):
        with parent_directory(root_fd, safe_path(path), missing_ok=True) as fd:
            name = PurePosixPath(path).name
            if fd is None or name_conflicts(fd, name):
                continue
            remove_empty_directory(fd, name)


def remove_empty_directory(fd, name):
    try:
        os.rmdir(name, dir_fd=fd)
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
            return False
        if exc.errno != errno.ENOENT:
            raise
    os.fsync(fd)
    return True
