"""Game media advertised by GET /api/roms/{id} (RomM 5.5 DetailedRomSchema)."""
from dataclasses import dataclass
from urllib.parse import quote, unquote

_RESOURCES = "/assets/romm/resources/"
_ART = ("box2d", "box2d_back", "box2d_side", "box3d", "fanart", "marquee", "logo",
        "miximage", "miximage_v2", "physical", "title_screen", "bezel")
MEDIA_TYPES = frozenset((*_ART, "screenshot", "manual", "video", "artwork"))
_IMAGES = {"png", "jpg", "jpeg", "webp", "gif", "tiff", "tif", "bmp", "avif", "jxl"}
_VIDEOS = {"mp4", "webm", "ogv", "mov", "m4v", "mkv", "avi", "wmv"}


@dataclass(frozen=True)
class MediaAsset:
    kind: str
    # Request target for RommClient.read. None reserves an advertised but unusable slot.
    path: str | None

    @property
    def resource(self):
        """Stable request path without RomM's cache stamp."""
        return self.path.partition("?")[0] if self.path else None


def _resource(game, value):
    # Covers and merged screenshots already carry the public prefix. Provider
    # paths, videos and manuals are relative to it (RomM frontend romFiles.ts).
    if not isinstance(value, str):
        return None
    path, _, query = value.removeprefix(_RESOURCES).partition("?")
    path = unquote(path)
    if (not path.startswith(f"roms/{game['platform_id']}/{game['id']}/")
            or any(part in ("", ".", "..") for part in path.split("/"))
            or "\\" in path or "%" in path or not path.isprintable()):
        return None
    target = _RESOURCES + quote(path)
    if query:
        target += "?" + quote(query, safe="=&%:+")
    return target


def _library_media(file):
    # Shared ROM files, not user galleries or images inside a game's data tree.
    kind = file.get("category")
    name = file.get("file_name")
    if kind not in ("manual", "screenshot"):
        if not file.get("is_top_level") or kind == "soundtrack" or not isinstance(name, str):
            return
        ext = name.rpartition(".")[2].lower()
        if ext not in _IMAGES | _VIDEOS:
            return
        kind = "video" if ext in _VIDEOS else "artwork"
    file_id = file.get("id")
    if (type(file_id) is not int or file_id < 1 or not isinstance(name, str)
            or not name or name in (".", "..") or "/" in name or "\\" in name):
        return MediaAsset(kind, None)
    return MediaAsset(kind, f"/api/roms/{file_id}/files/content/{quote(name, safe='')}")


def _references(game):
    large = game.get("path_cover_large")
    small = game.get("path_cover_small")
    if large or small:
        yield MediaAsset("box2d", _resource(game, large) or _resource(game, small))

    for path in game.get("merged_screenshots") or ():
        yield MediaAsset("screenshot", _resource(game, path))
    if game.get("path_manual") or game.get("has_manual"):
        yield MediaAsset("manual", _resource(game, game.get("path_manual")))
    if path := game.get("path_video"):
        yield MediaAsset("video", _resource(game, path))

    for source in ("ss_metadata", "gamelist_metadata", "launchbox_metadata"):
        provider = game.get(source) or {}
        for kind in (*_ART, "video", "video_normalized"):
            if path := provider.get(kind + "_path"):
                yield MediaAsset("video" if kind == "video_normalized" else kind,
                                 _resource(game, path))
        for disc in provider.get("physical_extra_discs") or ():
            if path := disc.get("path"):
                yield MediaAsset("physical", _resource(game, path))

    for file in game.get("files") or ():
        if asset := _library_media(file):
            yield asset


def game_media(game):
    """Keep server order within each kind, ignoring cache stamps for identity.

    Absent assets have no entry. A failed request must retain its entry, just
    like a missing request target, so later variants don't change position.
    """
    assets = []
    seen = set()
    for asset in _references(game):
        if key := asset.resource:
            if key in seen:
                continue
            seen.add(key)
        assets.append(asset)
    return assets
