"""Complete RomM listing snapshots. No inventory or ROM content."""
import json
import os
import sqlite3
from contextlib import closing
from copy import copy
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from itertools import pairwise
from tempfile import NamedTemporaryFile
from time import time

from ..library.filesystem import safe_path
from ..library.results import DownloadCancelled
from .artwork import prune_artwork, sync_artwork
from .changes import check_files, listing_signal, pending_changes
from .client import (
    MAX_GAMES_PER_REQUEST,
    ResponseTooLarge,
    RommClient,
    RommHttpError,
    background_requests,
    cache_directory,
    cache_publication,
    check_cache,
)
from .filters import CHOICE_FIELDS, parse_filter_choices, player_bounds
from .storage import LOW_SPACE, maintain_storage

SCHEMA = """
CREATE TABLE platform (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT, fs_slug TEXT,
    family_name TEXT, family_slug TEXT, category TEXT, generation INTEGER, rom_count INTEGER,
    icon_slug TEXT, icon_fs_slug TEXT,
    state TEXT NOT NULL DEFAULT 'current' CHECK(state IN ('current','hidden','absent'))
) STRICT;
CREATE TABLE game (
    id INTEGER PRIMARY KEY, platform_id INTEGER NOT NULL REFERENCES platform,
    name TEXT, fs_name TEXT NOT NULL, fs_size_bytes INTEGER CHECK(fs_size_bytes >= 0),
    path_cover_small TEXT, created_at TEXT, primary_region TEXT,
    first_release_date INTEGER, average_rating REAL, status TEXT,
    backlogged INTEGER NOT NULL, now_playing INTEGER NOT NULL,
    title_key TEXT NOT NULL, search_text TEXT NOT NULL, file_signal TEXT NOT NULL,
    screenshots TEXT, player_count TEXT, min_players INTEGER, max_players INTEGER,
    listing_hash BLOB NOT NULL, hltb_main_story INTEGER, hltb_pending INTEGER NOT NULL
) STRICT;
CREATE VIEW current_game AS
    SELECT * FROM game WHERE platform_id IN (SELECT id FROM platform WHERE state='current');
CREATE INDEX platform_games ON game(platform_id, title_key);
CREATE INDEX game_titles ON game(title_key);
CREATE INDEX game_players ON game(max_players, min_players, platform_id);
CREATE INDEX game_length ON game(hltb_main_story);
CREATE INDEX game_size ON game(fs_size_bytes);
CREATE INDEX game_added ON game(created_at);
CREATE INDEX game_release ON game(first_release_date);
CREATE INDEX game_rating ON game(average_rating);
CREATE INDEX game_region ON game(primary_region);
CREATE TABLE description (
    game_id INTEGER PRIMARY KEY REFERENCES game, content_hash BLOB NOT NULL,
    summary TEXT NOT NULL
) STRICT;
CREATE TABLE game_facet (
    game_id INTEGER REFERENCES game ON DELETE CASCADE, field TEXT, value TEXT, PRIMARY KEY(game_id, field, value)
) STRICT, WITHOUT ROWID;
CREATE VIEW current_facet AS
    SELECT f.* FROM game_facet f JOIN current_game g ON g.id=f.game_id;
CREATE INDEX facet_value ON game_facet(field, value, game_id);
CREATE TABLE extra_choice (
    platform_id INTEGER REFERENCES platform, field TEXT, value TEXT, PRIMARY KEY(platform_id, field, value)
) STRICT, WITHOUT ROWID;
CREATE TABLE file_check (
    game_id INTEGER PRIMARY KEY, platform_id INTEGER, local TEXT NOT NULL,
    checked TEXT, change TEXT, acknowledged TEXT
) STRICT;
CREATE TABLE sync_state (
    complete INTEGER PRIMARY KEY, last_success REAL NOT NULL,
    platforms INTEGER NOT NULL, games INTEGER NOT NULL
) STRICT;
"""


@dataclass(frozen=True)
class SyncResult:
    last_success: float
    games: int
    pending: int
    warnings: tuple[str, ...]


def catalogue_path():
    return cache_directory() / "catalogues" / "library.sqlite3"


def _schema(db):
    return db.execute("""
        SELECT name,sql FROM sqlite_schema
        WHERE NOT (type='table' AND name GLOB 'sqlite_stat[1-4]') ORDER BY name
    """).fetchall()


@cache
def _expected_schema():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
        return _schema(db)


def open_catalogue(client, *, validate=True):
    """Return a consistent read snapshot (caller closes it), or None on a cache miss."""
    if client is None:
        return None
    db = None
    try:
        if isinstance(getattr(client, "memory_catalogue", None), bytes):
            db = sqlite3.connect(":memory:")
            db.deserialize(client.memory_catalogue)
        else:
            path = catalogue_path().absolute()
            # SQLite needs write access to roll back a hot journal after a crash.
            mode = "rw" if path.with_suffix(".sqlite3-journal").exists() else "ro"
            db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if _schema(db) != _expected_schema():
            raise ValueError
        state = db.execute("SELECT last_success, platforms, games FROM sync_state WHERE complete=1").fetchone()
        # Startup and sync validate the whole snapshot; don't scan it again for every page.
        if not state:
            raise ValueError
        if validate or state[0] != client.catalogue_revision:
            if (db.execute("PRAGMA quick_check").fetchone() != ("ok",)
                    or db.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError
            counts = db.execute("""SELECT (SELECT count(*) FROM platform WHERE state!='absent'),
                                          count(*) FROM current_game""").fetchone()
            if counts != state[1:]:
                raise ValueError
        client.catalogue_revision = state[0]
        return db
    except (sqlite3.Error, OSError, ValueError):
        if db is not None:
            db.close()
        client.catalogue_revision = None
        return None


def catalogue_availability(client, rom_id, platform_id=None):
    return cached_detail(client, rom_id, platform_id)[0]


def cached_detail(client, rom_id, platform_id=None):
    """Read availability and display fields together. Never return a file manifest."""
    db = open_catalogue(client, validate=False)
    if db is None:
        return None, {}
    with closing(db):
        try:
            db.row_factory = sqlite3.Row
            row = db.execute("""
                SELECT p.state, g.id, g.platform_id, g.name, g.fs_name, g.fs_size_bytes,
                       g.path_cover_small, g.first_release_date, g.average_rating, g.player_count,
                       g.hltb_main_story, g.status, g.backlogged, g.now_playing, g.screenshots, d.summary
                FROM platform p LEFT JOIN game g ON g.id=?
                LEFT JOIN description d ON d.game_id=g.id
                WHERE p.id=coalesce(g.platform_id, ?)
            """, (rom_id, platform_id)).fetchone()
            if row and row["state"] == "hidden":
                return None, {}
            if not row or row["state"] != "current" or row["id"] is None:
                return False, {}
            game = dict(row)
            del game["state"]
            game["metadatum"] = {key: game.pop(key) for key in ("first_release_date", "average_rating", "player_count")}
            game["rom_user"] = {key: game.pop(key) for key in ("status", "backlogged", "now_playing")}
            game["hltb_metadata"] = {"main_story": game.pop("hltb_main_story")}
            game["merged_screenshots"] = json.loads(game.pop("screenshots") or "[]")
            for field, value in db.execute("SELECT field,value FROM game_facet WHERE game_id=?", (rom_id,)):
                target = game["metadatum"] if field == "genres" else game
                target.setdefault(field, []).append(value)
            return True, game
        except (sqlite3.Error, ValueError):
            return None, {}


def _browsing_platforms(db, platforms):
    # RomM's platform totals may include games this account cannot list.
    counts = dict(db.execute("SELECT platform_id, count(*) FROM current_game GROUP BY platform_id"))
    return [dict(platform, catalogue_count=counts.get(platform["id"], 0)) for platform in platforms]


def cached_platforms(client):
    """Read reported platforms and current listing counts; [] is a valid snapshot."""
    db = open_catalogue(client)
    if db is None:
        return None
    with closing(db):
        platforms = [dict(id=ident, title=name, fs_slug=fs_slug, icon_slugs=(slug, fs_slug),
                          family_name=family, family_slug=family_slug, category=category,
                          generation=generation, count=count)
                     for ident, name, slug, fs_slug, family, family_slug, category, generation, count
                     in db.execute("""SELECT id,name,slug,fs_slug,family_name,family_slug,
                                          category,generation,rom_count FROM platform WHERE state!='absent' ORDER BY id""")]
        return _browsing_platforms(db, platforms)


@dataclass(frozen=True)
class DiscoveryListing:
    platforms: list[dict]
    games: dict[int, list[dict] | None]
    absent: list[tuple[str, str]]


def discovery_listing(client):
    """Pin one generation for the whole scan, including empty platforms."""
    db = open_catalogue(client)
    if db is None:
        return None
    with closing(db):
        # None means the scan needs its own listing, not a confirmed empty platform.
        platforms = []
        listings = {}
        for ident, slug, canonical, state in db.execute("SELECT id,fs_slug,slug,state FROM platform WHERE state!='absent'"):
            platforms.append({"id": ident, "fs_slug": slug, "slug": canonical})
            listings[ident] = None if state == "hidden" else []
        absent = db.execute("""SELECT name,fs_slug FROM platform
                               WHERE state='absent' AND fs_slug IS NOT NULL ORDER BY id""").fetchall()
        for platform, ident, name in db.execute("SELECT platform_id,id,fs_name FROM current_game"):
            listings[platform].append({"id": ident, "fs_name": name})
        return DiscoveryListing(platforms, listings, absent)


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()


class _ListingChanged(ValueError):
    pass


def _pages(client, platforms, providers, cancel):
    offset = 0
    limit = MAX_GAMES_PER_REQUEST
    ids = None
    while True:
        _check(cancel)
        indexed = offset == 0 or offset + limit >= len(ids)
        try:
            page = client.games(platforms, offset, limit=limit, with_ids=indexed,
                                with_provider_metadata=providers)
        except ResponseTooLarge as exc:
            if limit == 1:
                raise ResponseTooLarge(f"Single ROM at offset {offset} exceeds 16 MiB with its listing data") from exc
            limit //= 2
            continue
        if indexed:
            index = page.get("rom_id_index")
            if (not isinstance(index, list) or page.get("total") != len(index)
                    or any(type(i) is not int for i in index)
                    or any(a >= b for a, b in pairwise(index))
                    or (ids is not None and ids != index)):
                raise _ListingChanged("RomM returned an incomplete or changing ID index")
            ids = index
        rows = page.get("items")
        if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                or [row.get("id") for row in rows] != ids[offset:offset + limit]
                or any((row.get("rom_user") or {}).get("hidden") for row in rows)):
            raise _ListingChanged("RomM visible games changed during sync")
        yield rows, len(ids)
        offset += len(rows)
        if offset == len(ids):
            return


def _stage_platforms(db, platforms, current, warm):
    # A hidden platform's metadata can change while its cached icon still
    # belongs to the last listing we refreshed.
    icons = {}
    db.executescript(SCHEMA)
    if warm:
        db.executescript("""
            INSERT INTO platform SELECT * FROM live.platform;
            UPDATE platform SET state='absent';
            CREATE TEMP TABLE seen(id INTEGER PRIMARY KEY);
            CREATE TEMP TABLE duration(id INTEGER PRIMARY KEY, seconds INTEGER);
            CREATE TEMP TABLE changed_description AS SELECT * FROM main.description WHERE 0;
        """)
        icons = {i: (slug, fs) for i, slug, fs in db.execute("SELECT id,icon_slug,icon_fs_slug FROM platform")}
    for p in platforms:
        ident = p["id"]
        if type(ident) is not int or not isinstance(p["title"], str):
            raise ValueError("Invalid RomM platform")
        icon = p["icon_slugs"] if ident in current else icons.get(ident, (None, None))
        db.execute("INSERT OR REPLACE INTO platform VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            ident, p["title"], *p["icon_slugs"], p["family_name"], p["family_slug"],
            p["category"], p["generation"], p["count"], *icon, "current" if ident in current else "hidden"))
    if warm:
        for table in ("extra_choice", "file_check"):
            db.execute(f"""INSERT INTO main.{table} SELECT * FROM live.{table}
                           WHERE platform_id IN (SELECT id FROM main.platform WHERE state!='current')""")
    db.commit()


def _stage_listings(client, db, current, reported_count, previous, providers, cancel, progress):
    if not current:
        return {}  # An empty platform_ids parameter would request the entire library.
    visible = sorted(current)
    scoped = [visible[start:start + 100] for start in range(0, len(visible), 100)]
    # RomM 5.5.2 can include hidden games on the unfiltered fast path.
    # On drift, roll back the attempt and require complete platform-scoped pages.
    for attempt in range(3):
        present = {}
        scopes = [None] if not attempt and len(current) == reported_count else scoped
        try:
            with db:
                for scope in scopes:
                    allowed = current if scope is None else set(scope)
                    processed = 0
                    for page, total in _pages(client, scope, providers, cancel):
                        for row in page:
                            _check(cancel)
                            if row.get("platform_id") not in allowed:
                                raise _ListingChanged("Unexpected platform in RomM listing")
                            fields = present.setdefault(row["platform_id"], set())
                            _stage_game(db, row, previous, providers, fields)
                        if previous is not None:
                            db.executemany("INSERT INTO seen VALUES (?)", ((row["id"],) for row in page))
                        processed += len(page)
                        if progress:
                            progress(processed, total)
            return present
        except _ListingChanged:
            if attempt == 2:
                raise


def _duration(row):
    provider = row.get("hltb_metadata") or {}
    if not isinstance(provider, dict):
        raise ValueError("Invalid RomM HLTB metadata")
    seconds = provider.get("main_story")
    return seconds if type(seconds) is int and seconds > 0 else None


@dataclass(frozen=True, slots=True)
class _PreviousGame:
    current: bool
    seconds: int | None
    pending: bool
    listing_hash: bytes
    content_hash: bytes | None


def _facets(row, meta, fields):
    ident = row["id"]
    facets = []
    for field in CHOICE_FIELDS:
        source = row if field in ("regions", "languages") else meta
        values = source.get(field) or []
        if not values and field in ("developers", "publishers"):
            values = row.get(field) or []
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"Invalid RomM {field}")
        for value in sorted(set(values)):
            if value.strip():
                facets.append((ident, field, value))
                if fields is not None:
                    fields.add(field)
    return facets


def _stage_game(db, row, previous, providers=True, fields=None):
    ident = row["id"]
    name = safe_path(row["fs_name"])
    if "/" in name or type(ident) is not int or type(row["platform_id"]) is not int:
        raise ValueError("Invalid RomM listing entry")
    meta = row.get("metadatum") or {}
    user = row.get("rom_user") or {}
    if not isinstance(meta, dict) or not isinstance(user, dict):
        raise ValueError("Invalid RomM metadata or account state")
    regions = row.get("regions") or []
    old = previous.get(ident) if previous is not None else None
    if providers:
        seconds, pending = _duration(row), False
    elif old:
        seconds, pending = old.seconds, old.pending or not old.current
    else:
        seconds, pending = None, True
    title = row.get("name_sort_key") or row.get("name") or name
    aliases = row.get("alternative_names") or []
    if not isinstance(aliases, list) or any(not isinstance(v, str) for v in aliases):
        raise ValueError("Invalid RomM alternative_names")
    search = "\n".join([row.get("name") or "", name, *aliases]).casefold()
    summary = row.get("summary")
    shots = row.get("merged_screenshots")
    if summary is not None and not isinstance(summary, str):
        raise ValueError("Invalid RomM summary")
    if shots is not None and (not isinstance(shots, list) or any(not isinstance(path, str) for path in shots)):
        raise ValueError("Invalid RomM screenshots")
    screenshots = json.dumps(shots, ensure_ascii=False) if shots else None
    content_hash = sha256(summary.encode()).digest() if summary is not None else None
    players = meta.get("player_count")
    if players is not None and not isinstance(players, str):
        raise ValueError("Invalid RomM player count")
    facets = _facets(row, meta, fields)
    values = (ident, row["platform_id"], row.get("name"), name, row.get("fs_size_bytes"),
              row.get("path_cover_small"), row.get("created_at"), regions[0] if regions else None,
              meta.get("first_release_date"), meta.get("average_rating"), user.get("status"),
              bool(user.get("backlogged")), bool(user.get("now_playing")), title.casefold(),
              search, listing_signal(row), screenshots, players)
    # Provider lookups can update duration independently of the listing.
    listing_hash = sha256(json.dumps((values, facets)).encode()).digest()
    if (not old or old.listing_hash != listing_hash or old.seconds != seconds
            or old.pending != pending):
        db.execute("INSERT INTO game VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*values, *player_bounds(players), listing_hash, seconds, pending))
        db.executemany("INSERT INTO game_facet VALUES (?,?,?)", facets)
    if content_hash != (old.content_hash if old else None):
        # A null delta clears a previous description; an explicit "" is data.
        table = "description" if previous is None else "changed_description"
        db.execute(f"INSERT INTO {table} VALUES (?,?,?)", (ident, content_hash, summary))


def _fill_choices(client, db, cancel, warnings, platforms):
    # Aggregate choices are not evidence that any particular game has that facet.
    for platform, present in platforms.items():
        _check(cancel)
        missing = CHOICE_FIELDS.keys() - present
        if not missing:
            continue
        try:
            choices = parse_filter_choices(client.game_filter_choices(platform))
        except (OSError, ValueError, TypeError, KeyError):
            warnings.append(f"Could not complete filter choices for platform {platform}")
            continue
        db.executemany("INSERT INTO extra_choice VALUES (?,?,?)",
                       ((platform, field, value) for field in missing for value in choices[field]))


def _batches(client, ids, cancel, warnings, **options):
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        _check(cancel)
        try:
            yield from client.games_by_ids(batch, **options)
        except (ResponseTooLarge, RommHttpError) as exc:
            if isinstance(exc, RommHttpError) and exc.status not in (413, 414, 431):
                continue
            if len(batch) == 1:
                warnings.append(f"ROM {batch[0]} exceeds the metadata request limit")
                continue
            middle = len(batch) // 2
            for part in (batch[:middle], batch[middle:]):
                yield from _batches(client, part, cancel, warnings, **options)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue


def cached_changes(client, inventory, settings_file):
    db = open_catalogue(client, validate=False)
    if db is None:
        return []
    with closing(db):
        return pending_changes(db, inventory, settings_file)


def hide_platforms(client, hidden):
    """Invalidate listings durably. Only a complete sync can promote them again."""
    if not hidden or client is None:
        return
    with cache_publication:
        check_cache(client, RommClient.current_epoch)
        snapshot = open_catalogue(client, validate=False)
        if snapshot is None:
            return
        with closing(snapshot):
            current = {i for i, in snapshot.execute("SELECT id FROM platform WHERE state='current'")}
        if not current.intersection(hidden):
            return
        memory = client.memory_catalogue
        path = ":memory:" if memory else catalogue_path().absolute().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(path, uri=True)) as db:
            if memory:
                db.deserialize(memory)
            with db:
                db.executemany("UPDATE platform SET state='hidden' WHERE id=? AND state='current'",
                               [(i,) for i in hidden])
                db.execute("UPDATE sync_state SET games=(SELECT count(*) FROM current_game)")
            if memory:
                client.memory_catalogue = db.serialize()
        client.visibility_revision = object()


def acknowledge_changes(client, changes):
    """Dismiss only the exact comparisons that were shown."""
    with cache_publication:
        check_cache(client, RommClient.current_epoch)
        memory = client.memory_catalogue
        path = ":memory:" if memory else catalogue_path().absolute().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(path, uri=True)) as db:
            if memory:
                db.deserialize(memory)
            with db:
                db.executemany("""UPDATE file_check SET acknowledged=change
                                  WHERE game_id=? AND local=? AND change=?""",
                               [(c.rom_id, c.local, c.change) for c in changes])
            if memory and client.memory_catalogue is memory:
                client.memory_catalogue = db.serialize()


def _save_snapshot(db, path, cancel, *, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.close()
        with closing(sqlite3.connect(temp.name)) as target:
            db.backup(target, name=name)
        _check(cancel)
        os.replace(temp.name, path)


def _publish(db, revision, cancel):
    # Only the complete ID set authorizes deletions. Replacing a game cascades
    # to facets, but the deferred description reference survives replacement.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT last_success FROM live.sync_state").fetchone() != (revision,):
            raise _ListingChanged("Catalogue changed during sync")
        db.execute("PRAGMA defer_foreign_keys=ON")
        # A user may have dismissed a notice while the listings were in flight.
        dismissed = {i for i, in db.execute("""
            UPDATE main.file_check AS staged SET acknowledged=old.acknowledged
            FROM live.file_check AS old WHERE staged.game_id=old.game_id
            AND staged.local=old.local AND staged.change=old.acknowledged
            AND staged.acknowledged IS NOT old.acknowledged RETURNING game_id
        """)}
        for table, keys in (("platform", "id"), ("extra_choice", "platform_id,field,value"),
                            ("file_check", "game_id"), ("sync_state", "complete")):
            _check(cancel)
            db.execute(f"""DELETE FROM live.{table} WHERE ({keys}) IN (
                SELECT {keys} FROM live.{table} EXCEPT SELECT {keys} FROM main.{table})""")
            db.execute(f"""INSERT OR REPLACE INTO live.{table}
                SELECT * FROM main.{table} EXCEPT SELECT * FROM live.{table}""")
        _check(cancel)
        db.execute("""CREATE TEMP TABLE departed AS SELECT id FROM live.game
                      WHERE platform_id IN (SELECT id FROM main.platform WHERE state='current')
                      AND id NOT IN seen""")
        db.execute("""DELETE FROM live.description WHERE game_id IN departed
                      OR game_id IN (SELECT game_id FROM changed_description WHERE summary IS NULL)""")
        db.execute("DELETE FROM live.game WHERE id IN departed")
        _check(cancel)
        db.execute("INSERT OR REPLACE INTO live.game SELECT * FROM main.game")
        db.execute("INSERT INTO live.game_facet SELECT * FROM main.game_facet")
        db.execute("""UPDATE live.game SET hltb_main_story=duration.seconds, hltb_pending=0
                      FROM duration WHERE game.id=duration.id""")
        db.execute("""INSERT OR REPLACE INTO live.description
                      SELECT * FROM changed_description WHERE summary IS NOT NULL""")
        _check(cancel)
    return dismissed


def current_cover_paths(client, ids):
    """Only the published catalogue can authorize a history row's download."""
    db = open_catalogue(copy(client), validate=False)
    if db is None:
        return {}
    with closing(db):
        return {ident: path for ident in ids
                for path, in db.execute("SELECT path_cover_small FROM current_game WHERE id=?", (ident,))}


def refresh_covers(client, *, download_all_covers, cancel, progress=None):
    db = open_catalogue(client, validate=False)
    if db is None:
        raise ValueError("Refresh Metadata before refreshing covers")
    with closing(db):
        return sync_artwork(client, db, manual=True, cancel=cancel, progress=progress,
                            download_all_covers=download_all_covers, covers_only=True)


def sync_catalogue(client, *, manual=False, cancel=None, platforms=None, hidden_platforms=frozenset(),
                   progress=None, artwork_progress=None, published=None, inventory=None,
                   settings_file=None, changed=None, download_all_covers=True):
    """Publish metadata before starting optional artwork transfers."""
    _check(cancel)
    epoch = RommClient.current_epoch
    check_cache(client, epoch)
    maintain_storage(client, epoch)
    if platforms is None:
        with background_requests(cancel):
            platforms = client.platforms()
    previous = open_catalogue(client)
    warm = previous is not None
    previous_checks = {}
    listings = None
    current = {p["id"] for p in platforms} - hidden_platforms
    warnings = []
    with background_requests(cancel), closing(sqlite3.connect(":memory:")) as db:
        memory = client.memory_catalogue
        if warm:
            with closing(previous):
                revision = previous.execute("SELECT last_success FROM sync_state").fetchone()[0]
                previous_checks = {i: values for i, *values in previous.execute(
                    """SELECT game_id,local,CASE WHEN state='current' THEN checked END,change,acknowledged
                       FROM file_check JOIN platform ON id=platform_id""")}
                listings = {i: _PreviousGame(*values) for i, *values in previous.execute("""
                    SELECT g.id,state='current',hltb_main_story,hltb_pending,listing_hash,content_hash
                    FROM game g JOIN platform p ON p.id=g.platform_id
                    LEFT JOIN description ON game_id=g.id""")}
            with cache_publication:
                check_cache(client, epoch)
                db.execute("ATTACH DATABASE ? AS live", (":memory:" if memory else str(catalogue_path()),))
            if memory:
                db.deserialize(memory, name="live")
        _check(cancel)
        db.execute("PRAGMA foreign_keys=ON")
        _stage_platforms(db, platforms, current, warm)
        present = _stage_listings(client, db, current, len(platforms), listings, manual or not warm, cancel, progress)
        del listings
        _fill_choices(client, db, cancel, warnings, present)
        if warm:
            # Pending retries and file comparisons must include unchanged visible games.
            db.execute("""CREATE TEMP VIEW current_game AS SELECT * FROM main.game UNION ALL
                          SELECT * FROM live.game WHERE id IN seen AND id NOT IN (SELECT id FROM main.game)""")
        pending = [i for i, in db.execute("SELECT id FROM current_game WHERE hltb_pending ORDER BY id")]
        db.commit()

        def batches(ids, **options):
            return _batches(client, ids, cancel, warnings, **options)

        for row in batches(pending, with_provider_metadata=True):
            try:
                seconds = _duration(row)
            except ValueError:
                continue
            db.execute("INSERT OR REPLACE INTO duration VALUES (?,?)", (row["id"], seconds))
        remaining = len(pending)
        if pending:
            remaining -= db.execute("SELECT count(*) FROM duration").fetchone()[0]
        notices = []
        if current and inventory is not None:
            try:
                notices = check_files(db, inventory, settings_file, previous_checks, batches, warnings)
            except (OSError, ValueError, sqlite3.Error) as exc:
                warnings.append(f"Could not compare installed games: {exc}")
        _check(cancel)
        count = db.execute("SELECT count(*) FROM seen" if warm else "SELECT count(*) FROM game").fetchone()[0]
        if not warm:
            # Without statistics SQLite favors the platform index even for all-platform player filters.
            db.execute("ANALYZE game")
        stamp = time()
        db.execute("INSERT INTO sync_state VALUES (1,?,?,?)", (stamp, len(platforms), count))
        db.commit()
        with cache_publication:
            check_cache(client, epoch)
            _check(cancel)
            if warm:
                if memory is not client.memory_catalogue:
                    raise _ListingChanged("In-memory catalogue changed during sync")
                dismissed = _publish(db, revision, cancel)
                notices = [notice for notice in notices if notice.rom_id not in dismissed]
            name = "live" if warm else "main"
            try:
                if not warm or memory:
                    _save_snapshot(db, catalogue_path(), cancel, name=name)
                client.memory_catalogue = None
            except (OSError, sqlite3.Error):
                client.memory_catalogue = db.serialize(name=name)
                warnings.append("Could not save the catalogue; using memory for this session. "
                                "Check cache permissions and free disk space.")
            client.catalogue_revision = stamp
        if warm:
            # Switch downstream counts and artwork pruning to the complete snapshot.
            db.execute("DROP VIEW temp.current_game")
            db.execute("CREATE TEMP VIEW current_game AS SELECT * FROM live.current_game")
            db.execute("CREATE TEMP VIEW game AS SELECT * FROM live.game")
        if manual:
            client.missing_covers.clear()
            client.invalid_images.clear()
        if published:
            published(_browsing_platforms(db, platforms))
        if notices and changed:
            changed(notices)
        try:
            prune_artwork(client, db, cancel)
        except (OSError, ValueError):
            warnings.append("Could not clean up the artwork cache")
        failures = sync_artwork(client, db, manual=manual, cancel=cancel, progress=artwork_progress,
                                download_all_covers=download_all_covers)
        if client.low_space:
            warnings.append(LOW_SPACE)
        if failures:
            warnings.append(f"Could not sync {failures} artwork files. Check free space and retry the refresh.")
        return SyncResult(stamp, count, remaining, tuple(warnings))
