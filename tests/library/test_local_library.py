import unittest
from unittest.mock import patch

from _inventory_fixtures import history_entries, preflight, set_library

from rommfolio.library.history import SECONDS_PER_DAY
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import installation_folder, recheck

from ._local_library import LocalLibraryFixture


class LocalLibraryTests(LocalLibraryFixture, unittest.TestCase):
    def test_transfer_history_keeps_failures_and_expires_downloads_and_removals(self):
        platform = {"id": 8, "title": "SNES"}
        then = 1_700_000_000
        with patch("rommfolio.library.history.time", return_value=then):
            complete = self.inventory.history.start(self.game, platform, len(self.body))
            self.inventory.history.finish(complete, "downloaded", "")
            fail = self.inventory.history.start(dict(self.game, id=2), platform, 20)
            self.inventory.history.finish(fail, "failed", "Network error")
            self.remove(self.preview())
        with patch("rommfolio.library.history.time", return_value=then + 7 * SECONDS_PER_DAY):
            entries = history_entries(self.inventory)
            self.assertEqual([entry.state for entry in entries], ["removed", "failed", "downloaded"])
            self.assertEqual(entries[0].size, len(self.body))
            self.inventory.history.prepare(0)
            self.assertEqual(history_entries(self.inventory), entries)
            self.inventory.history.prepare(7)
            self.assertEqual([entry.id for entry in history_entries(self.inventory)], [fail])

        retry = self.inventory.history.start(dict(self.game, id=2), platform, 20)
        self.inventory.history.dismiss(retry)
        self.assertEqual([entry.id for entry in history_entries(self.inventory)], [retry])
        self.inventory = Inventory(self.inventory.file)
        self.inventory.history.prepare(7)
        self.assertEqual(history_entries(self.inventory)[0].state, "failed")
        self.inventory.history.dismiss(retry)
        self.assertEqual(history_entries(self.inventory), [])

    def test_recheck_one_verified_import_preserves_fingerprints_and_unmanaged_files(self):
        folder = self.root / "snes/Set"
        folder.mkdir()
        first, second = folder / "one", folder / "two"
        game = dict(self.game, id=2, fs_name="Set", has_simple_single_file=False, files=[
            dict(self.game["files"][0], file_name=name, file_path="roms/snes/Set") for name in ("one", "two")])
        for file in (first, second):
            file.write_bytes(self.body)
        preflight(self.inventory, game, self.root, "snes")
        original, = self.inventory.entries(2)
        save = folder / "save.sav"
        save.write_bytes(b"save")
        self.rom.unlink()  # Do not reconcile any other game.
        first.unlink()
        second.unlink()

        def check(expected):
            entry, = self.inventory.entries(2)
            self.assertEqual(recheck(self.inventory, entry, selection=self.selection()), expected)
            updated, = self.inventory.entries(2)
            self.assertEqual(updated.state, expected)
            self.assertEqual(updated.members, original.members)

        check("missing")
        check("missing")
        first.write_bytes(self.body)
        check("incomplete")
        second.write_bytes(b"x" * len(self.body))
        check("modified")
        self.assertEqual(second.read_bytes(), b"x" * len(self.body))
        second.write_bytes(self.body)
        check("installed")
        self.assertEqual(self.inventory.statuses([1]), {1: "installed"})
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(history_entries(self.inventory), [])

    def test_recheck_rejects_inconclusive_storage_stale_results_and_pending_work(self):
        self.rom.unlink()
        recheck(self.inventory, self.preview(), selection=self.selection())
        entry, selection = self.preview(), self.selection()
        self.rom.write_bytes(self.body)
        with (
            patch("rommfolio.library.preflight.inspect_member", side_effect=PermissionError()),
            self.assertRaisesRegex(ValueError, "verify"),
        ):
            recheck(self.inventory, entry, selection=selection)
        offline = self.root.rename(self.root.with_name("offline"))
        with self.assertRaises(OSError):
            recheck(self.inventory, entry, selection=selection)
        offline.rename(self.root)
        with self.inventory.transaction() as db:
            operation = self.inventory.record_operation(db, entry.install_id, "single-file")
        with self.assertRaisesRegex(ValueError, "pending"):
            recheck(self.inventory, entry, selection=selection)
        with self.inventory.transaction() as db:
            db.execute("DELETE FROM operations WHERE id=?", (operation,))
            self.inventory.record_move(db, ("test", "snes", "snes", "new"))
        with self.assertRaisesRegex(ValueError, "move pending"):
            recheck(self.inventory, entry, selection=selection)
        self.inventory.complete_move("test")

        def switch(*_):
            set_library(self.inventory, self.root)
            return "installed"

        with (
            patch("rommfolio.library.local_library.recorded_state", side_effect=switch),
            self.assertRaisesRegex(ValueError, "library changed"),
        ):
            recheck(self.inventory, entry, selection=selection)
        self.assertEqual(self.preview(), entry)
        with self.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='modified'")
        with self.assertRaisesRegex(ValueError, "Installation changed"):
            recheck(self.inventory, entry, selection=self.selection())
        self.assertEqual(self.preview().state, "modified")

    def test_open_folder_holds_lock_and_rejects_redirected_directory(self):
        entry = self.preview()
        with installation_folder(self.inventory, entry, selection=self.selection()) as folder:
            self.assertEqual(folder, self.rom.parent)
            with self.assertRaisesRegex(ValueError, "operation is in progress"):
                self.removal_preview(entry)
        outside = self.root.with_name("outside")
        self.rom.parent.rename(outside)
        self.rom.parent.symlink_to(outside)
        with (
            self.assertRaises(OSError),
            installation_folder(self.inventory, entry, selection=self.selection()),
        ):
            self.fail("Opened a redirected folder")
