"""Filesystem reconciliation and journaled removal of recorded ROM members only."""
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

from ..config import read_config
from .destinations import (
    Layout,
    LibrarySelection,
    media_root,
    read_overrides,
    require_selection,
)
from .filesystem import (
    check_open_root,
    cleanup_directories,
    library_display_path,
    name_conflicts,
    open_root,
    operation_lock,
    parent_directory,
    publish,
    safe_path,
)
from .inventory import LocalInstallation
from .media_inventory import owned, prune, recorded_root
from .pending_gamelists import apply_changes, prepare_change
from .preflight import classify_members
from .results import RECOVERY_HINT
from .verification import (
    Member,
    Verification,
    file_progress,
    file_unchanged,
    inspect_member,
    member_directories,
    quarantine_path,
    verify_open_member,
)


def recorded_state(root_fd, entry: LocalInstallation, *, scan=None):
    return classify_members(root_fd, entry.members, scan=scan, managed=True).value


def quarantine_name(operation, member):
    return quarantine_path(operation, member.path).name


def _installation_root(inventory, entry, selection):
    root = require_selection(inventory, selection)
    if str(root) != entry.root:
        raise ValueError("This installation is outside the selected ROM library.")
    return root


def containing_folder(entry):
    if not entry.members:
        raise ValueError("No recorded files.")
    parents = [(Path(entry.root) / safe_path(member.path)).parent for member in entry.members]
    return Path(os.path.commonpath(parents))


@contextmanager
def installation_folder(inventory, entry, *, selection):
    """Keep the selection and member paths stable through the file-manager launch."""
    with operation_lock(inventory.lock_file):
        _installation_root(inventory, entry, selection)
        _check_entry(inventory, entry, selection)
        folder = containing_folder(entry)
        with open_root(folder):
            yield folder


@dataclass(frozen=True)
class RemovalPreview:
    entry: LocalInstallation
    selection: LibrarySelection
    platform_folder: str | None
    empty_platform: Path | None
    media: tuple[tuple[Path, Member], ...] = ()
    layout: Layout | None = None
    display_root: PurePosixPath | None = None
    display_media_root: PurePosixPath | None = None


def _media_preview(inventory, rom_id):
    with inventory.transaction() as db:
        if db.execute("SELECT 1 FROM media_writes WHERE rom_id=?", (rom_id,)).fetchone():
            raise ValueError(f"Media publication pending. {RECOVERY_HINT}")
        root = recorded_root(db)
        return tuple((root, owned(db, rom_id, kind)) for kind, in db.execute(
            "SELECT kind FROM media_files WHERE rom_id=? ORDER BY kind", (rom_id,)))


def _platform_folder(layout, entry, settings_file, platforms):
    if layout:
        return layout.folder
    slug = next((p.get("fs_slug") for p in platforms if p["id"] == entry.platform_id), None)
    if not slug:
        return None
    try:
        return read_overrides(settings_file).get(slug, slug)
    except (OSError, ValueError):
        return None  # Offline removal can still use journaled directories.


def _check_entry(inventory, entry, selection):
    if entry.state not in ("installed", "modified", "missing", "incomplete"):
        raise ValueError(f"Installation not ready. {RECOVERY_HINT}")
    with inventory.transaction() as db:
        db.execute("BEGIN")
        inventory.check_recorded_entry(db, selection, entry)


def recheck(inventory, entry, *, selection):
    """Verify only the recorded members; never replace their trusted fingerprints."""
    with operation_lock(inventory.lock_file):
        root = _installation_root(inventory, entry, selection)
        _check_entry(inventory, entry, selection)
        inventory.validate_fingerprints(entry.members)
        with open_root(root) as root_fd:
            state = recorded_state(root_fd, entry)
            check_open_root(root, root_fd)
        if state not in ("installed", "missing", "incomplete", "modified"):
            raise ValueError("Could not verify the recorded ROM files. Check storage access.")
        with inventory.transaction(immediate=True) as db:
            inventory.check_recorded_entry(db, selection, entry)
            db.execute("UPDATE installs SET state=? WHERE id=?", (state, entry.install_id))
        return state


def preview_removal(inventory, entry, *, selection, settings_file, platforms):
    with operation_lock(inventory.lock_file):
        _installation_root(inventory, entry, selection)
        _check_entry(inventory, entry, selection)
        layout = inventory.install_layout(entry.install_id)
        folder = _platform_folder(layout, entry, settings_file, platforms)
        media = _media_preview(inventory, entry.rom_id)
        return RemovalPreview(entry, selection, folder, _empty_platform_after_removal(entry, folder),
                              media, layout, PurePosixPath(library_display_path(entry.root)),
                              PurePosixPath(library_display_path(media[0][0])) if media else None)


def _empty_platform_after_removal(entry: LocalInstallation, folder):
    """Preview folder cleanup without rechecking checksums or touching files."""
    if entry.state == "modified" or not entry.members:
        return None
    if folder is None:
        # Offline, preview a direct top-level parent without guessing a nested mapping.
        parents = {PurePosixPath(member.path).parent for member in entry.members}
        if len(parents) != 1:
            return None
        parent = parents.pop()
        if len(parent.parts) != 1:
            return None
        folder = str(parent)
    try:
        directories = member_directories(entry.members, folder)
    except ValueError:
        return None
    if not directories:
        return None
    subdirectories = directories - {folder}
    expected = {folder: {}}
    expected.update((path, {}) for path in subdirectories)
    for path in subdirectories:
        directory = PurePosixPath(path)
        expected[str(directory.parent)][directory.name] = None
    for member in entry.members:
        path = PurePosixPath(member.path)
        expected[str(path.parent)][path.name] = member.size

    try:
        with open_root(entry.root) as root_fd:
            for path, contents in expected.items():
                try:
                    # parent_directory opens only the directory, not the final component.
                    with parent_directory(root_fd, path + "/preview") as fd:
                        for name in os.listdir(fd):
                            if name not in contents:
                                return None
                            size = contents[name]
                            if size is not None:
                                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                                    return None
                except FileNotFoundError:
                    if path == folder:
                        return None
    except (OSError, ValueError):
        return None
    return Path(entry.root) / folder


def _lookup(fd, name):
    if name_conflicts(fd, name):
        raise ValueError(f"Conflicting filename: {name}")
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _remove_member(fd, member, operation, progress, *, check_copy=None):
    """Return False for a blocked original. Errors keep the journal for retry."""
    name = PurePosixPath(member.path).name
    temporary = quarantine_name(operation, member)
    original = _lookup(fd, name)
    staged = _lookup(fd, temporary)
    if staged is None:
        if original is None:
            # A previous unlink may have succeeded but failed to sync.
            os.fsync(fd)
            return True
        if not stat.S_ISREG(original.st_mode):
            return False
        publish(fd, name, temporary)
        os.fsync(fd)
        staged = original
    elif original is not None:
        raise ValueError(f"Both original and staged files exist: {member.path} and {temporary}")
    elif not stat.S_ISREG(staged.st_mode):
        raise ValueError(f"Unexpected staged file: {temporary}")

    source = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        before = os.fstat(source)
        if not os.path.samestat(staged, before):
            raise ValueError(f"File replaced during staging: {member.path}")
        verified = verify_open_member(source, before, member, progress=progress) is Verification.VERIFIED
        if _lookup(fd, name) is not None:
            raise ValueError(f"Original path occupied during removal: {member.path}")
        current = _lookup(fd, temporary)
        if current is None or not os.path.samestat(before, current):
            raise ValueError(f"Staged file replaced during removal: {member.path}")
        removed = verified and file_unchanged(before, current)
        if removed and check_copy:
            try:
                check_copy()
            except Exception:
                publish(fd, temporary, name)
                os.fsync(fd)
                raise
        if removed:
            os.unlink(temporary, dir_fd=fd)
        else:
            publish(fd, temporary, name)
        os.fsync(fd)
        return removed
    finally:
        os.close(source)


def _finish_removal(inventory, entry: LocalInstallation, operation, progress=None, config_file=None):
    blocked = []
    with open_root(entry.root) as root_fd:
        for index, member in enumerate(entry.members):
            checked = file_progress(progress, "Removing", index, len(entry.members))
            with parent_directory(root_fd, member.path, missing_ok=True) as fd:
                if fd is not None and not _remove_member(fd, member, operation, checked):
                    blocked.append(member.path)
        if not blocked:
            directories = inventory.created_directories(entry.install_id)
            cleanup_directories(root_fd, directories)
    inventory.finish_removal(entry, operation, bool(blocked))
    if blocked:
        return "Removal incomplete. These files were left untouched: " + ", ".join(blocked)
    if config_file is not None:
        try:
            config = read_config(config_file)
            apply_changes(inventory, config, inventory.selection(), operation)
        except (OSError, ValueError, LookupError) as exc:
            return f"Local ROM copy removed. Gamelist not updated: {exc}"


def recover_removals(inventory, config_file=None):
    """Resume prior user-confirmed removals under the caller-held operation lock."""
    problems = []
    for install_id, operation in inventory.pending_removals().items():
        for entry in inventory.entries(install_id=install_id):
            try:
                with inventory.transaction() as db:
                    inventory.validate_removal(db, install_id, operation)
                message = _finish_removal(inventory, entry, operation, config_file=config_file)
                if message:
                    problems.append(message)
            except (OSError, ValueError) as exc:
                problems.append(f"Removal pending for {entry.title}: {exc}")
    if problems:
        raise ValueError("\n".join(problems))


def remove(inventory, preview: RemovalPreview, *, settings_file, platforms, progress=None, config_file=None):
    """Recheck the confirmed installation and cleanup boundary before journaling."""
    with operation_lock(inventory.lock_file):
        entry = preview.entry
        root = _installation_root(inventory, entry, preview.selection)
        matches = inventory.entries(install_id=entry.install_id)
        if not matches:
            return "This local installation has already been removed."
        _check_entry(inventory, entry, preview.selection)
        layout = inventory.install_layout(entry.install_id)
        folder = _platform_folder(layout, entry, settings_file, platforms)
        if _media_preview(inventory, entry.rom_id) != preview.media:
            raise ValueError("Media changed. Review the file list again.")
        if folder != preview.platform_folder or layout != preview.layout:
            raise ValueError("Platform folder changed. Review the file list again.")
        # Don't journal a new removal if its folder can't be opened now.
        with open_root(root):
            pass
        work = None
        if config_file is not None and layout:
            try:
                work = prepare_change(read_config(config_file), preview.selection, layout, None, [entry])
            except (ValueError, OSError) as exc:
                work = {"error": str(exc)}
        operation = inventory.begin_removal(entry.install_id, platform_folder=folder, gamelist=work)
        warning = _finish_removal(inventory, entry, operation, progress, config_file)
        try:
            retained = recover_media_removals(inventory, entry.rom_id)
        except (OSError, ValueError) as exc:
            return f"{warning or 'Local ROM copy removed.'} Media cleanup pending: {exc} {RECOVERY_HINT}"
        if retained:
            return f"{warning or 'Local ROM copy removed.'} {retained}"
        if warning:
            return warning
        return "Local ROM and managed media removed." if preview.media else "Local ROM copy removed."


def remove_media(inventory, rom_id, *, selection, config_file):
    """Remove managed media without changing an installation or its gamelist entry."""
    with operation_lock(inventory.lock_file):
        require_selection(inventory, selection)
        if inventory.has_pending_work(include_media=False):
            raise ValueError(RECOVERY_HINT)
        media = _media_preview(inventory, rom_id)
        config = read_config(config_file)
        if not media:
            return "No managed media."
        if media[0][0] != media_root(config):
            raise ValueError("Media folder changed. Retry Local Recovery.")
        with inventory.transaction(immediate=True) as db:
            db.execute("INSERT OR IGNORE INTO media_cleanup VALUES(?,?)", (rom_id, uuid4().hex))
        try:
            retained = recover_media_removals(inventory, rom_id)
        except (OSError, ValueError) as exc:
            return f"Media cleanup pending: {exc} {RECOVERY_HINT}"
        return retained or "Managed media removed."


def recover_media_removals(inventory, only=None):
    """Retry journaled media cleanup independently of installation state."""
    with inventory.transaction() as db:
        jobs = db.execute("SELECT rom_id,operation FROM media_cleanup").fetchall()
        root = recorded_root(db)
    errors = []
    retained = []
    for rom_id, operation in jobs:
        if only is not None and only != rom_id:
            continue
        try:
            with inventory.transaction() as db:
                members = [(kind, owned(db, rom_id, kind)) for kind, in db.execute(
                    "SELECT kind FROM media_files WHERE rom_id=?", (rom_id,))]
            with open_root(root) as root_fd:
                for kind, member in members:
                    try:
                        if _remove_media_member(root_fd, member, operation):
                            prune(inventory, root_fd, [member.path])
                        else:
                            retained.append(member.path)
                        check_open_root(root, root_fd)
                        with inventory.transaction() as db:
                            db.execute("DELETE FROM media_files WHERE rom_id=? AND kind=?", (rom_id, kind))
                    except (OSError, ValueError) as exc:
                        errors.append(str(exc))
            with inventory.transaction() as db:
                db.execute("""DELETE FROM media_cleanup WHERE rom_id=? AND NOT EXISTS
                              (SELECT 1 FROM media_files WHERE rom_id=?)""", (rom_id, rom_id))
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    warning = "Modified media retained: " + ", ".join(retained) if retained else None
    if errors:
        raise ValueError("; ".join(filter(None, [*errors, warning])))
    return warning


def _remove_media_member(root_fd, member, operation):
    """Leave known edits in place, but never abandon a staged removal."""
    state = inspect_member(root_fd, member)
    if state is Verification.UNSAFE:
        raise ValueError(f"Unsafe media path: {member.path}")
    with parent_directory(root_fd, member.path, missing_ok=True) as fd:
        if fd is None:
            return True
        if state is Verification.MISMATCH:
            if _lookup(fd, quarantine_name(operation, member)):
                raise ValueError(f"Staged media still present: {member.path}")
            return False
        return _remove_member(fd, member, operation, None)
