from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rommfolio.config import write_config
from rommfolio.library.transfers import DownloadRequest, Transfer

PNG = b"\x89PNG\r\n\x1a\nimage"


@pytest.fixture
def library(tmp_path, request, selected_library):
    inventory = selected_library
    selection = inventory.selection()
    root, media = selection.root, tmp_path / "media"
    media.mkdir()
    config = tmp_path / "config.json"
    write_config(config, {"media_folder": str(media), **getattr(request, "param", {})})
    game = dict(id=1, platform_id=2, fs_name="Game.rom", fs_path="roms/snes",
                has_simple_single_file=True, path_cover_large="roms/2/1/image",
                files=[dict(file_path="roms/snes", file_name="Game.rom", file_size_bytes=3)])
    platform = dict(id=2, fs_slug="snes")
    download_request = DownloadRequest.from_game(game, platform, selection)
    client = Mock()
    client.api.return_value = game
    client.stream_rom.side_effect = lambda game, output, *args, **kwargs: output.write(b"rom")

    def stream(path, output, cancel, progress):
        assert (root / "snes/Game.rom").read_bytes() == b"rom"
        assert inventory.entries()[0].state == "installed"
        output.write(PNG)
        progress(len(PNG), len(PNG))

    client.stream_media.side_effect = stream
    settings = tmp_path / "destinations"
    transfer = Transfer(inventory, client, settings, config, download_request)
    return SimpleNamespace(
        tmp_path=tmp_path, inventory=inventory, selection=selection, root=root, media=media,
        cover=media / "snes/covers/Game.png", settings=settings, config=config,
        game=game, platform=platform, client=client, stream=stream,
        download_request=download_request, transfer=transfer,
    )


def batch(lib, refresh=False):
    return lib.transfer.media.batch(lib.settings, [lib.platform], Mock(), refresh=refresh)


def remove_game(lib):
    from rommfolio.library.local_library import preview_removal, remove

    entry, = lib.inventory.entries()
    preview = preview_removal(lib.inventory, entry, selection=lib.selection, settings_file=lib.settings, platforms=[])
    return remove(lib.inventory, preview, settings_file=lib.settings, platforms=[])


def move_game(lib):
    from rommfolio.library.operations import change_mapping

    change_mapping(lib.inventory, lib.settings, "snes", "other", ["snes"], selection=lib.selection)
