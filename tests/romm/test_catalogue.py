import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import Mock, patch

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.browsing import GameBrowser, GameQuery, filter_choices
from rommfolio.romm.cache import cache_info, clear_cache
from rommfolio.romm.catalogue import (
    cached_platforms,
    catalogue_availability,
    catalogue_path,
    discovery_listing,
    sync_catalogue,
)
from rommfolio.romm.client import ResponseTooLarge, RommClient, RommHttpError
from rommfolio.romm.filters import CHOICE_FIELDS, STATUS_CHOICES
from rommfolio.romm.letters import LetterIndex

from ._catalogue import CatalogueFixture, game


class CatalogueTests(CatalogueFixture):
    def test_partial_sync_scopes_listings_and_rejects_out_of_scope_rows(self):
        platforms = self.client.platforms()
        platforms.extend(dict(platforms[0], id=i, title=str(i), icon_slugs=(None, None)) for i in (6, 9))
        self.rows[1]["platform_id"] = 9
        sync_catalogue(self.client, platforms=platforms, hidden_platforms={6})
        self.assertEqual(self.pages[-1]["platform_ids"], ["4", "9"])
        self.assertEqual(len(cached_platforms(self.client)), 3)
        self.rows[1]["platform_id"] = 6
        with self.assertRaisesRegex(ValueError, "Unexpected platform"):
            sync_catalogue(self.client, platforms=platforms, hidden_platforms={6})
        self.assertEqual(self.query("SELECT platform_id FROM current_game WHERE id=3"), [(9,)])

    def test_full_warm_manual_and_offline_reuse(self):
        sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT name,slug,fs_slug,rom_count FROM platform"), [("SNES", "snes", "sfc", 37)])
        self.assertEqual(self.query("SELECT primary_region,first_release_date,average_rating FROM game WHERE id=2"),
                         [("US", 10, 90.5)])
        self.assertEqual(self.query("SELECT search_text FROM game WHERE id=2"), [("game 2\n2.rom\nalias",)])
        self.assertCountEqual(self.query("SELECT value FROM game_facet WHERE game_id=2"),
                              [(v,) for v in ("US", "EU", "en", "Puzzle", "Studio", "Publisher")])
        self.assertEqual(self.query("SELECT id FROM game WHERE hltb_main_story >= 0"), [(2,)])
        for path in self.root.rglob("*"):
            if path.is_file():
                for text in (b"raw-provider-data", b"secret-token", b"synthetic"):
                    self.assertNotIn(text, path.read_bytes())
        restart = self.new_client("https://example.org:443", "secret-token")
        self.assertEqual(len(discovery_listing(restart).games[4]), 2)
        self.assertEqual(discovery_listing(self.new_client("https://example.org", "other")), discovery_listing(restart))
        index = LetterIndex().for_query(self.client, 4, False, {}).with_offsets(2, {"A": 0})
        self.rows = [dict(game(2), rom_user={}, alternative_names=[], metadatum={}), game(5, 60)]
        sync_catalogue(self.client)
        self.assertIsNone(index.for_query(self.client, 4, False, {}).total)
        self.assertEqual(self.lookups, [[5]])
        self.assertEqual(self.query("SELECT id,hltb_main_story,status,backlogged,now_playing FROM game ORDER BY id"),
                         [(2, 7200, None, 0, 0), (5, 60, "finished", 1, 1)])
        self.assertEqual(self.query("SELECT id FROM game WHERE search_text LIKE '%alias%'"), [(5,)])
        self.assertEqual(self.query("SELECT game_id FROM game_facet WHERE field='genres'"), [(5,)])
        sync_catalogue(self.client, manual=True)
        self.assertEqual(self.query("SELECT hltb_main_story FROM game WHERE id=2"), [(None,)])
        self.assertEqual([p["with_provider_metadata"][0] for p in self.pages], ["true", "false", "true"])

    def test_incremental_player_count_changes_and_removal(self):
        sync_catalogue(self.client)
        sql = "SELECT player_count, min_players, max_players FROM game WHERE id=2"
        assert self.query(sql) == [("2", 2, 2)]
        metadata = self.rows[0]["metadatum"]
        for value, bounds in [("1 – 4", (1, 4)), ("unknown", (None, None)),
                              ("2-8", (2, 8)), (None, (None, None))]:
            if value is None:
                del metadata["player_count"]
            else:
                metadata["player_count"] = value
            sync_catalogue(self.client)
            assert self.query(sql) == [(value, *bounds)]

    def test_sparse_metadata_updates_and_offline_restart(self):
        from rommfolio.romm import catalogue

        summary = "Full Édition\n" * 1000
        paths = ["/assets/second.png", "/assets/first.png"]
        self.rows[0].update(summary=summary, merged_screenshots=paths)
        self.rows[1]["summary"] = "Original"
        sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT value FROM game, json_each(screenshots) WHERE game.id=2"),
                         [(p,) for p in paths])
        self.assertFalse(any(call.args[0] in paths for call in self.client.read_artwork.call_args_list))

        # Only the changed summary should be staged, not game or facet rows.
        publish = catalogue._publish

        def inspect(db, revision, cancel):
            self.assertEqual(db.execute("SELECT id FROM main.game").fetchall(), [])
            self.assertEqual(db.execute("SELECT game_id FROM changed_description").fetchall(), [(3,)])
            return publish(db, revision, cancel)

        self.rows[1]["summary"] = "Updated"
        with patch.object(catalogue, "_publish", side_effect=inspect):
            sync_catalogue(self.client)
        self.rows[0].update(merged_screenshots=paths[::-1], name="Renamed")
        self.rows[0]["metadatum"]["developers"] = ["New studio"]
        self.rows[1]["summary"] = ""
        sync_catalogue(self.client, manual=True)
        self.client = self.new_client("https://example.org", "secret-token")
        self.client.api = Mock(side_effect=AssertionError("Offline"))
        self.assertEqual(self.query("SELECT game_id,summary FROM description ORDER BY game_id"), [(2, summary), (3, "")])
        self.assertEqual(self.query("SELECT value FROM game, json_each(screenshots) WHERE game.id=2"),
                         [(p,) for p in paths[::-1]])
        self.assertEqual(self.query("SELECT value FROM game_facet WHERE game_id=2 AND field='developers'"),
                         [("New studio",)])

    def test_description_gaps_clears_and_retention(self):
        self.rows[0]["summary"] = "Retain"
        self.rows[1]["summary"] = "Remove"
        sync_catalogue(self.client)
        with closing(sqlite3.connect(catalogue_path())) as db, db:
            db.execute("DELETE FROM description WHERE game_id=2")
        sync_catalogue(self.client)
        with patch.object(self, "rows", []):
            sync_catalogue(self.client, hidden_platforms={4})
        self.assertEqual(self.query("SELECT summary FROM description ORDER BY game_id"), [("Retain",), ("Remove",)])
        self.rows.pop()
        self.rows[0]["summary"] = None
        sync_catalogue(self.client)
        self.assertFalse(self.query("SELECT * FROM description"))
        self.assertEqual(self.query("SELECT id FROM game"), [(2,)])

    def test_restart_searches_disk_snapshot_without_api_even_when_choice_lookup_failed(self):
        self.rows = [dict(game(2, 7200), languages=[]), dict(game(3), languages=[])]
        self.client.game_filter_choices = Mock(side_effect=OSError("Unavailable"))
        result = sync_catalogue(self.client)
        self.assertTrue(any("filter choices" in warning for warning in result.warnings))
        restart = self.new_client("https://example.org", "secret-token")
        restart.api = Mock(side_effect=AssertionError("Unexpected network request"))
        browser = GameBrowser(restart)
        batch = browser.load(GameQuery(4, "hltb_main_story", search="alias", filters={"genres": "Puzzle"}))
        self.assertEqual([(g["id"], g["hltb_main_story"]) for g in batch.items], [(2, 7200), (3, None)])
        self.assertEqual(filter_choices(restart, 4)["genres"], ["Puzzle"])
        restart.api.assert_not_called()

    def test_missing_choices_are_supplemented_only_during_sync_and_removed_on_refresh(self):
        self.client.game_filter_choices = Mock(return_value={
            field: ["Supplement"] for field in CHOICE_FIELDS})
        self.rows = [dict(game(2), languages=[])]
        sync_catalogue(self.client)
        for platform in (4, None):
            choices = filter_choices(self.client, platform)
            self.assertEqual(choices["languages"], ["Supplement"])
            self.assertEqual(choices["genres"], ["Puzzle"])
        self.assertEqual(filter_choices(self.client, 99)["languages"], [])
        self.client.game_filter_choices.assert_called_once_with(4)
        self.rows = [game(2)]
        sync_catalogue(self.client)
        self.assertEqual(filter_choices(self.client, None)["languages"], ["en"])
        self.client.game_filter_choices.assert_called_once_with(4)

    def test_rotation_reconciles_complete_listings_without_replacing_usable_artwork(self):
        self.rows[0]["path_cover_small"] = "/assets/keep.png"
        sync_catalogue(self.client)
        cover = cover_path(artwork_root(), 2)
        before = cover.stat()
        platforms = self.api("platforms")
        self.rows = [self.rows[0], dict(game(9), platform_id=8)]
        platforms.append(dict(id=8, name="New"))
        self.client = self.new_client("https://example.org", "broader")
        self.client.api = Mock(side_effect=lambda path: platforms if path == "platforms" else self.api(path))
        self.client.read_artwork = Mock()
        sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT id FROM current_game ORDER BY id"), [(2,), (9,)])
        self.client.read_artwork.assert_not_called()
        self.assertEqual(cover.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(list(self.root.rglob("*.sqlite3")), [catalogue_path()])
        self.assertFalse((self.root / "rommfolio/accounts").exists())

        self.client = self.new_client("https://example.org", "narrower")
        self.client.api = Mock(side_effect=self.api)
        self.client.read_artwork = Mock()
        self.rows = [self.rows[0]]
        with patch.object(self.client, "games", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            sync_catalogue(self.client)
        self.assertEqual({p["id"] for p in cached_platforms(self.client)}, {4, 8})
        sync_catalogue(self.client)
        self.assertEqual([p["id"] for p in cached_platforms(self.client)], [4])
        self.assertEqual(self.query("SELECT id FROM current_game"), [(2,)])
        self.assertEqual(self.query("SELECT id FROM game ORDER BY id"), [(2,), (9,)])
        self.client.read_artwork.assert_not_called()

    def test_reset_during_cold_listing_blocks_late_publication(self):
        replacement = self.new_client("https://new.example", "new")
        def reset(done, total):
            clear_cache(replacement)
        with self.assertRaises(DownloadCancelled):
            sync_catalogue(self.client, progress=reset)
        self.assertFalse(catalogue_path().exists())

    def test_hidden_status_is_not_a_filter(self):
        self.assertNotIn("hidden", STATUS_CHOICES)
        self.assertFalse(GameQuery(None, filters={"statuses": "hidden"}).filters)

    def test_halving_and_last_index_retry(self):
        self.rows = [game(i) for i in range(1, 7)]
        def api(path):
            page = self.api(path)
            if not path.startswith("roms?"):
                return page
            if self.pages[-1]["limit"] != ["2"]:
                raise ResponseTooLarge()
            if len(self.pages) == 4:
                page["rom_id_index"][-1] = 7
            return page

        self.client.api.side_effect = api
        progress = Mock()
        with patch("rommfolio.romm.catalogue.MAX_GAMES_PER_REQUEST", 4):
            self.assertEqual(sync_catalogue(self.client, progress=progress).games, 6)
        self.assertEqual([call.args for call in progress.call_args_list[-3:]], [(2, 6), (4, 6), (6, 6)])
        self.assertEqual([p["offset"][0] for p in self.pages], list("00240024"))
        self.assertEqual([p["with_rom_id_index"][0] for p in self.pages[-3:]], ["true", "false", "true"])
        self.assertEqual(self.pages[2]["with_total"], ["false"])
        self.assertEqual(sum(call.args == ("platforms",) for call in self.client.api.call_args_list), 1)

    def test_hidden_row_on_unfiltered_page_restarts_with_complete_platform_scope(self):
        initial = sync_catalogue(self.client)
        self.rows[1]["rom_user"]["hidden"] = True
        with self.assertRaisesRegex(ValueError, "visible games"):
            sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT last_success FROM sync_state"), [(initial.last_success,)])

        def scoped(path):
            if "platform_ids=" in path:
                self.rows = self.rows[:1]
                self.rows[0]["name"] = "Updated during retry"
            return self.api(path)

        self.client.api.side_effect = scoped
        with patch("rommfolio.romm.catalogue.MAX_GAMES_PER_REQUEST", 1):
            sync_catalogue(self.client)
        self.assertEqual(self.pages[-1]["platform_ids"], ["4"])
        self.assertEqual(self.query("SELECT id,name FROM current_game"), [(2, "Updated during retry")])

    def test_permission_loss_then_return_with_unchanged_rom_timestamps(self):
        for row in self.rows:
            row["updated_at"] = "2026-01-01T00:00:00+00:00"
        initial = sync_catalogue(self.client)
        returning = self.rows.pop(0)
        self.rows[0]["rom_user"] = {}
        denied = RommHttpError(403, "Forbidden")
        with patch.object(self.client, "games", side_effect=denied), self.assertRaises(RommHttpError):
            sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT last_success FROM sync_state"), [(initial.last_success,)])
        self.assertEqual(self.query("SELECT id FROM current_game ORDER BY id"), [(2,), (3,)])

        sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT id,status,backlogged,now_playing FROM current_game"),
                         [(3, None, 0, 0)])
        returning["hltb_metadata"] = {}
        self.rows.insert(0, returning)
        sync_catalogue(self.client)
        self.assertEqual(self.lookups, [[2]])
        self.assertEqual(self.query("SELECT hltb_main_story FROM current_game WHERE id=2"), [(None,)])

    def test_failures_and_cancellation_preserve_snapshot(self):
        result = sync_catalogue(self.client)
        self.rows = [game(7), game(4)]
        with self.assertRaisesRegex(ValueError, "index"):
            sync_catalogue(self.client)
        self.assertEqual(len(self.pages), 4)
        self.rows = [game(7)]
        cancel = Event()
        def api(path):
            if path.startswith("roms?"):
                cancel.set()
            return self.api(path)
        self.client.api.side_effect = api
        with self.assertRaises(DownloadCancelled):
            sync_catalogue(self.client, cancel=cancel)
        with (
            patch.object(self.client, "games", side_effect=ResponseTooLarge()),
            self.assertRaisesRegex(ResponseTooLarge, "Single ROM"),
        ):
            sync_catalogue(self.client)
        self.assertEqual(self.query("SELECT last_success FROM sync_state"), [(result.last_success,)])
        self.assertEqual(self.query("SELECT id FROM game ORDER BY id"), [(2,), (3,)])

    def test_restart_rolls_back_hot_journal(self):
        initial = sync_catalogue(self.client)
        # Force dirty pages to disk, then exit without Python/SQLite cleanup.
        subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("DELETE FROM game")
db.execute("DELETE FROM sync_state")
db.execute("CREATE TABLE spill(data)")
db.execute("INSERT INTO spill VALUES(zeroblob(100000))")
os._exit(0)
""", str(catalogue_path())], check=True)
        journal = catalogue_path().with_suffix(".sqlite3-journal")
        assert journal.stat().st_size > 512
        with closing(RommClient("https://example.org", "token")) as restart:
            assert len(discovery_listing(restart).games[4]) == 2
            assert restart.catalogue_revision == initial.last_success
        assert not journal.exists()

    def test_cancel_during_publication_rolls_back_removals_even_after_restart(self):
        self.rows[0]["summary"] = "Before"
        initial = sync_catalogue(self.client)
        self.rows = []
        cancel = Event()
        connect = sqlite3.connect

        def observe(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(lambda sql: cancel.set() if sql.startswith("DELETE FROM live.game ") else None)
            return db

        with patch("sqlite3.connect", side_effect=observe), self.assertRaises(DownloadCancelled):
            sync_catalogue(self.client, cancel=cancel)
        restart = self.new_client("https://example.org", "secret-token")
        self.assertEqual(len(discovery_listing(restart).games[4]), 2)
        self.assertEqual(self.query("SELECT summary FROM description"), [("Before",)])
        self.assertEqual(self.query("SELECT last_success FROM sync_state"), [(initial.last_success,)])
        sync_catalogue(self.client)
        self.assertEqual(discovery_listing(restart).games, {4: []})

    def test_warm_splits_url_and_response_retries_only_pending_and_rejects_hidden(self):
        sync_catalogue(self.client)
        self.rows += [game(4), game(5), game(6)]
        def api(path):
            page = self.api(path)
            if "rom_ids=" in path:
                if len(self.lookups[-1]) == 3:
                    raise RommHttpError(414, "URI too long")
                if len(self.lookups[-1]) == 2:
                    raise ResponseTooLarge()
                if self.lookups[-1] == [4]:
                    raise OSError()
                if self.lookups[-1] == [5]:
                    return {"items": [dict(game(5, 42), rom_user={"hidden": True}), game(2, 3)]}
            return page
        self.client.api.side_effect = api
        self.assertEqual(sync_catalogue(self.client).pending, 2)
        self.assertEqual(self.query("SELECT hltb_main_story FROM game WHERE id=2"), [(7200,)])
        self.client.api.side_effect = self.api
        self.assertEqual(sync_catalogue(self.client).pending, 0)
        self.assertEqual(self.lookups[-1], [4, 5])
        self.assertEqual(len(self.lookups), 6)

    def test_rotated_token_reuses_catalogue_and_batches_at_most_500_new_ids(self):
        self.rows = []
        sync_catalogue(self.client)
        self.client = self.new_client("https://example.org", "rotated")
        self.client.api = Mock(side_effect=self.api)
        self.rows = [game(i) for i in range(1, 502)]
        sync_catalogue(self.client)
        self.assertEqual([len(ids) for ids in self.lookups], [500, 1])
        self.assertEqual(self.pages[-1]["with_provider_metadata"], ["false"])

    def test_only_complete_snapshots_can_establish_absence(self):
        sync_catalogue(self.client)
        self.assertTrue(catalogue_availability(self.client, 2))
        self.assertIs(catalogue_availability(self.client, 9), False)
        path = catalogue_path()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE sync_state SET complete=0")
        self.assertIsNone(catalogue_availability(self.client, 9))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE sync_state SET complete=1, games=games+1")
        self.assertIsNone(catalogue_availability(self.client, 9))
        path.unlink()
        self.assertIsNone(catalogue_availability(self.client, 9))


def test_visibility_edit_during_sync_invalidates_search_until_refreshed(tmp_path, monkeypatch, request):

    import pytest

    from rommfolio.romm.catalogue import hide_platforms

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    client = RommClient("https://example.org", "token")
    request.addfinalizer(client.close)
    rows = [game(2)]
    platforms = [dict(id=4, title="SNES", fs_slug="sfc", icon_slugs=("snes", "sfc"),
                      family_name=None, family_slug=None, category=None, generation=None, count=1)]
    client.read_artwork = Mock(return_value=(b"<svg/>", None, None))
    client.api = Mock(return_value=dict(items=rows, total=1, rom_id_index=[2]))
    sync_catalogue(client, platforms=platforms)
    browser = GameBrowser(client)
    query = GameQuery(None, search="alias")
    assert browser.load(query).total == 1
    cancel, started, resume = Event(), Event(), Event()

    def pause(*args):
        started.set()
        assert resume.wait(5)

    with ThreadPoolExecutor() as worker:
        refresh = worker.submit(sync_catalogue, client, platforms=platforms, progress=pause, cancel=cancel)
        try:
            assert started.wait(5)
            cancel.set()
            hide_platforms(client, {4})
        finally:
            resume.set()
        with pytest.raises(DownloadCancelled):
            refresh.result()
    assert not browser.load(query).total
    assert not filter_choices(client, None)["genres"]
    assert cache_info(client).server_games == 1
    offline = RommClient("https://example.org", "token")
    request.addfinalizer(offline.close)
    assert not GameBrowser(offline).load(query).items
    sync_catalogue(client, platforms=platforms)
    assert browser.load(query).total == 1
