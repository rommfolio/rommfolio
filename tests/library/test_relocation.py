import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import pytest
from _inventory_fixtures import empty_library

from rommfolio.library import relocation
from rommfolio.library.inventory import Inventory
from rommfolio.library.operations import rescan_library
from rommfolio.library.relocation import move_library
from rommfolio.library.results import LibrarySwitchCancelled
from rommfolio.library.verification import Member


@pytest.fixture
def library(tmp_path):
    inventory = empty_library(tmp_path)
    selection = inventory.selection()
    members = []
    for name in ("snes/Set/launch.cue", "snes/Set/track.bin"):
        path = selection.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = name.encode()
        path.write_bytes(data)
        members.append(Member(name, len(data), "sha256", hashlib.sha256(data).hexdigest()))
    with inventory.transaction() as db:
        install = inventory.record_installation(db, dict(id=7, name="Game"), members, "snes", state="installed")
        db.execute("INSERT INTO media_files VALUES(7,'cover','snes/cover.png',3,'abc')")
        inventory.set_gamelist_update(db, install, json.dumps(dict(
            generation=selection.generation, roms=str(selection.root))))
    target = tmp_path / "new"
    target.mkdir()
    return inventory, selection, target


def test_move_preserves_ownership_and_only_moves_recorded_members(library):
    inventory, selection, target = library
    save = selection.root / "snes/Set/save.sav"
    save.write_bytes(b"save")
    other = target / "snes/other"
    other.parent.mkdir()
    other.write_bytes(b"other")
    result = move_library(inventory, target, selection=selection)
    assert inventory.selection() == result
    assert result.root == target and result.generation == selection.generation + 1
    entry, = inventory.entries()
    for member in entry.members:
        assert (target / member.path).read_bytes() == member.path.encode()
        assert not (selection.root / member.path).exists()
    assert save.read_bytes() == b"save" and other.read_bytes() == b"other"
    assert not (target / "snes/Set/save.sav").exists()
    with inventory.transaction() as db:
        assert db.execute("SELECT rom_id,path FROM media_files").fetchall() == [(7, "snes/cover.png")]
        payload, = db.execute("SELECT payload FROM gamelist_work").fetchone()
        assert json.loads(payload) == dict(roms=str(target), generation=result.generation)


def test_cross_filesystem_move(library):
    inventory, selection, _ = library
    if not Path("/dev/shm").is_dir() or Path("/dev/shm").stat().st_dev == selection.root.stat().st_dev:
        pytest.skip("No separate tmpfs")
    with TemporaryDirectory(dir="/dev/shm") as directory:
        move_library(inventory, Path(directory), selection=selection)
        assert (Path(directory) / "snes/Set/track.bin").read_bytes() == b"snes/Set/track.bin"
        assert not (selection.root / "snes").exists()


@pytest.mark.parametrize("problem", ["same", "nested", "alias", "conflict", "case", "link", "modified", "missing"])
def test_preflight_rejects_conflicts_before_writing(library, problem, monkeypatch):
    inventory, selection, target = library
    source = selection.root
    if problem == "same":
        target = source
    elif problem == "nested":
        target = source / "snes"
    elif problem == "alias":
        monkeypatch.setattr("rommfolio.library.destinations.library_display_path", lambda root: "/host/roms")
    elif problem == "link":
        (target / "snes").symlink_to(source / "snes")
    elif problem in ("case", "conflict"):
        folder = target / ("SNES" if problem == "case" else "snes") / "Set"
        folder.mkdir(parents=True)
        (folder / "track.bin").write_bytes(b"snes/Set/track.bin")
    elif problem == "modified":
        (source / "snes/Set/track.bin").write_bytes(b"edited")
    else:
        (source / "snes/Set/track.bin").unlink()
    with pytest.raises((ValueError, OSError)):
        move_library(inventory, target, selection=selection)
    assert inventory.selection() == selection and not inventory.has_pending_work()
    assert (source / "snes/Set/launch.cue").is_file()
    assert not list(target.rglob("*.part"))


@pytest.mark.parametrize("denied", [1, 2])
def test_both_grants_must_be_writable(library, monkeypatch, denied):
    inventory, selection, target = library
    calls = []

    def check(fd):
        calls.append(fd)
        if len(calls) == denied:
            raise PermissionError("grant")

    monkeypatch.setattr(relocation, "check_directory_writable", check)
    with pytest.raises(OSError, match="grant"):
        move_library(inventory, target, selection=selection)
    assert inventory.selection() == selection and not inventory.has_pending_work()
    assert not list(target.iterdir())


@pytest.mark.parametrize("phase", ["Copying", "Removing"])
def test_restart_resumes_partial_move_offline(library, phase):
    inventory, selection, target = library
    cancel = Event()

    def stop(message, fraction):
        if message.startswith(phase) and "2 of 2" in message:
            cancel.set()

    with pytest.raises(LibrarySwitchCancelled):
        move_library(inventory, target, selection=selection, cancel=cancel, progress=stop)
    inventory = Inventory(inventory.file)
    assert inventory.has_pending_work() and inventory.selection() == selection
    assert (target / "snes/Set/launch.cue").exists()
    assert (selection.root / "snes/Set/track.bin").exists()
    with pytest.raises(ValueError, match="Retry Local Recovery"):
        rescan_library(inventory, None, None, [], selection=selection)
    move_library(inventory, None, selection=selection)
    assert not (selection.root / "snes").exists()
    assert not inventory.has_pending_work() and inventory.selection().root == target
    assert (target / "snes/Set/track.bin").read_bytes() == b"snes/Set/track.bin"


@pytest.mark.parametrize("changed", ["source", "copy"])
def test_recheck_before_unlink_preserves_original(library, changed):
    inventory, selection, target = library
    name = "snes/Set/launch.cue"

    def edit(message, fraction):
        if message.startswith("Removing") and fraction == (0 if changed == "source" else 0.5):
            ((selection.root if changed == "source" else target) / name).write_bytes(b"edit")

    with pytest.raises(ValueError, match="changed"):
        move_library(inventory, target, selection=selection, progress=edit)
    assert (selection.root / name).read_bytes() == (b"edit" if changed == "source" else name.encode())
    assert inventory.selection() == selection and inventory.has_pending_work()


def test_damaged_published_copy_blocks_all_removals(library):
    inventory, selection, target = library
    name = "snes/Set/track.bin"

    def damage(message, fraction):
        if message.startswith("Verifying") and fraction == 0:
            (target / name).write_bytes(b"!" * len(name))

    with pytest.raises(ValueError, match="modified copy"):
        move_library(inventory, target, selection=selection, progress=damage)
    assert (selection.root / "snes/Set/launch.cue").is_file()
    assert (selection.root / name).read_bytes() == name.encode()
    assert inventory.selection() == selection


def test_crash_mid_copy_reclaims_only_recorded_stage(library, monkeypatch):
    inventory, selection, target = library
    cancel = Event()

    def stop(message, fraction):
        if message.startswith("Copying") and fraction > 0:
            cancel.set()

    with monkeypatch.context() as patch:
        patch.setattr(relocation, "_discard_partial", lambda *_: None)
        with pytest.raises(LibrarySwitchCancelled):
            move_library(inventory, target, selection=selection, cancel=cancel, progress=stop)
    stage, = target.rglob("*.part")
    saved = stage.rename(stage.with_name("saved"))
    stage.write_bytes(b"unrelated")
    with pytest.raises(ValueError, match="Staging file changed"):
        move_library(inventory, None, selection=selection)
    assert stage.read_bytes() == b"unrelated"
    saved.replace(stage)
    move_library(inventory, None, selection=selection)
    assert not stage.exists()
    assert (target / "snes/Set/track.bin").is_file()
