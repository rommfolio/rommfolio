"""One download attempt, from destination selection through terminal history."""
import sqlite3
from dataclasses import dataclass, replace
from threading import Event
from time import time

from ..config import read_config
from ..romm.client import RommHttpError, request_cancellation
from .destinations import (
    LibrarySelection,
    destination,
    read_overrides,
    require_selection,
    resolve_layout,
)
from .gamelists import game_update, update_fields
from .history import TransferEvent
from .inventory import LocalInstallation
from .media_downloads import MediaSession
from .operations import download
from .pending_gamelists import pending_update
from .results import DownloadCancelled, InstallationResult, InstallationStatus
from .verification import matches_rom

MEDIA_NAMES = {
    "covers": "Cover", "backcovers": "Back cover", "3dboxes": "3D box",
    "fanart": "Fan art", "marquees": "Marquee", "miximages": "Mix image",
    "physicalmedia": "Physical media", "screenshots": "Screenshot",
    "titlescreens": "Title screen", "manuals": "Manual", "videos": "Video",
}


@dataclass(frozen=True)
class DownloadRequest:
    """Snapshot the intended game and library, not paths or a file manifest."""

    rom_id: int
    platform_id: int
    slug: str
    selection: LibrarySelection | None
    title: str
    platform_title: str
    cover_path: str | None
    size: int | None
    missing: LocalInstallation | None = None

    @classmethod
    def redownload(cls, entry, platform, selection):
        if entry.state != "missing" or not entry.members:
            raise ValueError("Review the missing installation before downloading.")
        if entry.platform_id != platform["id"] or not platform.get("fs_slug"):
            raise ValueError("This game's platform is no longer available.")
        return cls(entry.rom_id, entry.platform_id, platform["fs_slug"], selection, entry.title,
                   platform.get("title") or platform["fs_slug"], entry.cover_path,
                   sum(member.size for member in entry.members), entry)

    @classmethod
    def from_game(cls, game, platform, selection):
        platform_id = game.get("platform_id")
        if platform_id is not None and (type(platform_id) is not int or platform_id != platform["id"]):
            raise ValueError("This game's platform is no longer available.")
        slug = platform.get("fs_slug")
        return cls(game["id"], platform["id"], slug, selection,
                   game.get("name") or game["fs_name"], platform.get("title") or slug,
                   game.get("path_cover_small"), game.get("fs_size_bytes"))

    @classmethod
    def retry(cls, event: TransferEvent, platform, selection):
        if event.platform_id != platform["id"]:
            raise ValueError("This game's platform is no longer available.")
        slug = platform.get("fs_slug")
        return cls(event.rom_id, event.platform_id, slug, selection,
                   event.title, platform.get("title") or slug, event.cover_path, event.size)


@dataclass(frozen=True)
class TransferOutcome:
    result: InstallationResult
    local: LocalInstallation | None = None
    has_warnings: bool = False


class Transfer:
    """Prepare one attempt and record its outcome, both off the UI thread."""

    def __init__(self, inventory, client, settings_file, config_file, request: DownloadRequest,
                 *, current=lambda: True):
        self.inventory = inventory
        self.client = client
        self.settings_file = settings_file
        self.request = request
        self.verify_on_disk = read_config(config_file).get("verify_downloads") is True
        self._cancel = Event()
        self.current = current
        self.media = MediaSession(inventory, client, config_file, request.selection, self._cancel, current)
        self.root, self.relative = self._resolve_destination()
        self._started = False
        self.downloading_media = False
        self.verifying = None
        self.received = 0
        self.total = request.size
        game = {"id": request.rom_id, "name": request.title, "path_cover_small": request.cover_path}
        platform = {"id": request.platform_id, "title": request.platform_title}
        self.added = int(time())
        self.history_id = inventory.history.start(game, platform, self.total)

    def _resolve_destination(self):
        request = self.request
        root = require_selection(self.inventory, request.selection)
        # Checked before history starts and again under the operation lock after recovery.
        if request.missing is not None and self.inventory.entries(request.rom_id) != [request.missing]:
            raise ValueError("Installation changed. Review Library Problems before downloading.")
        mappings = read_overrides(self.settings_file)
        self.layout = resolve_layout(dict(fs_slug=request.slug), mappings,
                                     recorded=self.inventory.platform_layouts().get(request.platform_id))
        relative = self.layout.folder
        self.folder = str(destination(root, relative))
        return root, relative

    @property
    def canceling(self):
        return self._cancel.is_set()

    def cancel(self):
        self._cancel.set()

    def _fetch(self, progress, verification, on_warning):
        if self.canceling:
            raise DownloadCancelled()
        request = self.request
        if not self.current():
            raise ValueError("The connection or platform changed. Review the game before downloading.")
        try:
            with request_cancellation(self._cancel):
                game = self.client.api(f"roms/{request.rom_id}")
        except RommHttpError as exc:
            if exc.status == 404:
                return InstallationResult(InstallationStatus.ERROR, "This game is unavailable on RomM.")
            raise
        if self.canceling:
            raise DownloadCancelled()
        if (not matches_rom(game, request.rom_id) or type(game.get("platform_id")) is not int
                or game["platform_id"] != request.platform_id):
            message = "This game changed on the server. Review its details before downloading again."
            return InstallationResult(InstallationStatus.ERROR, message)

        if not self.current():
            raise ValueError("The connection or platform changed. Review the game before downloading.")
        self.game = game
        self.gamelist_error = None

        def prepare_gamelist(folder, members):
            try:
                path, fields = update_fields(folder, members, game)
                return pending_update(self.media.gamelist_config(), request.selection,
                                      request.slug, folder, request.rom_id, request.platform_id, path, fields)
            except Exception as exc:
                self.gamelist_error = str(exc)
                return None

        return download(
            self.inventory, self.client, game, self.root, self.relative, self._cancel, progress,
            settings_file=self.settings_file, config_file=self.media.config_file, selection=request.selection,
            resolve_destination=self._resolve_destination, get_layout=lambda: self.layout, verify_on_disk=self.verify_on_disk,
            history_id=self.history_id, verification=verification, on_warning=on_warning,
            prepare_gamelist=prepare_gamelist if self.media.deferred else None)

    def run(self, progress, *, finish_history=None, verification=None, planned=None,
            item_changed=None, on_installed=None) -> TransferOutcome:
        if self._started:
            raise RuntimeError("This transfer has already started.")
        self._started = True
        local = None
        warnings = []
        size = self.request.size

        def report(received, total):
            nonlocal size
            size = total
            progress(received, total)

        try:
            result = self._fetch(report, verification, warnings.append)
        except RommHttpError as exc:
            message = ("RomM denied this download. Check your token’s download permissions."
                       if exc.status == 403 else f"{exc} · Retry to start again.")
            result = InstallationResult(InstallationStatus.ERROR, message)
        except DownloadCancelled as exc:
            result = InstallationResult(InstallationStatus.ERROR, str(exc))
        except Exception as exc:
            result = InstallationResult(InstallationStatus.ERROR, f"{exc} · Retry to start again.")

        if result.status is not InstallationStatus.ERROR:
            # Local details are optional once download() has decided the outcome.
            try:
                entries = self.inventory.entries(self.request.rom_id)
                local = entries[0] if entries else None
            except (OSError, sqlite3.Error, ValueError) as exc:
                warnings.append(f"Could not load local details ({exc}). Reopen the game to refresh.")

        installed = result.status is InstallationStatus.INSTALLED
        if installed and local:
            size = sum(member.size for member in local.members)
        media_states = {}

        def plan(kinds):
            media_states.update(dict.fromkeys(kinds, "Not downloaded"))
            if planned:
                planned(kinds)

        def changed(key, state):
            if state in ("complete", "failed"):
                media_states[key] = state.capitalize()
            if item_changed:
                item_changed(key, state)

        media_result = None
        if installed and self.media.root:
            try:
                if not local:
                    raise ValueError("Cannot determine installed media paths.")
                self.downloading_media = True
                if on_installed:
                    on_installed(result, local)
                errors = self.media.fetch(self.game, self.relative, local, progress, planned=plan,
                                          item_changed=changed, verification=verification)
            except Exception as exc:
                errors = [str(exc)]
            if self.media.downloaded:
                media_result = "complete"
            if errors:
                media_result = "incomplete"
                message = ("Media download canceled. Completed files were kept." if self.canceling
                           else "Media incomplete: " + "; ".join(errors))
                result = replace(result, message="Game installed.")
                warnings.append(f"{message} Use Preferences → Download Missing Media.")
        if installed and self.media.deferred:
            if self.gamelist_error:
                warnings.append(f"Gamelist not queued: {self.gamelist_error}. Use Preferences → Refresh Gamelists.")
            else:
                result = replace(result, message=f"{result.message} Gamelist update pending.")
        elif installed and local and self.media.es_de:
            try:
                update = game_update(self.relative, local, self.game)
                errors = self.media.update_gamelist(self.layout, [update])
            except Exception as exc:
                errors = [str(exc)]
            if errors:
                warnings.append(f"Gamelist not updated: {errors[0]}. Use Preferences → Refresh Gamelists.")
        if warnings:
            result = replace(result, message=" · ".join([result.message, *warnings]))
        # Publication already committed the installation and its history state.
        # Only annotate that row; never recreate a cleared entry.
        summary = [result.message]
        if installed and self.verify_on_disk:
            summary.append("Game verification on disk: Complete")
        summary.extend(f"{MEDIA_NAMES.get(key, key)}: {state}" for key, state in media_states.items())
        try:
            finish = finish_history or self.inventory.history.finish
            finish(self.history_id, "downloaded" if installed else "failed", "\n".join(summary), size, media_result)
        except (OSError, sqlite3.Error) as exc:
            warnings.append(f"Could not update download history: {exc}")
            result = replace(result, message=f"{result.message} · {warnings[-1]}")
        return TransferOutcome(result, local, bool(warnings))
