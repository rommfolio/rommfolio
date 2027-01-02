"""Exercise the Compose seed transfer locally with tiny stand-ins and a fake API."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def seed(monkeypatch, tmp_path):
    dev = Path(__file__).resolve().parents[1] / "dev"
    monkeypatch.syspath_prepend(str(dev))
    spec = importlib.util.spec_from_file_location("seed", dev / "seed-library.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Run the exact container-side command against a disposable directory.
    popen = subprocess.Popen

    def local_exec(command, **kwargs):
        assert command[:5] == ["docker", "compose", "exec", "-T", "romm"]
        return popen([sys.executable, *command[6:-1], str(tmp_path)], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", local_exec)
    return module


def test_stage_rerun_and_conflict(seed, tmp_path):
    compose = ["docker", "compose"]
    source = tmp_path / "roms/psx/Set/disc.cue"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"one")
    source.chmod(0o600)
    target = tmp_path / "library/roms/psx/Set/disc.cue"
    entries, _ = seed.inputs(tmp_path)
    seed.stage(tmp_path, entries, compose)
    assert target.stat().st_mode & 0o777 == 0o644
    assert source.stat().st_mode & 0o777 == 0o600
    inode = target.stat().st_ino
    seed.stage(tmp_path, entries, compose)
    assert target.stat().st_ino == inode
    source.write_bytes(b"two")
    with pytest.raises(SystemExit):
        seed.stage(tmp_path, entries, compose)
    assert target.read_bytes() == b"one"
    assert source.read_bytes() == b"two"


def test_reject_linked_input(seed, tmp_path):
    (tmp_path / "roms").mkdir()
    (tmp_path / "roms/psx").symlink_to(tmp_path)
    with pytest.raises(SystemExit, match="Not a regular file"):
        seed.inputs(tmp_path)


def test_scan_and_catalogue(seed, monkeypatch, capsys, tmp_path):
    key = Path("nes/Example")
    source = tmp_path / "roms" / key
    source.parent.mkdir(parents=True)
    source.write_bytes(b"one")
    cover = tmp_path / "covers/nes/Example.png"
    cover.parent.mkdir(parents=True)
    cover.write_bytes(b"mock")
    token = tmp_path / "token"
    token.write_text("client")
    row = dict(platform_fs_slug="nes", fs_name="Example", id=1, missing_from_fs=False)
    game = dict(row, platform_id=2, name="Example", fs_path="roms/nes", has_simple_single_file=True,
                fs_size_bytes=3, files=[dict(file_name="Example", file_size_bytes=3,
                                             file_path="roms/nes")])
    statuses = iter(["queued", "started", "finished", "finished"])

    def api(path, *, bearer, data=None, artwork=None):
        if path == "tasks/scan":
            assert data == {"apis": []} and bearer == "admin"
            return {"task_id": "scan-id"}
        if path == "tasks/scan-id":
            return {"status": next(statuses)}
        if artwork:
            assert path == "roms/1" and artwork == cover and bearer == "admin"
            assert "path_cover_large" not in game
            game["path_cover_large"] = "roms/2/1/cover/big.png"
            return game
        assert bearer == "client"
        if path.startswith("roms?"):
            return {"items": [row], "total": 1}
        assert path == "roms/1"
        return game

    monkeypatch.setattr(seed.setup, "api", api)
    monkeypatch.setattr(seed.setup.time, "sleep", lambda _: None)
    monkeypatch.setattr(seed.setup, "TOKEN", token)
    monkeypatch.setattr(seed.setup, "access_token", lambda scopes: "admin")
    monkeypatch.setattr(sys, "argv", ["seed-library.py", str(tmp_path)])
    seed.main()
    seed.main()
    output = capsys.readouterr().out
    assert "CUE/BIN" in output and "single file" not in output and "no media" in output
    assert "cover" not in output
    entries, _ = seed.inputs(tmp_path)
    game["files"][0]["file_size_bytes"] = 1
    with pytest.raises(SystemExit, match="manifest differs"):
        seed.catalogue(entries, "client")


def test_mock_library_survives_server_changes(seed, tmp_path):
    import mock_library

    root = tmp_path / "source"
    mock_library.create(root)
    entries, covers = seed.inputs(root)
    sidecars = {Path("nes", name) for name in (*mock_library.MEDIA, "gamelist.xml")}
    games = entries.keys() - sidecars
    assert len(games) == 23
    assert {Path(system, "Café.bin") for system in ("nes", "snes", "gb")} <= games
    assert Path("psx/Mock Single") not in covers
    assert covers[Path("gb/Mock 1.gb")].read_bytes() != covers[Path("nes/Mock 1.nes")].read_bytes()
    shots = root / "roms/psx/Mock Set/screenshots"
    assert (shots / "1.png").read_bytes() != (shots / "2.png").read_bytes()
    for folder in mock_library.MEDIA:
        assert len(entries[Path("nes", folder)]) == 1
    assert covers.keys() <= games
    seed.stage(root, entries, ["docker", "compose"])
    name = "roms/nes/Mock 1.nes"
    (tmp_path / "library" / name).write_bytes(b"server change")
    assert (root / name).read_bytes() == mock_library.PAYLOAD

    def timestamps():
        return {p: p.stat().st_mtime_ns for p in root.rglob("*")}

    (root / name).write_bytes(b"local change")
    before = timestamps()
    mock_library.create(root)
    assert timestamps() == before
    assert (root / name).read_bytes() == b"local change"


def test_mock_library_refuses_linked_subtree(seed, tmp_path):
    import mock_library

    root = tmp_path / "source"
    root.mkdir()
    (root / "roms").symlink_to(tmp_path)
    with pytest.raises(SystemExit, match="linked"):
        mock_library.create(root)
    assert not (tmp_path / "nes").exists()


def test_playable_inputs_are_distinct_and_reproducible(seed, tmp_path):
    import mock_library

    mock_library.create(tmp_path)
    games = []
    for name in ("Dot East.nes", "Dot West.nes"):
        path = tmp_path / "roms/nes" / name
        rom = path.read_bytes()
        path.unlink()
        mock_library.create(tmp_path)
        assert path.read_bytes() == rom
        # One program bank and one tile bank, no battery-backed storage.
        assert rom[:8] == b"NES\x1a\x01\x01\x00\x00"
        assert len(rom) == 16 + 16384 + 8192
        games.append(rom)
    assert games[0] != games[1]


def test_mock_media_extends_scan_settings_once(seed, monkeypatch):
    config = {
        "SCAN_MEDIA": ["box2d", "bezel"],
        "SCAN_ARTWORK_PRIORITY_OVERRIDES": {"url_cover": ["gamelist"]},
        "SCAN_METADATA_PRIORITY": ["gamelist"], "SCAN_ARTWORK_PRIORITY": ["igdb"],
        "SCAN_REGION_PRIORITY": ["eu"], "SCAN_LANGUAGE_PRIORITY": ["fr"],
        "GAMELIST_AUTO_EXPORT_ON_SCAN": False, "PEGASUS_AUTO_EXPORT_ON_SCAN": False,
        "GAMELIST_MEDIA_THUMBNAIL": "box2d", "GAMELIST_MEDIA_IMAGE": "screenshot",
    }
    writes = []

    def api(path, **kwargs):
        if path == "config":
            return config
        assert path == "config/scan" and kwargs["method"] == "PUT"
        writes.append(kwargs["data"])
        config["SCAN_MEDIA"] = kwargs["data"]["media"]

    monkeypatch.setattr(seed.setup, "api", api)
    monkeypatch.setattr(seed.setup, "access_token", lambda scopes: "test")
    seed.enable_gamelist_media()
    seed.enable_gamelist_media()
    update, = writes
    assert {"box2d", "bezel", "box3d", "video", "screenshot"} <= set(update["media"])
    assert update["cover_priority"] == ["gamelist"]
    assert update["artwork_priority"] == ["igdb"]
    assert update["language_priority"] == ["fr"]


def test_private_esde_set_publishes_only_matching_local_inputs(seed, tmp_path):
    root = tmp_path / "input"
    folder = root / "roms/psx/Set"
    xml = root / "gamelists/psx/gamelist.xml"
    covers = root / "downloaded_media/psx/covers"
    for path in (folder, xml.parent, covers):
        path.mkdir(parents=True)
    (folder / "Launch.m3u").write_text("Disc.chd")
    (folder / "Disc.chd").write_bytes(b"test")
    screenshots = covers.parent / "screenshots"
    (screenshots / "Set").mkdir(parents=True)
    (screenshots / "Set/Launch.png").write_bytes(b"nested")
    (covers / "Launch.jpg").write_bytes(b"cover")
    (covers / "Unrelated.png").write_bytes(b"other")
    original = """<gameList><game><path>./Set/Launch.m3u</path><name>Example</name>
    <image>https://example.invalid/image</image><favorite>true</favorite></game>
    <game><path>./Unrelated.chd</path></game></gameList>"""
    xml.write_text(original)
    entries, _ = seed.inputs(root)
    sidecars, expected = seed.private_sidecars(root, entries, tmp_path)
    assert expected[Path("psx/Set")][1] == {"covers", "screenshots"}
    seed.stage(root, entries, ["docker", "compose"], sidecars)
    target = tmp_path / "library/roms/psx"
    assert (target / "covers/Set.jpg").read_bytes() == b"cover"
    assert (target / "screenshots/Set.png").read_bytes() == b"nested"
    assert not (target / "covers/Unrelated.png").exists()
    assert (target / "Set/Launch.m3u").read_text() == "Disc.chd"
    assert (target / "gamelist.xml").read_text() == (
        "<gameList><game><path>./Set</path><name>Example</name></game></gameList>")
    assert xml.read_text() == original
    (screenshots / "Launch.jpg").write_bytes(b"duplicate")
    with pytest.raises(SystemExit, match="Linked or ambiguous"):
        seed.private_sidecars(root, entries, tmp_path)
    (screenshots / "Launch.jpg").unlink()
    (screenshots / "Set").rename(screenshots / "Elsewhere")
    (screenshots / "Set").symlink_to(screenshots / "Elsewhere")
    with pytest.raises(SystemExit, match="Linked media directory"):
        seed.private_sidecars(root, entries, tmp_path)
    (screenshots / "Set").unlink()
    (covers / "Launch.png").symlink_to(xml)
    with pytest.raises(SystemExit, match="Linked or ambiguous"):
        seed.private_sidecars(root, entries, tmp_path)
    xml.write_text(original.replace("./Set/Launch.m3u", "../Launch.m3u"))
    with pytest.raises(SystemExit, match="Invalid launch path"):
        seed.private_sidecars(root, entries, tmp_path)


def test_private_media_folder_named_after_launcher_is_not_an_asset(seed, tmp_path):
    root = tmp_path / "input"
    playlist = root / "roms/psx/Set/Set.m3u"
    xml = root / "gamelists/psx/gamelist.xml"
    cover = root / "downloaded_media/psx/covers/Set/Set.png"
    for path in (playlist, xml, cover):
        path.parent.mkdir(parents=True)
    playlist.write_text("Disc.chd")
    playlist.with_name("Disc.chd").write_bytes(b"test")
    xml.write_text("<gameList><game><path>./Set/Set.m3u</path></game></gameList>")
    cover.write_bytes(b"nested")
    entries, _ = seed.inputs(root)
    sidecars, _ = seed.private_sidecars(root, entries, tmp_path)
    assert sidecars[Path("psx/covers/Set.png")] == cover
