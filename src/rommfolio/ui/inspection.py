"""Read-only game detail inspection, independent of GTK."""
import sqlite3
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import NotRequired, TypedDict

from ..library.destinations import (
    LibrarySelection,
    read_overrides,
    require_selection,
    resolve_layout,
)
from ..library.filesystem import safe_path
from ..library.inventory import LocalInstallation
from ..library.results import RECOVERY_HINT, InstallationResult, InstallationStatus
from ..library.verification import matches_rom
from ..romm.catalogue import cached_detail

STATUS = {
    "installed": "Installed", "missing": "Missing", "incomplete": "Incomplete",
    "modified": "Modified — left untouched", "unavailable": "Storage unavailable",
    "pending": f"Download interrupted. {RECOVERY_HINT}", "removing": f"Removal pending. {RECOVERY_HINT}",
}


def recorded_paths(entry, root=None):
    root = root or PurePosixPath(entry.root)
    return "\n".join(str(root / member.path) for member in entry.members)


class GameDisplay(TypedDict):
    id: int
    fs_name: str
    name: NotRequired[str | None]
    summary: NotRequired[str | None]
    fs_size_bytes: NotRequired[int | None]
    platform_id: NotRequired[int | None]
    regions: NotRequired[list[str] | None]
    languages: NotRequired[list[str] | None]
    rom_user: NotRequired[dict | None]
    metadatum: NotRequired[dict | None]
    hltb_metadata: NotRequired[dict | None]
    developers: NotRequired[list | None]
    publishers: NotRequired[list | None]
    path_cover_small: NotRequired[str | None]
    path_cover_large: NotRequired[str | None]
    merged_screenshots: NotRequired[list[str] | None]
    fs_path: NotRequired[str]
    files: NotRequired[list[dict] | None]


@dataclass(frozen=True)
class GameDetail:
    game: GameDisplay
    folder: str
    result: InstallationResult
    local: LocalInstallation | None = None
    selection: LibrarySelection | None = None
    available: bool | None = None
    retryable: bool = False

    @classmethod
    def recorded(cls, entry, selection, available):
        game = GameDisplay(id=entry.rom_id, name=entry.title, platform_id=entry.platform_id,
                           fs_name=PurePosixPath(entry.members[0].path).name if entry.members else "",
                           fs_size_bytes=sum(member.size for member in entry.members))
        result = InstallationResult(InstallationStatus(entry.state), STATUS.get(entry.state, entry.state))
        return cls(game, entry.root, result, entry, selection, available)


def inspect_game(inventory, settings_file, client, rom_id, selection, *, offline, history, platform_for, hidden):
    local = inventory.entries(rom_id)
    if local:
        entry = local[0]
        if entry.platform_id in hidden:
            return GameDetail.recorded(entry, selection, None)
        available, game = cached_detail(client, rom_id, entry.platform_id)
        detail = GameDetail.recorded(entry, selection, available)
        return replace(detail, game=detail.game | game)
    available, game = cached_detail(client, rom_id)
    if available:
        platform = platform_for(game, from_history=history is not None)
        return replace(inspect_local(inventory, settings_file, game, selection, platform), available=True)
    if history and history["platform_id"] in hidden:
        return GameDetail(history, "", InstallationResult(InstallationStatus.UNAVAILABLE,
                                                          "This platform is hidden."), selection=selection)
    if offline:
        raise ValueError("No cached details. Refresh Metadata in Preferences.")
    game = client.api(f"roms/{rom_id}")
    if not matches_rom(game, rom_id):
        raise ValueError("This game changed on the server. Refresh the catalogue and review its details.")
    if history is not None:
        game = history | game
        if game.get("platform_id") is None:
            game["platform_id"] = history["platform_id"]
    platform = platform_for(game, from_history=history is not None)
    return inspect_local(inventory, settings_file, game, selection, platform)


def inspect_local(inventory, settings_file, game: GameDisplay, selection, platform):
    """Preview the recorded state or destination without probing or adopting ROM files."""
    rom_id = game["id"]
    folder = "Unavailable"
    entry = None
    try:
        root = require_selection(inventory, selection)
        local = inventory.entries(rom_id)
        if local:
            entry = local[0]
            result = InstallationResult(InstallationStatus(entry.state), STATUS.get(entry.state, entry.state))
            return GameDetail(game, entry.root, result, entry, selection)
        if platform is None:
            raise ValueError("This game's platform is no longer available.")
        mappings = read_overrides(settings_file)
        relative = resolve_layout(platform, mappings,
                                  recorded=inventory.platform_layouts().get(platform["id"])).folder
        folder = str(root / safe_path(relative))
        local_status = InstallationResult(InstallationStatus.READY, "Ready to download.")
    except (ValueError, OSError, sqlite3.Error) as exc:
        local_status = InstallationResult(InstallationStatus.ERROR, f"Cannot prepare installation: {exc}")
    return GameDetail(game, folder, local_status, entry, selection)
