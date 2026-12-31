"""ROM manifest validation and local file verification."""
import errno
import hashlib
import os
import posixpath
import re
import stat
import zlib
from dataclasses import dataclass, replace
from enum import Enum, auto
from pathlib import PurePosixPath

from .filesystem import (
    DirectoryIndex,
    PathClaims,
    name_conflicts,
    parent_directory,
    path_key,
    safe_path,
)
from .results import DownloadCancelled, check_switch_cancelled


@dataclass(frozen=True)
class Member:
    path: str
    size: int
    algorithm: str
    digest: str


def quarantine_path(operation, path):
    key = hashlib.sha256(path.encode()).hexdigest()[:24]
    return PurePosixPath(path).with_name(f".rommfolio-remove-{operation}-{key}")


def member_checksum(file, algorithm):
    length = {"sha1": 40, "md5": 32, "crc": 8}.get(algorithm)
    value = file.get(algorithm + "_hash") if length else None
    if not value:
        return ""
    if (not isinstance(value, str) or len(value) != length
            or any(c not in "0123456789abcdefABCDEF" for c in value)):
        raise ValueError("Invalid server checksum")
    return value.lower()


def matches_rom(game, rom_id):
    return isinstance(game, dict) and type(game.get("id")) is int and game["id"] == rom_id


def file_manifest(game, platform_folder):
    safe_path(platform_folder)
    name = safe_path(game["fs_name"])
    if "/" in name:
        raise ValueError("ROM name must be a single directory entry")
    files = game.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("RomM supplied no file manifest")
    base = PurePosixPath(safe_path(game["fs_path"]))
    members = []
    for file in files:
        if not isinstance(file, dict):
            raise ValueError("Invalid ROM member in file manifest")
        if file.get("missing_from_fs"):
            raise ValueError("A ROM member is missing on the server")
        filename = safe_path(file["file_name"])
        if "/" in filename:
            raise ValueError("ROM filename contains a directory")
        folder = PurePosixPath(safe_path(file["file_path"]))
        try:
            relative = folder.relative_to(base) / filename
        except ValueError:
            raise ValueError("ROM member escapes the server game path") from None
        if game.get("has_simple_single_file"):
            if str(relative) != name or len(files) != 1:
                raise ValueError("Inconsistent single-file ROM manifest")
        elif not str(relative).startswith(name + "/"):
            raise ValueError("ROM member is outside its game directory")
        size = file["file_size_bytes"]
        if type(size) is not int or size < 0:
            raise ValueError("Invalid ROM member size")
        algorithm, digest = "", ""
        for candidate in ("sha1", "md5", "crc"):
            digest = member_checksum(file, candidate)
            if digest:
                algorithm = candidate
                break
        members.append(Member(f"{platform_folder}/{relative}", size, algorithm, digest))
    claims = PathClaims(path_key(member.path) for member in members)
    if len(claims.paths) != len(members) or not claims.paths.isdisjoint(claims.parents):
        raise ValueError("Duplicate or overlapping ROM paths")
    return members


def download_manifest(game, platform_folder):
    """Validate the ROM manifest before recovery can mutate the library."""
    members = file_manifest(game, platform_folder)
    if game.get("has_simple_single_file"):
        return members
    file_ids = [f.get("id") for f in game["files"]]
    if any(type(ident) is not int or ident < 1 for ident in file_ids) or len(set(file_ids)) != len(file_ids):
        raise ValueError("RomM must supply a unique file ID for every game member")
    return members


def member_directories(members, platform_folder):
    """Return the directories on the member paths, stopping at the platform folder."""
    try:
        platform = PurePosixPath(safe_path(platform_folder))
    except ValueError:
        return set()  # An invalid mapping cannot authorize directory cleanup.
    directories = set()
    for member in members:
        directory = PurePosixPath(safe_path(member.path)).parent
        if not directory.is_relative_to(platform):
            return set()
        while directory != platform:
            directories.add(str(directory))
            directory = directory.parent
        directories.add(str(platform))
    return directories


class Verification(Enum):
    VERIFIED = auto()
    MISSING = auto()
    UNSAFE = auto()
    MISMATCH = auto()
    NO_DIGEST = auto()


class ScanVerification:
    def __init__(self, cancel, progress):
        self.index = DirectoryIndex()
        self.cancel = cancel
        self.progress = progress

    def report(self, message, fraction=None):
        check_switch_cancelled(self.cancel)
        if self.progress is not None:
            self.progress(message, fraction)


def file_progress(report, action, index, count):
    """Include the current file's read-back in a multi-file operation."""
    if report is None:
        return None
    message = f"{action} ROM file {index + 1:,} of {count:,}…"
    report(message, index / count)

    def checked(done, size):
        report(message, (index + done / size) / count)

    return checked


def inspect_member(root_fd, member, cancel=None, *, scan=None, directory_index=None, progress=None):
    """Return a conclusive observation; propagate I/O failures to the caller."""
    if scan is not None:
        directory_index = scan.index
        scan.report(f"Checking {member.path}")
    fd = os.dup(root_fd)
    try:
        parts = safe_path(member.path).split("/")
        for index, part in enumerate(parts):
            # Detect differently cased names even on a case-sensitive host.
            if name_conflicts(fd, part, directory_index):
                return Verification.UNSAFE
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if index < len(parts) - 1:
                flags |= os.O_DIRECTORY
            try:
                if index == len(parts) - 1:
                    info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        return Verification.UNSAFE
                next_fd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                return Verification.MISSING
            except OSError as exc:
                if exc.errno not in (errno.ENOTDIR, errno.ELOOP):
                    raise
                return Verification.UNSAFE
            os.close(fd)
            fd = next_fd
        return verify_open_member(fd, os.fstat(fd), member, cancel, scan=scan, progress=progress)
    finally:
        os.close(fd)


def file_unchanged(before, after):
    return (os.path.samestat(before, after) and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns)


def verify_open_member(fd, before, member, cancel=None, *, scan=None, progress=None):
    if not stat.S_ISREG(before.st_mode):
        return Verification.UNSAFE
    if before.st_size != member.size:
        return Verification.MISMATCH
    if not member.digest:
        return Verification.NO_DIGEST
    checksum = 0 if member.algorithm == "crc" else hashlib.new(member.algorithm, usedforsecurity=False)
    checked = 0
    while chunk := os.read(fd, 1024 * 1024):
        checked += len(chunk)
        if checked > member.size:
            return Verification.MISMATCH
        if progress:
            progress(checked, member.size)
        if scan is not None:
            scan.report(f"Verifying {member.path}: {checked * 100 // member.size}%", checked / member.size)
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        if member.algorithm == "crc":
            checksum = zlib.crc32(chunk, checksum)
        else:
            checksum.update(chunk)
    if not file_unchanged(before, os.fstat(fd)):
        return Verification.MISMATCH
    if checked != member.size:
        raise OSError(errno.EIO, "Incomplete read of ROM file", member.path)
    digest = f"{checksum:08x}" if member.algorithm == "crc" else checksum.hexdigest()
    return Verification.VERIFIED if digest == member.digest else Verification.MISMATCH


class MemberWriter:
    """Count and fingerprint the bytes accepted by the staged output."""
    def __init__(self, output, member):
        self.output = output
        self.member = member
        self.size = 0
        self.algorithm = member.algorithm or "sha256"
        self.hash = None if self.algorithm == "crc" else hashlib.new(self.algorithm, usedforsecurity=False)
        self.crc = 0

    def write(self, chunk):
        if self.size + len(chunk) > self.member.size:
            raise ValueError("Download exceeds the expected ROM size")
        written = self.output.write(chunk)
        if written != len(chunk):
            raise OSError("Incomplete write to staged ROM")
        self.size += written
        if self.hash is None:
            self.crc = zlib.crc32(chunk, self.crc)
        else:
            self.hash.update(chunk)
        return written

    def flush(self):
        self.output.flush()

    def finish(self, inventory, operation, root_fd, staged, cancel, verify_on_disk, progress=None):
        if cancel.is_set():
            raise DownloadCancelled()
        digest = self.hash.hexdigest() if self.hash is not None else f"{self.crc:08x}"
        if self.size != self.member.size or (self.member.digest and digest != self.member.digest):
            raise ValueError("Downloaded ROM failed its integrity check")
        self.flush()
        os.fsync(self.output.fileno())
        # Without read-back, still check that the reachable path is our flushed file.
        with parent_directory(root_fd, staged.path) as fd:
            info = os.stat(PurePosixPath(staged.path).name, dir_fd=fd, follow_symlinks=False)
        if info.st_size != self.size or not os.path.samestat(info, os.fstat(self.output.fileno())):
            raise ValueError("Staged ROM changed during download")
        if verify_on_disk:
            expected = replace(staged, algorithm=self.algorithm, digest=digest)
            if progress:
                progress(0, self.size)
            if inspect_member(root_fd, expected, cancel, progress=progress) is not Verification.VERIFIED:
                raise ValueError("Downloaded ROM failed its on-disk integrity check")
        if not self.member.digest:
            inventory.record_member_digest(operation, self.member.path, self.algorithm, digest)


def validate_references(root_fd, stage, relative_names, cancel):
    names = set(relative_names)
    for name in relative_names:
        extension = PurePosixPath(name).suffix.lower()
        if extension not in (".cue", ".m3u", ".m3u8"):
            continue
        if cancel.is_set():
            raise DownloadCancelled()
        path = stage + "/" + name
        with parent_directory(root_fd, path) as fd:
            source = os.open(PurePosixPath(path).name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(source, "rb") as stream:
                data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("CUE or playlist exceeds the supported text size")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252")
        references = []
        for line in text.splitlines():
            if extension == ".cue":
                if re.match(r"\s*FILE\s", line, re.IGNORECASE):
                    match = re.fullmatch(r'\s*FILE\s+(?:"([^"]+)"|(\S+))\s+\S+\s*',
                                         line, re.IGNORECASE)
                    if not match:
                        raise ValueError("Unsupported CUE FILE reference")
                    references.append(match.group(1) or match.group(2))
            else:
                line = line.strip()
                if line and not line.startswith("#"):
                    references.append(line)
        if not references:
            raise ValueError(f"No file references found in {name}")
        for reference in references:
            reference = reference.replace("\\", "/")
            if reference.startswith("/") or ":" in reference or "\0" in reference:
                raise ValueError(f"Unsafe reference in {name}")
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), reference))
            if target not in names:
                raise ValueError(f"Missing or out-of-set reference in {name}: {reference}")
