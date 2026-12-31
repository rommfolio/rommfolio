"""Reduced detail fixtures based on RomM 5.5's schema and romArtwork.test.ts."""
import pytest

from rommfolio.romm.media import MediaAsset, game_media

ROOT = "/assets/romm/resources/roms/1/1/"


def test_provider_variants_and_resource_routes():
    detail = {
        "platform_id": 1, "id": 1,
        "path_cover_large": ROOT + "cover/big.png?ts=2026-01-01 12:00:00",
        "path_cover_small": ROOT + "cover/small.webp",
        "merged_screenshots": [ROOT + "screenshots/2.jpg", ROOT + "screenshots/0.jpg",
                               ROOT + "screenshots/2.jpg?v=1"],
        "has_manual": True, "path_manual": "roms/1/1/manual/1.pdf",
        "path_video": "roms/1/1/video/video.mp4",
        "ss_metadata": {
            "video_path": "roms/1/1/video/video.mp4",
            "video_normalized_path": "roms/1/1/video_normalized/video-normalized.mp4",
            "box2d_path": "roms/1/1/box2d/front.png",
            "box2d_side_path": "roms/1/1/box2d_side/side.png",
            "logo_path": "roms/1/1/logo/logo.png",
            "marquee_path": "roms/1/1/marquee/marquee.png",
            "miximage_path": "roms/1/1/miximage/a.png",
            "miximage_v2_path": "roms/1/1/miximage_v2/b.png",
            "physical_path": "roms/1/1/physical/disc.png",
            "physical_extra_discs": [{"disc": 2, "path": "roms/1/1/physical/disc2.png"}],
            "bezel_path": "roms/1/1/bezel/frame.png",
        },
        "gamelist_metadata": {"box3d_path": "roms/1/1/box3d/a.png",
                              "fanart_path": "roms/1/1/fanart/art.png",
                              "title_screen_path": "roms/1/1/title_screen/title.png"},
        "launchbox_metadata": {"box3d_path": "roms/1/1/box3d/b.png",
                               "box2d_back_path": "roms/1/1/box2d_back/back.png",
                               "box2d_path": "roms/1/1/cover/big.png"},
    }
    grouped = {}
    for asset in game_media(detail):
        assert asset.path.startswith(ROOT)
        grouped.setdefault(asset.kind, []).append(asset.path.removeprefix(ROOT))
    assert grouped == {
        "box2d": ["cover/big.png?ts=2026-01-01%2012:00:00", "box2d/front.png"],
        "screenshot": ["screenshots/2.jpg", "screenshots/0.jpg"],
        "manual": ["manual/1.pdf"],
        "video": ["video/video.mp4", "video_normalized/video-normalized.mp4"],
        "box2d_side": ["box2d_side/side.png"], "logo": ["logo/logo.png"],
        "marquee": ["marquee/marquee.png"], "miximage": ["miximage/a.png"],
        "miximage_v2": ["miximage_v2/b.png"],
        "physical": ["physical/disc.png", "physical/disc2.png"],
        "bezel": ["bezel/frame.png"], "box3d": ["box3d/a.png", "box3d/b.png"],
        "fanart": ["fanart/art.png"], "title_screen": ["title_screen/title.png"],
        "box2d_back": ["box2d_back/back.png"],
    }


def test_no_resources_or_personal_media():
    assert game_media({
        "ss_metadata": None, "launchbox_metadata": {}, "merged_screenshots": [],
        "path_cover_large": "", "path_manual": None, "has_manual": False,
        "url_manual": "https://example.org/manual.pdf", "youtube_video_id": "123",
        "user_screenshots": [{"path": ROOT + "private.png"}],
        "all_user_screenshots": [{"path": ROOT + "gallery.png"}],
        "user_saves": [{"screenshot_path": ROOT + "save.png"}],
        "user_states": [{"screenshot_path": ROOT + "state.png"}],
        "screenshot_path": ROOT + "last.png",
    }) == []


@pytest.mark.parametrize("bad", ["https://example.org/x", "//example.org/x", "/srv/romm/x",
                                 "roms/1/2/x", ROOT + "%2e%2e/x", ROOT + "%252e%252e/x"])
def test_unusable_advertisements_preserve_slots_and_allow_cover_fallback(bad):
    assert game_media({
        "id": 1, "platform_id": 1, "path_cover_large": bad,
        "path_cover_small": ROOT + "small.webp", "has_manual": True,
        "merged_screenshots": [bad, ROOT + "next.png"],
    }) == [MediaAsset("box2d", ROOT + "small.webp"), MediaAsset("screenshot", None),
           MediaAsset("screenshot", ROOT + "next.png"), MediaAsset("manual", None)]


def test_library_files_use_file_ids_not_filesystem_paths():
    assert game_media({"files": [
        {"id": 2, "category": "manual", "file_name": "Guide #1.md", "full_path": "/srv/x"},
        {"id": 3, "category": "screenshot", "file_name": "a.png"},
        {"id": 4, "is_top_level": True, "file_name": "Trailer.MP4"},
        {"id": 5, "is_top_level": True, "file_name": "Poster.jpg"},
        {"id": 6, "is_top_level": False, "file_name": "cutscene.mp4"},
        {"id": 7, "is_top_level": True, "file_name": "Game.sfc"},
    ]}) == [
        MediaAsset("manual", "/api/roms/2/files/content/Guide%20%231.md"),
        MediaAsset("screenshot", "/api/roms/3/files/content/a.png"),
        MediaAsset("video", "/api/roms/4/files/content/Trailer.MP4"),
        MediaAsset("artwork", "/api/roms/5/files/content/Poster.jpg"),
    ]
