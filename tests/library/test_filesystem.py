from threading import Event

import pytest

from rommfolio.library.filesystem import (
    library_disk_usage,
    open_root,
    operation_lock,
    parent_directory,
    path_key,
    publish,
    safe_path,
)


def test_lock_contends_and_releases_after_failure(tmp_path):
    lock = tmp_path / "operations.lock"
    with pytest.raises(RuntimeError, match="interrupted"), operation_lock(lock):
        with pytest.raises(ValueError, match="Another library operation"), operation_lock(lock):
            pytest.fail("Concurrent operation acquired the lock")
        raise RuntimeError("interrupted")
    with operation_lock(lock):
        pass


def test_root_rejects_relative_paths():
    with pytest.raises(ValueError), open_root("relative"):
        pytest.fail("Opened a relative root")


@pytest.mark.parametrize("suffix", ["", "library"])
def test_root_rejects_symlinks_and_symlink_ancestors(tmp_path, suffix):
    actual = tmp_path / "actual"
    (actual / "library").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    with pytest.raises(OSError), open_root(alias / suffix):
        pytest.fail("Followed a symlink")


def test_traversal_creates_missing_directories(tmp_path):
    (tmp_path / "platform").mkdir()
    with (
        open_root(tmp_path) as root_fd,
        parent_directory(root_fd, "platform/game/disc/file.bin", create=True),
    ):
        pass
    assert (tmp_path / "platform/game/disc").is_dir()


@pytest.mark.parametrize("name, error", [("platform", ValueError), ("link", OSError)])
def test_traversal_refuses_symlinks_and_case_collisions(tmp_path, name, error):
    (tmp_path / "Platform").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "Platform", target_is_directory=True)
    with (
        open_root(tmp_path) as root_fd,
        pytest.raises(error),
        parent_directory(root_fd, f"{name}/file.bin", create=True),
    ):
        pytest.fail(f"Traversed {name}")


def test_publish_between_directories_never_overwrites(tmp_path):
    (tmp_path / "target").mkdir()
    staged = tmp_path / "staged"
    target = tmp_path / "target/game.bin"
    staged.write_bytes(b"download")
    target.write_bytes(b"existing")
    with open_root(tmp_path) as source_fd, open_root(target.parent) as target_fd:
        with pytest.raises(FileExistsError):
            publish(source_fd, staged.name, target.name, target_fd)
        assert target.read_bytes() == b"existing"
        assert staged.read_bytes() == b"download"
        target.unlink()
        publish(source_fd, staged.name, target.name, target_fd)
    assert not staged.exists()
    assert target.read_bytes() == b"download"


@pytest.mark.parametrize("path", [None, "", "/absolute", "../escape", "a//b", "a/./b", "a\\b", "a\0b"])
def test_rejects_unsafe_paths(path):
    with pytest.raises(ValueError):
        safe_path(path)


def test_path_validation_and_unicode_case_normalization():
    assert safe_path("platform/game.bin") == "platform/game.bin"
    assert path_key("CAFÉ/Game.bin") == path_key("cafe\u0301/game.BIN")


def test_library_disk_usage_counts_allocated_blocks_once_and_stays_inside_root(tmp_path):
    root = tmp_path / "library"
    folder = root / "nested"
    folder.mkdir(parents=True)
    data = folder / "data"
    data.write_bytes(b"x" * 8192)
    (root / "link").hardlink_to(data)
    outside = tmp_path / "outside"
    outside.write_bytes(b"y" * 8192)
    link = root / "external"
    link.symlink_to(outside)
    expected = sum(path.lstat().st_blocks for path in (root, folder, data, link)) * 512
    cancel = Event()
    assert library_disk_usage(root, cancel) == expected
    cancel.set()
    assert library_disk_usage(root, cancel) is None
