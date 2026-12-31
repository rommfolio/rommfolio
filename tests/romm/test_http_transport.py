"""Real HTTP/1.1 framing, connection reuse, and stale socket recovery."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import pytest
from _loopback import loopback_server

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.artwork import _sync_image, artwork_root, cached_cover, cover_path
from rommfolio.romm.catalogue import sync_catalogue
from rommfolio.romm.client import RommClient, RommHttpError, background_requests


@pytest.fixture
def client():
    with closing(RommClient("https://example.org", "synthetic-token")) as client:
        yield client


def test_platforms_normalizes_display_names_and_optional_metadata(client):
    response = [
        {"id": 9, "name": "SNES", "display_name": "Super Nintendo", "slug": "snes",
         "fs_slug": "super-nintendo", "rom_count": 0, "family_name": "Nintendo",
         "family_slug": "nintendo", "category": "Console", "generation": 4},
        {"id": 3, "name": "NES", "display_name": ""},
    ]
    with patch.object(client, "api", return_value=response) as api:
        assert client.platforms() == [
            {"id": 9, "title": "Super Nintendo", "fs_slug": "super-nintendo",
             "icon_slugs": ("snes", "super-nintendo"), "count": 0, "family_name": "Nintendo",
             "family_slug": "nintendo", "category": "Console", "generation": 4},
            {"id": 3, "title": "NES", "fs_slug": None, "icon_slugs": (None, None),
             "count": None, "family_name": None, "family_slug": None,
             "category": None, "generation": None},
        ]
    api.assert_called_once_with("platforms")


@pytest.mark.parametrize("response,message", [
    ({}, "did not return a RomM platform list"),
    ([None], "invalid RomM platform list"),
    ([{"name": "NES"}], "invalid RomM platform list"),
    ([{"id": 3}], "invalid RomM platform list"),
    ([{"id": 3, "name": "NES"}] * 2, "invalid RomM platform list"),
    ([{"id": True, "name": "NES"}], "invalid RomM platform list"),
], ids=["not-list", "null-entry", "missing-id", "missing-name", "duplicate-id", "boolean-id"])
def test_platforms_rejects_invalid_responses(client, response, message):
    with patch.object(client, "api", return_value=response), pytest.raises(ValueError, match=message):
        client.platforms()


def test_games_requests_ungrouped_id_ordered_pages(client):
    with patch.object(client, "api") as api:
        client.games(None, 0, limit=500, with_ids=True, with_provider_metadata=True)
        client.games(7, 1000, limit=1000)
    sync, discovery = [urlsplit(call.args[0]) for call in api.call_args_list]
    assert sync.path == discovery.path == "roms"
    common = dict(order_by="id", order_dir="asc", group_by_meta_id="false",
                  with_files="false", with_total="true")
    assert dict(parse_qsl(sync.query)) == dict(
        common, limit="500", offset="0", with_rom_id_index="true", with_provider_metadata="true")
    assert dict(parse_qsl(discovery.query)) == dict(
        common, limit="1000", offset="1000", platform_ids="7",
        with_rom_id_index="false", with_provider_metadata="false")


@pytest.mark.parametrize("platform,path", [(7, "roms/filter-values?platform_ids=7"), (None, "roms/filter-values")])
def test_filter_choices_scope(client, platform, path):
    with patch.object(client, "api") as api:
        client.game_filter_choices(platform)
        api.assert_called_once_with(path)


def test_explicit_lookup_encodes_repeated_ids(client):
    with patch.object(client, "api", return_value={"items": []}) as api:
        client.games_by_ids((7, 2), with_provider_metadata=True)
        api.assert_called_once_with("roms?rom_ids=7&rom_ids=2&with_provider_metadata=true"
                                    "&with_files=false&limit=2&group_by_meta_id=false")


@pytest.mark.usefixtures("loopback_http")
class TransportTests(unittest.TestCase):
    def setUp(self):
        fixture = self
        self.accepted = 0
        self.requests = []
        self.auth = []
        self.closed = Event()
        self.finish_body = Event()
        self.addCleanup(self.finish_body.set)
        self.partial = Event()
        self.resume = Event()
        self.addCleanup(self.resume.set)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            disable_nagle_algorithm = True

            def finish(self):
                super().finish()
                fixture.closed.set()

            def do_GET(self):
                fixture.auth.append(self.headers.get("Authorization"))
                if self.path.endswith("/disconnect") and self.path not in fixture.requests:
                    fixture.requests.append(self.path)
                    self.close_connection = True
                    return
                fixture.requests.append(self.path)
                if self.path.startswith("/api/ok"):
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"[]")
                    return
                if self.path == "/malformed":
                    self.wfile.write(b"invalid status\r\n\r\n")
                    self.close_connection = True
                    return
                if self.path in ("/api/platforms", "/api/roms/slow", "/assets/slow"):
                    self.send_response(200)
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b"[")
                    fixture.partial.set()
                    if self.path != "/api/roms/slow":
                        fixture.resume.wait(3)
                        self.wfile.write(b" ")
                    if self.path != "/assets/slow":
                        fixture.finish_body.wait(3)
                        self.close_connection = True
                    return
                if self.path.startswith("/assets/cover?"):
                    if self.headers.get("If-None-Match") == '"image"':
                        self.send_response(304)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("ETag", '"image"')
                    self.send_header("Last-Modified", "Mon, 01 Jan 2024 00:00:00 GMT")
                    self.send_header("Content-Length", "5")
                    self.end_headers()
                    self.wfile.write(b"image")
                    return
                body = b"x" * 20 if self.path == "/large" else self.path.encode()
                self.send_response(500 if self.path == "/fail" else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.path.endswith("/truncated"):
                    self.close_connection = True
                    body = body[:-1]
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            def get_request(self):
                connection = super().get_request()
                fixture.accepted += 1
                return connection

        self.server = self.enterContext(loopback_server(Handler, Server))
        self.url = f"https://127.0.0.1:{self.server.server_port}"
        self.client = RommClient(self.url, "synthetic-token")
        self.addCleanup(self.client.close)

    def test_conditional_artwork_get_keeps_full_url_and_reuses_connection_after_304(self):
        first, second = "/assets/cover?ts=1", "/assets/cover?ts=2"
        data, tag, modified = self.client.read_artwork(first, None, {})
        self.assertEqual((data, tag, modified), (b"image", '"image"', "Mon, 01 Jan 2024 00:00:00 GMT"))
        self.assertEqual(self.client.read_artwork(second, None, {"If-None-Match": tag}),
                         (None, None, None))
        self.assertEqual(self.client.read("/next", 100), b"/next")
        self.assertEqual(self.requests, [first, second, "/next"])
        self.assertEqual(self.accepted, 1)

    def test_cover_cache_and_timings_do_not_log_credentials_or_query(self):
        path = "/assets/cover?ts=private-query"
        self.client.api("ok")
        with (TemporaryDirectory() as cache, patch.dict("os.environ", {"XDG_CACHE_HOME": cache}),
              self.assertLogs("rommfolio.performance", level="DEBUG") as logs):
            file = cover_path(artwork_root(), 1)
            self.assertIsNone(cached_cover(file))
            self.enterContext(patch("rommfolio.romm.artwork.image_frame"))
            _sync_image(self.client, file, (path,), False, None)
            self.assertEqual(Path(cached_cover(file)).read_bytes(), b"image")
            self.assertEqual(cached_cover(file), str(file))
        self.assertEqual(self.requests, ["/api/ok", path])
        self.assertEqual(self.accepted, 1)
        output = "\n".join(logs.output)
        for field in ("bytes=5", "reused=True", "pool_ms=", "headers_ms="):
            self.assertIn(field, output)
        self.assertNotIn("synthetic-token", output)
        self.assertNotIn("private-query", output)
        self.assertNotIn("/assets/cover", output)

    def test_screenshot_transport_requests_server_asset_on_every_call(self):
        path = "/assets/game shots/1.png"
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"XDG_CACHE_HOME": directory}):
            self.assertEqual(self.client.screenshot(path), b"/assets/game%20shots/1.png")
            self.assertEqual(self.client.screenshot(path), b"/assets/game%20shots/1.png")
            self.assertEqual(list(Path(directory).iterdir()), [])
            with self.assertRaises(ValueError):
                self.client.screenshot("https://external.example/screenshot.png")
        self.assertEqual(self.requests, ["/assets/game%20shots/1.png"] * 2)

    def test_invalid_targets_and_header_overrides_never_reach_the_server(self):
        for path in ("https://other.example/a", "//other.example/a", "/assets/%2e%2e/api"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.client.read(path, 100)
                with self.assertRaises(ValueError):
                    self.client.read_artwork(path, None, {})
                with self.assertRaises(ValueError):
                    self.client.screenshot(path)
        with self.assertRaises(ValueError):
            self.client.read_artwork("/assets/a", None, {"Authorization": "other"})
        with self.assertRaises(ValueError):
            self.client.stream_media("/api/roms/../../users", BytesIO(), Event(), lambda *_: None)
        self.assertEqual(self.accepted, 0)

    def test_stale_connection_get_is_retried_once_on_fresh_connection(self):
        self.assertEqual(self.client.read("/warm", 1024), b"/warm")
        with self.assertLogs("rommfolio.performance", level="DEBUG") as logs:
            self.assertEqual(self.client.read("/disconnect", 1024), b"/disconnect")
        self.assertEqual(self.accepted, 2)
        self.assertEqual(self.requests, ["/warm", "/disconnect", "/disconnect"])
        self.assertIn("attempt=2", "\n".join(logs.output))

    def test_fresh_disconnect_and_malformed_status_are_not_retried(self):
        with self.assertRaises(ConnectionError):
            self.client.read("/disconnect", 100)
        self.client.read("/warm", 100)
        with self.assertRaises(ConnectionError):
            self.client.read("/malformed", 100)
        self.assertEqual(self.requests, ["/disconnect", "/warm", "/malformed"])

    def test_stream_does_not_retry_a_stale_socket(self):
        self.client.read("/warm", 100)
        with self.assertRaises(ConnectionError):
            self.client.stream_media("/api/roms/disconnect", BytesIO(), Event(), lambda *_: None)
        self.assertEqual(self.requests, ["/warm", "/api/roms/disconnect"])

    def test_http_error_does_not_retry_and_discards_connection(self):
        self.client.read("/warm", 1024)
        with self.assertRaises(RommHttpError):
            self.client.read("/fail", 1024)
        self.assertEqual(self.requests, ["/warm", "/fail"])
        self.client.read("/next", 100)
        self.assertEqual(self.accepted, 2)

    def test_cancel_partial_cover_discards_socket_and_preserves_cached_file(self):
        cancel = Event()
        with TemporaryDirectory() as cache, ThreadPoolExecutor(1) as pool:
            file = Path(cache) / "covers" / "1"
            file.parent.mkdir(parents=True)
            file.write_bytes(b"previous")
            fetch = pool.submit(_sync_image, self.client, file, ("/assets/slow",), True, cancel)
            self.assertTrue(self.partial.wait(2))
            cancel.set()
            self.resume.set()
            with self.assertRaises(DownloadCancelled):
                fetch.result(timeout=2)
            # The server keeps the body open until the client disconnects.
            self.assertTrue(self.closed.wait(2))
            self.assertEqual(file.read_bytes(), b"previous")
            self.assertEqual(list(file.parent.iterdir()), [file])
        self.assertEqual(self.client.read("/next", 100), b"/next")
        self.assertEqual(self.requests, ["/assets/slow", "/next"])
        self.assertEqual(self.accepted, 2)

    def test_oversized_response_discards_partially_read_connection(self):
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.client.read("/large", 10)
        self.assertEqual(self.client.read("/next", 1024), b"/next")
        self.assertEqual(self.accepted, 2)

    def test_canceled_request_is_not_sent_or_retried(self):
        self.client.read("/warm", 1024)
        cancel = Event()
        cancel.set()
        with self.assertRaises(DownloadCancelled):
            self.client.read("/cancel", 1024, cancel)
        self.assertEqual(self.requests, ["/warm"])

    def test_truncated_stream_is_not_retried_or_reused(self):
        self.client.read("/warm", 100)
        with self.assertRaises(ConnectionError):
            self.client.stream_media("/api/roms/truncated", BytesIO(), Event(), lambda *_: None)
        self.client.read("/next", 100)
        self.assertEqual(self.requests, ["/warm", "/api/roms/truncated", "/next"])
        self.assertEqual(self.accepted, 2)

    def test_cancel_catalogue_during_small_reads_is_scoped_to_worker(self):
        cancel = Event()
        with ThreadPoolExecutor(1) as pool:
            sync = pool.submit(sync_catalogue, self.client, cancel=cancel)
            try:
                self.assertTrue(self.partial.wait(2))
                cancel.set()
                self.resume.set()
                self.assertEqual(self.client.api("ok-other"), [])
                with self.assertRaises(DownloadCancelled):
                    sync.result(timeout=2)
                self.assertEqual(pool.submit(self.client.api, "ok-next").result(timeout=2), [])
            finally:
                self.finish_body.set()
        self.assertEqual(self.requests, ["/api/platforms", "/api/ok-other", "/api/ok-next"])

    def test_read_timeout_after_partial_write_discards_socket_and_returns_slot(self):
        with patch("rommfolio.romm.client.POOL_SIZE", 1), patch("rommfolio.romm.client.READ_TIMEOUT", 0.2):
            client = RommClient(self.url, "token")
        self.addCleanup(client.close)
        output = BytesIO()
        try:
            with self.assertRaisesRegex(TimeoutError, "RomM request timed out"):
                client.stream_media("/api/roms/slow", output, Event(), lambda *_: None)
        finally:
            self.finish_body.set()
        self.assertEqual(output.getvalue(), b"[")
        self.assertEqual(client.read("/next", 100), b"/next")
        self.assertEqual(self.requests, ["/api/roms/slow", "/next"])
        self.assertEqual(self.accepted, 2)

    def test_workers_share_connections_across_request_types(self):
        self.client.read_artwork("/assets/art", None, {})
        with ThreadPoolExecutor(1) as pool:
            self.assertEqual(pool.submit(self.client.screenshot, "/assets/shot").result(), b"/assets/shot")
        output = BytesIO()
        args = output, Event(), lambda *_: None
        self.client.stream_media("/assets/romm/resources/a", *args)
        for i in (1, 2):
            path = f"/api/roms/1/content/a?file_ids={i}"
            self.client.stream_rom({"id": 1, "fs_name": "a"}, *args,
                                   file={"id": i, "file_size_bytes": len(path)})
        self.client.read("/api/next", 100)
        self.assertEqual(self.accepted, 1)
        self.assertEqual(len(self.requests), 6)

    def test_sessions_do_not_share_connections_or_credentials(self):
        self.client.read("/first", 100)
        self.client.close()
        self.assertTrue(self.closed.wait(2))
        with self.assertRaises(ConnectionError):
            self.client.read("/retired", 100)
        other = RommClient(self.url, "replacement")
        self.addCleanup(other.close)
        other.read("/second", 100)
        self.assertEqual(self.auth, ["Bearer synthetic-token", "Bearer replacement"])
        self.assertEqual(self.accepted, 2)

    def test_sync_leaves_capacity_for_visible_images_and_user_transfers(self):
        self.enterContext(patch("rommfolio.romm.client.BACKGROUND_LIMIT", 1))
        with patch("rommfolio.romm.client.POOL_SIZE", 2):
            client = RommClient(self.url, "token")
        self.addCleanup(client.close)
        cancel, queued_cancel = Event(), Event()

        def bulk():
            with background_requests(queued_cancel):
                return client.read_artwork("/assets/bulk", queued_cancel, {})

        with ThreadPoolExecutor(2) as pool:
            sync = pool.submit(sync_catalogue, client, cancel=cancel)
            try:
                self.assertTrue(self.partial.wait(2))
                queued = pool.submit(bulk)
                with self.assertRaises(TimeoutError):
                    queued.result(timeout=0.2)
                self.assertEqual(client.screenshot("/assets/shot"), b"/assets/shot")
                output = BytesIO()
                client.stream_media("/api/roms/user", output, Event(), lambda *_: None)
                self.assertEqual(output.getvalue(), b"/api/roms/user")
                queued_cancel.set()
                with self.assertRaises(DownloadCancelled):
                    queued.result(timeout=2)
                self.assertEqual(self.requests, ["/api/platforms", "/assets/shot", "/api/roms/user"])
            finally:
                cancel.set()
                self.resume.set()
                self.finish_body.set()
            with self.assertRaises(DownloadCancelled):
                sync.result(timeout=2)
        queued_cancel.clear()
        self.assertEqual(bulk()[0], b"/assets/bulk")

    def test_pool_limits_concurrent_transfers_and_releases_after_failure(self):
        with patch("rommfolio.romm.client.POOL_SIZE", 1):
            client = RommClient(self.url, "token")
        self.addCleanup(client.close)
        started, release, cancel = Event(), Event(), Event()

        def pause(*_):
            started.set()
            release.wait(3)
            raise OSError("write failed")

        with ThreadPoolExecutor(2) as pool:
            stream = pool.submit(client.stream_media, "/api/roms/1", BytesIO(), Event(), pause)
            try:
                self.assertTrue(started.wait(2))
                with patch("rommfolio.romm.client.POOL_TIMEOUT", 0.05), self.assertRaisesRegex(
                        TimeoutError, "waiting for a RomM connection"):
                    client.read("/busy", 100)
                queued = pool.submit(client.read, "/queued", 100, cancel)
                with self.assertRaises(TimeoutError):
                    queued.result(timeout=0.2)
                cancel.set()
                with self.assertRaises(DownloadCancelled):
                    queued.result(timeout=2)
                self.assertEqual(self.requests, ["/api/roms/1"])
            finally:
                release.set()
            with self.assertRaisesRegex(OSError, "write failed"):
                stream.result()
        self.assertEqual(client.read("/next", 100), b"/next")
        self.assertEqual(self.accepted, 2)
