"""Plan game media relative to the media root, without touching either tree."""
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..romm.media import MEDIA_TYPES, MediaAsset, game_media
from .destinations import folder_name
from .filesystem import path_key, safe_path

# Candidates in preference order, not necessarily their order across providers.
_TYPES = {
    "covers": ("box2d",), "backcovers": ("box2d_back",), "3dboxes": ("box3d",),
    "fanart": ("fanart",), "manuals": ("manual",), "marquees": ("marquee", "logo"),
    "miximages": ("miximage", "miximage_v2"), "physicalmedia": ("physical",),
    "screenshots": ("screenshot",), "titlescreens": ("title_screen",), "videos": ("video",),
}
ES_DE_TYPES = frozenset(kind for kinds in _TYPES.values() for kind in kinds)
_TRACKS = {".bin", ".img", ".iso", ".wav", ".flac", ".ogg", ".mp3", ".aiff"}


def launch_path(platform, members, *, single=None, media=False):
    """Offline, a direct member is a single ROM; sets live under their own directory."""
    platform = PurePosixPath(safe_path(str(platform)))
    paths = [PurePosixPath(safe_path(m.path)).relative_to(platform) for m in members]
    if not paths or any(not path.name for path in paths):
        raise ValueError("No installed ROM path")
    if single or (single is None and len(paths) == 1 and len(paths[0].parts) == 1):
        launcher, = paths
        return launcher.with_suffix("") if media else launcher

    # A set starts at the installed game directory, not the common parent
    # of its tracks (which can be several directories deeper).
    folder = PurePosixPath(paths[0].parts[0])
    if any(path == folder or not path.is_relative_to(folder) for path in paths):
        raise ValueError("Installed files do not form a single game directory")
    # ES-DE displays a directory game under its full name, including the
    # apparent extension, even when the emulator receives its matching child.
    directories = {p.parent for p in paths if p.suffix and p.name == p.parent.name}
    directories.update(d for p in paths for d in p.parents if d.suffix.lower() == ".ps3")
    if directories:
        candidates = [d for d in directories if all(p.is_relative_to(d) for p in paths)]
        if len(candidates) == 1:
            return candidates[0]
        raise ValueError(f"Ambiguous ES-DE directory launcher for {folder}")
    playlists = [p for p in paths if p.suffix.lower() in (".m3u", ".m3u8")]
    if len(playlists) == 1:
        return playlists[0].with_suffix("") if media else playlists[0]
    cues = [p for p in paths if p.suffix.lower() == ".cue"]
    if not playlists and len(cues) == 1 and all(p == cues[0] or p.suffix.lower() in _TRACKS for p in paths):
        return cues[0].with_suffix("") if media else cues[0]
    if folder.suffix and not playlists and not cues:
        return folder
    raise ValueError(f"Ambiguous ES-DE launcher for {folder}")


@dataclass(frozen=True)
class MediaTarget:
    asset: MediaAsset
    key: str
    stem: str

    @property
    def label(self):
        return PurePosixPath(self.stem).name if self.key.startswith("all:") else self.key

    def relative_path(self, header: bytes) -> str:
        """Only plain-text manuals need a suffix hint."""
        from gi.repository import Gio

        mime, uncertain = Gio.content_type_guess(None, header)
        if uncertain:
            mime = None
        all_media = self.key.startswith("all:")
        if self.asset.kind == "video":
            extension = _video_format(mime, header)
        elif self.asset.kind == "manual":
            extension = _manual_format(mime, header, self.asset.resource if all_media else None)
        else:
            extension = (_ALL_IMAGES if all_media else _ES_IMAGES).get(mime)
            # Shared MIME magic accepts even two-byte JPEG and four-byte GIF prefixes.
            if extension == "jpg" and not header.startswith(b"\xff\xd8\xff"):
                extension = None
            if extension == "gif" and not header.startswith((b"GIF87a", b"GIF89a")):
                extension = None
        if not extension:
            raise ValueError(f"Unsupported media format for {self.label}: {self.stem}")
        return f"{self.stem}.{extension}"


_ES_IMAGES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_ALL_IMAGES = {**_ES_IMAGES, "image/gif": "gif", "image/tiff": "tiff", "image/bmp": "bmp",
               "image/avif": "avif", "image/jxl": "jxl"}
_VIDEOS = {"video/vnd.avi": "avi", "video/x-msvideo": "avi", "video/ogg": "ogv",
           "application/ogg": "ogv"}


def _manual_format(mime, header, text_resource):
    if mime == "application/pdf" and header.startswith(b"%PDF-"):
        return "pdf"
    if not text_resource or mime not in ("text/plain", "text/markdown") or b"\0" in header:
        return None
    suffix = text_resource.rpartition(".")[2].lower()
    text = header.removeprefix(b"\xef\xbb\xbf").strip().lower()
    if suffix in ("md", "txt") and text and not text.startswith((b"<html", b"<!doctype")):
        return suffix


def _video_format(mime, header):
    # GIO can miss short EBML headers and groups several ftyp brands under
    # video/mp4. Keep the supported container brands and their ES-DE spelling.
    if header.startswith(b"\x1aE\xdf\xa3"):
        if b"webm" in header[:128]:
            return "webm"
        if b"matroska" in header[:128]:
            return "mkv"
    if header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand == b"qt  ":
            return "mov"
        if brand in (b"M4V ", b"M4VH", b"M4VP"):
            return "m4v"
        if brand in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"dash", b"MSNV"):
            return "mp4"
        return None
    # The ASF magic database only checks the first four bytes of the GUID.
    if header.startswith(bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")):
        return "wmv"
    return _VIDEOS.get(mime)


def plan_media(game, platform_folder, members, *, claims=None, enabled=MEDIA_TYPES):
    """Select one asset per type. Share PathClaims across games to detect collisions."""
    first = {}
    for asset in game_media(game):
        if asset.kind in enabled:
            first.setdefault(asset.kind, asset)
    platform = PurePosixPath(folder_name(platform_folder))
    stem = launch_path(platform, members, single=bool(game.get("has_simple_single_file")), media=True)
    targets = []
    for folder, kinds in _TYPES.items():
        for kind in kinds:
            if kind in first:
                path = safe_path(str(platform / folder / stem))
                targets.append(MediaTarget(first[kind], folder, path))
                break
    if claims is not None:
        keys = [path_key(target.stem) for target in targets]
        if claims.overlaps(keys):
            raise ValueError(f"Ambiguous game media path for {platform / stem}")
        claims.add(keys)
    return targets


def plan_all(game, platform_folder, _members, *, existing=None, enabled=MEDIA_TYPES):
    """Allocate free numbers in server order, retaining already owned filenames."""
    title = game.get("name") or game["fs_name"]
    title = "".join(c if c.isprintable() and c not in "/\\" else "_" for c in title)
    # Leave room for the ID even on filesystems with a 255-byte component limit.
    title = title.encode()[:220].decode(errors="ignore").strip(" .") or "Game"
    folder = safe_path(f"{folder_name(platform_folder)}/{title} [{game['id']}]")
    existing = existing or {}
    reserved = {PurePosixPath(path).stem for path in existing.values()}
    numbers = Counter()
    targets = []
    for asset in game_media(game):
        if asset.kind not in enabled:
            continue
        resource = asset.resource
        key = f"all:{resource}"
        if resource and key in existing:
            stem = str(PurePosixPath(safe_path(existing[key])).with_suffix(""))
        else:
            while True:
                numbers[asset.kind] += 1
                name = f"{asset.kind}-{numbers[asset.kind]:03}"
                if name not in reserved:
                    break
            stem = f"{folder}/{name}"
            if not resource:
                # Invalid references can fail independently but never own files.
                key = f"all:unavailable:{name}"
        targets.append(MediaTarget(asset, key, stem))
    return targets
