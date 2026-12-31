"""Shared setup, folder selection and rescan behavior on a real filesystem."""
import errno
import hashlib
import os
import sqlite3
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import InventoryFixture, preflight

from rommfolio.library.destinations import write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.operations import ScanSummary, download, rescan_library, select_library
from rommfolio.library.results import InstallationStatus, LibrarySwitchCancelled
from rommfolio.romm.catalogue import sync_catalogue
from rommfolio.romm.client import MAX_GAMES_PER_REQUEST, RommClient


class DiscoveryTests(InventoryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.platforms = [{"id": 8, "fs_slug": "snes"}]
        self.overrides = {"snes": "Nintendo-SFC"}
        write_overrides(self.config, self.overrides)

    def single(self, rom_id, filename, *, checksum=True):
        manifest = dict(self.game["files"][0], file_name=filename)
        if not checksum:
            manifest.pop("sha1_hash")
        return dict(self.game, id=rom_id, fs_name=filename, platform_id=8, files=[manifest])

    def folder_game(self, rom_id, name):
        return dict(self.single(rom_id, name), has_simple_single_file=False, files=[
            dict(self.game["files"][0], file_path=f"roms/snes/{name}/Disc 1"),
            dict(self.game["files"][0], file_path=f"roms/snes/{name}/Disc 2"),
        ])

    def local(self, path, content=None):
        file = self.root / "Nintendo-SFC" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(self.content if content is None else content)
        return file

    def client(self, *games):
        by_id = {game["id"]: game for game in games}
        return SimpleNamespace(server="server",
                               api=Mock(side_effect=lambda path: by_id[int(path.rsplit("/", 1)[1])]),
                               games=Mock(return_value={"items": list(games), "total": len(games)}))

    def scan(self, client):
        return rescan_library(self.inventory, self.config, client, self.platforms,
                              selection=self.inventory.selection())

    def test_catalogue_matches_names_but_only_live_manifests_authorize_adoption(self):
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(self.root.parent)))
        client = RommClient("https://example.org", "token")
        write_overrides(self.config, self.overrides)
        game = self.single(1, "Found.rom")
        self.local(game["fs_name"])
        client.api = Mock(side_effect=lambda path: {
            "platforms": [{"id": 8, "name": "SNES", "fs_slug": "snes"}],
            "roms": {"items": [game, self.single(2, "Absent.rom")],
                     "total": 2, "rom_id_index": [1, 2]},
        }[path.split("?")[0]])
        client.read_artwork = Mock(return_value=(b"<svg/>", None, None))
        sync_catalogue(client)
        client.api = Mock(return_value=self.single(1, "Found.rom", checksum=False))
        self.assertEqual(self.scan(client).skipped, 1)
        client.api.assert_called_once_with("roms/1")
        client.api = Mock(return_value=game)
        self.assertEqual(self.scan(client).verified, 1)
        client.api.assert_called_once_with("roms/1")

    def test_hidden_custom_folder_import_offline_verification_and_absent_report(self):
        from rommfolio.romm.browsing import GameBrowser, GameQuery

        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(self.root.parent)))
        client = RommClient("https://example.org", "token")
        client.api = Mock(side_effect=lambda path: {
            "platforms": [{"id": 8, "name": "SNES", "fs_slug": "snes"}],
        }[path])
        sync_catalogue(client, hidden_platforms={8})
        game = self.single(1, "Game.rom")
        partial = self.folder_game(2, "Partial")
        file = self.local("Game.rom")
        disc = self.local("Partial/Disc 1/game.rom")
        client.games = Mock(return_value={"items": [game, partial], "total": 2})
        client.api = Mock(side_effect={"roms/1": game, "roms/2": partial}.__getitem__)
        assert self.scan(client) == ScanSummary(verified=1, skipped=1)
        browser = GameBrowser(client)
        assert not browser.load(GameQuery(None)).items
        installed, = browser.load(GameQuery(None).with_inventory(self.inventory)).items
        assert (installed["id"], installed["available"]) == (1, None)
        assert self.inventory.statuses([1, 2]) == {1: "installed"}
        disc.unlink()
        disc.parent.rmdir()
        disc.parent.parent.rmdir()
        client.api.reset_mock()
        client.games.reset_mock()
        file.write_bytes(b"x" * len(self.content))
        assert self.scan(client) == ScanSummary(conflicting=1)
        client.api.assert_not_called()
        client.games.assert_not_called()

        file.write_bytes(self.content)
        (self.root / "unrelated").mkdir()
        sync_catalogue(client, platforms=[])
        self.platforms = []
        assert self.scan(client) == ScanSummary(unmapped=(("Nintendo-SFC", "SNES"),))
        assert self.inventory.statuses([1]) == {1: "modified"}
        assert file.read_bytes() == self.content

    def test_rescan_leaves_absent_platform_records_untouched(self):
        client = self.client(self.single(1, "Game.rom"))
        file = self.local("Game.rom")
        self.assertEqual(self.scan(client).verified, 1)
        before = self.inventory.entries()
        file.unlink()
        with patch.object(self, "platforms", [{"id": 9, "fs_slug": "nes"}]):
            self.assertEqual(self.scan(client), ScanSummary())
        self.assertEqual(self.inventory.entries(), before)
        self.assertEqual(self.scan(client).missing, 1)

    def test_setup_only_adopts_complete_verified_single_and_multi_file_games(self):
        games = [dict(self.single(1, "Verified.rom"), platform_id=None), self.folder_game(2, "Complete Set"),
                 self.folder_game(3, "Partial Set"), self.single(4, "Wrong.rom"),
                 self.single(5, "Hashless.rom", checksum=False), self.single(6, "Case.rom")]
        self.local("Verified.rom")
        for disc in ("Disc 1", "Disc 2"):
            self.local(f"Complete Set/{disc}/game.rom")
        self.local("Partial Set/Disc 1/game.rom")
        wrong_data = b"x" * len(self.content)
        wrong = self.local("Wrong.rom", wrong_data)
        hashless = self.local("Hashless.rom")
        self.local("CASE.rom")
        unknown = self.local("Unknown.rom")
        client = self.client(*games)
        inventory = Inventory(self.root.parent / "new.sqlite3")

        result = select_library(inventory, self.config, client, self.platforms, self.root,
                                selection=inventory.selection())
        self.assertEqual(result.scan, ScanSummary(verified=2, skipped=4))
        self.assertEqual(inventory.statuses(range(1, 7)), {1: "installed", 2: "installed"})
        self.assertEqual(len(inventory.entries(2)[0].members), 2)
        self.assertEqual(inventory.platform_download_counts(), {8: 2})
        self.assertEqual(inventory.library_problems(), [])
        self.assertFalse(inventory.has_pending_work())
        self.assertEqual(wrong.read_bytes(), wrong_data)
        self.assertEqual(hashless.read_bytes(), self.content)
        self.assertEqual(unknown.read_bytes(), self.content)

    def test_rescan_updates_observed_states_and_preserves_local_fingerprints(self):
        hashless = self.single(1, "Hashless.rom", checksum=False)
        missing = self.single(2, "Missing.rom")
        modified = self.single(3, "Modified.rom")
        incomplete = self.folder_game(4, "Incomplete")
        self.local("Modified.rom")
        missing_file = self.local("Missing.rom")
        missing_disc = self.local("Incomplete/Disc 1/game.rom")
        self.local("Incomplete/Disc 2/game.rom")
        client = self.client(hashless, missing, modified, incomplete)
        client.stream_rom = lambda game, output, cancel, progress: output.write(self.content)
        selection = self.inventory.selection()
        self.assertEqual(download(self.inventory, client, hashless, self.root, "Nintendo-SFC", Event(), None,
                                  settings_file=self.config, selection=selection).status, InstallationStatus.INSTALLED)
        self.assertEqual(self.scan(client).verified, 4)
        missing_file.unlink()
        missing_disc.unlink()
        self.local("Modified.rom", b"x" * len(self.content))

        client.api.reset_mock()
        self.assertEqual(self.scan(client), ScanSummary(verified=1, incomplete=1, conflicting=1, missing=1))
        self.assertEqual(self.inventory.selection(), selection)
        self.assertEqual(self.inventory.statuses(range(1, 5)),
                         {1: "installed", 2: "missing", 3: "modified", 4: "incomplete"})
        self.assertEqual(self.inventory.stored_fingerprints(1),
                         {"Nintendo-SFC/Hashless.rom": hashlib.sha256(self.content).hexdigest()})
        client.api.assert_not_called()

        (self.root / "Nintendo-SFC/Hashless.rom").unlink()
        self.scan(client)
        self.assertEqual([(p.rom_id, p.state) for p in self.inventory.library_problems()],
                         [(1, "missing"), (4, "incomplete"), (2, "missing"), (3, "modified")])

    def test_scan_indexes_each_directory_once_and_only_fetches_new_matches(self):
        recorded = self.single(1, "Recorded.rom")
        self.local("Recorded.rom")
        preflight(self.inventory, recorded, self.root, "Nintendo-SFC")
        self.local("New.rom")
        self.local("NEW.rom")
        client = self.client(recorded, self.single(2, "New.rom"), self.single(3, "Absent.rom"))
        with patch("os.listdir", wraps=os.listdir) as listing:
            self.assertEqual(self.scan(client), ScanSummary(verified=1, skipped=1))
        self.assertEqual(listing.call_count, 2)
        client.api.assert_called_once_with("roms/2")
        client.games.assert_called_once_with(8, 0, limit=MAX_GAMES_PER_REQUEST)
        (self.root / "Nintendo-SFC/NEW.rom").unlink()
        self.assertEqual(self.scan(client), ScanSummary(verified=2))

    def test_cancellation_during_managed_and_candidate_hashing_discards_observations(self):
        self.content = b"x" * (3 * 1024 * 1024)
        self.game["files"][0].update(file_size_bytes=len(self.content),
                                     sha1_hash=hashlib.sha1(self.content).hexdigest())
        game = self.single(1, "Large.rom")
        self.local("Large.rom")
        client = self.client(game)
        for managed in (False, True):
            with self.subTest(managed=managed):
                if managed:
                    preflight(self.inventory, game, self.root, "Nintendo-SFC")
                original = self.inventory.entries()
                cancel = Event()
                reports = []

                def progress(message, fraction, reports=reports, cancel=cancel):
                    reports.append(message)
                    if "33%" in message:
                        cancel.set()

                with self.assertRaises(LibrarySwitchCancelled):
                    rescan_library(self.inventory, self.config, client, self.platforms,
                                   selection=self.inventory.selection(), cancel=cancel, progress=progress)
                self.assertIn("33%", reports[-1])
                self.assertEqual(self.inventory.entries(), original)

    def test_unchanged_timestamp_does_not_hide_modification_or_replace_digest(self):
        game = self.single(1, "Recorded.rom")
        file = self.local("Recorded.rom")
        client = self.client(game)
        self.scan(client)
        original = self.inventory.entries()[0]
        before = file.stat()
        file.write_bytes(b"x" * len(self.content))
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.scan(client), ScanSummary(conflicting=1))
        changed = self.inventory.entries()[0]
        self.assertEqual(changed.state, "modified")
        self.assertEqual(changed.members, original.members)
        file.write_bytes(self.content)
        self.assertEqual(self.scan(client), ScanSummary(verified=1))

    def test_cancel_during_listing_keeps_prior_state(self):
        game = self.single(1, "Recorded.rom")
        file = self.local("Recorded.rom")
        self.scan(self.client(game))
        file.unlink()
        self.local("New.rom")
        original = self.inventory.entries()
        cancel = Event()
        client = self.client(self.single(2, "New.rom"))

        def listing(*args, **kwargs):
            cancel.set()
            return client.games.return_value

        client.games.side_effect = listing
        with self.assertRaises(LibrarySwitchCancelled):
            rescan_library(self.inventory, self.config, client, self.platforms,
                           selection=self.inventory.selection(), cancel=cancel)
        client.api.assert_not_called()
        self.assertEqual(self.inventory.entries(), original)

    def test_empty_folder_does_not_need_a_server_listing(self):
        client = self.client()
        self.assertEqual(self.scan(client), ScanSummary())
        client.games.assert_not_called()

    def test_another_games_path_claim_is_not_overwritten(self):
        game = self.single(1, "Shared.rom")
        self.local(game["fs_name"])
        preflight(self.inventory, game, self.root, "Nintendo-SFC")

        self.assertEqual(self.scan(self.client(dict(game, id=2))), ScanSummary(verified=1, conflicting=1))
        self.assertEqual(self.inventory.entries(2), [])
        self.assertEqual(self.inventory.statuses([1]), {1: "installed"})

    def prepare_rescan(self):
        """One missing installation and two verified candidates on disk."""
        recorded = self.single(1, "Recorded.rom")
        first = self.single(2, "First.rom")
        second = self.single(3, "Second.rom")
        old = self.local(recorded["fs_name"])
        preflight(self.inventory, recorded, self.root, "Nintendo-SFC")
        old.unlink()
        self.local(first["fs_name"])
        self.local(second["fs_name"])
        return first, second

    def test_failed_pagination_and_manifest_leave_prior_state_and_pending_adoptions_unchanged(self):
        first, second = self.prepare_rescan()
        original = self.inventory.entries()

        for later in ({"items": [], "total": 2}, {"items": [first], "total": 2},
                      {"items": [second], "total": 3}, {"items": [second]}):
            with self.subTest(later=later):
                client = self.client(first, second)
                client.games.side_effect = [{"items": [first], "total": 2}, later]
                with self.assertRaisesRegex(ValueError, "complete RomM listing"):
                    self.scan(client)
                self.assertEqual([call.args[1] for call in client.games.call_args_list], [0, 1])
                client.api.assert_called_once_with("roms/2")
                self.assertEqual(self.inventory.entries(), original)

        client = self.client(first, second)
        client.api.side_effect = [first, OSError("server unavailable")]
        with self.assertRaisesRegex(ValueError, "fetch the RomM manifest.*Second.rom"):
            self.scan(client)
        self.assertEqual(self.inventory.entries(), original)
        client.api.side_effect = [first, dict(second, files=[])]
        with self.assertRaisesRegex(ValueError, "verify the manifest.*no file manifest"):
            self.scan(client)
        self.assertEqual(self.inventory.entries(), original)

        self.assertEqual(self.scan(self.client(first, second)), ScanSummary(verified=2, missing=1))

    def test_failed_mapped_directory_read_is_not_an_empty_platform(self):
        first = self.single(1, "First.rom")
        self.local(first["fs_name"])
        bad = self.root / "nes"
        bad.mkdir()
        bad_stat = bad.stat()
        listdir = os.listdir
        client = self.client(first)
        platforms = [*self.platforms, {"id": 9, "fs_slug": "nes"}]

        def fail_on_directory(fd):
            if isinstance(fd, int) and os.path.samestat(os.fstat(fd), bad_stat):
                raise FileNotFoundError(errno.ENOENT, "directory read failed")
            return listdir(fd)

        with (
            patch("os.listdir", side_effect=fail_on_directory),
            self.assertRaisesRegex(OSError, "mapped platform folder nes.*directory read failed"),
        ):
            rescan_library(self.inventory, self.config, client, platforms, selection=self.inventory.selection())
        client.api.assert_called_once_with("roms/1")
        self.assertEqual(self.inventory.entries(), [])

    def test_adoptions_and_status_changes_are_committed_together(self):
        first, second = self.prepare_rescan()
        with self.inventory.transaction() as db:
            db.execute("""CREATE TRIGGER fail_scan BEFORE INSERT ON installs WHEN NEW.rom_id=3
                          BEGIN SELECT RAISE(ABORT,'scan transaction interrupted'); END""")

        with self.assertRaisesRegex(sqlite3.IntegrityError, "scan transaction interrupted"):
            self.scan(self.client(first, second))
        self.assertEqual(self.inventory.statuses([1, 2, 3]), {1: "installed"})
        self.assertFalse(self.inventory.has_pending_work())

    def test_cancel_after_last_adoption_rolls_back_entire_rescan(self):
        recorded = self.local("Recorded.rom")
        self.scan(self.client(self.single(1, recorded.name)))
        original = self.inventory.entries()
        recorded.unlink()
        new = self.local("New.rom")
        client = self.client(self.single(2, new.name))
        cancel = Event()
        record = self.inventory.record_installation

        def cancel_after_insert(*args, **kwargs):
            record(*args, **kwargs)
            cancel.set()

        with (
            patch.object(self.inventory, "record_installation", side_effect=cancel_after_insert),
            self.assertRaises(LibrarySwitchCancelled),
        ):
            rescan_library(self.inventory, self.config, client, self.platforms,
                           selection=self.inventory.selection(), cancel=cancel)
        self.assertEqual(self.inventory.entries(), original)
        self.assertEqual(new.read_bytes(), self.content)

    def test_unreadable_candidate_member_fails_scan_instead_of_counting_a_conflict(self):
        game = self.single(1, "Unreadable.rom")
        self.local(game["fs_name"])
        open_file = os.open

        def fail_on_file(path, flags, *args, **kwargs):
            if path == game["fs_name"]:
                raise PermissionError(errno.EACCES, "permission denied")
            return open_file(path, flags, *args, **kwargs)

        with (
            patch("rommfolio.library.verification.os.open", side_effect=fail_on_file),
            self.assertRaisesRegex(OSError, "Could not read ROM.*permission denied"),
        ):
            self.scan(self.client(game))
        self.assertEqual(self.inventory.entries(), [])
