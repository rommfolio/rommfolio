"""Queries and result batches for browsing RomM games, independent of GTK."""
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from copy import copy
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from types import MappingProxyType

from ..library.inventory import InstalledGame
from .catalogue import SCHEMA, open_catalogue
from .client import DEFAULT_BATCH_SIZE
from .filters import CHOICE_FIELDS, parse_filter_choices
from .letters import LetterIndex, browsing_revision

GROUPED_TITLE = "grouped_title"
SORT_COLUMNS = {
    "name": "title_key", GROUPED_TITLE: "title_key", "regions": "primary_region",
    "platform_name": "platform_rank(platform_id)",
    "fs_size_bytes": "fs_size_bytes", "created_at": "created_at",
    "first_release_date": "first_release_date", "average_rating": "average_rating",
    "hltb_main_story": "hltb_main_story",
}


class GameRefresh(Enum):
    BADGES = auto()
    INVENTORY = auto()
    CATALOGUE = auto()
    REPLACE = auto()


@dataclass(frozen=True)
class GameQuery:
    platform_id: int | None
    sort: str = "name"
    descending: bool = False
    search: str = ""
    filters: Mapping[str, str | int] = field(default_factory=dict)
    letter: str | None = None
    installed_ids: frozenset[int] | None = None
    installations: tuple[InstalledGame, ...] | None = None
    local_games: tuple[InstalledGame, ...] = ()
    installed_scope: bool = False

    def __post_init__(self):
        if self.installations is not None:
            object.__setattr__(self, "installed_ids", frozenset(game.rom_id for game in self.installations))
        # A request can outlive edits to the controls that created it.
        filters = dict(self.filters)
        if filters.get("statuses") == "hidden":
            del filters["statuses"]
        object.__setattr__(self, "filters", MappingProxyType(filters))

    @property
    def listing_key(self):
        """User choices, independent of inventory contents and the visible title initial."""
        installed = self.installed_scope or self.installations is not None or bool(self.filters.get("installed_only"))
        return (self.platform_id, installed, self.filters, self.search,
                self.sort, self.descending, self.letter if self.sort == GROUPED_TITLE else None)

    def with_inventory(self, inventory):
        """Bind membership once per listing, not once per page."""
        if self.installed_scope or self.filters.get("installed_only"):
            # A current RomM row can move an installation to a different platform.
            return replace(self, installations=inventory.installed_games(), local_games=())
        return replace(self, local_games=inventory.installed_games(self.platform_id))

    def statuses(self, inventory, ids):
        if self.installed_ids is not None:
            return {rom_id: "installed" for rom_id in ids if rom_id in self.installed_ids}
        return inventory.statuses(ids)


@dataclass(frozen=True)
class GameBatch:
    items: list[dict]
    total: int
    offset: int = 0
    excluded: int = 0
    group_start: int = 0
    matching: int | None = None


def _snapshot(client, query=None):
    db = open_catalogue(client, validate=False)
    if db is None and query is not None and query.installations is not None:
        # An empty schema supports the same joins and filters, but cannot prove absence.
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA)
    if db is None:
        raise ValueError("No complete server catalogue is available.")
    return closing(db)


def _platform_choices(db, query):
    # Use the same platform as the results, including games moved by RomM.
    games = query.installations or query.local_games
    platforms = set()
    if games:
        source, ids = _installed_source(db, games)
        platforms.update(ident for ident, in db.execute(f"SELECT DISTINCT platform_id FROM {source}", (ids,))
                         if ident is not None)
    if not query.installed_scope:
        platforms = {ident for ident, present in db.execute("""
            SELECT id, state='current' AND EXISTS (SELECT 1 FROM game WHERE platform_id=p.id)
            FROM platform p WHERE state!='absent'
        """) if present or ident in platforms}
    return platforms


def filter_choices(client, platform_id, *, query=None):
    where = "" if platform_id is None else " WHERE platform_id=?"
    params = () if platform_id is None else (platform_id,)
    choices = {field: [] for field in CHOICE_FIELDS}
    with _snapshot(client, query) as db:
        # Use the covering facet index alone if no rows need to be hidden.
        join = ""
        if platform_id is not None or db.execute("""
            SELECT 1 FROM platform p WHERE state!='current'
            AND EXISTS (SELECT 1 FROM game WHERE platform_id=p.id)
        """).fetchone():
            join = "JOIN current_game ON current_game.id=game_id"
        for key, value in db.execute(f"SELECT DISTINCT field,value FROM game_facet {join} {where}", params):
            choices[key].append(value)
        for key, value in db.execute(f"""
            SELECT field,value FROM extra_choice JOIN platform ON id=platform_id AND state='current' {where}
        """, params):
            choices[key].append(value)
        choices = parse_filter_choices(choices)
        if platform_id is None and query is not None:
            choices["platform_id"] = _platform_choices(db, query)
    return choices


def search_groups(text):
    """Each nonempty pipe-separated alternative requires all its words."""
    return [words for part in text.casefold().split("|") if (words := part.split())]


def _conditions(query):
    clauses, params = [], []
    if query.platform_id is not None:
        clauses.append("platform_id=?")
        params.append(query.platform_id)
    if query.filters.get("installed_only") and not query.installed_scope:
        # Filtering All Games must not add platforms absent from that destination.
        clauses.append("(NOT EXISTS (SELECT 1 FROM sync_state) OR platform_id IN "
                       "(SELECT id FROM platform WHERE state!='absent'))")
    if query.installed_ids is not None and query.installations is None:
        # One parameter even for libraries larger than SQLite's variable limit.
        clauses.append("id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(list(query.installed_ids)))
    for key, value in query.filters.items():
        if key == "platform_id":
            clauses.append("platform_id=?")
            params.append(value)
        elif key in CHOICE_FIELDS:
            clauses.append("id IN (SELECT game_id FROM current_facet WHERE field=? AND value=?)")
            params.extend((key, value))
        elif key == "players":
            clauses.append("min_players <= ? AND max_players >= ?")
            params.extend((value, value))
        elif key == "statuses":
            if value in ("backlogged", "now_playing"):
                clauses.append(f"{value}=1")
            else:
                clauses.append("status=?")
                params.append(value)
        elif key in ("hltb_main_story_min", "hltb_main_story_max"):
            clauses.append("hltb_main_story>=?" if key.endswith("_min") else "hltb_main_story<=?")
            params.append(value)
    alternatives = []
    for words in search_groups(query.search):
        alternatives.append(" AND ".join("instr(search_text, ?)" for _ in words))
        params.extend(words)
    if alternatives:
        clauses.append("(" + " OR ".join(alternatives) + ")")
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def _installed_source(db, games, *, local_only=False):
    # Pass only IDs through JSON. SQLite requests local fields by array index
    # only when needed for a filter, sort or displayed row.
    db.create_function("local_title", 1, lambda i: games[i].title)
    db.create_function("local_platform", 1, lambda i: games[i].platform_id)
    db.create_function("local_files", 1, lambda i: games[i].filenames)
    db.create_function("local_cover", 1, lambda i: games[i].cover)
    db.create_function("local_size", 1, lambda i: games[i].size)
    db.create_function("local_key", 1, lambda i: games[i].title.casefold())
    db.create_function("local_search", 1, lambda i: f"{games[i].title}\n{games[i].filenames}".casefold())
    ids = json.dumps([game.rom_id for game in games])
    if local_only:
        # Already checked membership and visibility for this revision. No
        # catalogue fields can contribute to the local side of the merge.
        return """(
            SELECT key AS position, value AS id, local_platform(key) AS platform_id,
                   local_size(key) AS fs_size_bytes, local_key(key) AS title_key,
                   local_search(key) AS search_text, NULL AS created_at, NULL AS primary_region,
                   NULL AS first_release_date, NULL AS average_rating, NULL AS hltb_main_story,
                   NULL AS min_players, NULL AS max_players,
                   NULL AS status, NULL AS backlogged, NULL AS now_playing
            FROM json_each(?)
        )""", ids
    return """(
        SELECT j.key AS position, j.value AS id, coalesce(g.platform_id, local_platform(j.key)) AS platform_id,
               coalesce(g.name, local_title(j.key)) AS name, coalesce(g.fs_name, local_files(j.key)) AS fs_name,
               coalesce(g.path_cover_small, local_cover(j.key)) AS path_cover_small,
               local_size(j.key) AS fs_size_bytes, coalesce(g.title_key, local_key(j.key)) AS title_key,
               local_search(j.key) || char(10) || coalesce(g.search_text, '') AS search_text,
               g.created_at, g.primary_region, g.first_release_date, g.average_rating,
               g.hltb_main_story, g.min_players, g.max_players, g.status, g.backlogged, g.now_playing,
               CASE WHEN coalesce(p.state, '') != 'hidden' AND EXISTS (SELECT 1 FROM sync_state)
                    THEN g.id IS NOT NULL END AS available
        FROM json_each(?) j LEFT JOIN current_game g ON g.id=j.value
        LEFT JOIN platform p ON p.id=coalesce(g.platform_id, local_platform(j.key))
    )""", ids


def _all_source(db, games):
    local, ids = _installed_source(db, games, local_only=True)
    return f"""(
        SELECT NULL AS position, id, platform_id, fs_size_bytes, title_key, search_text,
               created_at, primary_region, first_release_date, average_rating, hltb_main_story,
               min_players, max_players, status, backlogged, now_playing FROM current_game
        UNION ALL
        SELECT * FROM {local}
    )""", ids


def _unfiltered_count(db, query, local):
    # Keep the destination and search, but remove optional Installed membership.
    source = "current_game"
    where, params = _conditions(GameQuery(query.platform_id, search=query.search))
    if query.installed_scope and query.installations is not None:
        source, ids = _installed_source(db, query.installations)
        params.insert(0, ids)
    elif local:
        source, ids = _all_source(db, local)
        params.insert(0, ids)
    return db.execute(f"SELECT count(*) FROM {source} AS game {where}", params).fetchone()[0]


def _items(db, source, ids):
    # Remote IDs have already passed visibility checks in this snapshot.
    # Installed rows can overlap hidden games and must use current facets.
    remote = source == "game"
    facets = "game_facet" if remote else "current_facet"
    where = "WHERE id IN (SELECT value FROM json_each(?))" if remote else "ORDER BY position"
    rows = db.execute(f"""
        SELECT id, platform_id, name, fs_name, path_cover_small, fs_size_bytes, created_at,
               first_release_date, average_rating, hltb_main_story,
               (SELECT json_group_array(value) FROM {facets}
                WHERE game_id=game.id AND field='regions') AS regions
               {"" if remote else ", available"}
        FROM {source} AS game {where}
    """, (ids,))
    for row in rows:
        game = dict(row)
        if game.get("available") is not None:
            game["available"] = bool(game["available"])
        game["regions"] = json.loads(game["regions"])
        yield game


def _catalogue_page(db, query, local, column, order, offset, limit):
    """Merge narrow ordered streams; fetch metadata only for the winning IDs."""
    where, params = _conditions(query)
    keys = "platform_id, title_key" if query.sort == "platform_name" else column
    # The platform IN view is good for grouped counts, but drives a temporary
    # global sort. Walk the sort index and check visibility instead.
    sql = f"""
        SELECT id, NULL AS position, {keys} FROM game {where}
        {"AND" if where else "WHERE"} EXISTS (
            SELECT 1 FROM platform p WHERE p.id=game.platform_id AND p.state='current')
    """
    if local:
        source, ids = _installed_source(db, local, local_only=True)
        sql += f" UNION ALL SELECT id, position, {keys} FROM {source} AS game {where}"
        params = [*params, ids, *params]
    rows = db.execute(f"""
        SELECT id, position FROM ({sql}) ORDER BY {order} LIMIT ? OFFSET ?
    """, (*params, limit, offset)).fetchall()
    remote_ids = [ident for ident, pos in rows if pos is None]
    page = [local[pos] for _, pos in rows if pos is not None]
    items = {}
    if remote_ids:
        for item in _items(db, "game", json.dumps(remote_ids)):
            items[item["id"]] = item
    if page:
        for item in _items(db, *_installed_source(db, page)):
            items[item["id"]] = item
    return [items[row[0]] for row in rows]


@dataclass(frozen=True)
class _PageRange:
    """A logical listing backed by one or more spans in SQLite sort order."""

    spans: tuple[tuple[int, int], ...]
    total: int
    offset: int
    letter: str | None

    def page_offset(self, limit, rank=None, position=0):
        """Keep the selected ROM at its old position if still in this listing."""
        if rank is not None:
            preceding = 0
            for start, count in self.spans:
                if start <= rank < start + count:
                    return max(0, preceding + rank - start - position)
                preceding += count
        if self.offset >= self.total:
            return max(0, self.total - limit)
        return self.offset

    def slices(self, offset, limit):
        """Translate a logical page into absolute (start, count) pairs."""
        for start, count in self.spans:
            if offset >= count:
                offset -= count
                continue
            size = min(count - offset, limit)
            yield start + offset, size
            limit -= size
            if not limit:
                break
            offset = 0


def _page_range(query, index, total, offset):
    letter = None
    if query.sort == GROUPED_TITLE and index.letters:
        # Normalized initials (e.g. A and À) can occupy disjoint sorted ranges.
        letter = query.letter if query.letter in index.ranges else index.letters[0]
        spans = index.ranges[letter]
        total = sum(count for _, count in spans)
        if letter != query.letter:
            offset = 0
    else:
        spans = ((0, total),)
    return _PageRange(spans, total, offset, letter)


class GameBrowser:
    """Browse one active query, sharing counts and ordering across absolute reads."""

    def __init__(self, client):
        self.client = client
        self.query: GameQuery | None = None
        self.letter_index = LetterIndex()
        self.revision = None
        self._local_cache = None
        self._counts = None
        self._installed_order = None

    @property
    def search(self):
        return self.query.search if self.query else ""

    @property
    def preferences(self):
        return (self.query.sort, self.query.descending) if self.query else ("name", False)

    @property
    def letter(self):
        return self.query.letter if self.query else None

    def replaces_query(self, current: GameQuery) -> bool:
        return self.query is None or self.query.listing_key != current.listing_key

    def refresh_action(self, current: GameQuery | None) -> GameRefresh:
        """Compare a freshly bound query with the page on screen."""
        if current is None:
            return GameRefresh.BADGES
        if self.replaces_query(current):
            return GameRefresh.REPLACE
        previous = self.query
        # A membership change must prune removed rows even if a catalogue also arrived.
        if (previous.installed_ids != current.installed_ids
                or previous.installations != current.installations or previous.local_games != current.local_games):
            return GameRefresh.INVENTORY
        if self.revision != browsing_revision(self.client):
            return GameRefresh.CATALOGUE
        return GameRefresh.BADGES

    def invalidate_local_library(self):
        if self.query is not None and (self.query.installed_ids is not None or self.query.local_games):
            # This page and its letter offsets depend on the old folder's IDs.
            self.query = None
            self._installed_order = None
            self._counts = self._local_cache = None
            self.letter_index = LetterIndex()

    def _local_only(self, db, games):
        if not games:
            return ()
        key = browsing_revision(self.client), games
        if self._local_cache is None or self._local_cache[0] != key:
            if not db.execute("SELECT 1 FROM sync_state").fetchone():
                return games
            positions = db.execute("""
                SELECT j.key FROM json_each(?) j
                WHERE NOT EXISTS (SELECT 1 FROM current_game WHERE id=j.value)
            """, (json.dumps([game.rom_id for game in games]),))
            platforms = {i for i, in db.execute("SELECT id FROM platform WHERE state!='absent'")}
            self._local_cache = key, tuple(games[i] for i, in positions if games[i].platform_id in platforms)
        return self._local_cache[1]

    def _order_installations(self, db, query, where, params, order, by_title):
        # Share only immutable results across worker copies. Letter and offset
        # select a slice of the same order; a new catalogue or inventory invalidates it.
        key = (browsing_revision(self.client), query.platform_id,
               query.sort, query.descending, query.filters, query.search, query.installations)
        if self._installed_order is not None and self._installed_order[0] == key:
            return self._installed_order[1]

        source, ids = _installed_source(db, query.installations)
        initial = "substr(title_key,1,1)" if by_title else "NULL"
        rows = db.execute(f"""
            SELECT position, {initial} FROM {source} AS game {where} ORDER BY {order}
        """, (ids, *params))
        games = []
        offsets = {}
        for position, first in rows:
            if first is not None:
                offsets.setdefault(first, len(games))
            games.append(query.installations[position])
        index = LetterIndex()
        if by_title:
            index = index.with_offsets(len(games), offsets)
        result = tuple(games), index
        self._installed_order = key, result
        return result

    def _page(self, db, query, offset, limit, anchor):
        db.row_factory = sqlite3.Row
        where, params = _conditions(query)
        source = "current_game"
        # Optional Installed filters still need the All Games denominator.
        games = query.local_games
        if query.installations is not None and query.filters and not query.installed_scope:
            games = query.installations
        local = self._local_only(db, games)
        count_key = (browsing_revision(self.client), query.platform_id,
                     query.search, query.filters, query.installed_scope, query.installations,
                     query.installed_ids, local)
        cached = self._counts is not None and self._counts[0] == count_key
        if local and query.installations is None:
            source, ids = _all_source(db, local)
            params.insert(0, ids)
        direction = "DESC" if query.descending else "ASC"
        column = SORT_COLUMNS[query.sort]
        if query.sort == "platform_name":
            # Group by RomM ID even when two platform names are identical.
            platforms = sorted(db.execute("SELECT id, name FROM platform WHERE state!='absent'"),
                               key=lambda row: (row[1].casefold(), row[0]))
            ranks = {ident: rank for rank, (ident, _) in enumerate(platforms)}
            db.create_function("platform_rank", 1, ranks.get)
            order = f"{column} {direction} NULLS LAST, title_key {direction}, id {direction}"
        else:
            order = f"{column} {direction} NULLS LAST, id {direction}"
        index = LetterIndex()
        ordered = None
        if query.installations is not None:
            ordered, index = self._order_installations(db, query, where, params, order, column == "title_key")
            total = len(ordered)
        elif column == "title_key":
            index = self.letter_index.for_query(self.client, query.platform_id, query.descending,
                                                query.filters, query.search, local or query.installed_ids)
            if index.total is None:
                offsets = {}
                total = 0
                for initial, count in db.execute(f"""
                    SELECT substr(title_key,1,1) AS initial, count(*) FROM {source} AS game {where}
                    GROUP BY initial ORDER BY initial {direction}
                """, params):
                    offsets[initial] = total
                    total += count
                index = index.with_offsets(total, offsets)
            total = index.total
        elif cached:
            total = self._counts[1]
        else:
            total, = db.execute(f"SELECT count(*) FROM {source} AS game {where}", params).fetchone()

        excluded = 0
        if query.filters:
            excluded = self._counts[2] if cached else max(0, _unfiltered_count(db, query, local) - total)
        self._counts = count_key, total, excluded
        rank, position = None, 0
        if anchor is not None and (offset or total > limit or query.sort == GROUPED_TITLE):
            rom_id, position = anchor
            if ordered is not None:
                rank = next((i for i, game in enumerate(ordered) if game.rom_id == rom_id), None)
            else:
                rank = db.execute(f"""
                    SELECT pos FROM (
                        SELECT id, row_number() OVER (ORDER BY {order}) - 1 AS pos
                        FROM {source} AS game {where}
                    ) WHERE id=?
                """, (*params, rom_id)).fetchone()
                rank = rank[0] if rank else None
        # On relaunch the saved game determines the group, even if its title changed.
        if rank is not None and query.sort == GROUPED_TITLE and query.letter is None:
            query = replace(query, letter=index.letter_at(rank))
        listing = _page_range(query, index, total, offset)
        group_start = 0
        if listing.letter is not None:
            for initial in index.letters:
                if initial == listing.letter:
                    break
                group_start += sum(size for _, size in index.ranges[initial])
        offset = listing.page_offset(limit, rank, position)
        letter = index.letter_at(offset) if query.sort == "name" else listing.letter
        items = []
        for start, size in listing.slices(offset, limit):
            if ordered is None:
                items.extend(_catalogue_page(db, query, local, column, order, start, size))
            else:
                items.extend(_items(db, *_installed_source(db, ordered[start:start + size])))
        batch = GameBatch(items, listing.total, offset, excluded, group_start,
                          total if listing.letter is not None else None)
        return batch, index, letter

    def load(self, query: GameQuery, *, offset=0, limit=DEFAULT_BATCH_SIZE, anchor=None) -> GameBatch:
        with _snapshot(self.client, query) as db:
            # Publication can finish while this page is reading the previous snapshot.
            revision = browsing_revision(self.client)
            batch, index, letter = self._page(db, query, offset, limit, anchor)
        self.revision = revision
        if revision != browsing_revision(self.client):
            # Never associate cached results from the old snapshot with the new revision.
            index = LetterIndex()
            self._counts = self._local_cache = None
            self._installed_order = None
        elif query.installations is None:
            self._installed_order = None
        self.query = replace(query, letter=letter)
        self.letter_index = index
        return batch

    def read_at(self, offset):
        """Read an independent page of this result, retaining its cached counts and order."""
        if self.query is None or offset < 0:
            raise ValueError("Invalid game position")
        if self.revision != browsing_revision(self.client):
            raise ValueError("The catalogue changed. Reload the game list.")
        reader = copy(self)
        batch = reader.load(self.query, offset=offset)
        if reader.revision != self.revision or self.revision != browsing_revision(self.client):
            raise ValueError("The catalogue changed. Reload the game list.")
        return batch

    def load_letter(self, letter, *, search=None, last=False) -> GameBatch | None:
        query = self.query
        if query is None or query.sort != GROUPED_TITLE:
            return None
        search = query.search if search is None else search
        offset = 0
        if last and search == query.search:
            count = sum(length for _, length in self.letter_index.ranges.get(letter, ()))
            offset = max(0, count - DEFAULT_BATCH_SIZE)
        return self.load(replace(query, letter=letter, search=search), offset=offset)

    def jump_target(self, letter) -> int | None:
        if self.query is None or self.query.sort != "name":
            return None
        return self.letter_index.start(letter)
