from unittest.mock import Mock

import pytest
from _inventory_fixtures import history_entries

from rommfolio.config import write_config
from rommfolio.library import media_downloads
from rommfolio.library.media_inventory import owned
from rommfolio.library.results import InstallationStatus

from ._media import PNG, batch
from ._media import library as library


def test_transfer_uses_live_detail_after_publication(library):
    lib = library
    progress = Mock()
    planned = Mock()
    result = lib.transfer.run(progress, planned=planned)
    planned.assert_called_once_with(("covers",))
    assert not result.has_warnings, result.result.message
    assert lib.cover.read_bytes() == PNG
    lib.client.api.assert_called_once_with("roms/1")
    progress.assert_called_with(len(PNG), len(PNG))
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers").size == len(PNG)
    assert history_entries(lib.inventory)[0].size == 3
    assert history_entries(lib.inventory)[0].status_label == "ROM + Media Downloaded"


@pytest.mark.parametrize("problem", ["space", "symlink", "unknown", "changed", "format"])
def test_media_failure_never_overwrites_or_fails_rom(library, monkeypatch, problem):
    lib = library
    outside = lib.tmp_path / "outside"
    outside.mkdir()
    if problem == "space":
        monkeypatch.setattr(media_downloads, "available_bytes", lambda fd: 0)
    elif problem == "symlink":
        (lib.media / "snes").symlink_to(outside)
    elif problem == "unknown":
        lib.cover.parent.mkdir(parents=True)
        lib.cover.write_bytes(b"mine")
    elif problem == "changed":
        write_config(lib.config, {"media_folder": str(outside)})
    else:
        lib.client.stream_media.side_effect = lambda path, output, *_: output.write(b"<html>")
    outcome = lib.transfer.run(Mock())
    assert outcome.result.status is InstallationStatus.INSTALLED and outcome.has_warnings
    assert (lib.tmp_path / "ES-DE/gamelists/snes/gamelist.xml").is_file()
    assert not list(outside.iterdir())
    assert not list(lib.media.rglob(".rommfolio*"))
    assert lib.cover.read_bytes() == b"mine" if problem == "unknown" else not lib.cover.exists()
    assert "Download Missing Media" in history_entries(lib.inventory)[0].message
    assert history_entries(lib.inventory)[0].status_label == "ROM Downloaded · Media Incomplete"


@pytest.mark.parametrize("library", [{"frontend": "manual", "media_download_format": key} for key in ("none", "batocera", "unknown")],
                         indirect=True)
def test_disabled_format_skips_install_media_and_manual_requests(library):
    lib = library
    result = lib.transfer.run(Mock())
    assert result.result.status is InstallationStatus.INSTALLED and not result.has_warnings
    assert history_entries(lib.inventory)[0].status_label == "ROM Downloaded"
    lib.client.api.reset_mock()
    batch(lib)
    batch(lib, refresh=True)
    lib.client.api.assert_not_called()
    lib.client.stream_media.assert_not_called()
    assert not list(lib.media.iterdir())
    assert not (lib.tmp_path / "ES-DE/gamelists/snes/gamelist.xml").exists()


@pytest.mark.parametrize(("library", "no_art"), [({"media_folder": None}, False), ({}, True)],
                         ids=["unset", "no artwork"], indirect=["library"])
def test_no_media_requests_or_failures_without_folder_or_artwork(library, no_art):
    lib = library
    if no_art:
        lib.game.update(path_cover_large="", merged_screenshots=[], has_manual=False,
                        user_screenshots=[{"path": "roms/2/1/private.png"}])
    outcome = lib.transfer.run(Mock())
    assert outcome.result.status is InstallationStatus.INSTALLED and not outcome.has_warnings
    lib.client.stream_media.assert_not_called()
    assert not list(lib.media.iterdir())


def test_nested_set_uses_installed_launcher_and_first_shot_bytes(library):
    lib = library
    files = {"Launch.v2.cue": b'FILE "track.bin" BINARY\n', "track.bin": b"track"}
    resources = "/assets/romm/resources/roms/2/1/"
    lib.game.update(fs_name="Set.v1", has_simple_single_file=False,
                    files=[dict(id=i, file_path="roms/snes/Set.v1/Disc 1", file_name=name,
                                file_size_bytes=len(content))
                           for i, (name, content) in enumerate(files.items(), 1)],
                    merged_screenshots=[resources + name for name in ("2.jpg", "0.png", "2.jpg?v=2")],
                    path_manual="roms/2/1/manual.pdf")
    lib.client.stream_rom.side_effect = lambda game, output, *_, file: output.write(files[file["file_name"]])
    assets = {"image": PNG, "manual.pdf": b"%PDF-1.7", "2.jpg": b"RIFF1234WEBPimage"}
    lib.client.stream_media.side_effect = lambda path, output, *_: output.write(assets[path.split("/")[-1]])
    lib.transfer.verify_on_disk = True
    checked = []
    result = lib.transfer.run(Mock(), verification=lambda done, size: checked.append((done, size)))
    assert checked[:4] == [(n, len(data)) for data in files.values() for n in (0, len(data))]
    assert result.result.status is InstallationStatus.INSTALLED and not result.has_warnings, result.result.message
    assert sorted(call.args[0] for call in lib.client.stream_media.call_args_list) == sorted(
        resources + name for name in assets)
    assert {str(p.relative_to(lib.media)): p.read_bytes() for p in lib.media.rglob("*") if p.is_file()} == {
        "snes/covers/Set.v1/Disc 1/Launch.v2.png": PNG,
        "snes/manuals/Set.v1/Disc 1/Launch.v2.pdf": assets["manual.pdf"],
        "snes/screenshots/Set.v1/Disc 1/Launch.v2.webp": assets["2.jpg"],
    }
    assert len(result.local.members) == 2


def test_cancel_media_keeps_installed_game_and_completed_assets(library):
    lib = library
    lib.game["path_manual"] = "roms/2/1/manual"

    def stream(path, output, cancel, progress):
        if path.endswith("manual"):
            cancel.set()
        lib.stream(path, output, cancel, progress)

    lib.client.stream_media.side_effect = stream
    outcome = lib.transfer.run(Mock())
    assert outcome.result.status is InstallationStatus.INSTALLED and outcome.has_warnings
    assert lib.cover.read_bytes() == PNG
    assert not list(lib.media.rglob("*.pdf"))
    assert history_entries(lib.inventory)[0].state == "downloaded"


def test_cancel_between_assets_leaves_unchecked_items_unreported(library):
    lib = library
    lib.game["path_manual"] = "roms/2/1/manual"

    def cancel_after_cover(kind, state):
        if (kind, state) == ("covers", "complete"):
            lib.transfer.cancel()

    outcome = lib.transfer.run(Mock(), item_changed=cancel_after_cover)
    assert outcome.local.state == "installed"
    assert "Preferences → Download Missing Media" in outcome.result.message
    assert lib.cover.read_bytes() == PNG
    lib.client.stream_media.assert_called_once()
