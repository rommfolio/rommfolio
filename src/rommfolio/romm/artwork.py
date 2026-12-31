"""Catalogue artwork sync and viewport-driven cover downloads."""
import json
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from hashlib import sha256
from stat import S_ISREG
from threading import Condition, Event, Lock, Thread
from time import monotonic
from urllib.parse import unquote

from ..library.results import DownloadCancelled
from ..performance import log
from .client import (
    BULK_WORKERS,
    MAX_ARTWORK_BYTES,
    VIEWPORT_WORKERS,
    ResponseTooLarge,
    RommClient,
    RommHttpError,
    artwork_root,
    background_requests,
    cache_publication,
    check_cache,
    icon_filename,
    icon_paths,
    is_romm_asset,
    unwrap_png_icon,
)
from .storage import INDEX, artwork_files, maintain_storage, publish_image, under_pressure

COVER_DWELL_SECONDS = 0.1


SCREENSHOT_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ICON_TYPES = {"image/svg+xml", "image/vnd.microsoft.icon", "image/png"}
COVER_TYPES = SCREENSHOT_TYPES | {"image/avif", "image/bmp"}
MAX_PIXELS = 8192 * 4096  # At most 128 MiB of RGBA8 before scaling.


def image_frame(data, allowed, edge):
    import gi

    gi.require_version("Gly", "2")
    from gi.repository import GLib, Gly

    try:
        return _decode_frame(Gly, GLib.Bytes.new(data), allowed, edge)
    except GLib.Error as exc:
        raise ValueError("Invalid RomM image") from exc


def _decode_frame(Gly, data, allowed, edge):
    loader = Gly.Loader.new_for_bytes(data)
    formats = Gly.MemoryFormatSelection
    loader.set_accepted_memory_formats(formats.R8G8B8 | formats.R8G8B8A8)
    image = loader.load()
    if image.get_mime_type() not in allowed:
        raise ValueError("Unsupported RomM image format")
    width, height = image.get_width(), image.get_height()
    if not 0 < width * height <= MAX_PIXELS or max(width, height) > 32768:
        raise ValueError("Invalid RomM image dimensions")

    request = Gly.FrameRequest.new()
    if max(width, height) > edge:
        request.set_scale(edge, edge)
    return image.get_specific_frame(request)


def cover_path(root, rom_id):
    return root / "covers" / str(int(rom_id))


def _stamp(file):
    # Tie a failed decode to that exact file, not a concurrent replacement.
    try:
        stat = file.lstat()
        if S_ISREG(stat.st_mode):
            return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        pass


def cached_cover(file):
    stamp = _stamp(file)
    if stamp and 0 < stamp[1] <= MAX_ARTWORK_BYTES:
        return str(file)


def _icons(root, db):
    directory = root / "platform-icons"
    for slug, fs_slug, current in db.execute("SELECT icon_slug,icon_fs_slug,state='current' FROM platform"):
        if paths := icon_paths(slug, fs_slug):
            yield directory / icon_filename(paths), paths, current


def _saved_metadata(file, state):
    try:
        if file.stat().st_size:
            saved = json.loads(state.read_bytes())
            if (isinstance(saved, dict) and isinstance(saved.get("url"), str)
                    and all(isinstance(saved.get(k), str | None) for k in ("etag", "modified"))):
                return saved
    except (OSError, ValueError):
        pass
    return {}


def _resource(url):
    # A RomM timestamp is a cache buster, not part of the image identity.
    path, _, query = url.partition("?")
    return path, [field for field in query.split("&") if field and unquote(field.partition("=")[0]) != "ts"]


class _Transfer:
    """An Event-like cancellation check for all subscribers of one worker."""
    def __init__(self, cancel):
        self.subscribers = [cancel]
        self.result = Future()

    def is_set(self):
        return all(event is not None and event.is_set() for event in self.subscribers)

    def wait(self, timeout):
        deadline = monotonic() + timeout
        for event in self.subscribers:
            if event is None or not event.wait(max(0, deadline - monotonic())):
                return False
        return True


def shared_image(client, key, cancel, work):
    """Run on the first requesting worker; never hold the queue lock during I/O."""
    if not isinstance(client, RommClient):
        return work(cancel)
    with client.artwork_changed:
        pending = client.artwork_pending
        transfer = pending.get(key)
        owner = transfer is None or transfer.is_set()
        if owner:
            transfer = pending[key] = _Transfer(cancel)
        else:
            transfer.subscribers.append(cancel)
            client.artwork_changed.notify_all()
            while not transfer.result.done():
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                client.artwork_changed.wait(0.05)
    if owner:
        try:
            transfer.result.set_result(work(transfer if cancel is not None else None))
        except BaseException as exc:
            transfer.result.set_exception(exc)
        finally:
            with client.artwork_changed:
                if pending.get(key) is transfer:
                    del pending[key]
                client.artwork_changed.notify_all()
    return transfer.result.result()


def _sync_image(client, file, paths, manual, cancel, *, damaged=None, queued_at=None):
    epoch = RommClient.current_epoch
    revision = client.catalogue_revision

    def fetch(shared):
        if queued_at is not None:
            # Subscribe before dwelling so another view can keep an active GET alive.
            remaining = queued_at + COVER_DWELL_SECONDS - monotonic()
            if shared.wait(max(0, remaining)):
                raise DownloadCancelled()
        _transfer(client, file, paths, manual, shared, revision, epoch, damaged)

    # A conditional refresh differs from a miss only when bytes already exist.
    refresh = manual and bool(cached_cover(file))
    shared_image(client, (epoch, revision, file, refresh, damaged), cancel, fetch)


def _transfer(client, file, paths, manual, cancel, revision, epoch, damaged):
    def check():
        check_cache(client, epoch)
        if (cancel is not None and cancel.is_set()) or revision != client.catalogue_revision:
            raise DownloadCancelled()

    check()
    state = file.with_suffix(".json")
    icon = file.parent.name == "platform-icons"
    if damaged and _stamp(file) != damaged:
        return
    if icon and not manual and file in client.invalid_images:
        return
    if not icon:
        if not manual and not damaged and cached_cover(file):
            return
        if not manual and client.missing_covers.get(file) == paths[0]:
            return
        client.missing_covers.pop(file, None)
    old = _saved_metadata(file, state) if not damaged and (icon or manual) and cached_cover(file) else {}
    url = old.get("url")
    if icon and not manual and url in paths:
        return
    for path in paths:
        check()
        headers = {}
        if path == url or (not icon and url and _resource(path) == _resource(url)):
            if old.get("etag"):
                headers["If-None-Match"] = old["etag"]
            elif old.get("modified"):
                headers["If-Modified-Since"] = old["modified"]
        try:
            log.debug("image kind=%s source=network", file.parent.name)
            data, etag, modified = client.read_artwork(path, cancel, headers)
        except ResponseTooLarge:
            check()
            if icon:
                continue
            client.missing_covers[file] = path
            raise
        except RommHttpError as exc:
            check()
            if icon and exc.status in (404, 410):
                continue
            if not icon and exc.status in (404, 410):
                client.missing_covers[file] = path
            raise
        check()
        if data is None:
            if not headers or not file.is_file():
                raise ValueError("No image for conditional response")
            etag = etag or old.get("etag")
            modified = modified or old.get("modified")
        else:
            try:
                if icon:
                    if data.startswith(b"\x00\x00\x01\x00"):
                        data = unwrap_png_icon(data)
                    elif b"<svg" not in data[:4096].lower() or b"<html" in data[:4096].lower():
                        continue
                image_frame(data, ICON_TYPES if icon else COVER_TYPES, 64 if icon else 640)
            except ValueError:
                check()
                if icon:
                    continue
                client.missing_covers[file] = path
                raise
        with cache_publication:
            check()
            if damaged and _stamp(file) != damaged:
                return
            if under_pressure(client, len(data) if data else 0):
                return
            if data is not None:
                publish_image(file, data, state)
            metadata = dict(url=path, etag=etag, modified=modified)
            publish_image(state, json.dumps(metadata).encode())
        if data is not None:
            for loader in client.artwork_loaders.copy():
                loader.published(client, file)
        return
    check()
    client.invalid_images.add(file)
    raise ValueError("No platform icon available")


def _catalogue_keys(root, db, category):
    # Include retained games on hidden and absent platforms.
    if category == "covers":
        for ident, in db.execute("SELECT id FROM game"):
            yield str(ident)
    elif category == "screenshots":
        for row, in db.execute("SELECT screenshots FROM game WHERE screenshots IS NOT NULL"):
            for path in json.loads(row):
                yield sha256(path.encode()).hexdigest()
    else:
        for file, _, _ in _icons(root, db):
            yield file.name


def prune_artwork(client, db, cancel):
    if client.memory_catalogue is not None:
        return
    epoch, revision = RommClient.current_epoch, client.catalogue_revision
    root = artwork_root()

    def check_cancelled():
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()

    for category in ("covers", "platform-icons", "screenshots"):
        # Only delete known stale keys, never new arrivals during the scan.
        stale = set()
        for file in artwork_files(root, (category,)):
            check_cancelled()
            if category == "screenshots" and file.name.startswith(INDEX):
                continue
            if not file.name.startswith(".artwork-"):
                stale.add(file.stem)
        if stale:
            for key in _catalogue_keys(root, db, category):
                check_cancelled()
                stale.discard(key)
                if not stale:
                    break
        for file in artwork_files(root, (category,)):
            check_cancelled()
            if file.stem not in stale and not file.name.startswith(".artwork-") and file.suffix != ".json":
                continue
            with cache_publication:
                check_cache(client, epoch)
                if revision != client.catalogue_revision:
                    raise DownloadCancelled()
                if file.suffix == ".json" and file.stem not in stale and file.with_suffix("").is_file():
                    continue
                file.unlink(missing_ok=True)


def sync_artwork(client, db, *, manual, cancel, progress=None, download_all_covers=True, covers_only=False):
    epoch = RommClient.current_epoch
    revision = client.catalogue_revision
    root = artwork_root()
    if maintain_storage(client, epoch):
        return 0
    jobs = OrderedDict()
    if covers_only:
        client.missing_covers.clear()
    else:
        for file, paths, current in _icons(root, db):
            if current:
                jobs[file] = paths
    if download_all_covers or (covers_only and (root / "covers").is_dir()):
        for ident, path in db.execute("SELECT id,path_cover_small FROM current_game WHERE path_cover_small IS NOT NULL"):
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            file = cover_path(root, ident)
            if covers_only:
                if not download_all_covers and not cached_cover(file):
                    continue
            elif cached_cover(file):
                continue
            if is_romm_asset(path):
                jobs[file] = (path,)
    total = len(jobs)
    finished = False
    completed = 0
    next_update = 0
    progress_lock = Lock()

    def check():
        check_cache(client, epoch)
        if (cancel is not None and cancel.is_set()) or revision != client.catalogue_revision:
            raise DownloadCancelled()

    def take(visible):
        # Claim once, whether the viewport or the bulk queue gets there first.
        # Never hold this lock during a transfer, cache access or delivery.
        with client.artwork_changed:
            while jobs and not finished:
                if not visible:
                    return jobs.popitem(last=False)
                for files in client.artwork_loaders.values():
                    for file in files:
                        if file in jobs:
                            return file, jobs.pop(file)
                client.artwork_changed.wait()
        return None

    def worker(visible=False):
        nonlocal completed, next_update
        failures = 0
        while job := take(visible):
            check()
            if client.low_space:
                break
            file, paths = job
            try:
                refresh = covers_only or (manual and file.parent.name == "platform-icons")
                _sync_image(client, file, paths, refresh, cancel)
            except (OSError, ValueError):
                failures += 1
            if progress:
                with progress_lock:
                    completed += 1
                    now = monotonic()
                    if now >= next_update or completed == total:
                        progress(completed, total)
                        next_update = now + 0.2
        return failures

    def bulk():
        with background_requests(cancel):
            return worker()

    with ThreadPoolExecutor(max_workers=BULK_WORKERS + 1) as pool:
        priority = pool.submit(worker, True)
        try:
            workers = [pool.submit(bulk) for _ in range(min(BULK_WORKERS, total))]
            failures = sum(task.result() for task in workers)
        finally:
            with client.artwork_changed:
                finished = True
                client.artwork_changed.notify_all()
        failures += priority.result()

    check()
    return failures


class ArtworkLoader:
    def __init__(self, deliver, workers=VIEWPORT_WORKERS):
        self.deliver = deliver
        self.condition = Condition()
        self.pending = deque()
        self.tasks = {}
        self.watching = {}
        self.revision = None
        self.client = None
        self.rows = None
        self.closed = False
        for _ in range(workers):
            Thread(target=self._worker, daemon=True).start()

    def _stop_locked(self):
        if hasattr(self.client, "watch_artwork"):
            self.client.watch_artwork(self, None)
        for index, cancel in self.tasks.items():
            cancel.set()
            self.rows[index].pop("cover", None)
        self.watching.clear()
        self.tasks.clear()
        self.pending.clear()
        self.condition.notify_all()
        self.client = self.rows = None

    def stop(self):
        with self.condition:
            self._stop_locked()

    def published(self, client, file):
        """Deliver a new or replaced image only to current viewport subscribers."""
        with self.condition:
            if self.client is client:
                for index, watched in self.watching.items():
                    if file == watched:
                        # Supersede any decode of the old file. Never decode under
                        # the viewport lock or on the publishing thread.
                        self.tasks[index].set()
                        cancel = self.tasks[index] = Event()
                        self.pending.appendleft((client, self.rows, index, cancel, monotonic(), False, False))
                self.condition.notify_all()

    def load(self, client, rows, indices=None, *, fetch_covers=False, repair=False):
        """Keep relevant in-flight work, cancel offscreen work, prioritize the viewport."""
        with self.condition:
            if self.closed:
                return
            revision = getattr(client, "catalogue_revision", None)
            if self.rows is not rows or self.client is not client or self.revision != revision:
                self._stop_locked()
                self.client, self.rows = client, rows
                self.revision = revision
            if client is None:
                return
            indices = list(range(len(rows)) if indices is None else indices)
            wanted = set(indices)
            for index in list(self.tasks):
                if index not in wanted:
                    self.tasks.pop(index).set()
                    self.watching.pop(index, None)
                    rows[index].pop("cover", None)
            queued = {job[2]: job for job in self.pending if not job[3].is_set()}
            self.pending.clear()
            root = artwork_root()
            for index in indices:
                row = rows[index]
                if "icon_slugs" not in row and "id" not in row:
                    continue
                if index not in self.tasks:
                    if "icon_slugs" in row:
                        file = root / "platform-icons" / icon_filename(icon_paths(*row["icon_slugs"]))
                    else:
                        file = cover_path(root, row["id"])
                    self.watching[index] = file
                    cancel = self.tasks[index] = Event()
                    available = row.get("available", True)
                    self.pending.append((client, rows, index, cancel, monotonic(),
                                         fetch_covers and available, repair and available))
                elif index in queued:
                    self.pending.append(queued[index])
            if hasattr(client, "watch_artwork"):
                # The sidebar subscribes to every icon, not just visible ones.
                covers = tuple(self.watching[i] for i in indices
                               if i in self.watching and rows[i].get("path"))
                client.watch_artwork(self, covers)
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self._stop_locked()

    def _worker(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                client, rows, index, cancel, queued_at, fetch, repair = self.pending.popleft()
                file = self.watching.get(index)
                revision = self.revision
            started = monotonic()
            log.debug("artwork index=%d queue_ms=%.1f", index, (started - queued_at) * 1000)
            row = rows[index]
            epoch = RommClient.current_epoch
            try:
                if cancel.is_set():
                    continue
                stamp = _stamp(file) if fetch or repair else None
                if "icon_slugs" in row:
                    filename = client.platform_icon(*row["icon_slugs"], cancel=cancel)
                    paths = icon_paths(*row["icon_slugs"])
                else:
                    filename = cached_cover(file)
                    paths = (row.get("path"),)
                if cancel.is_set():
                    continue
                hit = filename and self.deliver(rows, index, filename, cancel) is not False
                log.debug("image kind=%s cache=%s", file.parent.name, "hit" if hit else "miss")
                if hit or cancel.is_set() or not (fetch or (repair and stamp)):
                    continue
                if not paths or not is_romm_asset(paths[0]) or client.catalogue_revision != revision:
                    continue
                check_cache(client, epoch)
                _sync_image(client, file, paths, False, cancel, damaged=stamp, queued_at=queued_at)
            except (OSError, ValueError, DownloadCancelled):
                continue
