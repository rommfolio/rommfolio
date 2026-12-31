"""Artwork concurrency, superseded queues, and network cancellation."""
import unittest
from contextlib import closing
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import Mock, patch

import pytest

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.artwork import ArtworkLoader, _sync_image, artwork_root, cover_path
from rommfolio.romm.client import (
    RommClient,
    RommHttpError,
    icon_cache_path,
    icon_paths,
    unwrap_png_icon,
)


class ArtworkTests(unittest.TestCase):
    def test_replacing_list_cancels_active_and_discards_queued_images(self):
        started = Event()
        replacement_done = Event()
        calls = []
        delivered = []

        def icon(path, fs_slug, cancel):
            calls.append(path)
            if path == "old-0":
                started.set()
                self.assertTrue(cancel.wait(2))
                return "stale.png"
            return "new.png"

        def deliver(rows, index, filename, cancel):
            delivered.append(filename)
            replacement_done.set()

        loader = ArtworkLoader(deliver, workers=1)
        self.addCleanup(loader.close)
        client = Mock(platform_icon=icon)
        loader.load(client, [{"icon_slugs": (f"old-{i}", None)} for i in range(20)])
        self.assertTrue(started.wait(2))
        loader.load(client, [{"icon_slugs": ("new", None)}])
        self.assertTrue(replacement_done.wait(2))
        self.assertEqual(calls, ["old-0", "new"])
        self.assertEqual(delivered, ["new.png"])

    def test_parallelism_is_bounded(self):
        started = Event()
        release = Event()
        complete = Event()
        lock = Lock()
        active = peak = count = finished = 0

        def icon(path, fs_slug, cancel):
            nonlocal active, peak, count
            with lock:
                active += 1
                count += 1
                peak = max(peak, active)
                if active == 4:
                    started.set()
            release.wait(2)
            with lock:
                active -= 1
            return path

        def deliver(*args):
            nonlocal finished
            with lock:
                finished += 1
                if finished == 12:
                    complete.set()

        loader = ArtworkLoader(deliver)
        self.addCleanup(loader.close)
        self.addCleanup(release.set)
        loader.load(Mock(platform_icon=icon), [{"icon_slugs": (str(i), None)} for i in range(12)])
        self.assertTrue(started.wait(2))
        with lock:
            self.assertEqual(count, 4)
        release.set()
        self.assertTrue(complete.wait(2))
        self.assertEqual(peak, 4)

    def test_scrolling_keeps_relevant_active_work_and_drops_offscreen_queue(self):
        started = Event()
        release = Event()
        done = Event()
        calls = []

        def icon(path, fs_slug, cancel):
            calls.append(path)
            if path == "0":
                started.set()
                release.wait(2)
                self.assertFalse(cancel.is_set())
            return path

        def deliver(rows, index, *args):
            if index == 2:
                done.set()

        loader = ArtworkLoader(deliver, workers=1)
        self.addCleanup(loader.close)
        self.addCleanup(release.set)
        rows = [{"icon_slugs": (str(i), None)} for i in range(100)]
        client = Mock(platform_icon=icon)
        loader.load(client, rows, [0, 1])
        self.assertTrue(started.wait(2))
        loader.load(client, rows, [0, 2])
        loader.load(client, rows, [0, 2])
        release.set()
        self.assertTrue(done.wait(2))
        self.assertEqual(calls, ["0", "2"])

    def test_finished_images_are_delivered_without_waiting_for_other_images(self):
        release = Event()
        fast_done = Event()

        def icon(path, fs_slug, cancel):
            if path == "slow":
                release.wait(2)
            return path

        def deliver(rows, index, *args):
            if index == 1:
                fast_done.set()

        loader = ArtworkLoader(deliver, workers=2)
        self.addCleanup(loader.close)
        self.addCleanup(release.set)
        loader.load(Mock(platform_icon=icon), [{"icon_slugs": ("slow", None)}, {"icon_slugs": ("fast", None)}])
        self.assertTrue(fast_done.wait(2))
        self.assertFalse(release.is_set())

    def test_conditional_revalidation_replacement_failure_retry_and_missing_file(self):
        cache = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", XDG_CACHE_HOME=cache))
        client = RommClient("https://example.org", "token")
        first = "/assets/a?key=%23&ts=1&key=2"
        second = "/assets/a?key=%23&ts=2&key=2"
        self.enterContext(patch("rommfolio.romm.artwork.image_frame"))
        file = cover_path(artwork_root(), 1)
        client.read_artwork = Mock(side_effect=[
            (b"first", '"tag"', "Monday"), (None, None, None), OSError(),
            (b"next", None, "Tuesday"), (None, None, None), (b"new", None, None)])
        def sync(path, manual=False):
            _sync_image(client, file, (path,), manual, None)

        sync(first)
        before = file.stat()
        sync(second)
        self.assertEqual(file.stat(), before)
        sync(second)
        client.read_artwork.assert_called_once()
        sync(first, manual=True)
        with self.assertRaises(OSError):
            sync(first, manual=True)
        self.assertEqual(file.read_bytes(), b"first")
        sync(second)
        self.assertEqual(file.read_bytes(), b"first")
        sync(second, manual=True)
        self.assertEqual(file.read_bytes(), b"next")
        sync(second, manual=True)
        file.unlink()
        sync(second)
        self.assertEqual(file.read_bytes(), b"new")
        tag = {"If-None-Match": '"tag"'}
        self.assertEqual([c.args for c in client.read_artwork.call_args_list], [
            (first, None, {}), (first, None, tag), (first, None, tag), (second, None, tag),
            (second, None, {"If-Modified-Since": "Tuesday"}), (second, None, {})])


def test_on_demand_cancels_stale_fetch_and_shares_visible_cover(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    client = RommClient("https://example.org", "token")
    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", Mock())
    started = Event()
    done = Event()
    delivered = set()

    def read(path, cancel, headers):
        if path == "/assets/old":
            started.set()
            assert cancel.wait(3)
        return b"thumbnail", None, None

    def deliver(rows, index, filename, cancel):
        delivered.add((rows[index]["path"], filename))
        if len(delivered) == 2:
            done.set()

    client.read_artwork = Mock(side_effect=read)
    loader = ArtworkLoader(deliver, workers=2)
    try:
        loader.load(client, [{"id": 1, "path": "/assets/old"}], fetch_covers=True)
        assert started.wait(3)
        rows = [{"id": 2, "path": "/assets/game?ts=1"}, {"id": 2, "path": "/assets/game?ts=2"},
                {"id": 3, "path": "/assets/hidden", "available": None}, {"id": 4, "path": "https://other.example/cover"}]
        loader.load(client, rows, fetch_covers=True)
        assert done.wait(3)
        assert not cover_path(artwork_root(), 1).exists()
        assert client.read_artwork.call_count == 2
        assert delivered == {(row["path"], str(cover_path(artwork_root(), 2))) for row in rows[:2]}
    finally:
        loader.close()


def test_missing_is_session_scoped_but_network_failure_and_cancel_are_retryable(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", Mock())
    client = RommClient("https://example.org", "token")
    file = cover_path(artwork_root(), 42)
    client.read_artwork = Mock(side_effect=[RommHttpError(404, "missing"), OSError("offline"),
                                            DownloadCancelled(), (b"ok", None, None)])

    def fetch(path):
        _sync_image(client, file, (path,), False, None)

    with pytest.raises(RommHttpError):
        fetch("/assets/a")
    fetch("/assets/a")
    client.read_artwork.assert_called_once()
    with pytest.raises(OSError):
        fetch("/assets/b")
    with pytest.raises(DownloadCancelled):
        fetch("/assets/b")
    fetch("/assets/b")
    assert file.read_bytes() == b"ok"


def test_stale_worker_cannot_republish_after_pruning(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    client = RommClient("https://example.org", "token")
    file = cover_path(artwork_root(), 1)

    def read(*_):
        client.catalogue_revision = 2
        return b"late", None, None

    client.read_artwork = read
    with pytest.raises(DownloadCancelled):
        _sync_image(client, file, ("/assets/a",), False, None)
    assert not file.exists()

def test_late_cover_cannot_overwrite_same_id_after_server_reset(tmp_path, monkeypatch):
    from rommfolio.romm.cache import clear_cache

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", Mock())
    old = RommClient("https://old.example", "old")
    new = RommClient("https://new.example", "new")
    file = cover_path(artwork_root(), 1)

    def replace_server(*_):
        clear_cache(new)
        file.parent.mkdir(parents=True)
        file.write_bytes(b"new")
        return b"late", None, None

    old.read_artwork = replace_server
    with pytest.raises(DownloadCancelled):
        _sync_image(old, file, ("/assets/old",), False, None)
    assert file.read_bytes() == b"new"


def test_clear_covers_during_transfer_cannot_repopulate(monkeypatch):
    from rommfolio.romm.cache import clear_cache

    client = RommClient("https://example.org", "token")
    file = cover_path(artwork_root(), 1)

    def read(*_):
        clear_cache(client, "covers")
        return b"late", None, None

    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", Mock())
    client.read_artwork = read
    with pytest.raises(DownloadCancelled):
        _sync_image(client, file, ("/assets/cover",), False, None)
    assert not file.exists() and not file.with_suffix(".json").exists()
    client.close()


@pytest.mark.parametrize("cancel_both", [False, True])
def test_shared_cover_only_cancels_when_last_view_leaves(monkeypatch, cancel_both):
    from concurrent.futures import ThreadPoolExecutor

    client = RommClient("https://example.org", "token")
    file = cover_path(artwork_root(), 7)
    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", Mock())
    first, second = Event(), Event()
    started, release = Event(), Event()

    def read(path, shared, headers):
        started.set()
        assert release.wait(3)
        assert shared.is_set() == cancel_both
        return b"thumbnail", None, None

    client.read_artwork = Mock(side_effect=read)
    with ThreadPoolExecutor(2) as pool:
        def fetch(cancel):
            return pool.submit(_sync_image, client, file, ("/assets/cover",), False, cancel)

        owner = fetch(first)
        assert started.wait(3)
        other = fetch(second)
        with client.artwork_changed:
            assert client.artwork_changed.wait_for(
                lambda: any(len(t.subscribers) == 2 for t in client.artwork_pending.values()), 3)
        first.set()
        if cancel_both:
            second.set()
        release.set()
        for result in (owner, other):
            if cancel_both:
                with pytest.raises(DownloadCancelled):
                    result.result()
            else:
                result.result()
    client.read_artwork.assert_called_once()
    assert file.exists() != cancel_both
    assert not client.artwork_pending
    client.close()


class PlatformIconTests(unittest.TestCase):
    def test_platform_icon_caches_png_from_ico_assets(self):
        self.enterContext(patch("rommfolio.romm.artwork.image_frame"))
        small = b"\x89PNG\r\n\x1a\nsmall frame"
        large = b"\x89PNG\r\n\x1a\nlarge frame"
        ico = (pack("<HHH", 0, 1, 2)
               + pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, len(small), 38)
               + pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(large), 38 + len(small))
               + small + large)
        client = self.enterContext(closing(RommClient("https://example.org", "token")))
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"XDG_CACHE_HOME": directory}):
            for slug in ("scummvm", "sms"):
                with self.subTest(slug=slug), patch.object(
                        client, "read_artwork", side_effect=[RommHttpError(404, "Not Found"),
                                                             (ico, None, None)]) as read:
                    paths = icon_paths(slug, slug)
                    file = icon_cache_path(paths)
                    _sync_image(client, file, paths, False, None)
                    path = client.platform_icon(slug, slug)
                    self.assertEqual(Path(path).read_bytes(), large)
                    self.assertEqual(client.platform_icon(slug, slug), path)
                    self.assertEqual([call.args[0] for call in read.call_args_list],
                                     [f"/assets/platforms/{slug}.svg", f"/assets/platforms/{slug}.ico"])

    def test_bitmap_and_truncated_icon_are_left_unchanged(self):
        bitmap = b"bitmap frame"
        ico = (pack("<HHH", 0, 1, 1) + pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, len(bitmap), 22)
               + bitmap)
        self.assertEqual(unwrap_png_icon(ico), ico)
        self.assertEqual(unwrap_png_icon(ico[:10]), ico[:10])
