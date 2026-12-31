import os
import subprocess

import pytest

from rommfolio.config import read_config, write_config
from rommfolio.library import startup_hook


@pytest.fixture
def hook(tmp_path):
    root = tmp_path / "ES-DE"
    root.mkdir()
    config = tmp_path / "config.json"
    write_config(config, {"media_folder": None})
    return root, config, root / "scripts/startup/50-rommfolio"


def test_startup_script_runs_headless_and_removes_only_its_own_file(hook, monkeypatch):
    root, config, script = hook
    launcher = root / "flatpak"
    launcher.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    launcher.chmod(0o700)
    monkeypatch.setenv("PATH", f"{root}:{os.environ['PATH']}")
    startup_hook.install_hook(config, root)
    assert read_config(config)["defer_gamelists"] is True
    args = subprocess.check_output([script], text=True).splitlines()
    assert args == ["run", "io.github.rommfolio.rommfolio", "--apply-pending-gamelists"]
    other = script.with_name("other")
    other.write_text("keep")
    startup_hook.disable_hook(config)
    assert read_config(config) == {"media_folder": None}
    assert list(script.parent.iterdir()) == [other]
    assert other.read_text() == "keep"


def test_preserve_existing_and_modified_hooks(hook):
    root, config, script = hook
    script.parent.mkdir(parents=True)
    script.write_text("other")
    with pytest.raises(ValueError, match="already exists"):
        startup_hook.install_hook(config, root)
    assert script.read_text() == "other"
    assert read_config(config) == {"media_folder": None}
    script.unlink()
    startup_hook.install_hook(config, root)
    script.write_text("edited")
    assert "left in place" in startup_hook.disable_hook(config, manual=True)
    assert script.read_text() == "edited"
    assert read_config(config) == {"media_folder": None, "frontend": "manual"}


def test_hook_never_follows_linked_startup_directory(hook, tmp_path):
    root, config, script = hook
    script.parent.parent.mkdir()
    script.parent.symlink_to(tmp_path)
    with pytest.raises(NotADirectoryError):
        startup_hook.install_hook(config, root)
    assert not script.exists()
    assert read_config(config) == {"media_folder": None}


def test_failed_preferences_write_does_not_leave_executable(hook, monkeypatch):
    root, config, script = hook

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr(startup_hook, "write_config", fail)
    with pytest.raises(OSError, match="full"):
        startup_hook.install_hook(config, root)
    assert not list(script.parent.iterdir())
    assert read_config(config) == {"media_folder": None}
