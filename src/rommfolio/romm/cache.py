"""Inspect and remove disposable server data."""
from contextlib import closing
from copy import copy
from dataclasses import dataclass

from .catalogue import catalogue_path, open_catalogue
from .client import (
    RommClient,
    artwork_root,
    cache_directory,
    cache_publication,
    check_cache,
    is_romm_asset,
)
from .storage import artwork_files, maintain_storage


@dataclass
class CacheInfo:
    success: float | None = None
    platforms: int = 0
    server_games: int = 0
    referenced: int = 0
    cached: int = 0
    metadata: int = 0
    icons: int = 0
    covers: int = 0
    screenshots: int = 0
    low_space: bool = False

    @property
    def size(self):
        return self.metadata + self.icons + self.covers + self.screenshots


def _files(*, screenshots=True):
    root = cache_directory()
    path = catalogue_path()
    if root.is_symlink() or path.parent.is_symlink():
        raise ValueError("Cannot manage a linked cache directory.")
    if path.parent.is_dir():
        yield path
        for suffix in ("-journal", "-wal", "-shm"):
            yield path.with_name(path.name + suffix)
    yield from artwork_files(artwork_root(), ("covers", "platform-icons"))
    if screenshots:
        yield from artwork_files(artwork_root(), ("screenshots",))


def cache_info(client):
    # Atomic artwork replacements change the directory timestamp. Invalidate
    # the previous count without walking the cache on every Preferences visit.
    pressure = maintain_storage(client, RommClient.current_epoch)
    artwork = artwork_root()

    def stamp(path):
        try:
            return path.stat().st_mtime_ns
        except (FileNotFoundError, NotADirectoryError):
            return None

    key = (client.catalogue_revision, client.visibility_revision,
           stamp(catalogue_path()),
           *(stamp(artwork / name) for name in ("covers", "platform-icons")))
    previous, info = client.cache_stats
    if previous != key:
        info = _measure(client)
        client.cache_stats = key, info
    # Gallery activity must not invalidate counts for the entire cover library.
    shots = stamp(artwork / "screenshots")
    if previous != key or shots != client.shot_stats_stamp:
        info.screenshots = sum(_size(file) for file in artwork_files(artwork, ("screenshots",)))
        client.shot_stats_stamp = shots
    result = copy(info)
    result.low_space = pressure
    return result


def _size(file):
    try:
        return file.lstat().st_size
    except (FileNotFoundError, NotADirectoryError):
        return 0


def _measure(client):
    # A concurrent publication must not have its revision reset by this reader.
    client = copy(client)
    info = CacheInfo()
    covers = set()
    db = open_catalogue(client, validate=False)
    if db is not None:
        with closing(db):
            info.success, info.platforms = db.execute(
                "SELECT last_success, platforms FROM sync_state").fetchone()
            # RomM reports totals even for platforms excluded from the local catalogue.
            info.server_games, = db.execute(
                "SELECT coalesce(sum(rom_count), 0) FROM platform WHERE state!='absent'").fetchone()
            covers = {str(i) for i, path in db.execute("SELECT id,path_cover_small FROM current_game")
                      if is_romm_asset(path)}
            info.referenced = len(covers)
    for file in _files(screenshots=False):
        size = _size(file)
        if file.parent.name == "covers":
            info.covers += size
            if size and file.name in covers:
                info.cached += 1
        elif file.parent.name == "platform-icons":
            info.icons += size
        else:
            info.metadata += size
    return info


def clear_cache(client, category=None):
    # Validate every directory before deleting anything. Keep the catalogue
    # usable if an artwork file cannot be removed.
    with cache_publication:
        check_cache(client, RommClient.current_epoch)
        if category not in (None, "covers", "screenshots"):
            raise ValueError("Unknown cache category")
        files = list(artwork_files(artwork_root(), (category,)) if category else _files())
        for file in reversed(files):
            file.unlink(missing_ok=True)
        client.cache_epoch = RommClient.current_epoch = object()
        client.cache_stats = None, None
        client.invalid_images.clear()
        if category is None:
            client.memory_catalogue = client.catalogue_revision = None
        if category != "screenshots":
            client.missing_covers.clear()
