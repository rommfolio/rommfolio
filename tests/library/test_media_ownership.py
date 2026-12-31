from unittest.mock import Mock

import pytest
from _inventory_fixtures import set_library

from rommfolio.config import write_config
from rommfolio.library import media_downloads
from rommfolio.library.inventory import Inventory
from rommfolio.library.media_inventory import owned
from rommfolio.library.results import InstallationStatus
from rommfolio.library.transfers import DownloadRequest, Transfer

from ._media import PNG, batch, move_game, remove_game
from ._media import library as library


def test_second_install_cannot_take_missing_same_stem_media(library):
    lib = library
    lib.transfer.run(Mock())
    lib.cover.unlink()
    game = dict(lib.game, id=3, fs_name="game.zip", path_cover_large="roms/2/3/cover.jpg",
                files=[dict(lib.game["files"][0], file_name="game.zip")])
    lib.client.api.return_value = game
    request = DownloadRequest.from_game(game, lib.platform, lib.selection)
    result = Transfer(lib.inventory, lib.client, lib.settings, lib.config, request).run(Mock())
    assert result.result.status is InstallationStatus.INSTALLED
    assert "Conflicting media path" in result.result.message
    lib.client.stream_media.assert_called_once()
    assert not lib.cover.exists()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers") and not owned(db, 3, "covers")


def test_move_then_remove_offline_retains_unrelated_files_and_existing_dirs(library):
    lib = library
    lib.cover.parent.mkdir(parents=True)
    lib.transfer.run(Mock())
    save = lib.cover.with_suffix(".sav")
    save.write_bytes(b"save")
    move_game(lib)
    assert not lib.cover.exists()
    assert (lib.media / "other/covers/Game.png").read_bytes() == PNG
    assert "removed" in remove_game(lib)
    assert not (lib.media / "other").exists()
    assert save.read_bytes() == b"save"
    assert not lib.inventory.entries()
    lib.client.api.assert_called_once()


def test_changed_media_and_destination_conflicts_block_move(library):
    lib = library
    lib.transfer.run(Mock())
    lib.cover.write_bytes(b"edit")
    with pytest.raises(ValueError, match="Modified"):
        move_game(lib)
    lib.cover.write_bytes(PNG)
    new = lib.media / "other/covers/Game.png"
    new.parent.mkdir(parents=True)
    new.write_bytes(PNG)
    with pytest.raises(ValueError, match="destination"):
        move_game(lib)
    assert new.read_bytes() == lib.cover.read_bytes() == PNG
    assert (lib.root / "snes/Game.rom").exists()
    assert not lib.inventory.pending_moves()


@pytest.mark.parametrize("reset_server", [False, True])
def test_library_replacement_forgets_media_without_deleting(library, reset_server):
    lib = library
    lib.transfer.run(Mock())
    candidate = Inventory(lib.tmp_path / "new")
    set_library(candidate, lib.root if reset_server else lib.tmp_path / "new-roms")
    lib.inventory.replace_library(candidate, expected=lib.selection, reset_server=reset_server)
    with lib.inventory.transaction() as db:
        assert not owned(db, 1, "covers")
    assert lib.cover.read_bytes() == PNG


@pytest.mark.parametrize("clear", [False, True])
def test_media_selection_forgets_claims_only(library, clear):
    from rommfolio.library.operations import change_media_folder

    lib = library
    lib.game["has_manual"] = True
    lib.transfer.run(Mock())
    original = lib.inventory.entries()
    other = lib.tmp_path / "other"
    other.mkdir()
    change_media_folder(lib.inventory, lib.config, None if clear else other, selection=lib.selection)
    with lib.inventory.transaction() as db:
        assert not owned(db, 1, "covers")
    assert lib.cover.read_bytes() == PNG
    assert lib.inventory.entries() == original
    assert lib.inventory.selection() == lib.selection
    assert not list(other.iterdir())


def test_missing_media_folder_keeps_ownership_until_storage_returns(library):
    from rommfolio.library.operations import refresh

    lib = library
    lib.transfer.run(Mock())
    offline = lib.media.rename(lib.tmp_path / "offline")
    assert "pending" in remove_game(lib)
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers")
    offline.rename(lib.media)
    refresh(lib.inventory, lib.settings, config_file=lib.config)
    assert not lib.cover.exists()
    assert not lib.inventory.has_pending_work()


def test_rescan_and_new_token_do_not_recheck_media(library, monkeypatch):
    from rommfolio.config import save_connection
    from rommfolio.library.operations import rescan_library

    lib = library
    lib.transfer.run(Mock())
    save_connection(lib.config, "https://example.org", "new")
    lib.client.games.return_value = ([], 0)
    lib.client.stream_media.reset_mock()
    monkeypatch.setattr(media_downloads, "open_root", Mock(side_effect=AssertionError))
    rescan_library(lib.inventory, lib.settings, lib.client, [], selection=lib.selection)
    lib.client.stream_media.assert_not_called()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers")
    assert lib.cover.read_bytes() == PNG


def test_folder_change_moves_rom_media_and_gamelist_together(library):
    from rommfolio.library.destinations import read_overrides
    from rommfolio.library.operations import change_mapping

    lib = library
    assert not lib.transfer.run(Mock()).has_warnings
    xml = lib.tmp_path / "ES-DE/gamelists/snes/gamelist.xml"
    cover = lib.cover.read_bytes()
    change_mapping(lib.inventory, lib.settings, "snes", "sfc", [lib.platform],
                   selection=lib.selection, config_file=lib.config)
    assert (lib.root / "sfc/Game.rom").read_bytes() == b"rom"
    assert read_overrides(lib.settings) == {"snes": "sfc"}
    assert (xml.parents[1] / "sfc/gamelist.xml").is_file()
    assert b"Game.rom" not in xml.read_bytes()
    assert not lib.cover.exists()
    moved = lib.media / "sfc/covers/Game.png"
    assert moved.read_bytes() == cover
    moved.unlink()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers").path == "sfc/covers/Game.png"
    lib.client.stream_media.side_effect = lambda path, file, *_: file.write(PNG)
    assert "Checked" in batch(lib)
    assert (lib.media / "sfc/covers/Game.png").read_bytes() == PNG


def test_local_mapping_keeps_server_paths_and_manual_layout_on_frontend_change(library):
    from rommfolio.library.destinations import read_overrides
    from rommfolio.library.operations import change_mapping

    lib = library
    platform = dict(id=2, fs_slug="server-name", icon_slugs=("ngc", "server-name"))
    request = DownloadRequest.from_game(lib.game, platform, lib.selection)
    lib.client.stream_media.side_effect = lambda path, file, *_: file.write(PNG)
    transfer = Transfer(lib.inventory, lib.client, lib.settings, lib.config, request)
    assert not transfer.run(Mock()).has_warnings
    assert (lib.root / "server-name/Game.rom").is_file()
    assert (lib.media / "server-name/covers/Game.png").is_file()
    assert not lib.settings.exists()
    assert request.slug == "server-name"
    write_config(lib.config, {"frontend": "manual", "media_folder": str(lib.media)})
    change_mapping(lib.inventory, lib.settings, request.slug, "Custom-GC", [platform],
                   config_file=lib.config, selection=lib.selection)
    assert read_overrides(lib.settings) == {"server-name": "Custom-GC"}
    write_config(lib.config, {"frontend": "es-de", "media_folder": str(lib.media)})
    assert "Refreshed" in transfer.media.refresh_gamelists(lib.settings, [platform], Mock())
    assert (lib.root / "Custom-GC/Game.rom").is_file()
    assert (lib.media / "Custom-GC/covers/Game.png").is_file()
