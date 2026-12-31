"""Disposable artwork storage. All index operations run under cache_publication."""
import os
import re
import sqlite3
from contextlib import closing, suppress
from pathlib import Path
from shutil import disk_usage
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from time import time_ns

from .client import (
    DEFAULT_SCREENSHOT_LIMIT,
    MAX_SCREENSHOT_BYTES,
    artwork_root,
    cache_directory,
    cache_publication,
    check_cache,
)

RESERVE = 64 * 1024 * 1024
SCREENSHOT_LIMITS = {0: "Off", 128_000_000: "128 MB", 256_000_000: "256 MB",
                     DEFAULT_SCREENSHOT_LIMIT: "512 MB", 1_000_000_000: "1 GB", 2_000_000_000: "2 GB"}
LOW_SPACE = "Low disk space on the cache drive. Screenshot caching and bulk artwork downloads paused."
INDEX = "index.sqlite3"


def screenshot_limit(config):
    limit = config.get("screenshot_cache_bytes")
    return limit if type(limit) is int and limit in SCREENSHOT_LIMITS else DEFAULT_SCREENSHOT_LIMIT


def publish_image(file, data, state=None):
    if any(parent.is_symlink() for parent in file.parents[:3]):
        raise OSError("Cannot write through a linked artwork directory.")
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, prefix=".artwork-", delete_on_close=False) as temp:
        temp.write(data)
        temp.close()
        # Never leave old validators paired with new bytes after interruption.
        if state is not None:
            state.unlink(missing_ok=True)
        Path(temp.name).replace(file)


def artwork_files(root, categories=("covers", "platform-icons", "screenshots")):
    """Only app-owned filenames, never following a linked cache directory."""
    if root.parent.parent.is_symlink() or root.parent.is_symlink() or root.is_symlink():
        raise ValueError("Cannot manage a linked artwork directory.")
    for category in categories:
        directory = root / category
        if directory.is_symlink():
            raise ValueError("Cannot manage a linked artwork directory.")
        if directory.is_dir():
            for file in directory.iterdir():
                if (re.fullmatch(r"[0-9a-f]{64}(?:\.json)?|\.artwork-[a-z0-9_]{8}", file.name)
                        or category == "screenshots" and re.fullmatch(r"index\.sqlite3(?:-journal|-wal|-shm)?", file.name)
                        or category == "covers" and re.fullmatch(r"[0-9]{1,19}(?:\.json)?", file.name)):
                    yield file


def _low_space(extra):
    path = cache_directory()
    while not path.exists() and path != path.parent:
        path = path.parent
    return disk_usage(path).free < RESERVE + extra


def _directory():
    directory = artwork_root() / "screenshots"
    if any(path.is_symlink() for path in (directory, directory.parent, directory.parent.parent)):
        raise OSError("Cannot manage a linked screenshot directory.")
    return directory


def _reconcile(db, directory):
    # Use modification times only for files with no recorded access.
    db.execute("CREATE TEMP TABLE disk (key TEXT PRIMARY KEY, size INTEGER, modified INTEGER)")
    for file in directory.iterdir():
        if re.fullmatch("[0-9a-f]{64}", file.name):
            try:
                stat = file.lstat()
            except FileNotFoundError:
                continue
            if S_ISREG(stat.st_mode):
                db.execute("INSERT INTO disk VALUES(?,?,?)", (file.name, stat.st_size, stat.st_mtime_ns))
        elif re.fullmatch(r"\.artwork-[a-z0-9_]{8}", file.name):
            # Publication holds the same lock, so this is a crashed writer.
            file.unlink(missing_ok=True)
    db.execute("DELETE FROM image WHERE key NOT IN (SELECT key FROM disk)")
    # Insert a complete row so a column count mismatch triggers an index rebuild.
    db.execute("""INSERT INTO image SELECT key,size,modified FROM disk WHERE true
                  ON CONFLICT(key) DO UPDATE SET size=excluded.size""")


def _evict(db, directory, limit):
    total, = db.execute("SELECT coalesce(sum(size),0) FROM image").fetchone()
    if total <= limit:
        return
    target = limit * 9 // 10
    # Finish each indexed read before deleting from the same table.
    while oldest := db.execute("SELECT key,size FROM image ORDER BY accessed LIMIT 256").fetchall():
        for key, size in oldest:
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
                raise sqlite3.DatabaseError("Invalid screenshot key")
            # Avoid pathlib interning thousands of one-use filenames on large trims.
            with suppress(FileNotFoundError):
                os.unlink(os.path.join(directory, key))
            db.execute("DELETE FROM image WHERE key=?", (key,))
            total -= size
            if total <= target:
                return


def _stamp(directory):
    # Track image directory changes and index truncation or replacement.
    # A replacement can have the same size and timestamp as the old index.
    try:
        stat = (directory / INDEX).lstat()
        modified = stat.st_ino, stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        modified = None
    return directory.stat().st_mtime_ns, modified


def _update(client, limit, file=None, data=None):
    directory = _directory()
    index = directory / INDEX
    stamp = _stamp(directory)
    previous = client.screenshot_stamp
    if file is None and previous == (stamp, limit):
        return
    if any(index.with_name(INDEX + suffix).is_symlink() for suffix in ("", "-journal", "-shm", "-wal")):
        raise OSError("Cannot use a linked screenshot index.")
    for attempt in range(2):
        try:
            with closing(sqlite3.connect(index, timeout=0.1)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA journal_mode=MEMORY")
                db.execute("""CREATE TABLE IF NOT EXISTS image(
                    key TEXT PRIMARY KEY, size INTEGER NOT NULL, accessed INTEGER NOT NULL
                ) STRICT""")
                db.execute("CREATE INDEX IF NOT EXISTS image_lru ON image(accessed)")
                if attempt or not previous or previous[0] != stamp:
                    _reconcile(db, directory)
                if file is not None:
                    if data is not None:
                        publish_image(file, data)
                    db.execute("INSERT OR REPLACE INTO image VALUES (?,?,?)",
                               (file.name, file.stat().st_size, time_ns()))
                if file is None or data is not None or previous != (stamp, limit):
                    _evict(db, directory, limit)
            client.screenshot_stamp = _stamp(directory), limit
            return
        except sqlite3.DatabaseError as exc:
            if attempt or getattr(exc, "sqlite_errorcode", sqlite3.SQLITE_ERROR) not in (
                    sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_ERROR):
                raise
            index.unlink(missing_ok=True)
            client.screenshot_stamp = None


def _trim(client, pressure):
    directory = _directory()
    if not directory.is_dir():
        return
    limit = client.screenshot_limit
    if pressure or not limit:
        # No SQLite writes required, even on a completely full filesystem.
        for file in artwork_files(artwork_root(), ("screenshots",)):
            file.unlink(missing_ok=True)
        client.screenshot_stamp = None
    elif (directory / INDEX).exists() or any(artwork_files(artwork_root(), ("screenshots",))):
        _update(client, limit)


def under_pressure(client, extra=0):
    """Called under cache_publication before growing artwork storage."""
    with suppress(OSError):
        pressure = _low_space(extra)
        notify = client.on_low_space
        if pressure and notify and not client.low_space:
            notify()
        client.low_space = pressure
        if pressure:
            _trim(client, True)
    return client.low_space


def maintain_storage(client, epoch):
    with cache_publication:
        check_cache(client, epoch)
        if under_pressure(client):
            return True
        with suppress(OSError, sqlite3.Error):
            _trim(client, False)
        return False


def read_screenshot(client, file, epoch):
    with cache_publication:
        check_cache(client, epoch)
        limit = client.screenshot_limit
        if not limit:
            return None
        with suppress(OSError):
            _directory()
            stat = file.lstat()
            if S_ISREG(stat.st_mode) and 0 < stat.st_size <= MAX_SCREENSHOT_BYTES:
                with file.open("rb") as source:
                    data = source.read(MAX_SCREENSHOT_BYTES + 1)
                if len(data) == stat.st_size:
                    if not under_pressure(client):
                        with suppress(OSError, sqlite3.Error):
                            _update(client, limit, file)
                    return data


def store_screenshot(client, file, data, epoch, revision, cancel):
    with cache_publication:
        check_cache(client, epoch)
        limit = client.screenshot_limit
        if (cancel.is_set() or revision != client.catalogue_revision
                or not 0 < len(data) <= min(MAX_SCREENSHOT_BYTES, limit)):
            return
        with suppress(OSError, sqlite3.Error, ValueError):
            if under_pressure(client, len(data)):
                return
            _directory().mkdir(parents=True, exist_ok=True)
            _update(client, limit, file, data)
