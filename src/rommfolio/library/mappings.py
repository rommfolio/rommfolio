"""Journaled moves of verified platform members within the shared ROM library."""
import json
import os
import uuid
from dataclasses import asdict, replace
from pathlib import PurePosixPath

from ..config import read_config
from .destinations import (
    Layout,
    destination,
    read_overrides,
    resolve_layout,
    validate_layout,
    write_overrides,
)
from .filesystem import (
    DirectoryIndex,
    PathClaims,
    check_open_root,
    cleanup_directories,
    name_conflicts,
    open_root,
    parent_directory,
    path_key,
    publish,
    safe_path,
)
from .media_inventory import check_claim, identity, owned, prune, record_directory, recorded_root
from .pending_gamelists import apply_changes, prepare_change
from .verification import Verification, file_progress, file_unchanged, inspect_member


def _checked_name(fd, path, index=None):
    name = PurePosixPath(path).name
    if name_conflicts(fd, name, index):
        raise ValueError(f"A conflicting name already exists for platform path: {path}")
    return name


def _lookup(root_fd, path, index=None):
    with parent_directory(root_fd, safe_path(path), missing_ok=True, index=index) as fd:
        if fd is None:
            return None
        name = _checked_name(fd, path, index)
        try:
            return os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None


def _validate_folders(root, source, target, slug, mappings):
    destination(root, source)
    destination(root, target)
    folders = PathClaims([path_key(source)])
    if source != target and folders.overlaps([path_key(target)]):
        raise ValueError("Use distinct, non-overlapping platform folders.")
    folders.add([path_key(target)])
    for other in mappings:
        if other and other != slug and folders.overlaps([path_key(mappings[other])]):
            raise ValueError("This folder overlaps another platform mapping.")


def _check_partial_target(root_fd, target, moves):
    """Only resume into directories containing expected members or their parents."""
    children = {target: set()}
    for _, new, _, _ in moves:
        path = PurePosixPath(new)
        while str(path) != target:
            children.setdefault(str(path.parent), set()).add(path.name)
            path = path.parent
    for folder, allowed in children.items():
        with parent_directory(root_fd, folder + "/check", missing_ok=True) as fd:
            if fd is not None and not allowed.issuperset(os.listdir(fd)):
                raise ValueError(f"Unexpected files in destination folder: {folder}")


def _plan(inventory, db, root_fd, source, target, *, recovering, progress=None):
    recorded, members, directories = inventory.check_move_reservations(db, source, target, recovering=recovering)
    _lookup(root_fd, source)
    names = DirectoryIndex()
    if source == target:
        for member in members:
            if inspect_member(root_fd, member, directory_index=names) is not Verification.VERIFIED:
                raise ValueError(f"Modified or unsafe managed ROM: {member.path}")
        return [], set()
    if _lookup(root_fd, target) and not recovering:
        raise FileExistsError("Destination folder already exists; no files were moved.")
    moves = []
    for index, member in enumerate(members):
        checked = file_progress(progress, "Checking", index, len(members))
        suffix = member.path[len(recorded):]
        old, new = source + suffix, target + suffix
        original, moved = _lookup(root_fd, old, names), _lookup(root_fd, new, names)
        if original and moved:
            raise ValueError(f"Both ROM paths exist: {old} and {new}")
        if not original and not moved:
            raise ValueError(f"Missing managed ROM: {member.path}")
        if (moved and not recovering) or (original and recorded == target):
            raise ValueError(f"Unexpected ROM location: {member.path}")
        path = old if original else new
        if inspect_member(root_fd, replace(member, path=path), progress=checked, directory_index=names) is not Verification.VERIFIED:
            raise ValueError(f"Modified or unsafe managed ROM: {path}")
        moves.append((old, new, original or moved, bool(moved)))
    if recovering:
        _check_partial_target(root_fd, target, moves)
    return moves, directories if recorded == source else set()


def _move_member(root_fd, old, new, verified, already_moved, *, created=None):
    with parent_directory(root_fd, old, missing_ok=already_moved) as src, \
            parent_directory(root_fd, new, create=not already_moved, created=created) as dst:
        name = _checked_name(dst, new)
        if already_moved:
            if _lookup(root_fd, old):
                raise ValueError(f"Both ROM paths exist: {old} and {new}")
        else:
            original = _checked_name(src, old)
            if not file_unchanged(verified, os.stat(original, dir_fd=src, follow_symlinks=False)):
                raise ValueError(f"ROM changed during move: {old}")
            publish(src, original, name, dst)
        current = os.stat(name, dir_fd=dst, follow_symlinks=False)
        # A rename changes ctime, but must preserve identity, size and mtime.
        if (not os.path.samestat(verified, current) or verified.st_size != current.st_size
                or verified.st_mtime_ns != current.st_mtime_ns):
            raise ValueError(f"ROM changed during move: {new}")
        os.fsync(dst)
        if src is not None:
            os.fsync(src)


def _reserve_media(db, move, rom_ids):
    ident, _, source, target = move
    folders = PathClaims(path_key(p) for p in (source, target))
    if folders.overlaps(path_key(path) for path, in db.execute("SELECT path FROM media_writes")):
        raise ValueError("Media publication pending. Retry Local Recovery.")
    rows = []
    for rom_id, kind, path in db.execute("SELECT rom_id,kind,path FROM media_files"):
        if rom_id not in rom_ids:
            continue
        if source != target and path.startswith(source + "/"):
            rows.append((rom_id, kind, target + path[len(source):]))
    if not rows:
        return
    index = DirectoryIndex()
    with open_root(recorded_root(db)) as fd:
        for rom_id, kind, new in rows:
            if db.execute("SELECT 1 FROM media_cleanup WHERE rom_id=?", (rom_id,)).fetchone():
                raise ValueError("Media cleanup pending. Retry Local Recovery.")
            member = owned(db, rom_id, kind)
            check_claim(db, rom_id, kind, new)
            if _lookup(fd, new, index):
                raise ValueError(f"Media destination already exists: {new}")
            original = _lookup(fd, member.path, index)
            if original and inspect_member(fd, member, directory_index=index) is not Verification.VERIFIED:
                raise ValueError(f"Modified or unsafe media: {member.path}")
            db.execute("INSERT INTO media_moves VALUES(?,?,?,?,?)", (ident, rom_id, kind, identity(original), new))


def _move_media(inventory, move):
    ident = move[0]
    with inventory.transaction() as db:
        root = recorded_root(db)
        files = [(owned(db, rom_id, kind), inode, new) for rom_id, kind, inode, new in db.execute(
            "SELECT rom_id,kind,inode,destination FROM media_moves WHERE operation=?", (ident,))]
    if not files:
        return
    with open_root(root) as fd:
        for member, inode, new in files:
            old = member.path
            original, moved = _lookup(fd, old), _lookup(fd, new)
            if not inode and not original and not moved:
                continue  # The missing claim moves with the ROM.
            if bool(original) == bool(moved) or identity(original or moved) != inode:
                raise ValueError(f"Conflicting media move: {old} to {new}")
            current = member if original else replace(member, path=new)
            if inspect_member(fd, current) is not Verification.VERIFIED:
                raise ValueError(f"Modified or unsafe media: {current.path}")
            _move_member(fd, old, new, original or moved, bool(moved),
                         created=lambda path: record_directory(inventory, path))
        prune(inventory, fd, [member.path for member, _, _ in files])
        check_open_root(root, fd)


def finish_move(inventory, root, settings_file, move, plan=None, progress=None, config_file=None):
    ident, slug, source, target = move
    mapping = read_overrides(settings_file)
    _validate_folders(root, source, target, slug, mapping)
    with inventory.transaction() as db:
        row = db.execute("SELECT payload FROM move_layout WHERE operation=?", (ident,)).fetchone()
    data = json.loads(row[0]) if row else {}
    if mapping.get(slug, source) not in (source, target):
        raise ValueError("Platform mapping changed during move.")
    with open_root(root) as root_fd:
        if plan is None:
            with inventory.transaction(immediate=True) as db:
                plan = _plan(inventory, db, root_fd, source, target, recovering=True)
        elif source != target and _lookup(root_fd, target):
            raise FileExistsError("Destination folder already exists.")
        _move_media(inventory, move)
        moves, directories = plan
        for index, member in enumerate(moves):
            if progress:
                progress(f"Moving ROM file {index + 1:,} of {len(moves):,}…", index / len(moves))
            _move_member(root_fd, *member)
        cleanup_directories(root_fd, directories)
        check_open_root(root, root_fd)
    inventory.remap_paths(source, target)
    if target == slug:
        mapping.pop(slug, None)
    else:
        mapping[slug] = target
    write_overrides(settings_file, mapping)
    inventory.complete_move(ident)
    if data.get("work") and config_file is not None:
        try:
            config = read_config(config_file)
            apply_changes(inventory, config, inventory.selection(), ident)
        except (OSError, ValueError, LookupError) as exc:
            return f"Gamelist not moved: {exc}"


def recover_moves(inventory, root, settings_file, config_file=None):
    for move in inventory.pending_moves():
        warning = finish_move(inventory, root, settings_file, move, config_file=config_file)
        if warning:
            raise ValueError(warning)


def change_mapping(inventory, root, settings_file, slug, override, platform_slugs, progress=None,
                   config_file=None):
    """Reserve the shared local folder and persist its name with the move."""
    mappings = read_overrides(settings_file)
    platforms = [p if isinstance(p, dict) else dict(fs_slug=p) for p in platform_slugs if p]
    platform = next((p for p in platforms if p.get("fs_slug") == slug), dict(fs_slug=slug))
    config = read_config(config_file) if config_file else {}
    target = resolve_layout(platform, {slug: override or slug})
    with inventory.transaction() as db:
        recorded = inventory.layouts(db)
    others = [layout for layout in recorded.values() if layout.slug != slug]
    for p in platforms:
        if p.get("fs_slug") != slug and p.get("id") not in recorded:
            try:
                others.append(resolve_layout(p, mappings))
            except ValueError:
                continue
    validate_layout(target, others)
    previous = next((v for v in recorded.values() if v.slug == slug), None)
    source = previous or Layout(slug, mappings.get(slug, slug))
    if previous == target:
        destination(root, source.folder)
        return "Platform folder unchanged."
    _validate_folders(root, source.folder, target.folder, slug, mappings)
    entries = [e for e in inventory.entries() if e.members and e.members[0].path.startswith(source.folder + "/")]
    if platform.get("id") and any(e.platform_id != platform["id"] for e in entries):
        raise ValueError("Another installation uses this folder.")
    # A platform with no installations can point at an existing import folder.
    # No existing files in that folder are moved or adopted by Apply.
    if not entries and platform.get("id") is not None:
        with inventory.transaction() as db:
            inventory.check_move_reservations(db, source.folder, target.folder)
        with open_root(root) as fd:
            _lookup(fd, target.folder)
        if target.folder == slug:
            mappings.pop(slug, None)
        else:
            mappings[slug] = target.folder
        write_overrides(settings_file, mappings)
        return "Platform folder mapping saved."
    work = None
    if entries and config_file:
        work = prepare_change(config, inventory.selection(), source, target, entries)
    data = dict(target=asdict(target), work=work)
    with inventory.transaction(immediate=True) as db:
        with open_root(root) as fd:
            plan = _plan(inventory, db, fd, source.folder, target.folder, recovering=False, progress=progress)
        move = (uuid.uuid4().hex, slug, source.folder, target.folder)
        inventory.record_move(db, move)
        db.execute("INSERT INTO move_layout VALUES(?,?)", (move[0], json.dumps(data)))
        _reserve_media(db, move, {e.rom_id for e in entries})
    warning = finish_move(inventory, root, settings_file, move, plan, progress, config_file)
    if warning:
        return f"Platform mapping updated. {warning}"
    return "Platform ROM files moved and mapping updated." if plan[0] else "Platform folder mapping saved."
