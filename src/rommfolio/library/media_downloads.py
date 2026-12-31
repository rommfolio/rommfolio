"""Serialized, independently recoverable game media transfers."""
import hashlib
import os
from dataclasses import replace
from pathlib import PurePosixPath
from uuid import uuid4

from ..config import read_config
from ..romm.client import request_cancellation
from .destinations import (
    check_media_roots,
    media_root,
    read_overrides,
    require_selection,
    resolve_layout,
)
from .filesystem import (
    DirectoryIndex,
    available_bytes,
    check_open_root,
    open_root,
    operation_lock,
    parent_directory,
    publish,
    safe_path,
)
from .gamelists import Gamelist, game_update
from .local_library import _lookup, _remove_member
from .media_formats import MEDIA_FORMATS, es_de, media_format, media_types
from .media_inventory import (
    check_claim,
    identity,
    owned,
    record_directory,
    recorded_root,
    select_root,
)
from .pending_gamelists import pending_update
from .results import DownloadCancelled
from .verification import Member, Verification, file_unchanged, inspect_member, matches_rom


def _finish_write(inventory, root_fd, row):
    """Resolve the rename/SQLite commit gap without adopting a matching stranger."""
    rom_id, kind, path, size, digest, stage, inode, predecessor = row
    key = rom_id, kind
    name = PurePosixPath(safe_path(path)).name
    if "/" in safe_path(stage) or not stage.startswith(".rommfolio-media-"):
        raise ValueError("Invalid media staging name")
    with parent_directory(root_fd, path) as fd:
        staged = _lookup(fd, stage)
        published = size >= 0 and identity(staged) != inode and identity(_lookup(fd, name)) == inode
        if published:
            member = Member(path, size, "sha256", digest)
            if inspect_member(root_fd, member) is not Verification.VERIFIED:
                raise ValueError(f"Published media changed: {path}")
            with inventory.transaction() as db:
                old = owned(db, *key)
            if old and predecessor:
                # Same-path refresh exchanged the files. For format changes the
                # old extension remains in place until the new file is durable.
                if old.path == path:
                    old = replace(old, path=str(PurePosixPath(path).with_name(stage)))
                with parent_directory(root_fd, old.path, missing_ok=True) as previous:
                    if previous is not None:
                        original = _lookup(previous, PurePosixPath(old.path).name)
                        if original and identity(original) != predecessor:
                            raise ValueError(f"Replaced media retained: {old.path}")
                        if not _remove_member(previous, old, stage, None):
                            raise ValueError(f"Modified media retained: {old.path}")
        elif staged:
            if identity(staged) != inode:
                raise ValueError(f"Media staging file changed: {stage}")
            os.unlink(stage, dir_fd=fd)
        os.fsync(fd)
    with inventory.transaction(immediate=True) as db:
        if published:
            check_claim(db, *key, path)
            db.execute("""INSERT INTO media_files VALUES(?,?,?,?,?)
                          ON CONFLICT(rom_id,kind) DO UPDATE SET
                          path=excluded.path,size=excluded.size,digest=excluded.digest""", row[:5])
        db.execute("DELETE FROM media_writes WHERE rom_id=? AND kind=?", key)
    return published


def recover_media(inventory):
    with inventory.transaction() as db:
        rows = db.execute("SELECT * FROM media_writes").fetchall()
        root = recorded_root(db)
    if rows:
        with open_root(root) as fd:
            for row in rows:
                _finish_write(inventory, fd, row)


class _Writer:
    def __init__(self, output, cancel):
        self.output = output
        self.cancel = cancel
        self.header = b""
        self.digest = hashlib.sha256()

    def check_space(self, size):
        if self.cancel.is_set():
            raise DownloadCancelled()
        if size and available_bytes(self.output.fileno()) < size:
            raise ValueError("Not enough space in the media folder")

    def write(self, data):
        self.check_space(len(data))
        self.header += data[:128 - len(self.header)]
        self.digest.update(data)
        if self.output.write(data) != len(data):
            raise OSError("Incomplete media write")


class MediaSession:
    def __init__(self, inventory, client, config_file, selection, cancel, current):
        self.inventory = inventory
        self.client = client
        self.verified_names = DirectoryIndex()
        self.config_file = config_file
        self.selection = selection
        self.cancel = cancel
        self.current = current
        config = read_config(config_file)
        self.format = media_format(config)
        self.es_de = es_de(config)
        self.deferred = self.es_de and config.get("defer_gamelists") is True
        self.es_de_folder = config.get("es_de_folder")
        self.types = media_types(config)
        layout = MEDIA_FORMATS[self.format]
        self.downloaded = False
        self.plan = layout.plan if self.types & layout.types else None
        self.root = media_root(config) if self.plan else None
        self.connection = config.get("connection")

    def _check(self, entry):
        if self.cancel.is_set():
            raise DownloadCancelled()
        config = read_config(self.config_file)
        if (not self.current() or self.connection != config.get("connection")
                or self.format != media_format(config) or self.types != media_types(config)
                or self.root != media_root(config)):
            raise ValueError("Connection or media settings changed")
        check_media_roots(self.selection.root, self.root)
        with self.inventory.transaction() as db:
            self.inventory.check_recorded_entry(db, self.selection, entry)

    def gamelist_config(self):
        config = read_config(self.config_file)
        if (not self.current() or self.connection != config.get("connection")
                or not self.es_de or not es_de(config)
                or self.deferred != (config.get("defer_gamelists") is True)
                or self.es_de_folder != config.get("es_de_folder")):
            raise ValueError("Connection or gamelist settings changed")
        return config

    def update_gamelist(self, layout, games):
        folder = layout.folder
        with operation_lock(self.inventory.lock_file):
            config = self.gamelist_config()
            listing = None if self.deferred else Gamelist(config, self.selection.root, folder)
            done = []
            errors = []
            with self.inventory.transaction() as db:
                for entry, path, fields in games:
                    try:
                        self.inventory.check_recorded_entry(db, self.selection, entry)
                        if self.deferred:
                            payload = pending_update(config, self.selection, layout.slug, folder,
                                                     entry.rom_id, entry.platform_id, path, fields)
                            self.inventory.set_gamelist_update(db, entry.install_id, payload)
                        else:
                            listing.update(path, fields)
                            done.append(entry.install_id)
                    except ValueError as exc:
                        errors.append(f"{entry.title}: {exc}")
            if listing:
                listing.save()
                with self.inventory.transaction() as db:
                    for ident in done:
                        self.inventory.set_gamelist_update(db, ident, None)
            return errors

    def refresh_gamelists(self, settings_file, platforms, progress):
        require_selection(self.inventory, self.selection)
        if not self.es_de:
            raise ValueError("Choose ES-DE first.")
        mappings = read_overrides(settings_file)
        pinned = self.inventory.platform_layouts()
        layouts = {}
        for platform in platforms:
            try:
                layouts[platform["id"]] = resolve_layout(platform, mappings, recorded=pinned.get(platform["id"]))
            except ValueError:
                continue
        groups = {}
        for entry in self.inventory.entries():
            if entry.state == "installed":
                groups.setdefault(layouts.get(entry.platform_id), []).append(entry)
        total = sum(map(len, groups.values()))
        count = 0
        problems = []
        for layout, entries in groups.items():
            folder = layout.folder if layout else None
            games = []
            for entry in entries:
                if self.cancel.is_set() or not self.current():
                    return "Gamelist refresh canceled. Completed systems were kept."
                count += 1
                progress(f"Gamelists {count}/{total} · {entry.title}", 0, None)
                try:
                    if not folder:
                        raise ValueError("Platform unavailable")
                    game = self._detail(entry.rom_id)
                    games.append(game_update(folder, entry, game))
                except Exception as exc:
                    problems.append(f"{entry.title}: {exc}")
            if games and not self.cancel.is_set():
                try:
                    problems.extend(self.update_gamelist(layout, games))
                except Exception as exc:
                    problems.append(f"{folder}: {exc}")
        if self.cancel.is_set():
            return "Gamelist refresh canceled. Completed systems were kept."
        if problems:
            return "Gamelist refresh incomplete. " + problems[0]
        if self.deferred:
            return f"Queued gamelist updates for {total} game(s)."
        return f"Refreshed gamelists for {total} game(s)."

    def _detail(self, rom_id):
        with request_cancellation(self.cancel):
            return self.client.api(f"roms/{rom_id}")

    def batch(self, settings_file, platforms, progress, *, refresh=False):
        """Use live details for all installed games, including verified imports."""
        if not self.plan:
            return "Media downloads are disabled."
        require_selection(self.inventory, self.selection)
        if not self.root:
            raise ValueError("Choose a media folder first.")
        pinned = self.inventory.platform_layouts()
        by_id = {p["id"]: p for p in platforms}
        entries = [e for e in self.inventory.entries() if e.state == "installed"]
        problems = []
        for index, entry in enumerate(entries, 1):
            if self.cancel.is_set() or not self.current():
                break
            config = read_config(self.config_file)
            if media_format(config) != self.format or media_types(config) != self.types:
                return "Media download settings changed. Completed files were kept."
            title = f"Media {index}/{len(entries)} · {entry.title}"
            progress(title, 0, None)
            try:
                game = self._detail(entry.rom_id)
                if (not matches_rom(game, entry.rom_id)
                        or entry.platform_id is not None and game.get("platform_id") != entry.platform_id):
                    raise ValueError("Game changed on RomM")
                platform = by_id.get(game.get("platform_id"))
                if not platform:
                    raise ValueError("Platform unavailable")
                layout = resolve_layout(platform, read_overrides(settings_file),
                                        recorded=pinned.get(platform["id"]))
                errors = self._fetch_entry(game, layout, entry, title, progress, refresh)
                if errors:
                    problems.append(f"{entry.title}: {'; '.join(errors)}")
            except Exception as exc:
                problems.append(f"{entry.title}: {exc}")
        if self.cancel.is_set():
            return "Media download canceled. Completed files were kept."
        if problems:
            return f"Media incomplete for {len(problems)} game(s). " + problems[0]
        return f"Checked media for {len(entries)} game(s)."

    def _fetch_entry(self, game, layout, entry, title, progress, refresh):
        item_title = title

        def changed(label, state):
            nonlocal item_title
            if state == "checking":
                item_title = f"{title} · {label}"
                progress(item_title, 0, None)

        def report(done, total):
            progress(item_title, done, total)

        return self.fetch(game, layout.folder, entry, report, refresh=refresh, item_changed=changed)

    def fetch(self, game, platform, entry, progress, *, refresh=False, planned=None, item_changed=None, verification=None):
        if not self.root:
            return []
        if entry.state != "installed" or game["id"] != entry.rom_id or game["platform_id"] != entry.platform_id:
            raise ValueError("Installation changed")
        errors = []
        with operation_lock(self.inventory.lock_file), open_root(self.selection.root) as rom_fd:
            self._check(entry)
            with self.inventory.transaction(immediate=True) as db:
                select_root(db, self.root)
            recover_media(self.inventory)
            options = {}
            if self.format == "all":
                with self.inventory.transaction() as db:
                    options["existing"] = dict(db.execute(
                        "SELECT kind,path FROM media_files WHERE rom_id=? AND kind GLOB 'all:*'",
                        (entry.rom_id,)))
            targets = self.plan(game, platform, entry.members, enabled=self.types, **options)
            if planned:
                planned(tuple(target.label for target in targets))
            if not targets:
                return errors
            with open_root(self.root) as media_fd:
                def check():
                    self._check(entry)
                    check_open_root(self.selection.root, rom_fd)
                    check_open_root(self.root, media_fd)

                for target in targets:
                    # A session failure between items says nothing about the next file.
                    check()
                    if item_changed:
                        item_changed(target.label, "checking")
                    try:
                        self._fetch_one(media_fd, entry.rom_id, target, progress, check, refresh, verification)
                    except Exception as exc:
                        if item_changed:
                            item_changed(target.label, "failed")
                        message = str(exc) or type(exc).__name__
                        errors.append(f"{target.label}: {message}")
                        if self.cancel.is_set():
                            break
                    else:
                        if item_changed:
                            item_changed(target.label, "complete")
        return errors

    def _fetch_one(self, root_fd, rom_id, target, progress, check, refresh, verification):
        key = rom_id, target.key
        path = target.stem + ".part"
        with self.inventory.transaction() as db:
            if db.execute("SELECT 1 FROM media_cleanup WHERE rom_id=?", (rom_id,)).fetchone():
                raise ValueError("Media removal pending. Retry Local Recovery.")
            check_claim(db, *key, path)
            old = owned(db, *key)
        verified = None
        if old:
            if str(PurePosixPath(old.path).with_suffix("")) != target.stem:
                raise ValueError(f"Conflicting media path: {old.path}")
            # A verified hit needs no predecessor for an exchange. Reuse the batch
            # directory snapshot until that directory changes.
            if not refresh:
                state = inspect_member(root_fd, old, self.cancel, progress=verification,
                                       directory_index=self.verified_names)
                if state is Verification.VERIFIED:
                    return
                if state is not Verification.MISSING:
                    raise ValueError(f"Modified media: {old.path}")
            else:
                with parent_directory(root_fd, old.path, missing_ok=True) as parent:
                    if parent is not None:
                        verified = _lookup(parent, PurePosixPath(old.path).name)
                state = inspect_member(root_fd, old, self.cancel, progress=verification)
                if state not in (Verification.MISSING, Verification.VERIFIED):
                    raise ValueError(f"Modified media: {old.path}")
        if not target.asset.path:
            raise ValueError("No usable RomM resource")
        stage = ".rommfolio-media-" + uuid4().hex
        with parent_directory(root_fd, path, create=True,
                              created=lambda p: record_directory(self.inventory, p)) as fd:
            raw = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(raw, "wb", buffering=0) as output:
                inode = identity(os.fstat(raw))
                row = (*key, path, -1, "", stage, inode, identity(verified))
                with self.inventory.transaction(immediate=True) as db:
                    check_claim(db, *key, path)
                    db.execute("INSERT INTO media_writes VALUES(?,?,?,?,?,?,?,?)", row)
                try:
                    writer = _Writer(output, self.cancel)

                    def report(done, total):
                        if not done:
                            writer.check_space(total)
                        progress(done, total)

                    self.client.stream_media(target.asset.path, writer, self.cancel, report)
                    os.fsync(raw)
                    path = target.relative_path(writer.header)
                    name = PurePosixPath(path).name
                    check()
                    exchange = bool(verified and old.path == path)
                    if not exchange and _lookup(fd, name):
                        raise ValueError(f"Unmanaged media file: {path}")
                    if identity(_lookup(fd, stage)) != inode:
                        raise ValueError("Media staging file changed")
                    row = (*key, path, output.tell(), writer.digest.hexdigest(), stage, inode, identity(verified))
                    with self.inventory.transaction(immediate=True) as db:
                        check_claim(db, *key, path)
                        db.execute("UPDATE media_writes SET path=?,size=?,digest=? WHERE rom_id=? AND kind=?",
                                   (*row[2:5], *key))
                    staged = Member(str(PurePosixPath(path).with_name(stage)), row[3], "sha256", row[4])
                    if inspect_member(root_fd, staged, self.cancel, progress=verification) is not Verification.VERIFIED:
                        raise ValueError("Media staging file changed")
                    check()
                    if verified:
                        with parent_directory(root_fd, old.path) as parent:
                            current = _lookup(parent, PurePosixPath(old.path).name)
                            if not current or not file_unchanged(verified, current):
                                raise ValueError(f"Media changed during refresh: {old.path}")
                    if exchange:
                        publish(fd, stage, name, exchange=True)
                        if identity(_lookup(fd, stage)) != identity(verified):
                            # A concurrent rename raced the last check. Undo the
                            # exchange rather than claiming or deleting the stranger.
                            if identity(_lookup(fd, name)) == inode:
                                publish(fd, stage, name, exchange=True)
                            raise ValueError(f"Media changed during refresh: {path}")
                    else:
                        publish(fd, stage, name)
                    os.fsync(fd)
                except Exception:
                    _finish_write(self.inventory, root_fd, row)
                    raise
                if not _finish_write(self.inventory, root_fd, row):
                    raise ValueError(f"Media publication failed: {path}")
                self.downloaded = True
