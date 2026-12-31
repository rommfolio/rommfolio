"""Folder-game installation via RomM's individually selected original files."""
import logging
import os
import stat
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import PurePosixPath

from .filesystem import (
    DirectoryIndex,
    open_root,
    parent_directory,
    path_key,
    publish,
    remove_empty_directory,
    safe_path,
)
from .preflight import classify_members
from .results import DownloadCancelled, InstallationResult, InstallationStatus
from .verification import MemberWriter, file_unchanged, validate_references


def _relative_names(members, target):
    names = []
    for member in members:
        path = PurePosixPath(safe_path(member.path))
        names.append(safe_path(str(path.relative_to(target))))
    return names


def clean_stage(parent_fd, stage, expected, *, partial=None):
    """Visit only expected directories, with one name snapshot per open directory."""
    tree = {}
    for name, original in expected.items():
        branch = tree
        path = PurePosixPath(safe_path(name))
        for part in path.parts[:-1]:
            branch = branch.setdefault(part, {})
        branch[path.name] = (original, name == partial)

    index = DirectoryIndex()

    def clean_directory(parent, name, children):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except FileNotFoundError:
            return True
        except NotADirectoryError:
            return False
        try:
            names = index.names(fd)
            for child, entry in children.items():
                if names.get(path_key(child)) != child:
                    continue
                if isinstance(entry, dict):
                    clean_directory(fd, child, entry)
                    continue
                original, unfinished = entry
                # A crash journal has paths only; partial writes still change size and times.
                matches = os.path.samestat if unfinished else file_unchanged
                with suppress(FileNotFoundError):
                    info = os.stat(child, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode) and (original is None or matches(original, info)):
                        os.unlink(child, dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(fd)
        return remove_empty_directory(parent, name)

    spelling = index.names(parent_fd).get(path_key(stage.name), stage.name)
    if spelling != stage.name or not clean_directory(parent_fd, stage.name, tree):
        warning = f"Unexpected files were left in place: {stage}"
        logging.getLogger(__name__).warning(warning)
        return warning


def recover_sets(inventory, root):
    """Caller holds the shared operation lock."""
    operations = inventory.pending_download_sets()
    warnings = []
    for operation, install_id, target, stage in operations:
        try:
            if "/" in safe_path(operation):
                continue
            with closing(inventory.connect()) as db:
                members = inventory.download_members(db, operation, install_id)
            with open_root(root) as root_fd:
                if target is None:
                    inventory.release(operation)
                    continue  # No stage could have been created yet.
                target_path = PurePosixPath(safe_path(target))
                stage_path = PurePosixPath(safe_path(stage))
                if stage_path == target_path or stage_path != target_path.parent / f".rommfolio-{operation}.part":
                    continue  # Keep an invalid journal rather than cleaning an unrelated directory.
                expected = dict.fromkeys(_relative_names(members, target_path))
                status = classify_members(root_fd, members)
                if status is InstallationStatus.UNAVAILABLE:
                    continue
                with parent_directory(root_fd, target, missing_ok=True) as parent_fd:
                    if parent_fd is None:
                        inventory.release(operation)
                        continue
                    if warning := clean_stage(parent_fd, stage_path, expected):
                        warnings.append(warning)
                if status is InstallationStatus.INSTALLED:
                    inventory.complete_operation(operation)
                else:
                    inventory.release(operation)
        except (OSError, ValueError):
            continue
    return " · ".join(warnings) or None


def download_set(inventory, client, game, root, platform_folder, operation, cancel, progress, members,
                 verify_on_disk, verification):
    """Install prepared members. Caller holds the shared operation lock and ran recovery."""
    target = platform_folder + "/" + game["fs_name"]
    relative_names = _relative_names(members, target)
    total = sum(m.size for m in members)
    stage = platform_folder + f"/.rommfolio-{operation}.part"
    stage_path = PurePosixPath(stage)
    published = False
    cleanup_failed = False
    warning = None
    try:
        with inventory.transaction() as db:
            inventory.record_download_set(db, operation, target, stage)
        with open_root(root) as root_fd, parent_directory(root_fd, target, create=True) as parent_fd:
            created = {}
            partial = None
            os.mkdir(stage_path.name, 0o700, dir_fd=parent_fd)
            try:
                os.fsync(parent_fd)
                received = 0
                for member, file, name in zip(members, game["files"], relative_names, strict=True):
                    if cancel.is_set():
                        raise DownloadCancelled()
                    staged = replace(member, path=stage + "/" + name)
                    with parent_directory(root_fd, staged.path, create=True) as fd:
                        source = os.open(PurePosixPath(staged.path).name,
                                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                         0o600, dir_fd=fd)
                        with os.fdopen(source, "wb") as output:
                            partial = name
                            created[name] = os.fstat(source)
                            writer = MemberWriter(output, member)

                            def report(count, _, offset=received):
                                progress(offset + count, total)

                            client.stream_rom(game, writer, cancel, report, file=file)
                            writer.finish(inventory, operation, root_fd, staged, cancel, verify_on_disk, verification)
                            created[name] = os.fstat(source)
                            partial = None
                        os.fsync(fd)
                    received += member.size
                validate_references(root_fd, stage, relative_names, cancel)
                if cancel.is_set():
                    raise DownloadCancelled()
                name = PurePosixPath(target).name
                if any(path_key(n) == path_key(name) for n in os.listdir(parent_fd)):
                    raise FileExistsError("Game directory appeared during download; it will not be merged.")
                publish(parent_fd, stage_path.name, name)
                published = True
                os.fsync(parent_fd)
                inventory.complete_operation(operation)
            finally:
                if not published:
                    try:
                        warning = clean_stage(parent_fd, stage_path, created, partial=partial)
                    except (OSError, ValueError):
                        cleanup_failed = True
                        raise
    except DownloadCancelled as exc:
        if warning:
            raise DownloadCancelled(warning) from exc
        raise
    finally:
        if not published and not cleanup_failed:
            inventory.release(operation)
    return InstallationResult(InstallationStatus.INSTALLED, "Download complete.")
