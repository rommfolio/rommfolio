"""Compare visible server files to inventory records, never to files on disk."""
import json
from dataclasses import dataclass
from hashlib import sha256

from ..library.destinations import read_overrides
from ..library.verification import file_manifest, member_checksum


@dataclass(frozen=True)
class FileChange:
    rom_id: int
    title: str
    local: str
    change: str


def _signature(values):
    return sha256(json.dumps(values).encode()).hexdigest()


def listing_signal(row):
    # Whole-ROM hashes can trigger a fresh check, never prove a member changed.
    return _signature([row.get(field) for field in (
        "fs_name", "fs_size_bytes", "updated_at", "has_simple_single_file",
        "sha1_hash", "md5_hash", "crc_hash")])


def _compare(local, game):
    remote = file_manifest(game, "platform")
    differences = []
    remaining = set(local)
    for member, file in zip(remote, game["files"], strict=True):
        path = member.path.partition("/")[2]
        remaining.discard(path)
        stored = local.get(path)
        if not stored or stored.size != member.size:
            differences.append((path, member.size))
        elif stored.digest:
            digest = member_checksum(file, stored.algorithm)
            if digest and digest != stored.digest.lower():
                differences.append((path, member.size, digest))
    differences.extend((path, None) for path in remaining)
    return _signature(sorted(differences)) if differences else None


def _relative_members(entry, slug, overrides):
    # A platform slug may have changed on the server since installation.
    folders = [overrides.get(slug, slug), *overrides.values()]
    for folder in folders:
        if folder and all(m.path.startswith(folder + "/") for m in entry.members):
            return {m.path.removeprefix(folder + "/"): m for m in entry.members}
    return {m.path.partition("/")[2]: m for m in entry.members}


def _local_signature(selection, members):
    return _signature([selection.generation, str(selection.root),
                       [(p, m.size, m.algorithm, m.digest) for p, m in members.items()]])


def pending_changes(db, inventory, settings_file):
    """Restore unacknowledged comparisons only for matching local installations."""
    checks = {i: values for i, *values in db.execute("""
        SELECT c.game_id,c.local,c.change,p.fs_slug FROM file_check c
        JOIN platform p ON p.id=c.platform_id AND p.state='current'
        WHERE c.change IS NOT NULL AND c.change IS NOT c.acknowledged""")}
    if not checks:
        return []
    selection = inventory.selection()
    overrides = read_overrides(settings_file)
    notices = []
    for entry in inventory.installed_by_rom_ids(checks):
        local, change, slug = checks[entry.rom_id]
        if local == _local_signature(selection, _relative_members(entry, slug, overrides)):
            notices.append(FileChange(entry.rom_id, entry.title, local, change))
    return notices


def check_files(db, inventory, settings_file, previous, batches, warnings):
    selection = inventory.selection()
    if not selection or not selection.root:
        return []
    overrides = read_overrides(settings_file) if settings_file else {}
    pending = {}
    notices = []

    def record(entry, local, signal, change, acknowledged):
        db.execute("INSERT OR REPLACE INTO file_check VALUES (?,?,?,?,?,?)",
                   (entry.rom_id, entry.platform_id, local, signal, change, acknowledged))
        if change and change != acknowledged:
            notices.append(FileChange(entry.rom_id, entry.title, local, change))

    current = (i for i, in db.execute("SELECT id FROM platform WHERE state='current'"))
    for entry in inventory.installed_on_platforms(current):
        if not entry.members:
            continue
        row = db.execute("""SELECT g.fs_name,g.fs_size_bytes,g.file_signal,p.fs_slug
                            FROM current_game g JOIN platform p ON p.id=g.platform_id WHERE g.id=?""",
                         (entry.rom_id,)).fetchone()
        old_local, checked, change, acknowledged = previous.get(entry.rom_id, (None,) * 4)
        if not row:
            # Visibility can be temporary. Retain the dismissal, but require a
            # fresh comparison when the ID returns.
            if old_local == _local_signature(selection, _relative_members(entry, None, overrides)):
                record(entry, old_local, None, change, acknowledged)
            continue
        name, size, signal, slug = row
        members = _relative_members(entry, slug, overrides)
        local = _local_signature(selection, members)
        if local != old_local:
            change = acknowledged = None
        elif signal == checked:
            record(entry, local, signal, change, acknowledged)
            continue
        # A different top-level name or a different single member size is
        # conclusive without downloading a manifest.
        if (any(p.partition("/")[0] != name for p in members)
                or (name in members and size is not None and size != members[name].size)):
            record(entry, local, signal, _signature([name, size]), acknowledged)
        else:
            pending[entry.rom_id] = entry, local, signal, acknowledged, members, change

    for game in batches(list(pending), with_files=True):
        ident = game["id"]
        if ident not in pending:
            continue
        entry, local, signal, acknowledged, members, change = pending[ident]
        try:
            change = _compare(members, game)
        except (KeyError, TypeError, ValueError):
            continue
        record(entry, local, signal, change, acknowledged)
        del pending[ident]
    # Missing, malformed or failed responses have no completed signal. Keep
    # dismissal state so a successful retry doesn't repeat an old notice.
    for entry, local, _, acknowledged, _, change in pending.values():
        record(entry, local, None, change, acknowledged)
    if pending:
        warnings.append(f"Could not check server files for {len(pending)} games; will retry next sync")
    if inventory.selection() != selection:
        db.execute("DELETE FROM file_check WHERE platform_id IN (SELECT id FROM platform WHERE state='current')")
        return []
    return notices
