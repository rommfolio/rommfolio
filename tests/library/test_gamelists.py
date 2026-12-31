from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
from _inventory_fixtures import set_library

from rommfolio.config import write_config
from rommfolio.library import gamelists
from rommfolio.library.destinations import gamelist_root, write_overrides
from rommfolio.library.filesystem import operation_lock
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import preview_removal, recheck, remove
from rommfolio.library.media import launch_path
from rommfolio.library.operations import change_mapping, refresh
from rommfolio.library.pending_gamelists import apply_pending
from rommfolio.library.results import InstallationStatus
from rommfolio.library.transfers import DownloadRequest, Transfer

STATE = """<playcount>003</playcount><playtime>123</playtime><lastplayed>20261201T203000</lastplayed>
<favorite>true</favorite><completed>true</completed><hidden>true</hidden><altemulator>alt</altemulator>
<custom attr="a"><item>value</item></custom>"""
OTHER = """<folder><path>./Game.rom</path><name>Label</name></folder>
<game><path>./other.rom</path><name>Title</name><playcount>2</playcount></game>"""


@pytest.fixture
def lib(tmp_path):
    roms = tmp_path / "ROMs"
    roms.mkdir()
    inventory = Inventory(tmp_path / "db")
    selection = set_library(inventory, roms)
    settings, config = tmp_path / "platform-folders.json", tmp_path / "config.json"
    write_config(config, {"media_folder": None})
    platform = dict(id=2, fs_slug="snes")
    game = dict(id=1, platform_id=2, fs_name="Game.rom", fs_path="roms/snes", name="Title",
                has_simple_single_file=True,
                files=[dict(file_path="roms/snes", file_name="Game.rom", file_size_bytes=3)])
    client = Mock()
    client.api.return_value = game
    client.stream_rom.side_effect = lambda game, output, *args, **kwargs: output.write(b"rom")
    default_request = DownloadRequest.from_game(game, platform, selection)
    xml = tmp_path / "ES-DE/gamelists/snes/gamelist.xml"

    def transfer(request=default_request):
        return Transfer(inventory, client, settings, config, request)

    def uninstall(rom_id=1):
        entry, = inventory.entries(rom_id)
        preview = preview_removal(inventory, entry, selection=selection, settings_file=settings, platforms=[])
        return remove(inventory, preview, settings_file=settings, platforms=[], config_file=config)

    return SimpleNamespace(**locals())


def test_redownload_merges_statistics_written_after_first_install(lib):
    entry = lib.transfer().run(Mock()).local
    tree = ET.parse(lib.xml)
    tree.find("game").extend(ET.fromstring(f"<state>{STATE}</state>"))
    tree.write(lib.xml)
    (lib.roms / entry.members[0].path).unlink()
    assert recheck(lib.inventory, entry, selection=lib.selection) == "missing"
    missing, = lib.inventory.library_problems()
    request = DownloadRequest.redownload(missing, lib.platform, lib.selection)
    lib.game["name"] = "Revised"
    outcome = lib.transfer(request).run(Mock())
    assert outcome.result.status is InstallationStatus.INSTALLED and not outcome.has_warnings
    assert lib.client.stream_rom.call_count == 2
    game, = ET.parse(lib.xml).findall("game")
    assert game.findtext("name") == "Revised"
    assert game.findtext("playcount") == "003"
    assert game.findtext("playtime") == "123"
    assert game.findtext("lastplayed") == "20261201T203000"


def test_refresh_and_offline_removal_preserve_play_history_of_retained_game(lib):
    other = dict(lib.game, id=2, fs_name="Other.rom",
                 files=[dict(lib.game["files"][0], file_name="Other.rom")])
    games = {"roms/1": lib.game, "roms/2": other}
    lib.client.api.side_effect = games.__getitem__
    transfer = lib.transfer()
    assert not transfer.run(Mock()).has_warnings
    request = DownloadRequest.from_game(other, lib.platform, lib.selection)
    assert not lib.transfer(request).run(Mock()).has_warnings

    # ES-DE moves the last played game to the end when saving its statistics.
    tree = ET.parse(lib.xml)
    played = tree.find("game[path='./Game.rom']")
    tree.getroot().remove(played)
    played.extend(ET.fromstring(f"<state>{STATE}</state>"))
    tree.getroot().append(played)
    tree.write(lib.xml)
    lib.game["name"] = other["name"] = "Revised"
    assert "Refreshed" in transfer.media.refresh_gamelists(lib.settings, [lib.platform], Mock())
    refreshed = ET.parse(lib.xml)
    assert [g.findtext("name") for g in refreshed.findall("game")] == ["Revised", "Revised"]
    lib.client.api.side_effect = AssertionError("Offline")
    assert "removed" in lib.uninstall(2)
    retained, = ET.parse(lib.xml).findall("game")
    assert retained.findtext("path") == "./Game.rom"
    for field in ("playcount", "playtime", "lastplayed", "favorite"):
        assert retained.findtext(field) == played.findtext(field)


def test_offline_removal_does_not_rewrite_unmatched_gamelist(lib):
    assert not lib.transfer().run(Mock()).has_warnings
    existing = f"<gameList>{OTHER}</gameList>"
    lib.xml.write_text(existing)
    assert "removed" in lib.uninstall()
    assert lib.xml.read_text() == existing


def test_install_without_artwork_and_explicit_refresh_retry(lib):
    assert gamelist_root({}) == Path.home() / "ES-DE/gamelists"
    lib.game.update(summary="A & B <C>", metadatum=dict(average_rating=85, first_release_date=883612800000,
                    developers=[{"name": "Studio"}], publishers=["Publisher"], genres=["Action", "RPG"],
                    player_count="1-2"))
    transfer = lib.transfer()
    assert not transfer.run(Mock()).has_warnings
    game = ET.parse(lib.xml).find("game")
    assert {node.tag: node.text for node in game} == {
        "path": "./Game.rom", "nomultiscrape": "true", "name": "Title", "desc": "A & B <C>", "rating": "0.85",
        "releasedate": "19980101T000000", "developer": "Studio", "publisher": "Publisher",
        "genre": "Action, RPG", "players": "1-2",
    }
    lib.xml.unlink()
    refresh(lib.inventory, lib.settings, config_file=lib.config)
    assert not lib.xml.exists()
    batch = transfer.media.refresh_gamelists
    lib.client.api.side_effect = OSError("Offline")
    assert "Offline" in batch(lib.settings, [lib.platform], Mock())
    lib.client.api.side_effect = None
    assert "Refreshed" in batch(lib.settings, [lib.platform], Mock())
    lib.game.update(name="New title")
    batch(lib.settings, [lib.platform], Mock())
    game, = ET.parse(lib.xml).findall("game")
    assert game.findtext("name") == "New title"
    lib.client.stream_media.assert_not_called()


def test_append_formats_compact_entries_without_changing_field_text(lib):
    lib.xml.parent.mkdir(parents=True)
    desc = "  First line\nSecond line  "
    lib.xml.write_text(f"<gameList><game><path>./Other.rom</path><desc>{desc}</desc></game></gameList>")
    assert not lib.transfer().run(Mock()).has_warnings
    xml = lib.xml.read_text()
    assert "<gameList>\n\t<game>\n\t\t<path>./Other.rom</path>" in xml
    assert "\n\t</game>\n\t<game>\n\t\t<path>./Game.rom</path>" in xml
    assert xml.endswith("\n\t</game>\n</gameList>\n")
    assert ET.parse(lib.xml).findtext("game/desc") == desc


def test_merge_move_and_remove_offline(lib):
    folder = lib.tmp_path / "Custom"
    xml = folder / "gamelists/snes/gamelist.xml"
    xml.parent.mkdir(parents=True)
    write_config(lib.config, {"es_de_folder": str(folder), "media_download_types": []})
    absolute = lib.roms / "snes/Game.rom"
    xml.write_text(f"""<gameList>{OTHER}<game><path>{absolute}</path>
        <name>Old title</name><desc>Keep me</desc>{STATE}</game></gameList>""")
    assert not lib.transfer().run(Mock()).has_warnings
    assert not lib.xml.exists()
    game = ET.parse(xml).findall("game")[1]
    assert game.findtext("name") == "Title" and game.findtext("desc") == "Keep me"
    lib.client.api.side_effect = AssertionError("No network")
    change_mapping(lib.inventory, lib.settings, "snes", "new", ["snes"], selection=lib.selection,
                   config_file=lib.config)
    moved = folder / "gamelists/new/gamelist.xml"
    game, = ET.parse(moved).findall("game")
    assert game.findtext("path") == "./Game.rom"
    for field in ET.fromstring(f"<state>{STATE}</state>"):
        assert ET.tostring(game.find(field.tag)).strip() == ET.tostring(field).strip()
    assert ET.parse(xml).findtext("folder/name") == "Label"
    other, = ET.parse(xml).findall("game")
    assert other.findtext("playcount") == "2"
    assert "removed" in lib.uninstall()
    assert not ET.parse(moved).findall("game")
    lib.client.api.assert_called_once()


def test_install_reports_duplicates_but_removal_cleans_all_matches(lib):
    lib.xml.parent.mkdir(parents=True)
    xml = (f"<gameList>{OTHER}<game><path>./Game.rom</path></game>"
           "<game><path>./sub/../Game.rom</path></game></gameList>")
    lib.xml.write_text(xml)
    result = lib.transfer().run(Mock())
    assert "Duplicate" in result.result.message
    assert lib.xml.read_text() == xml
    lib.uninstall()
    assert ET.parse(lib.xml).findtext("folder/name") == "Label"
    other, = ET.parse(lib.xml).findall("game")
    assert other.findtext("path") == "./other.rom"


@pytest.mark.parametrize("content", ["<gameList>", "<other/>", "<gameList/><gameList/>"])
def test_invalid_xml_never_replaced_or_fails_rom(lib, content):
    lib.xml.parent.mkdir(parents=True)
    lib.xml.write_text(content)
    outcome = lib.transfer().run(Mock())
    assert outcome.result.status is InstallationStatus.INSTALLED
    assert outcome.has_warnings and "Gamelist" in outcome.result.message
    assert "Gamelist" in lib.uninstall()
    assert lib.xml.read_text() == content
    assert not lib.inventory.entries()


def test_preserve_system_override_and_comments(lib):
    lib.xml.parent.mkdir(parents=True)
    sibling = "<alternativeEmulator>Custom</alternativeEmulator>"
    lib.xml.write_text(f'<?xml version="1.0"?>{sibling}<!--test--><gameList/>')
    session = lib.transfer()
    assert not session.run(Mock()).has_warnings
    lib.game.update(name="Renamed")
    session.media.refresh_gamelists(lib.settings, [lib.platform], Mock())
    assert sibling + "<!--test-->" in lib.xml.read_text()
    assert "<name>Renamed</name>" in lib.xml.read_text()


def test_no_write_through_symlinks_or_into_roms(lib):
    lib.xml.parent.mkdir(parents=True)
    outside = lib.tmp_path / "outside"
    outside.write_text("<gameList/>")
    lib.xml.symlink_to(outside)
    assert lib.transfer().run(Mock()).has_warnings
    assert outside.read_text() == "<gameList/>"
    with pytest.raises(ValueError, match="separate"):
        gamelists.Gamelist({"es_de_folder": str(lib.roms)}, lib.roms, "snes")


def test_concurrent_update_and_failed_publication_leave_original(lib, monkeypatch):
    assert not lib.transfer().run(Mock()).has_warnings
    document = gamelists.Gamelist({}, lib.roms, "snes")
    document.remove(Path("Game.rom"))
    edited = f"<gameList>{OTHER}</gameList>"
    lib.xml.write_text(edited)
    with pytest.raises(ValueError, match="changed"):
        document.save()
    document = gamelists.Gamelist({}, lib.roms, "snes")
    document.remove(Path("other.rom"))
    monkeypatch.setattr(gamelists.os, "replace", Mock(side_effect=OSError("No space")))
    with pytest.raises(OSError, match="No space"):
        document.save()
    assert lib.xml.read_text() == edited
    assert list(lib.xml.parent.iterdir()) == [lib.xml]


@pytest.mark.parametrize(("paths", "expected"), [
    (["Game/Disc.cue", "Game/Disc.bin", "Game/list.M3U"], "Game/list.M3U"),
    (["Game/sub/Disc.cue", "Game/sub/Disc.bin"], "Game/sub/Disc.cue"),
    (["Game.ps3/PS3_GAME/PARAM.SFO"], "Game.ps3"),
    (["Game/disc1.cue", "Game/disc2.cue"], None),
])
def test_set_launch_paths(paths, expected):
    members = [SimpleNamespace(path=f"snes/{name}") for name in paths]
    if expected:
        assert str(launch_path("snes", members)) == expected
    else:
        with pytest.raises(ValueError, match="Ambiguous"):
            launch_path("snes", members)


def test_failed_destination_write_never_discards_move_source(lib, monkeypatch):
    lib.xml.parent.mkdir(parents=True)
    source = f"<gameList><game><path>./Game.rom</path>{STATE}</game></gameList>"
    lib.xml.write_text(source)
    assert not lib.transfer().run(Mock()).has_warnings
    before = lib.xml.read_bytes()
    monkeypatch.setattr(gamelists, "publish", Mock(side_effect=OSError("No space")))
    result = change_mapping(lib.inventory, lib.settings, "snes", "new", ["snes"],
                            selection=lib.selection, config_file=lib.config)
    assert "No space" in result
    assert (lib.roms / "new/Game.rom").read_bytes() == b"rom"
    assert lib.xml.read_bytes() == before
    assert "removed" in lib.uninstall()
    assert not (lib.tmp_path / "ES-DE/gamelists/new/gamelist.xml").exists()


def test_concurrent_creation_is_not_replaced(lib):
    listing = gamelists.Gamelist({}, lib.roms, "snes")
    listing.update(Path("Game.rom"), {"name": "New"})
    lib.xml.parent.mkdir(parents=True)
    existing = f"<gameList>{OTHER}</gameList>"
    lib.xml.write_text(existing)
    with pytest.raises(FileExistsError):
        listing.save()
    assert lib.xml.read_text() == existing
    assert list(lib.xml.parent.iterdir()) == [lib.xml]


@pytest.fixture
def deferred(lib):
    write_config(lib.config, {"media_folder": None, "defer_gamelists": True})
    lib.game.update(summary="From RomM & offline", metadatum={"player_count": "1-4"})
    return lib


def test_deferred_install_and_refresh_merge_latest_xml_offline(deferred):
    lib = deferred
    transfer = lib.transfer()
    assert not transfer.run(Mock()).has_warnings
    assert not lib.xml.exists()
    assert lib.inventory.pending_gamelists() == 1
    lib.game["name"] = "Updated"
    assert "Queued" in transfer.media.refresh_gamelists(lib.settings, [lib.platform], Mock())
    lib.client.api.side_effect = AssertionError("Offline")
    lib.xml.parent.mkdir(parents=True)
    lib.xml.write_text(f"<gameList>{OTHER}<game><path>./Game.rom</path>{STATE}</game></gameList>")
    reopened = Inventory(lib.inventory.file)
    assert reopened.pending_gamelists() == 1
    with operation_lock(reopened.lock_file), pytest.raises(ValueError, match="in progress"):
        apply_pending(reopened, lib.config, lib.settings)
    assert "Applied 1" in apply_pending(reopened, lib.config, lib.settings)
    assert reopened.pending_gamelists() == 0
    root = ET.parse(lib.xml)
    game = root.find("game[path='./Game.rom']")
    assert game.findtext("name") == "Updated"
    assert game.findtext("desc") == "From RomM & offline"
    assert game.findtext("players") == "1-4"
    assert game.findtext("favorite") == "true" and game.findtext("playcount") == "003"
    assert root.findtext("game[path='./other.rom']/playcount") == "2"


@pytest.mark.parametrize("change", ["mapping", "root", "generation", "files", "duplicate", "malformed"])
def test_stale_or_conflicting_work_stays_pending(deferred, change):
    lib = deferred
    entry = lib.transfer().run(Mock()).local
    document = "<gameList/>"
    if change == "mapping":
        write_overrides(lib.settings, {"snes": "other"})
    elif change == "root":
        write_config(lib.config, {"es_de_folder": str(lib.tmp_path / "elsewhere")})
    elif change == "generation":
        set_library(lib.inventory, lib.roms)
    elif change == "files":
        (lib.roms / entry.members[0].path).write_bytes(b"bad")
    elif change == "duplicate":
        document = "<gameList>" + "<game><path>./Game.rom</path></game>" * 2 + "</gameList>"
    else:
        document = "<gameList>"
    lib.xml.parent.mkdir(parents=True)
    lib.xml.write_text(document)
    with pytest.raises(ValueError, match="still pending"):
        apply_pending(lib.inventory, lib.config, lib.settings)
    assert lib.inventory.pending_gamelists() == 1
    assert lib.xml.read_text() == document


def test_recover_install_and_interrupted_acknowledgement(deferred, monkeypatch):
    lib = deferred

    def interrupted(*args):
        raise OSError("Interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(lib.inventory, "complete_operation", interrupted)
        assert lib.transfer().run(Mock()).result.status is InstallationStatus.ERROR
    assert lib.inventory.pending_gamelists() == 0
    refresh(lib.inventory, lib.settings, config_file=lib.config)
    assert lib.inventory.pending_gamelists() == 1 and not lib.xml.exists()
    with monkeypatch.context() as patch:
        patch.setattr(lib.inventory, "set_gamelist_update", interrupted)
        with pytest.raises(ValueError, match="Interrupted"):
            apply_pending(lib.inventory, lib.config, lib.settings)
    assert lib.inventory.pending_gamelists() == 1
    before = lib.xml.stat()
    apply_pending(lib.inventory, lib.config, lib.settings)
    assert lib.inventory.pending_gamelists() == 0
    assert lib.xml.stat().st_ino == before.st_ino
    assert len(ET.parse(lib.xml).findall("game")) == 1


def test_removal_cancels_unpublished_metadata(deferred):
    lib = deferred
    assert not lib.transfer().run(Mock()).has_warnings
    assert "removed" in lib.uninstall()
    assert lib.inventory.pending_gamelists() == 0
    assert not lib.xml.exists()


def test_deferred_batch_only_acknowledges_durable_matches(deferred, monkeypatch):
    lib = deferred
    for ident, name in enumerate(("First", "Second", "Third"), 1):
        filename = name + ".rom"
        game = dict(lib.game, id=ident, fs_name=filename, name=name,
                    files=[dict(lib.game["files"][0], file_name=filename)])
        lib.client.api.return_value = game
        request = DownloadRequest.from_game(game, lib.platform, lib.selection)
        assert not lib.transfer(request).run(Mock()).has_warnings
    lib.xml.parent.mkdir(parents=True)
    duplicate = "<game><path>./Second.rom</path></game>" * 2
    lib.xml.write_text(f"<gameList>{duplicate}</gameList>")
    with monkeypatch.context() as patch:
        replace = Mock(side_effect=OSError("No space"))
        patch.setattr(gamelists.os, "replace", replace)
        with pytest.raises(ValueError, match="3 still pending"):
            apply_pending(lib.inventory, lib.config, lib.settings)
        replace.assert_called_once()
    assert lib.xml.read_text() == f"<gameList>{duplicate}</gameList>"
    with pytest.raises(ValueError, match="Applied 2; 1 still pending"):
        apply_pending(lib.inventory, lib.config, lib.settings)
    assert [game.findtext("name") for game in ET.parse(lib.xml).findall("game")] == [
        None, None, "First", "Third"]


@pytest.mark.parametrize("setting", ["", "<nomultiscrape>false</nomultiscrape>",
                                      "<nomultiscrape>true</nomultiscrape>"])
@pytest.mark.parametrize("sibling", [True, False])
def test_existing_scraper_policy_emulator_and_path_normalization(lib, setting, sibling):
    emulator = "<alternativeEmulator><label>Custom</label></alternativeEmulator>"
    lib.xml.parent.mkdir(parents=True)
    lib.xml.write_text(f"{emulator if sibling else ''}<gameList>{'' if sibling else emulator}"
                       f"<game><path>Game.rom</path>{setting}<sortname>ABC</sortname></game>"
                       "<folder><path>Game.rom</path><folderlink>./Other</folderlink></folder></gameList>")
    assert not lib.transfer().run(Mock()).has_warnings
    listing = gamelists.Gamelist({}, lib.roms, "snes")
    assert (listing.document if sibling else listing.xml).findtext("alternativeEmulator/label") == "Custom"
    assert listing.xml.findtext("folder/path") == "Game.rom"
    assert listing.xml.findtext("folder/folderlink") == "./Other"
    game, = listing.xml.findall("game")
    assert game.findtext("path") == "./Game.rom" and game.findtext("sortname") == "ABC"
    assert game.findtext("nomultiscrape") == (ET.fromstring(setting).text if setting else None)


@pytest.mark.parametrize("stop", ["before", "between", "after"])
def test_move_restarts_without_losing_or_duplicating_play_history(lib, monkeypatch, stop):
    assert not lib.transfer().run(Mock()).has_warnings
    tree = ET.parse(lib.xml)
    tree.find("game").extend(ET.fromstring(f"<state>{STATE}</state>"))
    tree.write(lib.xml)
    moved = lib.xml.parents[1] / "sfc/gamelist.xml"
    original = gamelists.Gamelist.save

    def interrupt(self, **kwargs):
        if stop == "before" or (stop == "between" and self.directory == lib.xml.parent):
            raise OSError("interrupted")
        original(self, **kwargs)
        if stop == "after" and self.directory == lib.xml.parent:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(gamelists.Gamelist, "save", interrupt)
        result = change_mapping(lib.inventory, lib.settings, "snes", "sfc", [lib.platform],
                                selection=lib.selection, config_file=lib.config)
        assert "interrupted" in result
    assert moved.exists() == (stop != "before")
    assert bool(ET.parse(lib.xml).findall("game")) == (stop != "after")
    reopened = Inventory(lib.inventory.file)
    assert reopened.pending_gamelists() == 1
    assert "Applied 1" in apply_pending(reopened, lib.config, lib.settings)
    assert not ET.parse(lib.xml).findall("game")
    game, = ET.parse(moved).findall("game")
    assert game.findtext("playcount") == "003" and game.findtext("favorite") == "true"
    assert game.findtext("nomultiscrape") == "true"
    assert not reopened.pending_gamelists()


@pytest.mark.parametrize("replacement", ["source", "destination", "rom", "root"])
def test_move_retry_never_deletes_after_replacement(lib, monkeypatch, replacement):
    assert not lib.transfer().run(Mock()).has_warnings
    original = gamelists.Gamelist.save

    def stop(self, **kwargs):
        if self.directory == lib.xml.parent:
            raise OSError("stop")
        original(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(gamelists.Gamelist, "save", stop)
        change_mapping(lib.inventory, lib.settings, "snes", "new", [lib.platform],
                       selection=lib.selection, config_file=lib.config)
    moved = lib.xml.parents[1] / "new/gamelist.xml"
    if replacement == "rom":
        (lib.roms / "new/Game.rom").write_bytes(b"bad")
    elif replacement == "root":
        write_config(lib.config, {"es_de_folder": str(lib.tmp_path / "other")})
    else:
        path = lib.xml if replacement == "source" else moved
        path.rename(path.with_suffix(".bak"))
        path.write_text("<gameList><game><path>./Game.rom</path><name>New</name></game></gameList>")
    before = lib.xml.read_bytes(), moved.read_bytes()
    with pytest.raises(ValueError, match="pending"):
        apply_pending(Inventory(lib.inventory.file), lib.config, lib.settings)
    assert (lib.xml.read_bytes(), moved.read_bytes()) == before


@pytest.mark.parametrize("replacement", [False, True])
def test_offline_removal_retry_after_inventory_commit(lib, monkeypatch, replacement):
    assert not lib.transfer().run(Mock()).has_warnings
    with monkeypatch.context() as patch:
        patch.setattr(gamelists.Gamelist, "save", Mock(side_effect=OSError("Interrupted")))
        assert "Interrupted" in lib.uninstall()
    reopened = Inventory(lib.inventory.file)
    assert not reopened.entries() and reopened.pending_gamelists() == 1
    if replacement:
        lib.xml.write_text("<gameList><game><path>./Game.rom</path><name>New</name></game></gameList>")
        with pytest.raises(ValueError, match="changed"):
            apply_pending(reopened, lib.config, lib.settings)
        assert ET.parse(lib.xml).findtext("game/name") == "New"
    else:
        apply_pending(reopened, lib.config, lib.settings)
        assert not ET.parse(lib.xml).findall("game")
        assert not reopened.pending_gamelists()


def test_deferred_update_follows_mapping_before_first_publication(deferred):
    lib = deferred
    assert not lib.transfer().run(Mock()).has_warnings
    change_mapping(lib.inventory, lib.settings, "snes", "new", [lib.platform],
                   selection=lib.selection, config_file=lib.config)
    assert not lib.xml.exists()
    apply_pending(lib.inventory, lib.config, lib.settings)
    assert ET.parse(lib.xml.parents[1] / "new/gamelist.xml").findtext("game/path") == "./Game.rom"
