import os
import unittest
from contextlib import closing
from unittest.mock import patch

from _inventory_fixtures import history_entries, preflight

from rommfolio.library.filesystem import publish
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import quarantine_name
from rommfolio.library.operations import refresh
from rommfolio.library.results import InstallationStatus
from rommfolio.library.verification import verify_open_member

from ._local_library import LocalLibraryFixture


class RemovalRecoveryTests(LocalLibraryFixture, unittest.TestCase):
    def test_recovery_preserves_both_names_and_reservations_until_conflict_clears(self):
        entry = self.preview()
        operation = self.inventory.begin_removal(entry.install_id)
        staged = self.rom.with_name(quarantine_name(operation, entry.members[0]))
        other = dict(self.game, id=2, fs_name=staged.name,
                     files=[dict(self.game["files"][0], file_name=staged.name)])
        result = preflight(self.inventory, other, self.root, "snes")
        self.assertEqual(result.status, InstallationStatus.CONFLICT)
        self.rom.rename(staged)
        self.rom.write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "Both original and staged"):
            refresh(self.inventory, self.config)
        self.assertEqual(staged.read_bytes(), self.body)
        self.assertEqual(self.rom.read_bytes(), b"new")
        self.assertEqual(self.inventory.pending_removals(), {entry.install_id: operation})
        self.assertEqual(history_entries(self.inventory), [])
        self.rom.rename(self.rom.with_suffix(".new"))
        with patch("rommfolio.library.local_library.verify_open_member", wraps=verify_open_member) as verify:
            refresh(self.inventory, self.config)
            refresh(self.inventory, self.config)
            verify.assert_called_once()
        self.assertFalse(staged.exists())
        self.assertEqual([e.state for e in history_entries(self.inventory)], ["removed"])

    def test_in_place_change_after_hash_is_restored(self):
        def change_after_read(fd, before, member, *, progress):
            result = verify_open_member(fd, before, member, progress=progress)
            staged, = self.rom.parent.glob(".rommfolio-remove-*")
            staged.write_bytes(b"x" * len(self.body))
            os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            return result

        with patch("rommfolio.library.local_library.verify_open_member", side_effect=change_after_read):
            self.assertIn("left untouched", self.remove(self.preview()))
        self.assertEqual(self.rom.read_bytes(), b"x" * len(self.body))
        self.assertEqual(self.preview().state, "modified")
        self.assertEqual(history_entries(self.inventory), [])

    def test_replaced_staged_file_is_not_unlinked_after_verification(self):
        def replace_after_read(fd, before, member, *, progress):
            result = verify_open_member(fd, before, member, progress=progress)
            staged, = self.rom.parent.glob(".rommfolio-remove-*")
            staged.rename(self.rom.with_suffix(".old"))
            staged.write_bytes(b"replacement")
            return result

        with (
            patch("rommfolio.library.local_library.verify_open_member", side_effect=replace_after_read),
            self.assertRaisesRegex(ValueError, "replaced"),
        ):
            self.remove(self.preview())
        self.assertTrue(self.inventory.pending_removals())
        staged, = self.rom.parent.glob(".rommfolio-remove-*")
        self.assertEqual(staged.read_bytes(), b"replacement")
        with self.assertRaisesRegex(ValueError, "left untouched"):
            refresh(self.inventory, self.config)
        self.assertEqual(self.rom.read_bytes(), b"replacement")
        self.assertEqual(self.preview().state, "modified")
        self.assertEqual(history_entries(self.inventory), [])

    def test_blocked_restore_never_overwrites_or_finalizes(self):
        self.rom.write_bytes(b"modified")

        def race(fd, source, destination):
            if destination == self.rom.name:
                self.rom.write_bytes(b"occupied")
            publish(fd, source, destination)

        with (
            patch("rommfolio.library.local_library.publish", side_effect=race),
            self.assertRaises(FileExistsError),
        ):
            self.remove(self.preview())
        staged, = self.rom.parent.glob(".rommfolio-remove-*")
        self.assertEqual(staged.read_bytes(), b"modified")
        self.assertEqual(self.rom.read_bytes(), b"occupied")
        self.assertTrue(self.inventory.pending_removals())
        self.assertEqual(history_entries(self.inventory), [])

    def test_missing_during_unlink_is_not_treated_as_already_absent(self):
        with (
            patch("rommfolio.library.local_library.os.unlink", side_effect=FileNotFoundError),
            self.assertRaises(FileNotFoundError),
        ):
            self.remove(self.preview())
        self.assertTrue(self.inventory.pending_removals())
        self.assertEqual(history_entries(self.inventory), [])
        staged, = self.rom.parent.glob(".rommfolio-remove-*")
        self.assertEqual(staged.read_bytes(), self.body)

    def test_interrupted_removal_resumes_from_quarantine(self):
        with (
            patch("rommfolio.library.local_library.os.fsync", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.remove(self.preview())
        self.assertFalse(self.rom.exists())
        self.assertTrue(list(self.rom.parent.glob(".rommfolio-remove-*")))
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries(), [])
        self.assertFalse(self.rom.parent.exists())

    def test_failed_unlink_sync_defers_history_until_retry(self):
        with (
            patch("rommfolio.library.local_library.os.fsync", side_effect=[None, OSError("sync failed")]),
            self.assertRaisesRegex(OSError, "sync failed"),
        ):
            self.remove(self.preview())
        self.assertEqual(list(self.rom.parent.iterdir()), [])
        self.assertTrue(self.inventory.pending_removals())
        self.assertEqual(history_entries(self.inventory), [])
        with (
            patch("rommfolio.library.local_library.os.fsync", side_effect=OSError("still offline")),
            self.assertRaisesRegex(ValueError, "still offline"),
        ):
            refresh(self.inventory, self.config)
        self.assertTrue(self.inventory.pending_removals())
        refresh(self.inventory, self.config)
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual([e.state for e in history_entries(self.inventory)], ["removed"])

    def test_interrupted_removal_after_unlink_uses_existing_directory_journal(self):
        self.rom.unlink()
        install_id = self.preview().install_id
        # Recovery must use persisted candidates, not rebuild them from the members.
        unrelated = self.root / "unrelated"
        unrelated.mkdir()
        empty_dir = self.rom.parent / "old-staging-dir"
        empty_dir.mkdir()
        with closing(self.inventory.connect()) as db, db:
            db.execute("INSERT INTO operations VALUES('crash',?,'remove')", (install_id,))
            db.execute("INSERT INTO created_dirs VALUES(?,?)", (install_id, "snes/old-staging-dir"))

        reopened = Inventory(self.inventory.file)
        refresh(reopened, self.config)

        self.assertTrue(unrelated.is_dir())
        self.assertFalse(empty_dir.exists())
        self.assertFalse(self.rom.parent.exists())
        self.assertEqual(reopened.entries(), [])
        self.assertEqual(reopened.pending_removals(), {})
