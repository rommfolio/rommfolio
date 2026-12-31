"""Crash-recoverable single-file downloads; all writes stay under directory handles."""
import errno
import os
from contextlib import suppress
from dataclasses import replace
from pathlib import PurePosixPath

from .filesystem import open_root, parent_directory, path_key, publish, safe_path
from .preflight import classify_members
from .results import DownloadCancelled, InstallationResult, InstallationStatus
from .verification import Member, MemberWriter


def recover_single(inventory, root):
    """Caller holds the shared operation lock; inaccessible roots remain pending for later."""
    rows = inventory.pending_single_files()
    for operation, path, size, algorithm, digest in rows:
        try:
            if "/" in safe_path(operation):
                continue
            with open_root(root) as root_fd:
                status = classify_members(root_fd, [Member(path, size, algorithm, digest)])
                if status is InstallationStatus.UNAVAILABLE:
                    continue
                try:
                    with parent_directory(root_fd, path) as parent_fd:
                        with suppress(FileNotFoundError):
                            os.unlink(f".rommfolio-{operation}.part", dir_fd=parent_fd)
                        os.fsync(parent_fd)
                except FileNotFoundError:
                    pass
                if status is InstallationStatus.INSTALLED:
                    inventory.complete_operation(operation)
                else:
                    inventory.release(operation)
        except (OSError, ValueError):
            # Leave unfinished work journaled when the folder is inaccessible.
            continue


def download_single(inventory, client, game, root, operation, cancel, progress, member, verify_on_disk, verification):
    """Install one prepared member. Caller holds the shared operation lock and ran recovery."""
    temporary = f".rommfolio-{operation}.part"
    published = False
    cleanup_failed = False

    try:
        with open_root(root) as root_fd, parent_directory(
                root_fd, member.path, create=True) as parent_fd:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent_fd)
            try:
                with os.fdopen(fd, "wb") as output:
                    writer = MemberWriter(output, member)
                    client.stream_rom(game, writer, cancel, progress)
                    staged = replace(member, path=str(PurePosixPath(member.path).parent / temporary))
                    writer.finish(inventory, operation, root_fd, staged, cancel, verify_on_disk, verification)
                if cancel.is_set():
                    raise DownloadCancelled()
                name = PurePosixPath(member.path).name
                if any(path_key(n) == path_key(name) for n in os.listdir(parent_fd)):
                    raise FileExistsError(errno.EEXIST, "Destination appeared during download", name)
                os.fsync(parent_fd)
                publish(parent_fd, temporary, name)
                published = True
                os.fsync(parent_fd)
                inventory.complete_operation(operation)
            finally:
                if not published:
                    try:
                        os.unlink(temporary, dir_fd=parent_fd)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        cleanup_failed = True
                        raise
    finally:
        # After publication retain the journal on failure so recovery can finish.
        if not published and not cleanup_failed:
            inventory.release(operation)
    return InstallationResult(InstallationStatus.INSTALLED, "Download complete.")
