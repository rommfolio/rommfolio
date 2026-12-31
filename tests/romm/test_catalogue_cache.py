import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch

from _inventory_fixtures import set_library

from rommfolio.library.inventory import Inventory
from rommfolio.library.verification import Member
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.cache import cache_info, clear_cache
from rommfolio.romm.catalogue import (
    catalogue_availability,
    catalogue_path,
    open_catalogue,
    sync_catalogue,
)
from rommfolio.romm.client import image_cache_path

from ._catalogue import CatalogueFixture, game


class CatalogueCacheTests(CatalogueFixture):
    def test_incompatible_catalogue_rebuild_preserves_inventory(self):
        inventory = Inventory(self.root / "inventory.sqlite3")
        set_library(inventory, self.root / "unmounted")
        with inventory.transaction() as db:
            inventory.record_installation(db, self.rows[0], [Member("sfc/2.rom", 15, "md5", "a" * 32)],
                                          "sfc", state="installed")
        before = inventory.entries()
        sync_catalogue(self.client)
        with closing(sqlite3.connect(catalogue_path())) as db:
            db.execute("DROP INDEX game_players")
        self.rows[0]["summary"] = "Rebuilt"
        sync_catalogue(self.client)
        self.assertEqual(self.pages[-1]["with_provider_metadata"], ["true"])
        self.assertEqual(self.query("SELECT summary FROM description"), [("Rebuilt",)])
        self.assertEqual(inventory.entries(), before)

    def test_cache_stats_and_clear_only_manage_catalogue_and_artwork(self):
        path = "/assets/cover.png"
        self.rows = [dict(game(i), path_cover_small=url) for i, url in enumerate(
            (path, path + "?ts=2", "/assets/missing.png", ""), 1)]
        result = sync_catalogue(self.client)
        cover_path(artwork_root(), 3).unlink()
        cover = cover_path(artwork_root(), 1)
        other = cover_path(artwork_root() / "other", 1)
        other.parent.mkdir(parents=True)
        other.write_bytes(b"unrelated")
        rom = cover.parent / "game.rom"
        rom.write_bytes(b"keep")
        with patch("rommfolio.romm.storage.disk_usage", return_value=Mock(free=1)):
            info = cache_info(self.client)
        with patch("rommfolio.romm.cache.artwork_files", side_effect=AssertionError("unnecessary scan")):
            assert cache_info(self.client).size == info.size
        self.assertTrue(info.low_space)
        self.assertEqual((info.success, info.platforms, info.server_games, info.cached, info.referenced),
                         (result.last_success, 1, 37, 2, 3))
        artwork = cover.parent.parent
        metadata = catalogue_path().stat().st_size
        self.assertEqual(info.size, metadata + sum(f.stat().st_size for f in artwork.glob("*/*") if f.is_file() and f != rom))
        clear_cache(self.client)
        self.assertIsNone(open_catalogue(self.client))
        self.assertIsNone(catalogue_availability(self.client, 1))
        self.assertEqual(cache_info(self.client).size, 0)
        self.assertEqual([f for f in artwork.glob("*/*") if f.is_file()], [rom])
        self.assertEqual(rom.read_bytes(), b"keep")
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_clear_refuses_linked_artwork_without_deleting_the_snapshot(self):
        sync_catalogue(self.client)
        cover = cover_path(artwork_root(), 2)
        cover.parent.symlink_to(self.root, target_is_directory=True)
        unrelated = self.root / cover.name
        unrelated.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "linked"):
            clear_cache(self.client)
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertTrue(catalogue_availability(self.client, 2))

    def test_prune_handles_screenshots_temps_and_unpaired_validators(self):
        self.rows[0]["merged_screenshots"] = ["/assets/keep"]
        sync_catalogue(self.client)
        keep, old = [image_cache_path("screenshots", "/assets/" + key) for key in ("keep", "old")]
        validator = cover_path(artwork_root(), 2).with_suffix(".json")
        temp = old.with_name(".artwork-1234abcd")
        unrelated = old.with_name("tmp1234abcd")
        for file in (keep, old, validator, temp, unrelated):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"data")
        sync_catalogue(self.client, hidden_platforms={4}, download_all_covers=False)
        with patch.object(self.client, "platforms", return_value=[]):
            sync_catalogue(self.client, download_all_covers=False)
        assert keep.exists() and unrelated.exists()
        assert not any(f.exists() for f in (old, temp, validator))
        self.rows = []
        sync_catalogue(self.client, download_all_covers=False)
        assert not keep.exists()

    def test_planner_statistics_are_not_application_schema(self):
        sync_catalogue(self.client)
        path = catalogue_path()
        with closing(sqlite3.connect(path)) as db:
            db.execute("ANALYZE")
        with closing(open_catalogue(self.client)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM current_game").fetchone(), (2,))
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE unexpected(id INTEGER)")
        self.assertIsNone(open_catalogue(self.client))

    def test_cache_misses_and_memory_fallback(self):
        sync_catalogue(self.client)
        path = catalogue_path()
        with closing(sqlite3.connect(path)) as db:
            db.execute("ALTER TABLE game DROP COLUMN player_count")
        self.assertIsNone(open_catalogue(self.client))
        path.write_bytes(b"corrupt")
        self.assertIsNone(open_catalogue(self.client))
        path.unlink()
        path.parent.rmdir()
        path.parent.touch()
        self.assertTrue(sync_catalogue(self.client).warnings)
        self.assertEqual(self.pages[-1]["with_provider_metadata"], ["true"])
        self.assertEqual(self.query("SELECT count(*) FROM game"), [(2,)])
        self.assertEqual(cache_info(self.client).server_games, 37)
        self.rows[0]["summary"] = "Memory"
        self.assertTrue(sync_catalogue(self.client).warnings)
        self.assertEqual(self.query("SELECT summary FROM description"), [("Memory",)])
        path.parent.unlink()
        sync_catalogue(self.client)
        self.assertIsNone(self.client.memory_catalogue)
        self.assertEqual(self.query("SELECT summary FROM description"), [("Memory",)])
        clear_cache(self.client)
        self.assertIsNone(open_catalogue(self.client))
