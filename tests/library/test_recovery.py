import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import InventoryFixture, history_entries, set_library

from rommfolio.library import operations, recovery
from rommfolio.library.destinations import LibrarySelection, read_overrides
from rommfolio.library.filesystem import operation_lock
from rommfolio.library.local_library import preview_removal, remove
from rommfolio.library.results import InstallationStatus


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.inventory = Mock(lock_file=Path(self.temp.name) / "operations.lock")
        self.root = Path("/roms")
        self.config = Path(self.temp.name) / "platform-folders.json"
        self.selection = LibrarySelection(self.root, 1)
        self.inventory.selection.return_value = self.selection
        self.inventory.pending_work_kinds.return_value = set()
        self.events = []
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        for name in ("recover_moves", "recover_single", "recover_sets"):
            self.patches.enter_context(patch.object(
                recovery, name, side_effect=lambda inv, root, *args, name=name: self.record_recovery(name, root)))
        for name in ("recover_removals", "recover_media", "recover_media_removals"):
            self.patches.enter_context(patch.object(
                recovery, name, side_effect=lambda inv, *args, name=name: self.record_locked(name)))

    def record_recovery(self, event, root):
        self.assertEqual(root, self.root)
        self.record_locked(event)

    def record_locked(self, event):
        # A second acquisition must fail: recovery and workers share one outer lock.
        with self.assertRaises(ValueError), operation_lock(self.inventory.lock_file):
            self.fail("Operation lock not held")
        self.events.append(event)

    def test_refresh_recovers_in_order_without_reading_a_snapshot(self):
        self.assertIsNone(operations.refresh(self.inventory, self.config))
        self.inventory.entries.assert_not_called()
        self.assertEqual(self.events, ["recover_moves", "recover_single",
                                       "recover_sets", "recover_removals", "recover_media", "recover_media_removals"])
        with operation_lock(self.inventory.lock_file):
            pass  # The boundary released its lock.

    def test_refresh_without_a_selected_folder_does_not_run_recovery(self):
        self.inventory.selection.return_value = LibrarySelection(None, 1)
        self.assertIsNone(operations.refresh(self.inventory, self.config))
        self.inventory.entries.assert_not_called()
        self.assertEqual(self.events, [])

    def test_download_paths_recover_under_lock_before_worker(self):
        game = {"fs_name": "game.rom", "fs_path": "roms/snes", "has_simple_single_file": True,
                "files": [{"id": 1, "file_name": "game.rom", "file_path": "roms/snes",
                           "file_size_bytes": 1}]}
        folder_game = dict(game, fs_name="Game", has_simple_single_file=False,
                           files=[dict(game["files"][0], file_path="roms/snes/Game")])

        def reserve(*args, **kwargs):
            self.record_locked("preflight")
            return Mock(status=InstallationStatus.READY, operation="op")

        self.patches.enter_context(patch.object(operations, "run_preflight", side_effect=reserve))
        for manifest, worker in ((game, "download_single"), (folder_game, "download_set")):
            with self.subTest(worker=worker):
                self.events.clear()
                with patch.object(operations, worker,
                                  side_effect=lambda *args: self.record_locked("worker") or "done"):
                    result = operations.download(
                        self.inventory, Mock(), manifest, self.root, "snes", None, None,
                        settings_file=self.config, selection=self.selection)
                self.assertEqual(result, "done")
                self.assertEqual(self.events, ["recover_moves", "recover_single", "recover_sets", "preflight", "worker"])

    def test_invalid_manifest_does_not_start_recovery(self):
        for game in ({"has_simple_single_file": True, "fs_name": "../bad"},
                     {"has_simple_single_file": False, "fs_name": "../bad"}):
            with self.assertRaises(ValueError):
                operations.download(self.inventory, Mock(), game, self.root, "snes", None, None,
                                    settings_file=self.config, selection=self.selection)
        self.assertEqual(self.events, [])

    def test_mapping_only_recovers_moves_before_worker(self):
        with patch.object(operations.mappings, "change_mapping",
                          side_effect=lambda *args: self.record_locked("mapping") or "saved"):
            result = operations.change_mapping(self.inventory, self.config, "snes", "new", [],
                                               selection=self.selection)
        self.assertEqual(result, "saved")
        self.assertEqual(self.events, ["recover_moves", "mapping"])

    def test_recovery_failure_prevents_work_and_releases_lock(self):
        with (
            patch.object(recovery, "recover_moves", side_effect=ValueError("Move pending")),
            self.assertRaisesRegex(ValueError, "Move pending"),
        ):
            operations.refresh(self.inventory, self.config)
        self.inventory.entries.assert_not_called()
        self.assertEqual(self.events, [])
        with operation_lock(self.inventory.lock_file):
            pass

    def test_worker_failure_releases_lock(self):
        with (
            patch.object(operations.mappings, "change_mapping", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            operations.change_mapping(self.inventory, self.config, "snes", "new", [],
                                           selection=self.selection)
        with operation_lock(self.inventory.lock_file):
            pass


class WorkflowRecoveryTests(InventoryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.selection = self.inventory.selection()

    def download(self, client, game):
        return operations.download(self.inventory, client, game, self.root, "snes",
                                   Event(), lambda *_: None, settings_file=self.config,
                                   selection=self.selection)

    def test_download_rejects_another_root_before_reservation(self):
        other = self.root.with_name("other")
        other.mkdir()
        for root, resolver in ((other, None), (self.root, lambda: (other, "snes"))):
            with self.subTest(root=root), self.assertRaisesRegex(ValueError, "outside the selected"):
                operations.download(self.inventory, Mock(server="server"), self.game, root, "snes", Event(), None,
                                    settings_file=self.config, selection=self.selection, resolve_destination=resolver)
            self.assertEqual(self.inventory.entries(), [])
            self.assertEqual(list(other.iterdir()), [])

    def test_queued_writes_fail_before_recovery_or_preflight(self):
        old = self.selection
        set_library(self.inventory, self.root.with_name("other"))
        set_library(self.inventory, self.root)
        client = Mock()

        with patch.object(recovery, "recover_moves") as moves, patch.object(operations, "run_preflight") as check:
            for attempt in (
                lambda: operations.download(self.inventory, client, self.game, self.root, "snes", Event(), None,
                                            settings_file=self.config, selection=old),
                lambda: operations.change_mapping(self.inventory, self.config, "snes", "new", [],
                                                  selection=old),
                lambda: operations.rescan_library(self.inventory, self.config, client, [], selection=old),
                lambda: operations.refresh(self.inventory, self.config, selection=old),
                lambda: operations.select_library(self.inventory, self.config, client, [], self.root, selection=old),
            ):
                with self.assertRaisesRegex(ValueError, "selected ROM library changed"):
                    attempt()
        moves.assert_not_called()
        check.assert_not_called()
        client.stream_rom.assert_not_called()

    def test_live_download_excludes_other_workflows_and_its_stage_survives(self):
        self.put_rom(self.content)
        self.assertEqual(self.preflight().status, InstallationStatus.INSTALLED)
        installed, = self.inventory.entries()
        preview = preview_removal(self.inventory, installed, selection=self.selection,
                                  settings_file=self.config, platforms=())
        next_game = dict(self.game, id=2, fs_name="second.rom",
                         files=[dict(self.game["files"][0], file_name="second.rom")])
        streaming = Event()
        finish = Event()

        def stream(game, output, cancel, progress):
            output.write(self.content)
            output.flush()
            streaming.set()
            if not finish.wait(5):
                raise TimeoutError("Test did not release the transfer")

        client = SimpleNamespace(server="server", stream_rom=stream)
        next_root = self.root.with_name("new-library")
        next_root.mkdir()
        with ThreadPoolExecutor(max_workers=1) as pool:
            transfer = pool.submit(self.download, client, next_game)
            try:
                self.assertTrue(streaming.wait(5))
                journal = self.inventory.pending_single_files()
                self.assertEqual(len(journal), 1)
                part, = self.root.rglob("*.part")
                for name, attempt in (
                    ("download", lambda: self.download(client, next_game)),
                    ("switch", lambda: operations.select_library(
                        self.inventory, self.config, client, [], next_root, selection=self.selection)),
                    ("refresh", lambda: operations.refresh(self.inventory, self.config)),
                    ("removal", lambda: remove(self.inventory, preview, settings_file=self.config, platforms=())),
                    ("mapping", lambda: operations.change_mapping(
                        self.inventory, self.config, "snes", "new-snes", ["snes"],
                        selection=self.selection)),
                ):
                    with self.subTest(workflow=name), self.assertRaisesRegex(
                            ValueError, "Another library operation is in progress"):
                        attempt()
                self.assertEqual(self.inventory.pending_single_files(), journal)
                self.assertEqual(part.read_bytes(), self.content)
                self.assertEqual((self.root / installed.members[0].path).read_bytes(), self.content)
                self.assertEqual(self.inventory.selection(), self.selection)
                self.assertEqual(read_overrides(self.config), {})
            finally:
                finish.set()
            self.assertEqual(transfer.result(timeout=5).status, InstallationStatus.INSTALLED)

        operations.refresh(self.inventory, self.config)
        entries = self.inventory.entries()
        self.assertEqual([(entry.rom_id, entry.state) for entry in entries],
                         [(1, "installed"), (2, "installed")])
        self.assertEqual(self.inventory.pending_single_files(), [])
        self.assertFalse(part.exists())

    def test_switch_validates_the_new_folder_before_recovering_the_current_one(self):
        previous = self.preflight()
        part = self.root / "snes" / f".rommfolio-{previous.operation}.part"
        part.parent.mkdir()
        part.write_bytes(b"partial")
        candidate = self.root.with_name("new-library")
        client = SimpleNamespace(server="server")

        with self.assertRaises(FileNotFoundError):
            operations.select_library(self.inventory, self.config, client, [], candidate, selection=self.selection)
        candidate.mkdir()
        with (
            patch.object(operations, "check_directory_writable", side_effect=PermissionError("write denied")),
            self.assertRaisesRegex(OSError, "new ROM library folder.*write denied"),
        ):
            operations.select_library(self.inventory, self.config, client, [], candidate, selection=self.selection)
        self.assertEqual(self.inventory.selection(), self.selection)
        self.assertEqual(part.read_bytes(), b"partial")
        self.assertTrue(self.inventory.has_pending_work())

    def test_switch_finishes_pending_single_and_multi_downloads_and_removal(self):
        self.put_rom(self.content)
        self.assertEqual(self.preflight().status, InstallationStatus.INSTALLED)
        installed, = self.inventory.entries()
        self.inventory.begin_removal(installed.install_id)
        unknown = self.root / "snes/save.sav"
        unknown.write_bytes(b"keep")
        single = dict(self.game, id=2, fs_name="second.rom",
                      files=[dict(self.game["files"][0], file_name="second.rom")])
        single_op = self.preflight(single).operation
        partial_file = self.root / "snes" / f".rommfolio-{single_op}.part"
        partial_file.write_bytes(b"partial single")
        multi = dict(self.game, id=3, fs_name="Collection", has_simple_single_file=False,
                     files=[dict(self.game["files"][0], file_path="roms/snes/Collection")])
        multi_op = self.preflight(multi).operation
        stage = f"snes/.rommfolio-{multi_op}.part"
        with self.inventory.transaction() as db:
            self.inventory.record_download_set(db, multi_op, "snes/Collection", stage)
        (self.root / stage).mkdir()
        (self.root / stage / "game.rom").write_bytes(b"partial multi")
        candidate = self.root.with_name("new-library")
        candidate.mkdir()

        result = operations.select_library(self.inventory, self.config, SimpleNamespace(server="server"),
                                           [], candidate, selection=self.selection)

        self.assertEqual(result.selection.root, candidate)
        self.assertFalse(partial_file.exists())
        self.assertFalse((self.root / stage).exists())
        self.assertFalse((self.root / installed.members[0].path).exists())
        self.assertEqual(unknown.read_bytes(), b"keep")
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual([item.state for item in history_entries(self.inventory)], ["removed"])

    def test_switch_stops_when_recovery_leaves_a_journal_pending(self):
        pending = self.preflight()
        part = self.root / "snes" / f".rommfolio-{pending.operation}.part"
        part.mkdir(parents=True)  # Single-file cleanup cannot unlink a directory.
        candidate = self.root.with_name("new-library")
        (candidate / "snes").mkdir(parents=True)
        copy = candidate / "snes/game.rom"
        copy.write_bytes(self.content)
        client = Mock(server="server")

        with self.assertRaisesRegex(ValueError, "unfinished work after recovery: download"):
            operations.select_library(self.inventory, self.config, client, [{"id": 1, "fs_slug": "snes"}],
                                      candidate, selection=self.selection)
        self.assertEqual(self.inventory.selection(), self.selection)
        self.assertEqual(self.inventory.pending_work_kinds(), {"single-file"})
        self.assertTrue(part.is_dir())
        self.assertEqual(copy.read_bytes(), self.content)
        self.assertEqual(list(candidate.iterdir()), [candidate / "snes"])
        client.games.assert_not_called()

    def test_download_recovers_an_interrupted_reservation_before_claiming_its_path(self):
        previous = self.preflight()
        self.assertTrue(previous.operation)
        part = self.root / "snes" / f".rommfolio-{previous.operation}.part"
        part.parent.mkdir()
        part.write_bytes(b"partial")

        def stream(game, output, cancel, progress):
            self.assertFalse(part.exists())
            journal, = self.inventory.pending_single_files()
            self.assertNotEqual(journal[0], previous.operation)
            output.write(self.content)

        client = SimpleNamespace(server="server", stream_rom=stream)
        self.assertEqual(self.download(client, self.game).status, InstallationStatus.INSTALLED)
        self.assertEqual((self.root / "snes/game.rom").read_bytes(), self.content)
        self.assertEqual(self.inventory.pending_single_files(), [])
        self.assertEqual(list(self.root.rglob("*.part")), [])
