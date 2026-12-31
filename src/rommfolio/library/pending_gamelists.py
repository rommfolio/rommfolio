"""Offline ES-DE publication. Only the verified installation owns an update."""
import json
import os
from collections import defaultdict
from dataclasses import asdict
from pathlib import PurePosixPath

from ..config import read_config
from .destinations import (
    Layout,
    check_gamelist_root,
    gamelist_root,
    read_overrides,
    resolve_layout,
)
from .filesystem import (
    DirectoryIndex,
    check_open_root,
    open_root,
    operation_lock,
    parent_directory,
    path_key,
    safe_path,
)
from .gamelists import Gamelist, game_content, validate_fields
from .media import launch_path
from .media_formats import es_de
from .verification import Member, Verification, inspect_member


def pending_update(config, selection, slug, folder, rom_id, platform_id, path, fields):
    return json.dumps(dict(
        generation=selection.generation, roms=str(selection.root), root=str(gamelist_root(config)),
        slug=slug, folder=folder, rom_id=rom_id, platform_id=platform_id,
        path=str(path), fields=fields))


def _validate(inventory, db, selection, root, mappings, install_id, update):
    if (update["generation"] != selection.generation or update["roms"] != str(selection.root)
            or update["root"] != str(root)):
        raise ValueError("Library or gamelist directory changed")
    slug, folder = update["slug"], update["folder"]
    layout = resolve_layout(dict(fs_slug=slug), mappings)
    if layout.folder != folder:
        raise ValueError("Platform mapping changed")
    entry = inventory.available_entry(db, selection, install_id)
    if (entry.state != "installed" or entry.rom_id != update["rom_id"]
            or entry.platform_id != update["platform_id"]):
        raise ValueError("Installation changed")
    path = launch_path(folder, entry.members)
    if str(path) != update["path"]:
        raise ValueError("Launch path changed")
    validate_fields(path, update["fields"])
    return entry, path


def apply_pending(inventory, config_file, settings_file):
    """Merge into the current documents, acknowledging only durable systems."""
    with operation_lock(inventory.lock_file):
        config = read_config(config_file)
        if not es_de(config):
            raise ValueError("Choose ES-DE first.")
        selection = inventory.selection()
        mappings = read_overrides(settings_file)
        groups = defaultdict(list)
        with inventory.transaction() as db:
            for ident, payload in db.execute(
                    "SELECT install_id,payload FROM gamelist_work WHERE kind='update'"):
                update = json.loads(payload)
                groups[update["folder"]].append((ident, update))
        errors = []
        try:
            applied = apply_changes(inventory, config, selection)
        except ValueError as exc:
            applied = 0
            errors.append(str(exc))
        if not groups and not applied and not errors:
            return "No pending gamelist updates."
        if not selection.root:
            raise ValueError("Choose a ROM folder first.")
        root = check_gamelist_root(config, selection.root)
        index = DirectoryIndex()
        with open_root(selection.root) as fd:
            for folder, updates in groups.items():
                try:
                    listing = Gamelist(config, selection.root, folder)
                    done = []
                    with inventory.transaction() as db:
                        for ident, update in updates:
                            try:
                                entry, path = _validate(inventory, db, selection, root, mappings, ident, update)
                                if any(inspect_member(fd, member, directory_index=index) != Verification.VERIFIED
                                       for member in entry.members):
                                    raise ValueError("Installed files changed")
                                listing.update(path, update["fields"])
                                done.append(ident)
                            except (ValueError, OSError) as exc:
                                errors.append(f"{update['path']}: {exc}")
                    if done:
                        check_open_root(selection.root, fd)
                        listing.save(durable_retry=True)
                        with inventory.transaction(immediate=True) as db:
                            for ident in done:
                                inventory.set_gamelist_update(db, ident, None)
                        applied += len(done)
                except (ValueError, OSError, LookupError) as exc:
                    errors.append(f"{folder}: {exc}")
        if errors:
            raise ValueError(f"Applied {applied}; {inventory.pending_gamelists()} still pending. {errors[0]}")
        return f"Applied {applied} gamelist update(s)."


def _stamp(info):
    if info:
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _root_identity(path):
    with open_root(path) as fd:
        info = os.fstat(fd)
        return [info.st_dev, info.st_ino]


def prepare_change(config, selection, source, target, entries):
    """Snapshot identities, never XML. Only the confirmed games may be deleted."""
    if not es_de(config):
        return None
    work = dict(roms=str(selection.root), generation=selection.generation,
                source=asdict(source),
                target=asdict(target) if target else None, paths=[])
    try:
        old = Gamelist(config, selection.root, source.folder)
        if not old.before:
            return None
        work["root"] = str(old.root)
        work["roots"] = [_root_identity(selection.root), _root_identity(old.root)]
        work["before"] = _stamp(old.before)
        for entry in entries:
            path = launch_path(source.folder, entry.members)
            if path in old.games:
                work["paths"].append([entry.install_id, entry.rom_id, str(path)])
                if not target:
                    work["removed"] = [m.path for m in entry.members]
        if not work["paths"]:
            return None
        if target and source.folder != target.folder:
            new = Gamelist(config, selection.root, target.folder)
            work["destination"] = _stamp(new.before)
    except (OSError, ValueError, LookupError) as exc:
        # Without an original identity, never authorize deletion on a later retry.
        work["error"] = str(exc)
    return work


def _apply_change(inventory, config, selection, ident, work):
    if not es_de(config):
        raise ValueError("Choose ES-DE first.")
    if "error" in work:
        raise ValueError(work["error"])
    if (work["generation"] != selection.generation or work["roms"] != str(selection.root)
            or work["root"] != str(check_gamelist_root(config, selection.root))
            or work["roots"] != [_root_identity(selection.root), _root_identity(gamelist_root(config))]):
        raise ValueError("Library or gamelist directory changed")
    source = Layout(**work["source"])
    target = Layout(**work["target"]) if work["target"] else None
    old = Gamelist(config, selection.root, source.folder)
    new = None
    paths = [PurePosixPath(safe_path(path)) for _, _, path in work["paths"]]
    if _published(old, work.get("source_write")):
        old.save(durable_retry=True)
        return
    if _stamp(old.before) != work["before"]:
        raise ValueError("Source gamelist changed or replaced")
    index = DirectoryIndex()
    with open_root(selection.root) as fd, inventory.transaction() as db:
        layouts = inventory.layouts(db)
        for (install_id, rom_id, _), path in zip(work["paths"], paths, strict=True):
            if not target:
                if inventory.installation_id(db, rom_id):
                    raise ValueError("Game reinstalled")
                removed = [Member(safe_path(name), 0, "", "") for name in work["removed"]]
                if launch_path(source.folder, removed) != path:
                    raise ValueError("Removed launch path changed")
                for member in removed:
                    with parent_directory(fd, member.path, missing_ok=True) as parent:
                        name = PurePosixPath(member.path).name
                        if parent is not None and path_key(name) in index.names(parent):
                            raise ValueError("Removed game path occupied")
                continue
            entry = inventory.available_entry(db, selection, install_id)
            if (entry.rom_id != rom_id or layouts.get(entry.platform_id, target) != target
                    or launch_path(target.folder, entry.members) != path
                    or any(inspect_member(fd, member, directory_index=index) != Verification.VERIFIED
                           for member in entry.members)):
                raise ValueError("Moved installation changed")
        check_open_root(selection.root, fd)

    def remember(key, info):
        work[key] = _stamp(info)
        with inventory.transaction(immediate=True) as db:
            db.execute("UPDATE gamelist_work SET payload=? WHERE rowid=?", (json.dumps(work), ident))

    if target and target.folder != source.folder:
        new = Gamelist(config, selection.root, target.folder)
        published = _published(new, work.get("destination_write"))
        if not published and _stamp(new.before) != work["destination"]:
            raise ValueError("Destination gamelist changed or replaced")
    for path in paths:
        matches = old.games.get(path, [])
        if target:
            if len(matches) != 1:
                raise ValueError(f"Conflicting gamelist entries for {path}")
            game = matches[0]
            node = game.find("path")
            if not new:
                if not node.text.startswith("./"):
                    node.text = f"./{path}"
                    old.changed = True
                continue
            node.text = f"./{path}"
            if published:
                copies = new.games.get(path, [])
                if len(copies) != 1 or game_content(copies[0]) != game_content(game):
                    raise ValueError(f"Moved entry replaced: {path}")
            else:
                if path in new.games:
                    raise ValueError(f"Destination already contains {path}")
                new.xml.append(game)
                new.changed = True
        old.remove(path)
    if new:
        new.save(durable_retry=True, staged=lambda info: remember("destination_write", info))

    def before_removal(info):
        remember("source_write", info)
        if new:
            # An external editor may have replaced the destination while we
            # staged the source. Never discard the only copy of play history.
            with open_root(new.directory) as fd:
                current = os.stat("gamelist.xml", dir_fd=fd, follow_symlinks=False)
                if _stamp(current)[:4] != work["destination_write"][:4]:
                    raise ValueError("Destination gamelist replaced during move")

    old.save(durable_retry=True, staged=before_removal)


def _published(listing, staged):
    # Rename changes ctime. Match the staged inode, length and mtime.
    return staged and listing.before and _stamp(listing.before)[:4] == staged[:4]


def apply_changes(inventory, config, selection, operation=None):
    """Under the operation lock, retry committed removals/moves before metadata."""
    with inventory.transaction() as db:
        rows = db.execute("""SELECT rowid,payload FROM gamelist_work
                             WHERE kind!='update' AND install_id IS NULL ORDER BY rowid""").fetchall()
    applied = 0
    errors = []
    for ident, payload in rows:
        work = json.loads(payload)
        if operation and work["operation"] != operation:
            continue
        try:
            _apply_change(inventory, config, selection, ident, work)
            with inventory.transaction(immediate=True) as db:
                db.execute("DELETE FROM gamelist_work WHERE rowid=?", (ident,))
            applied += 1
        except (OSError, ValueError, LookupError) as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError(f"Gamelist update pending: {errors[0]}")
    return applied
