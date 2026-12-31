"""Read-only RomM API over direct HTTPS."""
import hashlib
import json
import os
import ssl
import zlib
from collections import deque
from contextlib import closing, contextmanager
from contextvars import ContextVar
from itertools import islice
from pathlib import Path
from struct import unpack_from
from threading import Condition, Lock
from time import monotonic
from urllib.parse import quote, unquote, urlencode, urlsplit

from urllib3 import HTTPSConnectionPool, Timeout
from urllib3.exceptions import EmptyPoolError, HTTPError, NewConnectionError, SSLError
from urllib3.exceptions import TimeoutError as HTTPTimeoutError

from ..library.results import DownloadCancelled
from ..performance import log

DEFAULT_BATCH_SIZE = 48
MAX_GAMES_PER_REQUEST = 1000
BULK_WORKERS = 4
VIEWPORT_WORKERS = 4
BACKGROUND_LIMIT = BULK_WORKERS + 1  # Allow a concurrent catalogue request.
POOL_SIZE = BACKGROUND_LIMIT + VIEWPORT_WORKERS + 1  # One active user transfer.
POOL_TIMEOUT = 12
CONNECT_TIMEOUT = 12
READ_TIMEOUT = 12
DEFAULT_SCREENSHOT_LIMIT = 512_000_000
MAX_SCREENSHOT_BYTES = 16 * 1024 * 1024
MAX_ARTWORK_BYTES = 4 * 1024 * 1024


_request_cancel = ContextVar("request_cancel", default=None)
_background = ContextVar("background", default=False)


@contextmanager
def background_requests(cancel=None):
    token = _background.set(True)
    try:
        with request_cancellation(cancel):
            yield
    finally:
        _background.reset(token)


@contextmanager
def request_cancellation(cancel):
    """Scope nested API calls to this worker, never the shared client."""
    token = _request_cancel.set(cancel)
    try:
        yield
    finally:
        _request_cancel.reset(token)


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()


def _read_chunk(response, size, cancel):
    # read() can keep filling the buffer indefinitely on a trickling peer.
    _check_cancel(cancel)
    chunk = response.read1(size)
    _check_cancel(cancel)
    return chunk


# Serialize reset with final catalogue and artwork writes, never network requests.
cache_publication = Lock()


def check_cache(client, epoch):
    if epoch is not RommClient.current_epoch or (isinstance(client, RommClient) and client.cache_epoch is not epoch):
        raise DownloadCancelled()


def cache_directory():
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "rommfolio"


def artwork_root():
    return cache_directory() / "artwork"


def image_cache_path(category, key):
    return artwork_root() / category / hashlib.sha256(key.encode()).hexdigest()


def icon_paths(slug, fs_slug):
    names = []
    for value in (slug, fs_slug):
        name = (value or "").strip().lower()
        if name and "/" not in name and name not in names:
            names.append(name)
    if not names:
        return ()
    if "default" not in names:
        names.append("default")
    return tuple(f"/assets/platforms/{quote(name, safe='')}.{ext}"
                 for name in names for ext in ("svg", "ico"))


def icon_filename(paths):
    return hashlib.sha256(json.dumps(paths).encode()).hexdigest()


def icon_cache_path(paths):
    return artwork_root() / "platform-icons" / icon_filename(paths)


class ResponseTooLarge(ValueError):
    pass


def _response_length(response):
    length = response.headers.get("Content-Length")
    transfer = response.headers.get("Transfer-Encoding")
    if transfer is not None and (length is not None or transfer.lower() != "chunked"
                                 or not response.chunked):
        raise ValueError("Invalid RomM response framing")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise ValueError("Invalid RomM response length")
        return int(length)
    return None


class _Bandwidth:
    """Reserve time on one shared timeline, without holding a lock during I/O."""

    def __init__(self):
        self.rate = 0
        self.deadline = 0
        self.changed = Condition()

    def set_rate(self, rate):
        with self.changed:
            if self.rate != rate:
                self.rate = rate
                self.deadline = monotonic()
                self.changed.notify_all()

    def read(self, response, size, cancel):
        rate = self.rate
        if not rate:
            return _read_chunk(response, size, cancel)
        # Keep read-ahead small even at low rates. Charge actual wire bytes,
        # not the requested size: read1 often returns short TLS records.
        chunk = _read_chunk(response, min(size, max(1, rate // 20)), cancel)
        if not chunk:
            return chunk
        with self.changed:
            if rate != self.rate:
                return chunk
            # Allow up to 50 ms of credit for I/O and scheduler delays.
            deadline = max(self.deadline, monotonic() - 0.05) + len(chunk) / rate
            self.deadline = deadline
            while self.rate == rate and (delay := deadline - monotonic()) > 0:
                self.changed.wait(min(delay, 0.1))
                _check_cancel(cancel)
        return chunk


def _chunks(response, cancel, remaining, block_size, bandwidth):
    # Probe one byte beyond the limit even without Content-Length.
    while True:
        size = block_size if remaining is None else min(block_size, remaining + 1)
        chunk = bandwidth.read(response, size, cancel) if bandwidth else _read_chunk(response, size, cancel)
        if not chunk:
            return
        if remaining is not None:
            remaining -= len(chunk)
            if remaining < 0:
                raise ResponseTooLarge("RomM response exceeds the size limit")
        yield chunk


def _read_body(response, limit, cancel, bandwidth):
    encoding = response.headers.get("Content-Encoding", "identity").lower()
    if encoding not in ("gzip", "identity"):
        raise ValueError("Unsupported RomM response encoding")
    wire_limit = limit + (64 * 1024 if encoding == "gzip" else 0)
    length = _response_length(response)
    if length is not None and length > wire_limit:
        raise ResponseTooLarge("RomM response exceeds the size limit")

    # Automatic decoding can't enforce both byte budgets or require exactly
    # one complete gzip member. Bound expansion before allocating the output.
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
    data = bytearray()
    for chunk in _chunks(response, cancel, wire_limit, 64 * 1024, bandwidth):
        if decoder:
            try:
                chunk = decoder.decompress(chunk, limit + 1 - len(data))
            except zlib.error as exc:
                raise ValueError("Invalid gzip response") from exc
            if decoder.unused_data:
                raise ValueError("Trailing gzip data")
            if len(data) + len(chunk) > limit:
                raise ResponseTooLarge("RomM response exceeds the size limit")
        data.extend(chunk)
    if decoder and not decoder.eof:
        raise ValueError("Incomplete gzip data")
    return bytes(data)


def _server_path(path):
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return False
    decoded = unquote(path.partition("?")[0])
    return ("\\" not in decoded and decoded.isprintable()
            and not any(part in (".", "..") for part in decoded.split("/")))


def is_romm_asset(path):
    return _server_path(path) and path.startswith("/assets/")


def unwrap_png_icon(data):
    """Glycin's ICO loader rejects embedded RGB PNGs. Decode the largest PNG directly."""
    png_header = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(b"\x00\x00\x01\x00") or len(data) < 6:
        return data
    count, = unpack_from("<H", data, 4)
    directory_end = 6 + count * 16
    if directory_end > len(data):
        return data
    best = None
    best_area = 0
    for entry in range(6, directory_end, 16):
        width, height, _, _, _, _, length, start = unpack_from("<BBBBHHII", data, entry)
        end = start + length
        area = (width or 256) * (height or 256)
        if (area > best_area and directory_end <= start and end <= len(data)
                and data.startswith(png_header, start, end)):
            best = data[start:end]
            best_area = area
    return best if best is not None else data


class RommHttpError(ValueError):
    def __init__(self, status, reason):
        super().__init__(f"RomM returned HTTP {status}: {reason}")
        self.status = status


def server_address(server):
    url = urlsplit(server.strip())
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment):
        raise ValueError("Enter an HTTPS server URL without credentials, query or fragment.")
    return url.hostname, url.port if url.port is not None else 443, quote(url.path.rstrip("/"), safe="/%")


class _RommPool(HTTPSConnectionPool):
    def _make_request(self, conn, method, url, *, timing, **kwargs):
        # Inspect the checked-out socket before urllib3 connects it. Pool-wide
        # counters cannot distinguish reuse by concurrent requests.
        timing["acquired"] = monotonic()
        timing["reused"] = not conn.is_closed
        _check_cancel(_request_cancel.get())
        try:
            return super()._make_request(conn, method, url, **kwargs)
        except ConnectionError:
            # Identify a dropped socket before urllib3 wraps it like other
            # protocol failures (e.g. a malformed HTTP status line).
            timing["stale"] = timing["reused"]
            raise

    def _validate_conn(self, conn):
        super()._validate_conn(conn)
        # Cancellation during DNS, TCP or TLS setup must precede the GET.
        _check_cancel(_request_cancel.get())


class RommClient:
    # Process-local only. A URL reset invalidates even workers holding old clients.
    current_epoch = object()

    def __init__(self, server, token):
        self.host, self.port, self.base_path = server_address(server)
        # http.client includes the entire header value in validation errors.
        if not token or not all("!" <= char <= "~" for char in token):
            raise ValueError("Enter only the RomM client API token, without spaces or line breaks.")
        self.server = f"{self.host}:{self.port}{self.base_path}"
        self.token = token
        self.cache_epoch = RommClient.current_epoch
        self.catalogue_revision = None
        self.visibility_revision = None
        self.memory_catalogue = None
        self.artwork_loaders = {}
        self.artwork_changed = Condition()
        self.artwork_pending = {}
        self.invalid_images = set()
        self.missing_covers = {}
        self.cache_stats = None, None
        self.shot_stats_stamp = None
        self.screenshot_stamp = None
        self.screenshot_limit = DEFAULT_SCREENSHOT_LIMIT
        self._bandwidth = _Bandwidth()
        self.low_space = False
        self.on_low_space = None
        self._background_queue = deque()
        self._background_changed = Condition()
        self.on_connection_error = None
        context = ssl.create_default_context()
        context.hostname_checks_common_name = False
        self._pool = _RommPool(
            self.host, self.port, ssl_context=context,
            maxsize=POOL_SIZE, block=True, retries=False,
            timeout=Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT))

    @property
    def download_limit(self):
        return self._bandwidth.rate

    @download_limit.setter
    def download_limit(self, rate):
        self._bandwidth.set_rate(rate)

    def close(self):
        self.cache_epoch = None
        self._pool.close()

    def watch_artwork(self, loader, covers):
        with self.artwork_changed:
            if covers is None:
                self.artwork_loaders.pop(loader, None)
            elif self.artwork_loaders.get(loader) != covers:
                self.artwork_loaders[loader] = covers
                self.artwork_changed.notify_all()

    def read(self, path, limit, cancel=None):
        if not _server_path(path):
            raise ValueError("Invalid RomM request path")
        return self._get(path, limit, cancel)[0]

    def read_artwork(self, path, cancel, validators):
        if not is_romm_asset(path):
            raise ValueError("RomM artwork is not a server asset")
        if validators and validators.keys() - {"If-None-Match", "If-Modified-Since"}:
            raise ValueError("Invalid RomM artwork validators")
        return self._get(quote(path, safe="/?=&%:+"), MAX_ARTWORK_BYTES, cancel, validators)

    @contextmanager
    def _admission(self, cancel):
        # Count queue time against the same deadline as the urllib3 pool.
        deadline = monotonic() + POOL_TIMEOUT

        def wait_time():
            _check_cancel(cancel)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for a RomM connection")
            return min(0.1, remaining) if cancel is not None else remaining

        if not _background.get():
            yield wait_time
            return

        # A semaphore lets fast bulk workers repeatedly jump ahead of a
        # waiting page. Admit the first N requests in arrival order instead.
        ticket = object()
        with self._background_changed:
            self._background_queue.append(ticket)
        try:
            with self._background_changed:
                while ticket not in islice(self._background_queue, BACKGROUND_LIMIT):
                    self._background_changed.wait(wait_time())
            yield wait_time
        finally:
            with self._background_changed:
                self._background_queue.remove(ticket)
                self._background_changed.notify_all()

    def _open(self, path, headers, wait_time, timing):
        while True:
            try:
                return self._pool.urlopen(
                    "GET", self.base_path + path, headers=headers, redirect=False,
                    preload_content=False, decode_content=False, enforce_content_length=True,
                    pool_timeout=wait_time(), timing=timing)
            except EmptyPoolError:
                continue

    @contextmanager
    def _response(self, path, cancel, encoding, validators=None, timing=None):
        headers = {"Authorization": f"Bearer {self.token}", "Accept-Encoding": encoding}
        if validators:
            headers.update(validators)
        try:
            with self._admission(cancel) as wait_time:
                with request_cancellation(cancel):
                    response = self._open(path, headers, wait_time, timing if timing is not None else {})
                try:
                    # At EOF urllib3 releases automatically. On early exit,
                    # close the unread socket before returning its slot.
                    with closing(response):
                        _check_cancel(cancel)
                        yield response
                finally:
                    response.release_conn()
        except HTTPError as exc:
            _check_cancel(cancel)
            if isinstance(exc, SSLError):
                raise ConnectionError(f"RomM TLS connection failed: {exc}") from exc
            if isinstance(exc, HTTPTimeoutError) and not isinstance(exc, NewConnectionError):
                raise TimeoutError("RomM request timed out") from exc
            raise ConnectionError("RomM connection failed") from exc

    def _get(self, path, limit, cancel, validators=None):
        for attempt in range(2):
            started = monotonic()
            timing = {}
            size = 0
            status = None
            try:
                with self._response(path, cancel, "gzip", validators, timing) as response:
                    timing["headers"] = monotonic()
                    status = response.status
                    if status == 304 and validators:
                        _read_chunk(response, 1, cancel)
                        data = None
                    elif status == 200:
                        bandwidth = self._bandwidth if path.startswith("/assets/") else None
                        data = _read_body(response, limit, cancel, bandwidth)
                        size = len(data)
                    else:
                        raise RommHttpError(status, response.reason)
                    return data, response.headers.get("ETag"), response.headers.get("Last-Modified")
            except RommHttpError as exc:
                if self.on_connection_error and exc.status == 401:
                    self.on_connection_error(exc)
                raise
            except OSError as exc:
                _check_cancel(cancel)
                if not attempt and timing.get("stale"):
                    continue
                if self.on_connection_error:
                    self.on_connection_error(exc)
                raise
            finally:
                log.debug(
                    "http kind=%s status=%s bytes=%d reused=%s attempt=%d "
                    "pool_ms=%s headers_ms=%s total_ms=%.1f",
                    "api" if path.startswith("/api/") else "asset", status, size, timing.get("reused"), attempt + 1,
                    *[f"{(timing[key] - started) * 1000:.1f}" if key in timing else "none"
                      for key in ("acquired", "headers")],
                    (monotonic() - started) * 1000)

    def api(self, path):
        return json.loads(self.read("/api/" + path, 16 * 1024 * 1024, _request_cancel.get()))

    def platforms(self):
        """Fetch and normalize the platform list."""
        platforms = self.api("platforms")
        if not isinstance(platforms, list):
            raise ValueError("The server did not return a RomM platform list.")
        try:
            rows = [{"title": p.get("display_name") or p["name"], "id": p["id"],
                     "fs_slug": p.get("fs_slug"),
                     "icon_slugs": (p.get("slug"), p.get("fs_slug")), "count": p.get("rom_count"),
                     "family_name": p.get("family_name"), "family_slug": p.get("family_slug"),
                     "category": p.get("category"), "generation": p.get("generation")}
                    for p in platforms]
            if (any(type(p["id"]) is not int or not isinstance(p["title"], str) for p in rows)
                    or len({p["id"] for p in rows}) != len(rows)):
                raise TypeError
            return rows
        except (AttributeError, KeyError, TypeError):
            raise ValueError("The server returned an invalid RomM platform list.") from None

    def games(self, platform, offset, *, limit, with_ids=False, with_provider_metadata=False):
        params = dict(limit=limit, offset=offset, order_by="id", order_dir="asc",
                      group_by_meta_id="false", with_files="false",
                      with_total="true" if platform is not None or with_ids else "false",
                      with_rom_id_index="true" if with_ids else "false",
                      with_provider_metadata="true" if with_provider_metadata else "false")
        if platform is not None:
            params["platform_ids"] = platform
        return self.api("roms?" + urlencode(params, doseq=True))

    def game_filter_choices(self, platform):
        path = "roms/filter-values"
        if platform is not None:
            path += "?" + urlencode({"platform_ids": platform})
        return self.api(path)

    def games_by_ids(self, ids, *, with_provider_metadata=False, with_files=False):
        params = {"rom_ids": ids, "with_provider_metadata": "true" if with_provider_metadata else "false"}
        params.update(with_files="true" if with_files else "false", limit=len(ids), group_by_meta_id="false")
        items = self.api("roms?" + urlencode(params, doseq=True))["items"]
        visible = set(ids)
        return [row for row in items if row["id"] in visible and not (row.get("rom_user") or {}).get("hidden")]

    def stream_rom(self, game, output, cancel, progress, file=None):
        """Stream original content in bounded chunks; never follow HTTP redirects."""
        path = f"/api/roms/{game['id']}/content/{quote(game['fs_name'], safe='')}"
        if file is not None:
            path += "?" + urlencode({"file_ids": file["id"]})
        expected = (file if file is not None else game["files"][0])["file_size_bytes"]
        self._stream(path, output, cancel, progress, expected)

    def stream_media(self, path, output, cancel, progress):
        if not _server_path(path) or not path.startswith(("/assets/romm/resources/", "/api/roms/")):
            raise ValueError("Invalid RomM media path")
        self._stream(path, output, cancel, progress, None)

    def _stream(self, path, output, cancel, progress, expected):
        try:
            with self._response(path, cancel, "identity") as response:
                self._copy_stream(response, output, cancel, progress, expected)
        except (ConnectionError, TimeoutError, RommHttpError) as exc:
            if self.on_connection_error and not cancel.is_set() and getattr(exc, "status", None) != 403:
                self.on_connection_error(exc)
            raise

    def _copy_stream(self, response, output, cancel, progress, expected):
        if response.status != 200:
            raise RommHttpError(response.status, response.reason)
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("Unexpected encoded response")
        length = _response_length(response)
        if expected is None:
            if length is None and not response.chunked:
                raise ValueError("Incomplete media response framing")
            if length == 0:
                raise ValueError("Invalid media length")
            expected = length
            progress(0, expected)
        elif length is not None and length != expected:
            raise ValueError("Download size does not match the server manifest")
        received = 0
        for chunk in _chunks(response, cancel, expected, 256 * 1024, self._bandwidth):
            received += len(chunk)
            output.write(chunk)
            progress(received, expected)
        if expected is None and not received:
            raise ValueError("Empty media response")
        if expected is not None and received != expected:
            raise ValueError("Download ended before the complete file was received")

    def platform_icon(self, slug, fs_slug, cancel=None):
        if paths := icon_paths(slug, fs_slug):
            file = icon_cache_path(paths)
            return str(file) if file.is_file() else None

    def screenshot(self, path, cancel=None):
        if not is_romm_asset(path):
            raise ValueError("RomM screenshot is not a server asset")
        return self.read(quote(path, safe="/?=&%:+"), MAX_SCREENSHOT_BYTES, cancel)
