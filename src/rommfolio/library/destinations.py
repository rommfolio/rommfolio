"""Selection snapshots and the independently stored platform folder mappings."""
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ..config import read_config, write_config
from .filesystem import (
    check_directory_writable,
    check_open_root,
    library_display_path,
    open_root,
    path_key,
    safe_path,
)


@dataclass(frozen=True)
class LibrarySelection:
    """A snapshot of the selection, not a persistent identity for the folder."""

    root: Path | None
    generation: int


def normalized_library_root(root):
    """Compare Linux path spellings without following symlinks or identifying moved folders."""
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("The library root must be absolute")
    # Linux treats a double leading slash the same as a single slash.
    return Path(os.path.normpath("/" + str(root).lstrip("/")))


def _read_settings(file):
    try:
        settings = json.loads(file.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("Invalid ROM folder settings")
    return settings


def read_overrides(file):
    overrides = _read_settings(file).get("overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("Invalid ROM folder settings")
    if not all(isinstance(value, str) for value in overrides.values()):
        raise ValueError("Invalid platform folder mapping")
    return overrides


def write_overrides(file, overrides):
    write_config(file, {"overrides": overrides}, durable=True)


def folder_name(value):
    if "/" in safe_path(value):
        raise ValueError("Use one local folder name, not a path.")
    return value


@dataclass(frozen=True)
class Layout:
    slug: str
    folder: str


def resolve_layout(platform, overrides, *, recorded=None):
    slug = platform.get("fs_slug")
    if not slug:
        raise ValueError("Missing RomM folder name.")
    layout = Layout(slug, folder_name(overrides.get(slug, slug)))
    if recorded and recorded != layout:
        raise ValueError("Platform mapping changed. Apply the new layout in Preferences.")
    return layout


def validate_layout(layout, others):
    for other in others:
        if path_key(layout.folder) == path_key(other.folder):
            raise ValueError(f"Local folder also used by {other.slug}. Choose separate folders.")


def check_selection(inventory, expected):
    selection = inventory.selection()
    if selection != expected:
        raise ValueError("The selected ROM library changed. Refresh and try again.")
    return selection


def require_selection(inventory, expected):
    selection = check_selection(inventory, expected)
    inventory.check_no_library_move()
    if selection.root is None:
        raise ValueError("Choose a ROM library folder first.")
    return selection.root


def destination(root, relative):
    if not root or not root.is_dir():
        raise ValueError("ROMs folder unavailable. Choose the folder in Preferences.")
    safe_path(relative)
    if root.is_symlink():
        raise ValueError("The ROMs folder must not be a symbolic link.")
    current = root
    for part in relative.split("/"):
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ValueError(f"Not a safe platform folder: {current}")
    return current


def default_media_folder():
    return Path.home() / "ES-DE" / "downloaded_media"


def media_root(config):
    value = config.get("media_folder")
    if isinstance(value, str) and Path(value).is_absolute():
        return Path(value)
    return None


def es_de_root(config):
    value = config.get("es_de_folder")
    if value is None:
        return Path.home() / "ES-DE"
    if not isinstance(value, str):
        raise ValueError("Invalid ES-DE data folder")
    return normalized_library_root(value)


def gamelist_root(config):
    return es_de_root(config) / "gamelists"


def check_gamelist_root(config, roms):
    root = gamelist_root(config)
    check_media_roots(roms, root.parent, "ROM and gamelist", child=root.name)
    check_media_roots(media_root(config), root.parent, "media and gamelist", child=root.name)
    return root


def check_media_roots(roms, media, labels="ROM and media", *, child=""):
    if roms is None or media is None:
        return
    # Separate portal grants can hide nesting on the host.
    for left, right in ((roms, media), (library_display_path(roms), library_display_path(media))):
        a, b = normalized_library_root(left), normalized_library_root(right) / child
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError(f"Choose separate {labels} folders, neither inside the other.")


def save_media_root(file, root, roms):
    if root is not None:
        check_media_roots(roms, root)
        with open_root(root) as fd:
            check_directory_writable(fd)
            check_open_root(root, fd)
    settings = read_config(file)
    if root is not None:
        gamelists = gamelist_root(settings)
        check_media_roots(root, gamelists.parent, "media and gamelist", child=gamelists.name)
    settings["media_folder"] = str(normalized_library_root(root)) if root is not None else None
    write_config(file, settings, durable=True)
