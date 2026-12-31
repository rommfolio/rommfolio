import hashlib
from unittest.mock import Mock

import pytest

from rommfolio.library import media_downloads
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import remove_media
from rommfolio.library.media_inventory import owned

from ._media import PNG, batch, move_game, remove_game
from ._media import library as library


def test_remove_media_keeps_installation_and_gamelist(library):
    lib = library
    lib.transfer.run(Mock())
    xml = lib.tmp_path / "ES-DE/gamelists/snes/gamelist.xml"
    original = xml.read_bytes()
    save = lib.root / "snes/Game.sav"
    save.write_bytes(b"save")
    remove_media(lib.inventory, 1, selection=lib.selection, config_file=lib.config)
    assert not lib.cover.exists() and not lib.inventory.has_media(1)
    assert lib.inventory.statuses([1]) == {1: "installed"}
    assert (lib.root / "snes/Game.rom").read_bytes() == b"rom"
    assert save.read_bytes() == b"save" and xml.read_bytes() == original
    batch(lib)
    assert lib.cover.read_bytes() == PNG


def test_cleanup_retries_only_io_failures(library, monkeypatch):
    from rommfolio.library.operations import refresh

    lib = library
    lib.game.update(merged_screenshots=["roms/2/1/a.png"])
    lib.transfer.run(Mock())
    lib.cover.write_bytes(b"edited")
    with monkeypatch.context() as patch:
        patch.setattr("rommfolio.library.local_library._remove_member", Mock(side_effect=OSError("offline")))
        message = remove_media(lib.inventory, 1, selection=lib.selection, config_file=lib.config)
    assert "Modified media retained" in message and "offline" in message and "Retry Local Recovery" in message
    assert lib.inventory.has_pending_work()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers") is None
    # Even restoring the original bytes must not let the retry delete this file.
    lib.cover.write_bytes(PNG)
    assert refresh(lib.inventory, lib.settings, config_file=lib.config) is None
    assert not lib.inventory.has_pending_work() and not lib.inventory.has_media(1)
    assert list(lib.media.rglob("*.png")) == [lib.cover]


def test_removal_releases_edited_media(library):
    lib = library
    lib.transfer.run(Mock())
    lib.cover.write_bytes(b"mine")
    assert "Modified media" in remove_game(lib)
    assert not lib.inventory.entries() and not lib.inventory.has_pending_work()
    assert lib.cover.read_bytes() == b"mine"
    assert not lib.inventory.has_media(1)


def test_recover_interrupted_media_move(library, monkeypatch):
    from rommfolio.library import mappings
    from rommfolio.library.operations import refresh

    lib = library
    lib.transfer.run(Mock())
    publish = mappings.publish

    def interrupt(*args):
        publish(*args)
        raise OSError("power loss")

    with monkeypatch.context() as patch:
        patch.setattr(mappings, "publish", interrupt)
        with pytest.raises(OSError, match="power loss"):
            move_game(lib)
    assert (lib.media / "other/covers/Game.png").exists()
    refresh(Inventory(lib.inventory.file), lib.settings)
    assert (lib.root / "other/Game.rom").exists()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers").path == "other/covers/Game.png"


def test_startup_recovers_publication_without_network(library, monkeypatch):
    from rommfolio.library.operations import refresh

    lib = library
    with monkeypatch.context() as patch:
        patch.setattr(media_downloads, "_finish_write", Mock(side_effect=OSError("interrupted")))
        assert lib.transfer.run(Mock()).has_warnings
    assert lib.inventory.has_pending_work()
    refresh(Inventory(lib.inventory.file), lib.settings)
    assert lib.cover.read_bytes() == PNG
    assert not lib.inventory.has_pending_work()
    lib.client.stream_media.assert_called_once()
    with lib.inventory.transaction() as db:
        assert owned(db, 1, "covers").path == "snes/covers/Game.png"


@pytest.mark.parametrize("replacement", [PNG + b"new", b"\xff\xd8\xffjpeg"], ids=["exchange", "new extension"])
def test_interrupted_refresh_retires_predecessor_only_after_recovery(library, monkeypatch, replacement):
    from rommfolio.library.operations import refresh

    lib = library
    lib.transfer.run(Mock())
    lib.client.stream_media.side_effect = lambda path, output, *_: output.write(replacement)
    with monkeypatch.context() as patch:
        patch.setattr(media_downloads, "_finish_write", Mock(side_effect=OSError("interrupted")))
        assert "interrupted" in batch(lib, refresh=True)
    assert sorted(path.read_bytes() for path in lib.cover.parent.iterdir()) == sorted([PNG, replacement])
    reopened = Inventory(lib.inventory.file)
    refresh(reopened, lib.settings)
    assert not reopened.has_pending_work()
    with reopened.transaction() as db:
        member = owned(db, 1, "covers")
        assert member.digest == hashlib.sha256(replacement).hexdigest()
    assert list(lib.cover.parent.iterdir()) == [lib.media / member.path]
    assert (lib.media / member.path).read_bytes() == replacement
    assert lib.client.stream_media.call_count == 2
