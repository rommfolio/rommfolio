"""Destination checks, adoption and atomic claims through run_preflight."""
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from _inventory_fixtures import ROM_CONTENT, InventoryFixture, preflight

from rommfolio.library.filesystem import open_root
from rommfolio.library.inventory import Inventory
from rommfolio.library.preflight import inspect_candidate
from rommfolio.library.results import InstallationStatus
from rommfolio.library.verification import file_manifest


class PreflightTests(InventoryFixture, unittest.TestCase):
    def test_inspection_neither_reserves_missing_files_nor_adopts_verified_files(self):
        members = file_manifest(self.game, "snes")
        with open_root(self.root) as root_fd:
            missing = inspect_candidate(root_fd, self.game, "snes", members)
            self.assertIs(missing.status, InstallationStatus.MISSING)
            self.put_rom(self.content)
            verified = inspect_candidate(root_fd, self.game, "snes", members)
            self.assertIs(verified.status, InstallationStatus.INSTALLED)
        self.assertEqual(self.inventory.entries(), [])
        self.assertFalse(self.inventory.has_pending_work())

    def test_preflight_reserves_ready_destination_and_reports_pending(self):
        reservation = self.preflight()
        self.assertEqual(reservation.status, InstallationStatus.READY)
        self.assertTrue(reservation.operation)
        pending = self.preflight()
        self.assertEqual(pending.status, InstallationStatus.PENDING)
        self.assertIsNone(pending.operation)

    def test_existing_copy_requires_checksum_and_survives_restart(self):
        self.put_rom(self.content)
        self.assertEqual(self.preflight().status, InstallationStatus.INSTALLED)
        self.inventory = Inventory(self.inventory.file)
        self.assertEqual(self.preflight().status, InstallationStatus.INSTALLED)
        with closing(sqlite3.connect(self.inventory.file)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM members").fetchone()[0], 1)
        self.game["files"][0]["sha1_hash"] = None
        self.assertEqual(self.preflight().status, InstallationStatus.CONFLICT)

    def test_conflict_is_never_modified(self):
        self.put_rom(b"unrelated")
        self.assertEqual(self.preflight().status, InstallationStatus.CONFLICT)
        self.assertEqual((self.root / "snes/game.rom").read_bytes(), b"unrelated")

    def test_reservation_serializes_concurrent_claims_and_release(self):
        other = dict(self.game, id=2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda g: self.preflight(g), [self.game, other]))
        operations = [result.operation for result in results if result.operation]
        self.assertEqual(len(operations), 1)
        self.assertTrue(any(result.status is InstallationStatus.CONFLICT for result in results))
        self.inventory.release(operations[0])
        self.assertTrue(self.preflight(other).operation)

    def test_reservation_rolls_back_all_inventory_rows_if_journal_insert_fails(self):
        with self.inventory.transaction() as db:
            db.execute("""CREATE TRIGGER fail_claim BEFORE INSERT ON operations
                          BEGIN SELECT RAISE(ABORT, 'journal failure'); END""")

        with self.assertRaisesRegex(sqlite3.IntegrityError, "journal failure"):
            self.preflight()

        with self.inventory.transaction() as db:
            self.assertEqual(self.inventory.read_selection(db).root, self.root)
            for table in ("installs", "members", "created_dirs", "operations"):
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,))
            db.execute("DROP TRIGGER fail_claim")

        result = self.preflight()
        self.assertEqual(result.status, InstallationStatus.READY)
        self.assertTrue(result.operation)
        self.assertEqual(self.inventory.entries()[0].state, "pending")

    def test_case_collisions_and_symlinks(self):
        (self.root / "SNES").mkdir()
        self.assertEqual(self.preflight().status, InstallationStatus.CONFLICT)
        (self.root / "SNES").rmdir()
        (self.root / "snes").symlink_to(Path(self.temp.name), target_is_directory=True)
        self.assertEqual(self.preflight().status, InstallationStatus.CONFLICT)

    def test_insufficient_space_does_not_reserve(self):
        with patch("rommfolio.library.preflight.os.fstatvfs", return_value=SimpleNamespace(f_bavail=0, f_frsize=4096)):
            result = self.preflight()
        from gi.repository import GLib

        self.assertEqual(result.status, InstallationStatus.INSUFFICIENT_SPACE)
        self.assertIn(GLib.format_size(len(self.content)), result.message)
        self.assertIsNone(result.operation)

    def test_manifest_preserves_siblings_and_shared_prefixes(self):
        game = dict(self.game, fs_name="Game", has_simple_single_file=False)
        file = dict(self.game["files"][0], file_path="roms/snes/Game/Disc")
        game["files"] = [file, dict(file, file_name="game"), dict(file, file_name="game.cue")]
        members = file_manifest(game, "snes")
        self.assertEqual([member.path for member in members], [
            "snes/Game/Disc/game.rom", "snes/Game/Disc/game", "snes/Game/Disc/game.cue",
        ])

    def test_inconclusive_read_neither_adopts_nor_reserves(self):
        self.put_rom(self.content)
        for failure in (OSError("read failed"), [self.content[:1], b""]):
            with self.subTest(failure=failure), patch("os.read", side_effect=failure):
                self.assertIs(self.preflight().status, InstallationStatus.UNAVAILABLE)
            self.assertEqual(self.inventory.entries(), [])
            self.assertFalse(self.inventory.has_pending_work())

    def test_unavailable_drive_is_not_missing_game(self):
        self.root.rmdir()
        with self.assertRaises(FileNotFoundError):
            self.preflight()


def test_multi_file_relative_structure_and_partial_install(selected_library, nested_game):
    members = file_manifest(nested_game, "Nintendo/sfc")
    assert members[0].path == "Nintendo/sfc/Game/Disc 1/game.rom"
    root = selected_library.selection().root
    folder = root / "snes/Game/Disc 1"
    folder.mkdir(parents=True)
    (folder / "game.rom").write_bytes(ROM_CONTENT)
    assert preflight(selected_library, nested_game, root, "snes").status is InstallationStatus.INCOMPLETE


@pytest.mark.parametrize("path", ["../escape", "/absolute", "snes/../escape", "snes//bad"],
                         ids=["leading-parent", "absolute", "embedded-parent", "empty-component"])
def test_unsafe_destination(single_game, path):
    with pytest.raises(ValueError):
        file_manifest(single_game, path)


def test_wrong_platform(single_game):
    single_game["files"][0]["file_path"] = "roms/another-platform"
    with pytest.raises(ValueError):
        file_manifest(single_game, "snes")


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("directory,name", [
    ("Game", "Café"),
    ("Game", "CAFE\u0301"),
    ("Game/Café/Disc", "track.bin"),
    ("Game/CAFE\u0301", "track.bin"),
], ids=["duplicate", "normalized-duplicate", "ancestor", "normalized-ancestor"])
def test_manifest_rejects_colliding_members(nested_game, directory, name, reverse):
    first = dict(nested_game["files"][0], file_path="roms/snes/Game", file_name="Café")
    other = dict(first, file_path=f"roms/snes/{directory}", file_name=name)
    nested_game["files"] = [other, first] if reverse else [first, other]
    with pytest.raises(ValueError, match="Duplicate or overlapping"):
        file_manifest(nested_game, "snes")
