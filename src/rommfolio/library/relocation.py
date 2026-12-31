"""Move the selected inventory without importing or transferring unrelated files."""
import os
import stat
from pathlib import Path
from uuid import uuid4

from ..config import read_config
from .destinations import (
    LibrarySelection,
    check_gamelist_root,
    check_media_roots,
    check_selection,
    media_root,
    normalized_library_root,
)
from .filesystem import (
    DirectoryIndex,
    available_bytes,
    check_directory_writable,
    check_open_root,
    cleanup_directories,
    open_root,
    operation_lock,
    parent_directory,
    publish,
    safe_path,
)
from .local_library import _lookup, _remove_member
from .media_inventory import identity
from .results import (
    RECOVERY_HINT,
    DownloadCancelled,
    LibrarySwitchCancelled,
    check_switch_cancelled,
)
from .verification import Verification, file_progress, file_unchanged, inspect_member


def _lookup_path(root, path):
    with parent_directory(root, safe_path(path), missing_ok=True) as fd:
        return None if fd is None else _lookup(fd, Path(path).name)


def _discard_partial(fd, temporary, inode):
    staged = _lookup(fd, temporary)
    if staged is not None:
        if identity(staged) != inode or not stat.S_ISREG(staged.st_mode):
            raise ValueError(f"Staging file changed: {temporary}")
        os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)


def _copy(inventory, source, target, member, temporary, cancel, progress):
    name = Path(member.path).name
    with (parent_directory(source, member.path) as src,
          parent_directory(target, member.path, create=True) as dst):
        original = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
        with os.fdopen(original, "rb") as reader:
            before = os.fstat(original)
            if not stat.S_ISREG(before.st_mode) or before.st_size != member.size:
                raise ValueError(f"Changed ROM: {member.path}")
            fd = os.open(temporary, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600, dir_fd=dst)
            with os.fdopen(fd, "wb") as output:
                inode = identity(os.fstat(fd))
                try:
                    with inventory.transaction() as db:
                        db.execute("UPDATE library_move SET member=?,inode=?", (member.path, inode))
                    while chunk := reader.read(1024 * 1024):
                        check_switch_cancelled(cancel)
                        output.write(chunk)
                        if progress:
                            progress(output.tell(), member.size or 1)
                        if output.tell() > member.size:
                            raise ValueError(f"Changed ROM: {member.path}")
                    check_switch_cancelled(cancel)
                    output.flush()
                    os.fsync(fd)
                    if not file_unchanged(before, os.fstat(original)):
                        raise ValueError(f"Changed ROM: {member.path}")
                    if identity(_lookup(dst, temporary)) != inode:
                        raise ValueError(f"Staging file changed: {temporary}")
                    if _lookup(dst, name):
                        raise ValueError(f"Destination already exists: {member.path}")
                    publish(dst, temporary, name)
                    os.fsync(dst)
                finally:
                    _discard_partial(dst, temporary, inode)


def _check_copy(dst, member, stamp):
    current = _lookup_path(dst, member.path)
    if current is None or not file_unchanged(stamp, current):
        raise ValueError(f"Copy changed during move: {member.path}")


def _prepare(inventory, src, dst, removing, last, cancel, progress):
    entries = inventory.entries()
    for entry in entries:
        inventory.validate_fingerprints(entry.members)
    members = [member for entry in entries for member in entry.members]
    if removing:
        return members, []
    names = DirectoryIndex()
    needed = []
    # Entries have stable installation/path order under the operation lock.
    # Only paths through the journaled copy may already exist on retry.
    copying = last is not None
    for index, member in enumerate(members):
        check_switch_cancelled(cancel)
        checked = file_progress(progress, "Checking", index, len(members))
        state = inspect_member(src, member, cancel, progress=checked, directory_index=names)
        if state is not Verification.VERIFIED:
            raise ValueError(f"Missing, modified or unsafe ROM: {member.path}")
        # Both single-file games and folder games own a single platform child.
        parts = Path(member.path).parts
        if last is None and len(parts) > 2:
            game = "/".join(parts[:2])
            if _lookup_path(dst, game):
                raise ValueError(f"Game folder already exists: {game}")
        existing = _lookup_path(dst, member.path)
        if existing and not copying:
            raise ValueError(f"Destination already exists: {member.path}")
        if not existing:
            if copying and member.path != last:
                raise ValueError(f"Missing previously copied ROM: {member.path}")
            needed.append(member)
        if member.path == last:
            copying = False
    if copying:
        raise ValueError("The installation list changed during the move.")
    if sum(member.size for member in needed) > available_bytes(dst):
        raise ValueError("Not enough free space in the new ROM folder.")
    return members, needed


def _finish(inventory, selection, target, src, dst):
    with inventory.transaction() as db:
        directories = {path for path, in db.execute("SELECT path FROM created_dirs")}
    cleanup_directories(src, directories)
    check_open_root(selection.root, src)
    check_open_root(target, dst)
    generation = selection.generation + 1
    with inventory.transaction(immediate=True) as db:
        inventory.set_selection(db, target, generation)
        db.execute("""UPDATE gamelist_work SET payload=json_set(payload,'$.roms',?,'$.generation',?)
                      WHERE kind='update' AND json_extract(payload,'$.roms')=?
                      AND json_extract(payload,'$.generation')=?""",
                   (str(target), generation, str(selection.root), selection.generation))
        db.execute("DELETE FROM library_move")
    return LibrarySelection(target, generation)


def move_library(inventory, target, *, selection, config_file=None, cancel=None, progress=None):
    """A None target resumes the journal rather than authorizing a new move."""
    with operation_lock(inventory.lock_file):
        source = check_selection(inventory, selection).root
        if source is None:
            raise ValueError("Choose a ROM library folder first.")
        resume = target is None
        if resume:
            pending = inventory.pending_library_move()
            if not pending:
                raise ValueError("No interrupted ROM folder move.")
            operation, target, removing, last, inode = pending
        else:
            if inventory.has_pending_work():
                raise ValueError(f"Finish pending operations before moving ROMs. {RECOVERY_HINT}")
            # ES-DE moves/removals are bound to the old root's identity. Unlike
            # relative metadata updates, they cannot follow a change of root.
            with inventory.transaction() as db:
                if db.execute("SELECT 1 FROM gamelist_work WHERE kind!='update'").fetchone():
                    raise ValueError("Finish pending ES-DE changes with Refresh Gamelists before moving ROMs.")
            operation, removing, last = uuid4().hex, False, None
        config = read_config(config_file) if config_file else {}
        if "/" in safe_path(operation):
            raise ValueError("Invalid move journal.")
        temporary = f".rommfolio-{operation}.part"
        with open_root(source) as src, open_root(target) as dst:
            target = normalized_library_root(target)
            check_media_roots(source, target, "old and new ROM")
            if os.path.samestat(os.fstat(src), os.fstat(dst)):
                raise ValueError("Choose a different ROM folder.")
            check_media_roots(target, media_root(config))
            check_gamelist_root(config, target)
            for root, fd in ((source, src), (target, dst)):
                try:
                    check_directory_writable(fd)
                except OSError as exc:
                    raise OSError(f"Could not write to ROM folder {root}: {exc}") from exc

            def check_roots():
                check_open_root(source, src)
                check_open_root(target, dst)

            check_roots()
            if last and not removing:
                with parent_directory(dst, safe_path(last), missing_ok=True) as fd:
                    if fd is not None:
                        _discard_partial(fd, temporary, inode)
            try:
                members, needed = _prepare(inventory, src, dst, removing, last, cancel, progress)
                check_roots()
                check_switch_cancelled(cancel)
                if not resume:
                    with inventory.transaction() as db:
                        db.execute("INSERT INTO library_move(id,operation,target,removing) VALUES(1,?,?,0)",
                                   (operation, str(target)))
                for index, member in enumerate(needed):
                    checked = file_progress(progress, "Copying", index, len(needed))
                    _copy(inventory, src, dst, member, temporary, cancel, checked)

                # Read the published files back, including copies from previous attempts.
                stamps = {}
                names = DirectoryIndex()
                for index, member in enumerate(members):
                    check_switch_cancelled(cancel)
                    checked = file_progress(progress, "Verifying", index, len(members))
                    stamps[member] = _lookup_path(dst, member.path)
                    state = inspect_member(dst, member, cancel, progress=checked, directory_index=names)
                    if stamps[member] is None or state is not Verification.VERIFIED:
                        raise ValueError(f"Missing or modified copy: {member.path}")
            except DownloadCancelled:
                raise LibrarySwitchCancelled() from None

            # Check the entire published set before touching any original.
            for member in members:
                _check_copy(dst, member, stamps[member])
            with inventory.transaction() as db:
                db.execute("UPDATE library_move SET removing=1")

            def check_copy(member):
                check_roots()
                _check_copy(dst, member, stamps[member])

            for index, member in enumerate(members):
                checked = file_progress(progress, "Removing original", index, len(members))
                check_switch_cancelled(cancel)
                check_copy(member)
                with parent_directory(src, member.path, missing_ok=True) as fd:
                    if fd is not None and not _remove_member(
                            fd, member, operation, checked, check_copy=lambda m=member: check_copy(m)):
                        raise ValueError(f"Original changed during move: {member.path}")
            check_roots()
            return _finish(inventory, selection, target, src, dst)
