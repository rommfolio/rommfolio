"""Exercise response framing against an HTTP/1.1 peer, including malformed replies."""
import gzip
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from io import BytesIO
from threading import Event
from time import monotonic
from unittest.mock import Mock

import pytest
from _loopback import loopback_server

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.client import ResponseTooLarge, RommClient, RommHttpError


@pytest.fixture
def response_server(loopback_http):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append((self.path, self.headers.get("Accept-Encoding")))
            status, headers, body = self.server.reply
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with loopback_server(Handler) as server:
        client = RommClient(f"https://127.0.0.1:{server.server_port}/my server/", "secret")
        try:
            yield server, client, requests
        finally:
            client.close()


@pytest.mark.parametrize("headers,body", [
    ([], b"abc"),
    ([("Content-Length", "5")], b"abc"),
    ([("Content-Length", "+3")], b"abc"),
    ([("Content-Length", "3"), ("Content-Length", "3")], b"abc"),
    ([("Content-Length", "3"), ("Content-Encoding", "gzip")], b"abc"),
    ([("Transfer-Encoding", "chunked"), ("Content-Length", "3")], b"3\r\nabc\r\n0\r\n\r\n"),
    ([("Transfer-Encoding", "chunked")], b"3\r\nabc\r\n"),
    ([("Transfer-Encoding", "chunked")], b"0\r\n\r\n"),
])
def test_media_rejects_invalid_framing_or_encoding(response_server, headers, body):
    server, client, requests = response_server
    server.reply = 200, headers, body
    with pytest.raises((ValueError, ConnectionError)):
        client.stream_media("/api/roms/1", BytesIO(), Event(), Mock())
    assert requests == [("/my%20server/api/roms/1", "identity")]


def test_chunked_media_reports_unknown_total_and_streams_original_bytes(response_server):
    server, client, requests = response_server
    server.reply = 200, [("Transfer-Encoding", "chunked")], b"2\r\nab\r\n1\r\nc\r\n0\r\n\r\n"
    output, updates = BytesIO(), []
    client.stream_media("/assets/romm/resources/a", output, Event(),
                        lambda n, total: updates.append((n, total)))
    assert requests == [("/my%20server/assets/romm/resources/a", "identity")]
    assert output.getvalue() == b"abc"
    assert updates[0] == (0, None) and updates[-1] == (3, None)


def test_rom_length_mismatch_fails_before_writing(response_server):
    server, client, _ = response_server
    server.reply = 200, [("Content-Length", "3")], b"abc"
    game = {"id": 1, "fs_name": "test", "files": [{"file_size_bytes": 4}]}
    output = BytesIO()
    with pytest.raises(ValueError, match="manifest"):
        client.stream_rom(game, output, Event(), Mock())
    assert not output.getvalue()


def test_redirects_are_not_followed_for_gets_or_transfers(response_server):
    server, client, requests = response_server
    server.reply = 302, [("Location", "/other"), ("Content-Length", "0")], b""
    with pytest.raises(RommHttpError) as error:
        client.api("platforms")
    assert error.value.status == 302
    with pytest.raises(RommHttpError) as error:
        client.stream_media("/api/roms/1", BytesIO(), Event(), Mock())
    assert error.value.status == 302
    assert requests == [("/my%20server/api/platforms", "gzip"),
                        ("/my%20server/api/roms/1", "identity")]


def test_gzip_wire_limit_applies_even_when_decoded_body_is_small(response_server):
    server, client, _ = response_server
    # An unterminated gzip filename consumes wire bytes without producing output.
    body = b"\x1f\x8b\x08\x08" + bytes(6) + b"x" * 65536
    server.reply = 200, [("Content-Encoding", "gzip")], body
    with pytest.raises(ResponseTooLarge):
        client.read("/api/roms", 1)


def test_gzip_limit_applies_to_decoded_bytes(response_server):
    server, client, _ = response_server
    data = b"a" * 100000
    server.reply = 200, [("Content-Encoding", "gzip")], gzip.compress(data)
    assert client.read("/api/roms", len(data)) == data
    with pytest.raises(ResponseTooLarge):
        client.read("/api/roms", len(data) - 1)


@pytest.mark.parametrize("body", [
    b"not gzip",
    gzip.compress(b"data")[:-1],
    gzip.compress(b"data") + b"junk",
    gzip.compress(b"data") * 2,
], ids=["invalid", "truncated", "trailing", "second-member"])
def test_invalid_gzip_is_not_retried(response_server, body):
    server, client, requests = response_server
    server.reply = 200, [("Content-Encoding", "gzip")], body
    with pytest.raises(ValueError, match="gzip"):
        client.read("/api/roms", 100)
    assert requests == [("/my%20server/api/roms", "gzip")]


@pytest.mark.parametrize("headers,body,error", [
    ([("Content-Encoding", "br")], b"abc", ValueError),
    ([("Content-Length", "4")], b"abc", ConnectionError),
    ([("Transfer-Encoding", "chunked")], b"3\r\nabc\r\n", ConnectionError),
    ([("Transfer-Encoding", "chunked")], b"5\r\nabcde\r\n0\r\n\r\n", ResponseTooLarge),
])
def test_bounded_get_rejects_invalid_response(response_server, headers, body, error):
    server, client, _ = response_server
    server.reply = 200, headers, body
    with pytest.raises(error):
        client.read("/api/roms", 4)


def test_rom_media_and_artwork_share_one_speed_limit(response_server):
    server, client, _ = response_server
    data = b"x" * 2000
    server.reply = 200, [("Content-Length", str(len(data)))], data
    client.download_limit = 10_000
    game = {"id": 1, "fs_name": "test", "files": [{"file_size_bytes": len(data)}]}
    rom, media = BytesIO(), BytesIO()
    start = monotonic()
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(client.stream_rom, game, rom, Event(), Mock())
        second = pool.submit(client.stream_media, "/api/roms/1", media, Event(), Mock())
        artwork, _, _ = client.read_artwork("/assets/cover", Event(), {})
        first.result()
        second.result()
    assert monotonic() - start >= 0.54  # 6000 bytes at 10 KB/s, less one read of credit.
    assert rom.getvalue() == media.getvalue() == artwork == data


@pytest.mark.parametrize("cancel_download", [False, True])
def test_limit_changes_and_cancellation_during_transfer(response_server, cancel_download):
    server, client, _ = response_server
    data = b'{"id":1}'
    server.reply = 200, [("Content-Length", str(len(data)))], data
    client.download_limit = 1
    output, started, cancel = BytesIO(), Event(), Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(client.stream_media, "/api/roms/1", output, cancel, lambda *_: started.set())
        try:
            assert started.wait(2)
            assert pool.submit(client.api, "platforms").result(timeout=2) == {"id": 1}
            assert not stream.done()
            if cancel_download:
                cancel.set()
                with pytest.raises(DownloadCancelled):
                    stream.result(timeout=2)
            else:
                client.download_limit = 0
                stream.result(timeout=2)
                assert output.getvalue() == data
        finally:
            client.download_limit = 0
