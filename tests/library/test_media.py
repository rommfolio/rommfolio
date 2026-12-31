import pytest

from rommfolio.config import read_config, write_config
from rommfolio.library.destinations import check_media_roots, media_root, save_media_root
from rommfolio.library.filesystem import PathClaims
from rommfolio.library.media import plan_media
from rommfolio.library.verification import Member


def test_media_requires_explicit_selection_and_can_be_cleared(tmp_path):
    assert media_root({}) is None
    file = tmp_path / "config.json"
    write_config(file, {"verify_downloads": True})
    media = tmp_path / "media"
    media.mkdir()
    roms = tmp_path / "roms"
    save_media_root(file, media, roms)
    assert media_root(read_config(file)) == media
    assert not list(media.iterdir())
    save_media_root(file, None, roms)
    assert media_root(read_config(file)) is None
    assert read_config(file)["verify_downloads"]


def test_portal_selection_persists_grant_not_display_path(tmp_path, monkeypatch):
    from rommfolio.library import filesystem

    info = tmp_path / ".flatpak-info"
    alias = tmp_path / "run/user/1000/doc"
    mount = tmp_path / "run/flatpak/doc"
    info.touch()
    alias.parent.mkdir(parents=True)
    alias.symlink_to("../../flatpak/doc")
    (mount / "123/Media").mkdir(parents=True)
    monkeypatch.setattr(filesystem, "_FLATPAK_INFO", info)
    monkeypatch.setattr(filesystem, "_PORTAL_ALIAS", alias)
    monkeypatch.setattr(filesystem, "_PORTAL_MOUNT", mount)
    monkeypatch.setattr(filesystem.os, "getxattr", lambda path, key: b"/home/me/Media\0" if path == alias / "123/Media" else bytes(path))
    file = tmp_path / "config.json"
    selected = alias / "123/Media"
    save_media_root(file, selected, None)
    restored = media_root(read_config(file))
    assert restored == selected
    display, available, free = filesystem.inspect_library_folder(restored, writable=True)
    assert (display, available) == ("/home/me/Media", True)
    assert free is not None


def test_reject_unsafe_media_roots_without_losing_preference(tmp_path, monkeypatch):
    file = tmp_path / "config.json"
    roms, media = tmp_path / "roms", tmp_path / "media"
    roms.mkdir()
    media.mkdir()
    save_media_root(file, media, roms)
    link = tmp_path / "link"
    link.symlink_to(media)
    for invalid in (roms, tmp_path, roms / "nested", link, tmp_path / "missing"):
        with pytest.raises((OSError, ValueError)):
            save_media_root(file, invalid, roms)
        assert media_root(read_config(file)) == media

    hosts = {roms: "/home/me/Games", media: "/home/me/Games/art"}
    monkeypatch.setattr("rommfolio.library.destinations.library_display_path", hosts.get)
    with pytest.raises(ValueError, match="separate"):
        check_media_roots(roms, media)


def test_media_grant_cannot_overlap_derived_gamelists(tmp_path, monkeypatch):
    file = tmp_path / "config.json"
    data, media = tmp_path / "ES-DE", tmp_path / "media"
    media.mkdir()
    write_config(file, {"es_de_folder": str(data)})
    hosts = {data: "/home/me/ES-DE", media: "/home/me/ES-DE/gamelists/art"}
    monkeypatch.setattr("rommfolio.library.destinations.library_display_path", hosts.get)
    with pytest.raises(ValueError, match="media and gamelist"):
        save_media_root(file, media, None)


def plan(*names, single=False, claims=None, **fields):
    game = dict(id=3, platform_id=1, has_simple_single_file=single,
                path_cover_small="roms/1/3/small.webp", **fields)
    members = [Member("snes/" + name, 1, "", "") for name in names]
    return plan_media(game, "snes", members, claims=claims)


def test_one_per_type_in_provider_preference_order():
    targets = plan("RPG/Game.v2.sfc", single=True, path_cover_large="roms/1/3/big.jpg",
                   merged_screenshots=["roms/1/3/b.jpg", "roms/1/3/a.jpg"],
                   path_manual="roms/1/3/main.pdf", path_video="roms/1/3/main.mp4",
                   ss_metadata={"logo_path": "roms/1/3/logo.png", "bezel_path": "roms/1/3/b.png",
                                "miximage_v2_path": "roms/1/3/v2.png", "box2d_side_path": "roms/1/3/side.png"},
                   gamelist_metadata={"marquee_path": "roms/1/3/m.png", "miximage_path": "roms/1/3/v1.png"},
                   files=[{"category": "manual", "id": 5, "file_name": "other.pdf"},
                          {"is_top_level": True, "id": 6, "file_name": "movie.mp4"}])
    assert [(t.stem, t.asset.path.split("/")[-1]) for t in targets] == [
        (f"snes/{kind}/RPG/Game.v2", filename)
        for kind, filename in (("covers", "big.jpg"), ("manuals", "main.pdf"), ("marquees", "m.png"),
                               ("miximages", "v1.png"), ("screenshots", "b.jpg"), ("videos", "main.mp4"))]
    assert targets[0].relative_path(b"\x89PNG\r\n\x1a\n") == "snes/covers/RPG/Game.v2.png"
    assert targets[1].relative_path(b"%PDF-1.7").endswith("Game.v2.pdf")
    with pytest.raises(ValueError, match="Unsupported"):
        targets[1].relative_path(b"not a PDF")


@pytest.mark.parametrize(("files", "stem"), [
    (["disc.CUE", "track.bin", "List.M3U"], "Set.v1/List"),
    (["Disc 1/Launch.cue", "Disc 1/track.BIN"], "Set.v1/Disc 1/Launch"),
    (["a.cue", "b.cue", "track.bin"], None),
    (["a.m3u", "b.m3u"], None),
    (["a.cue", "other.exe"], None),
    (["Set.v1"], "Set.v1"),
])
def test_installed_set_launchers(files, stem):
    if stem is None:
        with pytest.raises(ValueError, match="Ambiguous"):
            plan(*("Set.v1/" + name for name in files))
        return
    target, = plan(*("Set.v1/" + name for name in files))
    assert target.stem == "snes/covers/" + stem


def test_sets_in_different_folders_have_independent_media():
    claims = PathClaims([])
    plan("First/Game.m3u", "First/1.chd", "First/2.chd", claims=claims)
    target, = plan("Second/Game.m3u", "Second/1.chd", claims=claims)
    assert target.stem == "snes/covers/Second/Game"


def test_same_stem_collision_even_with_different_extensions():
    claims = PathClaims([])
    plan("Game.sfc", single=True, claims=claims)
    with pytest.raises(ValueError, match="Ambiguous"):
        plan("game.zip", single=True, claims=claims)


@pytest.mark.parametrize(("ext", "header"), [
    ("avi", b"RIFF1234AVI "), ("wmv", bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")),
    ("mkv", b"\x1aE\xdf\xa3\x42\x82\x88matroska"), ("webm", b"\x1aE\xdf\xa3\x42\x82\x84webm"),
    ("mov", b"1234ftypqt  "), ("mp4", b"1234ftypisom"), ("m4v", b"1234ftypM4V "),
])
def test_library_video_formats(ext, header):
    _, video = plan("Game.sfc", single=True,
                    files=[{"is_top_level": True, "id": 7, "file_name": "Movie." + ext.upper()}])
    assert video.relative_path(header) == "snes/videos/Game." + ext
    with pytest.raises(ValueError, match="Unsupported"):
        video.relative_path(b"1234ftypavif")


def test_all_sanitizes_duplicate_titles_and_keeps_library_media_formats():
    from rommfolio.library.media import plan_all

    for ident in (1, 2):
        game = dict(id=ident, platform_id=3, name="../Game\\Title\n",
                    files=[{"id": 4, "category": "manual", "file_name": "Guide.md"},
                           {"id": 5, "is_top_level": True, "file_name": "movie.mp4"}],
                    user_screenshots=[{"path": f"roms/3/{ident}/personal.png"}])
        manual, video = plan_all(game, "snes", [])
        folder = f"snes/_Game_Title_ [{ident}]"
        assert manual.relative_path(b"# Guide") == folder + "/manual-001.md"
        assert video.relative_path(b"OggS") == folder + "/video-001.ogv"


@pytest.mark.parametrize(("files", "launcher", "stem"), [
    (["Example.m3u/Example.m3u", "Example.m3u/D1.chd"], "Example.m3u", "Example.m3u"),
    (["Example.cue/Example.cue", "Example.cue/D1.gdi"], "Example.cue", "Example.cue"),
    (["Example.ps3/PS3_GAME/PARAM.SFO"], "Example.ps3", "Example.ps3"),
    (["Example/Example.m3u", "Example/D1.chd"], "Example/Example.m3u", "Example/Example"),
    (["Example/Disc/Disc.cue", "Example/Disc/Track.bin"], "Example/Disc/Disc.cue", "Example/Disc/Disc"),
])
def test_media_and_xml_share_directory_game_identity(files, launcher, stem):
    from rommfolio.library.media import launch_path

    members = [Member("psx/" + path, 1, "", "") for path in files]
    assert str(launch_path("psx", members)) == launcher
    game = dict(id=3, platform_id=1, has_simple_single_file=False, path_cover_small="roms/1/3/small.webp")
    cover, = plan_media(game, "psx", members)
    assert cover.stem == "psx/covers/" + stem


def test_regional_choices_unknown_platform_and_conflicting_layouts():
    from rommfolio.library.destinations import resolve_layout, validate_layout

    sega = {"id": 1, "slug": "genesis", "fs_slug": "md"}
    assert resolve_layout(sega, {}).folder == "md"
    regional = resolve_layout(sega, {"md": "megadrive"})
    assert regional.folder == "megadrive"
    unknown = {"id": 2, "slug": "unknown", "fs_slug": "nes"}
    assert resolve_layout(unknown, {}).folder == "nes"
    for folder in ("../escape", "nested/name", "/outside", ".", ""):
        with pytest.raises(ValueError):
            resolve_layout(unknown, {"nes": folder})
    other = resolve_layout(unknown, {"nes": "MegaDrive"})
    with pytest.raises(ValueError, match="separate"):
        validate_layout(regional, [other])


@pytest.mark.parametrize(("extension", "header"), [
    ("png", b"\x89PNG\r\n\x1a\n"), ("jpg", b"\xff\xd8\xff"), ("webp", b"RIFF1234WEBP"),
    ("gif", b"GIF89a"), ("tiff", b"II*\0"), ("bmp", b"BM" + bytes(52)),
    ("avif", b"1234ftypavif"), ("jxl", b"\xff\x0a"),
])
def test_image_allowlists_ignore_suffix(extension, header):
    from rommfolio.library.media import MediaTarget
    from rommfolio.romm.media import MediaAsset

    asset = MediaAsset("screenshot", "/assets/wrong.pdf")
    assert MediaTarget(asset, "all:shot", "shot").relative_path(header) == f"shot.{extension}"
    target = MediaTarget(asset, "screenshots", "shot")
    if extension in ("png", "jpg", "webp"):
        assert target.relative_path(header) == f"shot.{extension}"
    else:
        with pytest.raises(ValueError, match="Unsupported"):
            target.relative_path(header)


@pytest.mark.parametrize(("kind", "header"), [
    ("video", b"1234ftypiso"), ("video", b"\x30\x26\xb2\x75"), ("video", b"1234ftypM4A "),
    ("screenshot", b"\xff\xd8"), ("screenshot", b"GIF8"), ("screenshot", b"\x89PNG"),
    ("screenshot", b"<html>"), ("screenshot", b"%PDF-1.7"), ("manual", b"%PDF"),
    ("manual", b"\xef\xbb\xbf  <!DOCTYPE html>"), ("manual", b"\n<html>"),
    ("manual", b"\0binary"), ("manual", b"  "), ("manual", b"GIF89a"),
])
def test_invalid_or_wrong_kind_media(kind, header):
    from rommfolio.library.media import MediaTarget
    from rommfolio.romm.media import MediaAsset

    target = MediaTarget(MediaAsset(kind, "/assets/guide.txt"), "all:item", "item")
    with pytest.raises(ValueError, match="Unsupported"):
        target.relative_path(header)


def test_only_all_media_uses_text_manual_suffix():
    from rommfolio.library.media import MediaTarget
    from rommfolio.romm.media import MediaAsset

    asset = MediaAsset("manual", "/assets/Guide.TXT?ts=1")
    assert MediaTarget(asset, "all:guide", "guide").relative_path(b"Guide") == "guide.txt"
    for target in (MediaTarget(asset, "manuals", "guide"),
                   MediaTarget(MediaAsset("manual", "/assets/guide.pdf"), "all:guide", "guide")):
        with pytest.raises(ValueError, match="Unsupported"):
            target.relative_path(b"Guide")
