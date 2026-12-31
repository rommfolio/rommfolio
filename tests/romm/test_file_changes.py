from pathlib import Path
from unittest.mock import patch

from _inventory_fixtures import history_entries, set_library

from rommfolio.library.destinations import write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.verification import Member
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.browsing import GameBrowser, GameQuery, filter_choices
from rommfolio.romm.catalogue import (
    acknowledge_changes,
    cached_changes,
    cached_platforms,
    catalogue_availability,
    discovery_listing,
    sync_catalogue,
)

from ._catalogue import CatalogueFixture, game


class FileChangeTests(CatalogueFixture):
    def setUp(self):
        super().setUp()
        self.inventory = Inventory(self.root / "inventory.sqlite3")
        set_library(self.inventory, self.root / "unmounted")
        self.settings = self.root / "settings.json"
        write_overrides(self.settings, {"sfc": "custom/snes"})
        self.notices = []

    def install(self, row, members):
        with self.inventory.transaction() as db:
            self.inventory.record_installation(db, row, members,
                                               "custom/snes", state="installed")

    def sync_files(self):
        return sync_catalogue(self.client, inventory=self.inventory, settings_file=self.settings,
                              changed=self.notices.append)

    def test_absent_platform_is_retained_but_excluded_until_it_returns(self):
        row = self.rows[0]
        row["path_cover_small"] = "/assets/cover.png"
        self.install(row, [Member("custom/snes/2.rom", 12, "md5", "a" * 32)])
        self.sync_files()
        files = [cover_path(artwork_root(), row["id"]), Path(self.client.platform_icon("snes", "sfc"))]
        before = self.inventory.entries(), self.settings.read_bytes()
        query = GameQuery(None, installed_scope=True, search="game").with_inventory(self.inventory)
        all_games = GameQuery(None).with_inventory(self.inventory)
        self.assertEqual(GameBrowser(self.client).load(all_games).total, 2)
        self.assertEqual(GameBrowser(self.client).load(query).total, 1)
        self.client.read_artwork.reset_mock()
        with patch.object(self.client, "platforms", return_value=[]), patch.object(self, "rows", []):
            self.sync_files()
            sync_catalogue(self.client, manual=True)
        restart = self.new_client("https://example.org", "secret-token")
        self.assertEqual(cached_platforms(restart), [])
        local, = GameBrowser(restart).load(query).items
        self.assertIs(local["available"], False)
        self.assertEqual(GameBrowser(restart).load(all_games).total, 0)
        self.assertEqual(GameBrowser(restart).load(GameQuery(None, search="alias")).total, 0)
        self.assertFalse(filter_choices(restart, None)["genres"])
        self.assertFalse(discovery_listing(restart).games)
        self.assertFalse(cached_changes(restart, self.inventory, self.settings))
        self.assertEqual(self.query("SELECT search_text FROM game WHERE id=2"), [("game 2\n2.rom\nalias",)])
        self.assertEqual(self.query("SELECT count(*) FROM file_check"), [(1,)])
        self.client.read_artwork.assert_not_called()
        self.assertTrue(all(file.is_file() for file in files))
        self.assertEqual(before, (self.inventory.entries(), self.settings.read_bytes()))
        row["name"] = "Returned game"
        self.sync_files()
        self.assertEqual(GameBrowser(restart).load(query).items[0]["name"], "Returned game")
        self.assertEqual(GameBrowser(restart).load(all_games).total, 2)
        self.assertEqual(cached_platforms(restart)[0]["id"], 4)

    def test_hidden_platform_skips_all_game_work_and_retains_local_only_installation(self):
        row = self.rows[0]
        row["path_cover_small"] = "/assets/cover.png"
        self.install(row, [Member("custom/snes/2.rom", 12, "md5", "a" * 32)])
        self.sync_files()
        cover = cover_path(artwork_root(), row["id"])
        icon = Path(self.client.platform_icon("snes", "sfc"))
        old = self.query("SELECT * FROM file_check")
        self.client.api.side_effect = lambda path: (
            [dict(id=4, name="Renamed", slug="new", fs_slug="sfc")] if path == "platforms" else self.api(path))
        self.client.api.reset_mock()
        self.client.read_artwork.reset_mock()
        self.notices.clear()
        result = sync_catalogue(self.client, manual=True, hidden_platforms={4}, inventory=self.inventory,
                                settings_file=self.settings, changed=self.notices.append)
        self.assertEqual((result.games, result.pending), (0, 0))
        self.assertEqual([call.args[0] for call in self.client.api.call_args_list], ["platforms"])
        self.client.read_artwork.assert_not_called()
        self.assertTrue(cover.is_file())
        self.assertTrue(icon.is_file())
        self.assertEqual(cached_platforms(self.client)[0]["title"], "Renamed")
        self.assertEqual(self.query("SELECT * FROM file_check"), old)
        self.assertFalse(self.notices)
        self.assertFalse(cached_changes(self.client, self.inventory, self.settings))
        self.assertIsNone(catalogue_availability(self.client, 2))
        self.assertIsNone(catalogue_availability(self.client, 99, 4))
        self.assertEqual(cached_platforms(self.client)[0]["id"], 4)
        self.assertEqual(discovery_listing(self.client).games, {4: None})
        browser = GameBrowser(self.client)
        self.assertFalse(browser.load(GameQuery(None)).items)
        local = self.inventory.installed_games()
        item, = browser.load(GameQuery(None, installations=local)).items
        self.assertIsNone(item["available"])
        self.assertEqual(item["regions"], [])
        self.assertFalse(browser.load(GameQuery(None, installations=local, filters={"genres": "Puzzle"})).items)
        self.assertFalse(filter_choices(self.client, None)["genres"])
        self.sync_files()
        self.assertEqual(self.lookups, [[2, 3]])
        self.assertTrue(self.notices)

    def test_file_changes_batch_retry_and_dismiss_only_confirmed_differences(self):
        for row in self.rows:
            self.install(row, [Member("custom/snes/" + row["fs_name"], 15, "md5", "a" * 32)])
            row.update(fs_path="roms/sfc", has_simple_single_file=True, md5_hash="b" * 32)
        event = self.inventory.history.start(self.rows[0], {"id": 4}, 15)
        self.inventory.history.finish(event, "downloaded", "", 15)
        before = self.inventory.entries(), history_entries(self.inventory)
        self.rows.append(game(4))
        digests = {2: "A" * 32, 3: None}

        def api(path):
            page = self.api(path)
            if "rom_ids=" in path:
                self.assertIn("with_files=true", path)
                ids = self.lookups[-1]
                if len(self.lookups) == 1:
                    raise OSError("offline")
                page["items"] = [dict(row, files=[dict(file_name=row["fs_name"], file_path="roms/sfc",
                    file_size_bytes=15, sha1_hash="f" * 40, md5_hash=digests[row["id"]])])
                    for row in self.rows if row["id"] in ids]
            return page

        self.client.api.side_effect = api
        self.assertTrue(self.sync_files().warnings)
        self.sync_files()
        self.rows[0].update(name="Metadata only")
        self.sync_files()
        self.assertEqual(self.lookups, [[2, 3], [2, 3]])
        self.assertEqual(self.notices, [])
        self.rows[0].update(updated_at="new")
        digests[2] = "c" * 32
        self.rows[1].update(fs_size_bytes=16)
        self.sync_files()
        self.assertEqual(self.lookups[-1], [2])
        self.assertEqual(len(self.notices), 1)
        self.assertCountEqual([c.title for c in self.notices[0]], ["Game 2", "Game 3"])
        self.sync_files()
        self.assertCountEqual(self.notices[0], self.notices[1])
        self.assertEqual(len(self.lookups), 3)
        self.assertCountEqual(cached_changes(self.client, self.inventory, self.settings), self.notices[-1])
        acknowledge_changes(self.client, self.notices[-1])
        self.assertFalse(cached_changes(self.client, self.inventory, self.settings))
        self.notices.clear()
        self.rows[0].update(updated_at="later")
        self.sync_files()
        self.assertFalse(self.notices)
        digests[2] = "d" * 32
        self.rows[0].update(md5_hash="e" * 32)
        self.sync_files()
        self.assertEqual([c.rom_id for c in self.notices[-1]], [2])
        self.assertEqual(before, (self.inventory.entries(), history_entries(self.inventory)))

    def test_acknowledgement_during_listing_survives_publication(self):
        self.install(self.rows[0], [Member("custom/snes/2.rom", 12, "md5", "a" * 32)])
        self.sync_files()
        changes = self.notices.pop()
        sync_catalogue(self.client, inventory=self.inventory, settings_file=self.settings,
                       changed=self.notices.append, progress=lambda *_: acknowledge_changes(self.client, changes))
        self.assertFalse(self.notices)
        self.assertFalse(cached_changes(self.client, self.inventory, self.settings))

    def test_folder_member_paths_sizes_and_missing_hashes(self):
        row = self.rows[0]
        row.update(fs_name="Game", fs_path="roms/sfc", has_simple_single_file=False,
                   files=[dict(file_path="roms/sfc/Game/disc", file_name="track", file_size_bytes=10),
                          dict(file_path="roms/sfc/Game", file_name="cue", file_size_bytes=5)])
        self.install(row, [Member("custom/snes/Game/cue", 5, "sha256", "c" * 64),
                           Member("custom/snes/Game/disc/track", 10, "sha1", "d" * 40)])
        self.sync_files()
        row.update(updated_at="metadata")
        row["files"].reverse()
        self.sync_files()
        self.assertFalse(self.notices)
        row.update(updated_at="reorganized")
        row["files"][1]["file_path"] = "roms/sfc/Game"
        self.sync_files()
        self.assertEqual(len(self.notices), 1)
        acknowledge_changes(self.client, self.notices.pop())
        self.rows.remove(row)
        self.sync_files()
        self.assertEqual(self.query("SELECT checked FROM file_check WHERE game_id=2"), [(None,)])
        self.lookups.clear()
        self.rows.insert(0, row)
        self.sync_files()
        self.assertIn([row["id"]], self.lookups)
        self.assertFalse(self.notices)
        row.update(updated_at="resized")
        row["files"][0]["file_size_bytes"] = 4
        row["files"][1]["file_size_bytes"] = 11
        self.sync_files()
        self.assertEqual(len(self.notices), 1)
