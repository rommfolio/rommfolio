"""Real disposable SQLite index and cache files, no network."""
import sqlite3
from contextlib import closing
from threading import Event
from unittest.mock import Mock

import pytest

from rommfolio.library.results import DownloadCancelled
from rommfolio.romm.cache import cache_info, clear_cache
from rommfolio.romm.client import RommClient, artwork_root, cache_directory, image_cache_path
from rommfolio.romm.storage import INDEX, maintain_storage, read_screenshot, store_screenshot


@pytest.mark.parametrize("xdg_cache", [None, ""])
def test_cache_defaults_to_home(monkeypatch, tmp_path, xdg_cache):
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    if xdg_cache is None:
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", xdg_cache)
    assert cache_directory() == home / ".cache" / "rommfolio"


@pytest.fixture
def client():
    client = RommClient("https://example.org", "token")
    yield client
    client.close()


def store(client, number, size=10):
    file = image_cache_path("screenshots", f"/assets/{number}")
    store_screenshot(client, file, b"a" * size, client.cache_epoch, client.catalogue_revision, Event())
    return file


def test_lru_survives_restart_and_trims_to_headroom(client):
    client.screenshot_limit = 100
    files = [store(client, i) for i in range(10)]
    with closing(RommClient("https://example.org", "token")) as restart:
        restart.screenshot_limit = 100
        assert read_screenshot(restart, files[0], restart.cache_epoch) == b"a" * 10
        files.append(store(restart, 10))
        assert [i for i, file in enumerate(files) if not file.exists()] == [1, 2]
        restart.screenshot_limit = 50
        maintain_storage(restart, restart.cache_epoch)
        assert [i for i, file in enumerate(files) if file.exists()] == [0, 8, 9, 10]


def test_lower_limit_trims_across_batches_without_removing_recent_hits(client):
    files = [store(client, i, 1) for i in range(300)]
    assert read_screenshot(client, files[0], client.cache_epoch) == b"a"
    client.screenshot_limit = 10
    maintain_storage(client, client.cache_epoch)

    kept = {files[0], *files[-8:]}
    assert {file for file in files if file.exists()} == kept
    with closing(sqlite3.connect(files[0].parent / INDEX)) as db:
        assert {key for key, in db.execute("SELECT key FROM image")} == {file.name for file in kept}


@pytest.mark.parametrize("damage", ["missing", "corrupt", "incompatible"])
def test_rebuild_index_from_files_preserves_hits(client, damage):
    file = store(client, 1)
    index = file.parent / INDEX
    if damage == "missing":
        index.unlink()
    elif damage == "corrupt":
        index.write_bytes(b"broken")
    else:
        replacement = index.with_suffix(".new")
        with closing(sqlite3.connect(replacement)) as db:
            db.execute("CREATE TABLE image(key TEXT PRIMARY KEY, game_id INTEGER, size INTEGER, accessed INTEGER)")
        replacement.replace(index)

    maintain_storage(client, client.cache_epoch)
    with closing(sqlite3.connect(index)) as db:
        assert db.execute("SELECT * FROM image").fetchall() == [(file.name, 10, file.stat().st_mtime_ns)]
    assert read_screenshot(client, file, client.cache_epoch) == b"a" * 10


def test_recover_index_and_external_removals(client):
    client.screenshot_limit = 20
    first = store(client, 1)
    index = first.parent / INDEX
    first.unlink()
    assert not read_screenshot(client, first, client.cache_epoch)
    second = store(client, 2)
    index.write_bytes(b"")
    third = store(client, 3)
    assert third.exists() and second.exists()
    store(client, 4)
    assert not second.exists() and not third.exists()
    for file in first.parent.iterdir():
        file.unlink()
    first.parent.rmdir()
    assert store(client, 4).exists()


def test_clear_blocks_late_writes_and_off_keeps_no_files(client):
    file = store(client, 1)
    other = file.with_name("unrelated")
    other.write_bytes(b"keep")
    epoch = client.cache_epoch
    clear_cache(client, "screenshots")
    with pytest.raises(DownloadCancelled):
        store_screenshot(client, file, b"late", epoch, None, Event())
    assert list(file.parent.iterdir()) == [other]
    store(client, 2)
    client.screenshot_limit = 0
    maintain_storage(client, client.cache_epoch)
    assert not store(client, 3).exists()
    assert not cache_info(client).screenshots
    assert other.read_bytes() == b"keep"


def test_pressure_uses_cache_drive_and_does_not_grow(client, monkeypatch):
    file = store(client, 1)
    client.on_low_space = Mock()
    space = Mock(return_value=Mock(free=1))
    monkeypatch.setattr("rommfolio.romm.storage.disk_usage", space)
    assert not store(client, 2).exists()
    assert client.low_space and not file.exists()
    client.on_low_space.assert_called_once()
    space.assert_called_with(artwork_root().parent)
    space.return_value.free = 200_000_000
    assert store(client, 3).exists() and not client.low_space


def test_linked_cache_and_index_are_not_followed(client, tmp_path):
    directory = artwork_root() / "screenshots"
    directory.parent.mkdir(parents=True)
    directory.symlink_to(tmp_path)
    assert not store(client, 1).exists()
    directory.unlink()
    directory.mkdir()
    target = tmp_path / "other"
    target.write_bytes(b"keep")
    (directory / INDEX).symlink_to(target)
    assert not store(client, 2).exists()
    clear_cache(client)
    assert target.read_bytes() == b"keep"


def test_restart_recovers_replacement_before_index_commit(client, monkeypatch):
    from rommfolio.romm import storage

    first = store(client, 1)
    second = store(client, 2)
    partial = first.with_name(".artwork-deadbeef")
    partial.write_bytes(b"unfinished")
    unrelated = first.with_name(".artwork-not-a-temp")
    unrelated.write_bytes(b"keep")
    with monkeypatch.context() as patch:
        patch.setattr(storage, "_evict", Mock(side_effect=OSError("interrupted")))
        store(client, 1, 15)
        third = store(client, 3)
    second.unlink()
    with closing(RommClient("https://example.org", "token")) as restart:
        maintain_storage(restart, restart.cache_epoch)
        with closing(sqlite3.connect(first.parent / INDEX)) as db:
            assert set(db.execute("SELECT key,size FROM image")) == {
                (first.name, 15), (third.name, 10)}
        assert read_screenshot(restart, third, restart.cache_epoch) == b"a" * 10
    assert not partial.exists() and unrelated.read_bytes() == b"keep"
