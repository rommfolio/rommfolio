from unittest.mock import Mock

import pytest
from _inventory_fixtures import history_entries

from rommfolio.config import update_config, write_config
from rommfolio.library.media_inventory import owned
from rommfolio.library.results import InstallationStatus
from rommfolio.library.transfers import Transfer

from ._media import PNG, batch, move_game, remove_game
from ._media import library as library


def test_unavailable_media_root_retries_when_storage_returns(library):
    lib = library
    offline = lib.media.rename(lib.tmp_path / "offline")
    result = lib.transfer.run(Mock())
    assert result.result.status is InstallationStatus.INSTALLED and result.has_warnings
    lib.client.stream_media.assert_not_called()
    assert not lib.media.exists()
    offline.rename(lib.media)
    assert "Checked" in batch(lib)
    assert lib.cover.read_bytes() == PNG


def test_disabling_media_during_refresh_preserves_ownership(library):
    lib = library
    lib.transfer.run(Mock())
    with lib.inventory.transaction() as db:
        original = owned(db, 1, "covers")

    def disable(path, output, *_):
        output.write(PNG + b"replacement")
        write_config(lib.config, {"media_folder": str(lib.media), "frontend": "manual"})

    lib.client.stream_media.side_effect = disable
    batch(lib, refresh=True)
    assert lib.cover.read_bytes() == PNG
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers") == original


def test_partial_retry_and_refresh(library):
    lib = library
    lib.game["path_manual"] = "roms/2/1/manual"

    def partial(path, output, *_):
        if path.endswith("image"):
            raise OSError("offline")
        output.write(b"%PDF-1.4")

    lib.client.stream_media.side_effect = partial
    states = []
    result = lib.transfer.run(Mock(), item_changed=lambda *event: states.append(event))
    assert states == [("covers", "checking"), ("covers", "failed"),
                      ("manuals", "checking"), ("manuals", "complete")]
    assert result.has_warnings and result.local.state == "installed"
    assert "Preferences → Download Missing Media" in result.result.message
    assert "offline" in result.result.message
    assert (lib.media / "snes/manuals/Game.pdf").exists()
    lib.client.stream_media.reset_mock()
    lib.client.stream_media.side_effect = lib.stream
    assert "Checked" in batch(lib)
    lib.client.stream_media.assert_called_once()
    del lib.game["path_manual"]
    lib.client.stream_media.side_effect = lambda path, output, *_: output.write(b"bad")
    assert "Unsupported" in batch(lib, True)
    assert lib.cover.read_bytes() == PNG
    lib.client.stream_media.reset_mock()
    assert "Checked" in batch(lib)
    lib.client.stream_media.assert_not_called()
    lib.client.stream_media.side_effect = lambda path, output, *_: output.write(PNG + b"new")
    assert "Checked" in batch(lib, True)
    assert lib.cover.read_bytes() == PNG + b"new"
    lib.client.stream_media.side_effect = lambda path, output, *_: output.write(b"\xff\xd8\xffjpg")
    assert "Checked" in batch(lib, True)
    assert not lib.cover.exists()
    assert lib.cover.with_suffix(".jpg").exists()
    assert not list(lib.media.rglob(".rommfolio*"))
    assert len(history_entries(lib.inventory)) == 1


def test_refresh_never_replaces_changed_media(library):
    lib = library
    lib.transfer.run(Mock())

    def change(path, output, *_):
        lib.cover.write_bytes(b"mine")
        output.write(PNG + b"new")

    lib.client.stream_media.side_effect = change
    assert "changed" in batch(lib, True)
    assert "Modified" in batch(lib, True)
    assert lib.cover.read_bytes() == b"mine"


@pytest.mark.parametrize("library", [{"frontend": "manual", "media_download_format": "all"}], indirect=True)
def test_all_retry_reordered_screenshots_and_refresh(library):
    lib = library
    shots = ["roms/2/1/" + name for name in ("z", "a", "b")]
    lib.game.update(name="Same", merged_screenshots=[*shots, shots[0] + "?ts=2"],
                    ss_metadata={"bezel_path": "roms/2/1/frame.jpg"})
    data = {"image": PNG, "z": PNG + b"z", "b": PNG + b"b", "frame.jpg": b"GIF89aframe"}

    def stream(path, output, *_):
        name = path.partition("?")[0].split("/")[-1]
        if name not in data:
            raise OSError("offline")
        output.write(data[name])

    lib.client.stream_media.side_effect = stream
    states = []
    planned = Mock()
    result = lib.transfer.run(Mock(), planned=planned, item_changed=lambda *event: states.append(event))
    assert "screenshot-002: offline" in result.result.message
    planned.assert_called_once_with(("box2d-001", "screenshot-001", "screenshot-002",
                                     "screenshot-003", "bezel-001"))
    assert ("screenshot-002", "failed") in states and ("screenshot-003", "complete") in states
    folder = lib.media / "snes/Same [1]"
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        "box2d-001.png": PNG, "screenshot-001.png": data["z"],
        "screenshot-003.png": data["b"], "bezel-001.gif": data["frame.jpg"]}
    lib.game["merged_screenshots"] = [shots[2], shots[0] + "?ts=3", shots[1], "roms/2/1/new"]
    lib.client.stream_media.reset_mock()
    data.update(a=PNG + b"a", new=PNG + b"new")
    assert "Checked" in batch(lib)
    assert [call.args[0].split("/")[-1] for call in lib.client.stream_media.call_args_list] == ["a", "new"]
    data["b"] += b"updated"
    assert "Checked" in batch(lib, refresh=True)
    for index, name in enumerate(("z", "a", "b", "new"), 1):
        assert (folder / f"screenshot-{index:03}.png").read_bytes() == data[name]


def test_format_switch_preserves_other_claims_and_strangers(library):
    lib = library
    lib.game.update(name="Game", has_manual=True)
    assert lib.transfer.run(Mock()).has_warnings
    folder = lib.media / "snes/Game [1]"
    folder.mkdir()
    stranger = folder / "box2d-001.png"
    stranger.write_bytes(b"mine")

    def switch(key):
        write_config(lib.config, {"media_folder": str(lib.media), "frontend": key, "media_download_format": "all"})
        lib.transfer = Transfer(lib.inventory, lib.client, lib.settings, lib.config, lib.download_request)

    switch("manual")
    lib.game.update(has_manual=False, merged_screenshots=["roms/2/1/shot"])
    assert "Unmanaged" in batch(lib)
    assert stranger.read_bytes() == b"mine"
    shot = folder / "screenshot-001.png"
    assert shot.read_bytes() == lib.cover.read_bytes() == PNG
    switch("es-de")
    assert "Checked" in batch(lib)
    move_game(lib)
    assert (lib.media / "other/Game [1]/screenshot-001.png").read_bytes() == PNG
    assert "removed" in remove_game(lib)
    assert not (lib.media / "other").exists()
    assert stranger.read_bytes() == b"mine"


@pytest.mark.parametrize("library", [{"frontend": "manual", "media_download_format": "all"}], indirect=True)
def test_all_cancel_between_variants_stops_after_failed_item(library):
    lib = library
    lib.game.update(path_cover_large=None, merged_screenshots=[
        "roms/2/1/first", "../invalid", "roms/2/1/last"])

    def cancel(key, state):
        if state == "failed":
            lib.transfer.cancel()

    result = lib.transfer.run(Mock(), item_changed=cancel)
    assert result.has_warnings and result.local.state == "installed"
    lib.client.stream_media.assert_called_once()
    assert (lib.media / "snes/Game.rom [1]/screenshot-001.png").read_bytes() == PNG


@pytest.mark.parametrize("library", [
    {"frontend": layout, "media_download_format": "all", "media_download_types": ["screenshot", "logo"]}
    for layout in ("es-de", "manual")
], indirect=True)
def test_selected_types_filter_install_retry_and_refresh(library):
    lib = library
    lib.game.update(has_manual=True, path_video="roms/2/1/video",
                    merged_screenshots=["roms/2/1/first", "roms/2/1/second"],
                    ss_metadata={"marquee_path": "roms/2/1/sign", "logo_path": "roms/2/1/logo"})

    def requested():
        return sorted(call.args[0].split("/")[-1] for call in lib.client.stream_media.call_args_list)

    planned = Mock()
    assert not lib.transfer.run(Mock(), planned=planned).has_warnings
    if lib.transfer.media.format == "all":
        planned.assert_called_once_with(("screenshot-001", "screenshot-002", "logo-001"))
        expected = ["first", "logo", "second"]
    else:
        planned.assert_called_once_with(("marquees", "screenshots"))
        expected = ["first", "logo"]
    assert requested() == expected
    lib.client.stream_media.reset_mock()
    assert "Checked" in batch(lib, refresh=True)
    assert requested() == expected

    # Enable only covers. Existing, now disabled, files remain owned and untouched.
    files = {path for path in lib.media.rglob("*") if path.is_file()}
    update_config(lib.config, media_download_types=["box2d"])
    lib.transfer = Transfer(lib.inventory, lib.client, lib.settings, lib.config, lib.download_request)
    for refresh in (False, True):
        lib.client.stream_media.reset_mock()
        assert "Checked" in batch(lib, refresh)
        assert requested() == ["image"]
    assert all(path.read_bytes() == PNG for path in files)
    with lib.inventory.transaction() as db:
        assert db.execute("SELECT count(*) FROM media_files").fetchone()[0] == len(files) + 1


@pytest.mark.parametrize("library", [{"media_download_types": []}, {"media_download_types": ["bezel"]}],
                         indirect=True)
def test_no_types_for_format_skips_media_requests(library):
    assert not library.transfer.run(Mock()).has_warnings
    library.client.api.reset_mock()
    assert "disabled" in batch(library, refresh=True)
    library.client.api.assert_not_called()
    library.client.stream_media.assert_not_called()
