"""Image limits and format policy with the installed sandboxed loaders."""
from struct import pack
from unittest.mock import Mock

import pytest

from ._fixtures import gtk_display as gtk_display


def png(width, height, alpha=True, *, color=0x336699FF):
    from rommfolio.ui.gtk import GdkPixbuf

    pixels = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, alpha, 8, width, height)
    pixels.fill(color)
    return pixels.save_to_bufferv("png", [], [])[1]


@pytest.mark.gtk
@pytest.mark.usefixtures("gtk_display")
class TestImages:
    def test_gallery_restarts_offline_and_off_mode_only_decodes(self, caplog):
        import logging
        from threading import Event

        from rommfolio.performance import log
        from rommfolio.romm.client import RommClient, image_cache_path
        from rommfolio.romm.storage import maintain_storage
        from rommfolio.ui.screenshots import load_screenshot

        assert not log.isEnabledFor(logging.DEBUG)
        caplog.set_level("DEBUG", logger=log.name)
        path = "/assets/game/shot.png?ts=private-query"
        file = image_cache_path("screenshots", path)
        image = png(16, 16)

        def load(client, offline):
            return load_screenshot(client, path, Event(), offline, client.cache_epoch)

        client = RommClient("https://example.org", "token")
        client.screenshot = Mock(return_value=image)
        assert load(client, False) and file.read_bytes() == image
        client.close()
        restart = RommClient("https://example.org", "token")
        restart.screenshot = Mock(return_value=image)
        assert load(restart, True) and load(restart, False)
        restart.screenshot.assert_not_called()
        restart.screenshot_limit = 0
        maintain_storage(restart, restart.cache_epoch)
        assert not load(restart, True)
        assert load(restart, False) and not file.exists()
        restart.screenshot.assert_called_once()
        assert all(field in caplog.text for field in ("cache=miss", "cache=hit", "source=network"))
        assert "/assets/" not in caplog.text and "private-query" not in caplog.text
        restart.close()

    @pytest.mark.parametrize("alpha", [False, True])
    def test_scaled_raster_preserves_color_and_alpha(self, alpha):
        from rommfolio.romm.artwork import COVER_TYPES
        from rommfolio.ui.gtk import Gdk
        from rommfolio.ui.images import image_texture

        # An odd RGB width leaves padding between rows. Check the final pixel.
        texture = image_texture(png(10, 14, alpha, color=0xFF000080), COVER_TYPES, 7)
        assert (texture.get_width(), texture.get_height()) == (5, 7)
        reader = Gdk.TextureDownloader.new(texture)
        reader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        pixels, stride = reader.download_bytes()
        offset = 6 * stride + 4 * 4
        assert pixels.get_data()[offset:offset + 4] == bytes((255, 0, 0, 128 if alpha else 255))

    def test_screenshot_dimensions_and_format(self):
        from rommfolio.ui.gtk import GLib
        from rommfolio.ui.screenshots import screenshot_texture

        texture = screenshot_texture(png(2400, 120))
        assert (texture.get_width(), texture.get_height()) == (2160, 108)
        for data in (png(32769, 1), png(16, 16)[:32],
                     b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>'):
            with pytest.raises((ValueError, GLib.Error)):
                screenshot_texture(data)

    @pytest.mark.parametrize("alpha", [True, False])
    def test_icon_fallback_renders_largest_embedded_png(self, tmp_path, monkeypatch, alpha):
        from rommfolio.romm.artwork import _sync_image
        from rommfolio.romm.client import RommClient, RommHttpError, icon_cache_path, icon_paths
        from rommfolio.ui.images import artwork_texture

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
        client = RommClient("https://example.org", "token")
        paths = icon_paths("system", None)
        file = icon_cache_path(paths)
        small, large = png(16, 16), png(256, 256, alpha)
        ico = (pack("<HHH", 0, 1, 2)
               + pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, len(small), 38)
               + pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(large), 38 + len(small))
               + small + large)
        client.read_artwork = Mock(side_effect=[RommHttpError(404, "Not Found"),
                                                (b"<html>", None, None),
                                                RommHttpError(404, "Not Found"), (ico, None, None)])
        _sync_image(client, file, paths, False, None)
        texture = artwork_texture(client.platform_icon("system", None), icon=True)
        assert texture.get_width() == 256
        assert client.read_artwork.call_args.args[0] == "/assets/platforms/default.ico"

    def test_cached_icon_and_invalid_artwork(self, tmp_path):
        from rommfolio.romm.client import MAX_ARTWORK_BYTES
        from rommfolio.ui.images import artwork_texture

        file = tmp_path / "cached"
        file.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="512">'
                         b'<rect width="100%" height="100%" fill="red"/></svg>')
        texture = artwork_texture(file, icon=True)
        assert (texture.get_width(), texture.get_height()) == (640, 320)
        for data in (b"<svg", png(16, 16) + bytes(MAX_ARTWORK_BYTES), png(32769, 1)):
            file.write_bytes(data)
            assert artwork_texture(file, icon=True) is None

    def test_invalid_cover_is_suppressed_and_never_replaces_good_bytes(self, tmp_path, monkeypatch):
        from rommfolio.romm.artwork import _sync_image, artwork_root, cover_path
        from rommfolio.romm.client import RommClient

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
        client = RommClient("https://example.org", "token")
        file = cover_path(artwork_root(), 7)
        good = png(48, 64)
        bad = good[:36]
        client.read_artwork = Mock(side_effect=[(bad, None, None), (good, "tag", None), (bad, None, None)])

        def fetch(manual=False):
            _sync_image(client, file, ("/assets/a",), manual, None)

        with pytest.raises(ValueError):
            fetch()
        fetch()
        client.read_artwork.assert_called_once()
        assert not file.exists()
        fetch(True)
        state = file.with_suffix(".json").read_bytes()
        with pytest.raises(ValueError):
            fetch(True)
        assert file.read_bytes() == good and file.with_suffix(".json").read_bytes() == state

    @pytest.mark.parametrize("icon", [False, True])
    def test_corrupt_hit_repaired_without_validators_only_online(self, icon):
        from queue import Queue
        from threading import current_thread, main_thread

        from rommfolio.romm.artwork import artwork_root, cover_path
        from rommfolio.romm.client import RommClient, icon_cache_path, icon_paths
        from rommfolio.ui.images import artwork_loader

        client = RommClient("https://example.org", "token")
        paths = icon_paths("system", None) if icon else ("/assets/cover",)
        file = icon_cache_path(paths) if icon else cover_path(artwork_root(), 7)
        rows = [{"icon_slugs": ("system", None)} if icon else {"id": 7, "path": paths[0]}]
        file.parent.mkdir(parents=True)
        file.write_bytes(b"corrupt")
        file.with_suffix(".json").write_text('{"url":"' + paths[0] + '","etag":"old"}')
        other = file.with_name("42")
        other.write_bytes(b"untouched")
        good = (b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>' if icon else png(16, 16))
        client.read_artwork = Mock(return_value=(good, "new", None))
        results = Queue()

        def post(apply, rows, index, texture, cancel):
            results.put((texture, current_thread()))

        loader = artwork_loader(post, None, workers=1)
        try:
            loader.load(client, rows)
            assert results.get(timeout=5)[0] is None
            client.read_artwork.assert_not_called()
            loader.stop()
            loader.load(client, rows, repair=True)
            assert results.get(timeout=5)[0] is None
            texture, worker = results.get(timeout=5)
            assert texture.get_width() == 16 and worker is not main_thread()
            client.read_artwork.assert_called_once()
            assert client.read_artwork.call_args.args[2] == {}
            assert file.read_bytes() == good and other.read_bytes() == b"untouched"
        finally:
            loader.close()
            client.close()

    def test_screenshot_repair_and_invalid_response_suppression(self):
        from threading import Event

        from rommfolio.romm.client import RommClient, image_cache_path
        from rommfolio.ui.screenshots import load_screenshot

        client = RommClient("https://example.org", "token")
        path = "/assets/game/shot.png"
        file = image_cache_path("screenshots", path)
        file.parent.mkdir(parents=True)
        file.write_bytes(b"broken")
        image = png(16, 16)
        client.screenshot = Mock(side_effect=[OSError(), image, b"invalid"])

        def load(offline=False):
            return load_screenshot(client, path, Event(), offline, client.cache_epoch)

        assert load(True) is None
        client.screenshot.assert_not_called()
        with pytest.raises(OSError):
            load()
        assert load() and file.read_bytes() == image
        file.unlink()
        with pytest.raises(ValueError):
            load()
        assert load() is None
        assert not file.exists() and client.screenshot.call_count == 3
        client.close()

    def test_off_mode_shares_concurrent_screenshot_but_not_later_loads(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from rommfolio.romm.client import RommClient, image_cache_path
        from rommfolio.ui.screenshots import load_screenshot

        client = RommClient("https://example.org", "token")
        client.screenshot_limit = 0
        path = "/assets/game/shot.png"
        image = png(16, 16)
        first, second = Event(), Event()
        started, release = Event(), Event()

        def read(path, shared):
            started.set()
            assert release.wait(3) and not shared.is_set()
            return image

        client.screenshot = Mock(side_effect=read)

        def load(cancel):
            return load_screenshot(client, path, cancel, False, client.cache_epoch)

        with ThreadPoolExecutor(2) as pool:
            owner = pool.submit(load, first)
            assert started.wait(3)
            other = pool.submit(load, second)
            with client.artwork_changed:
                assert client.artwork_changed.wait_for(
                    lambda: any(len(t.subscribers) == 2 for t in client.artwork_pending.values()), 3)
            first.set()
            release.set()
            assert other.result() is owner.result() is not None
        client.screenshot.assert_called_once()
        assert load(second) and client.screenshot.call_count == 2
        assert not image_cache_path("screenshots", path).exists()
        client.close()
