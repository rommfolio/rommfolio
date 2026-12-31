from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event, Lock
from unittest.mock import Mock, patch

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.artwork import ArtworkLoader, artwork_root, cover_path
from rommfolio.romm.cache import cache_info, clear_cache
from rommfolio.romm.catalogue import (
    refresh_covers,
    sync_catalogue,
)
from rommfolio.romm.client import image_cache_path

from ._catalogue import CatalogueFixture, game


class ArtworkPublicationTests(CatalogueFixture):
    def test_refresh_modes_use_current_ids_and_only_cover_refresh_rechecks_cached_files(self):
        self.rows[0]["path_cover_small"] = "/assets/old"
        sync_catalogue(self.client)
        self.rows[0]["path_cover_small"] = "/assets/new"
        self.rows[1]["path_cover_small"] = "/assets/other"
        self.client.read_artwork.reset_mock()
        sync_catalogue(self.client, manual=True, download_all_covers=False)
        self.client.read_artwork.assert_called_once_with("/assets/platforms/snes.svg", None, {})
        self.client.api.reset_mock()
        revision = self.client.catalogue_revision
        for bulk, expected in ((False, ["/assets/new"]), (True, ["/assets/new", "/assets/other"])):
            self.client.read_artwork.reset_mock()
            assert not refresh_covers(self.client, download_all_covers=bulk, cancel=None)
            self.assertCountEqual([c.args[0] for c in self.client.read_artwork.call_args_list], expected)
        self.client.api.assert_not_called()
        assert self.client.catalogue_revision == revision

    def test_low_space_pauses_artwork_but_publishes_metadata_and_preserves_covers(self):
        self.rows[0]["path_cover_small"] = "/assets/first"
        self.rows[0]["merged_screenshots"] = ["/assets/shot"]
        sync_catalogue(self.client)
        shot = image_cache_path("screenshots", "/assets/shot")
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(b"image")
        cover = cover_path(artwork_root(), 2)
        self.rows[1].update(path_cover_small="/assets/next", name="New title")
        self.client.read_artwork.reset_mock()
        with patch("rommfolio.romm.storage.disk_usage", return_value=Mock(free=1)):
            result = sync_catalogue(self.client, manual=True)
            assert any("Low disk space" in warning for warning in result.warnings)
            refresh_covers(self.client, download_all_covers=True, cancel=None)
            self.client.read_artwork.assert_not_called()
        assert not shot.exists() and cover.is_file()
        assert self.query("SELECT name FROM game WHERE id=3") == [("New title",)]
        sync_catalogue(self.client)
        assert cover_path(artwork_root(), 3).exists()
        info = cache_info(self.client)
        assert info.icons and info.covers and info.metadata
        clear_cache(self.client, "covers")
        after = cache_info(self.client)
        assert not after.covers and not cover.with_suffix(".json").exists()
        assert after.size == info.size - info.covers and after.success == info.success

    def test_warm_on_demand_sync_retains_covers_and_bulk_sync_fills_only_gaps(self):
        first, second = "/assets/first", "/assets/second"
        self.rows[0]["path_cover_small"] = first
        sync_catalogue(self.client)
        saved = cover_path(artwork_root(), 2)
        restart = self.new_client("https://example.org", "secret-token")
        restart.api = self.client.api
        restart.read_artwork = Mock(return_value=(b"thumbnail", None, None))
        self.rows[1]["path_cover_small"] = second
        sync_catalogue(restart, download_all_covers=False)
        restart.read_artwork.assert_not_called()
        assert saved.is_file() and saved.with_suffix(".json").is_file()
        assert not cover_path(artwork_root(), 3).exists()
        sync_catalogue(restart)
        restart.read_artwork.assert_called_once_with(second, None, {})
        assert cover_path(artwork_root(), 3).exists()

    def test_artwork_separates_ids_after_publication_and_prunes_only_managed_files(self):
        path = "/assets/shared.png?size=small&ts=1"
        self.rows = [dict(game(i), path_cover_small=ref) for i, ref in enumerate(
            [path, path, "", None, "https://outside.example/image"], 1)]

        def fetch(url, cancel, headers):
            self.assertEqual(len(self.query("SELECT id FROM game")), 5)
            return (b"<svg/>" if url.endswith(".svg") else b"cover", None, None)

        self.client.read_artwork.side_effect = fetch
        progress = Mock()
        self.assertFalse(sync_catalogue(self.client, artwork_progress=progress).warnings)
        progress.assert_called_with(3, 3)
        self.assertCountEqual([c.args[0] for c in self.client.read_artwork.call_args_list],
                              ["/assets/platforms/snes.svg", path, path])
        cover = cover_path(artwork_root(), 1)
        icon = Path(self.client.platform_icon("SNES", "sfc"))
        other = cover_path(artwork_root() / "other", 1)
        other.parent.mkdir(parents=True)
        other.write_bytes(b"other")
        self.rows = []
        with patch("rommfolio.romm.catalogue._publish", side_effect=OSError), self.assertRaises(OSError):
            sync_catalogue(self.client)
        self.assertTrue(cover.exists())
        sync_catalogue(self.client)
        self.assertFalse(cover.exists())
        self.assertFalse(cover.with_suffix(".json").exists())
        self.assertTrue(icon.exists())
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(self.client.read_artwork.call_count, 3)

    def test_viewport_claims_pending_cover_once_while_bulk_workers_are_busy(self):
        paths = [f"/assets/{i}.png" for i in range(1, 21)]
        self.rows = [dict(game(i), path_cover_small=path) for i, path in enumerate(paths, 1)]
        started, release, delivered = Event(), Event(), Event()
        progress = Mock()
        loader = ArtworkLoader(lambda *_: delivered.set(), workers=1)
        self.addCleanup(loader.close)
        busy = Barrier(4, action=started.set, timeout=3)

        def fetch(path, cancel, headers):
            if not started.is_set():
                busy.wait()
                release.wait(5)
            return b"<svg/>", None, None

        self.client.read_artwork.side_effect = fetch
        with ThreadPoolExecutor(1) as pool:
            sync = pool.submit(sync_catalogue, self.client, artwork_progress=progress)
            try:
                self.assertTrue(started.wait(2))
                loader.load(self.client, [{"id": 20, "path": paths[-1]}])
                self.assertTrue(delivered.wait(2))
                self.assertEqual(self.client.read_artwork.call_count, 5)
            finally:
                release.set()
            self.assertFalse(sync.result(timeout=3).warnings)
        progress.assert_called_with(21, 21)
        self.assertCountEqual([call.args[0] for call in self.client.read_artwork.call_args_list],
                              [*paths, "/assets/platforms/snes.svg"])

    def test_cancel_artwork_stops_queue_without_rolling_back_published_games(self):
        self.rows = [dict(game(i), path_cover_small=f"/assets/{i}.png") for i in range(1, 21)]
        cancel = Event()
        started = Barrier(4, action=cancel.set, timeout=3)
        requests = []
        lock = Lock()

        def fetch(path, token, headers):
            with lock:
                requests.append(path)
            started.wait()
            return b"cancelled", None, None

        self.client.read_artwork.side_effect = fetch
        with self.assertRaises(DownloadCancelled):
            sync_catalogue(self.client, cancel=cancel)
        self.assertEqual(len(requests), 4)
        self.assertEqual(self.query("SELECT count(*) FROM game"), [(20,)])
        self.assertFalse((self.root / "rommfolio" / "artwork").exists())
