import unittest
from threading import Event
from unittest.mock import patch

from _inventory_fixtures import history_entries, preflight

from rommfolio.library.destinations import write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import remove
from rommfolio.library.operations import download, refresh
from rommfolio.library.verification import verify_open_member

from ._local_library import LocalLibraryFixture


class RemovalTests(LocalLibraryFixture, unittest.TestCase):
    def test_remove_preserves_neighboring_saves_and_unknown_files(self):
        preview = self.removal_preview(self.preview())
        self.assertEqual(preview.empty_platform, self.rom.parent)
        save = self.rom.with_suffix(".sav")
        save.write_bytes(b"save")
        extra = self.rom.parent / "notes.txt"
        extra.write_text("keep")
        remove(self.inventory, preview, settings_file=self.config, platforms=())
        self.assertFalse(self.rom.exists())
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(extra.read_text(), "keep")
        self.assertEqual(self.inventory.entries(), [])

    def test_changed_mapping_cannot_widen_confirmed_cleanup(self):
        self.change("Nintendo-sfc")
        platforms = [{"id": 8, "fs_slug": "snes"}]
        preview = self.removal_preview(self.preview(), platforms)
        self.assertEqual(preview.empty_platform, self.root / "Nintendo-sfc")
        write_overrides(self.config, {"snes": "Nintendo"})
        with self.assertRaisesRegex(ValueError, "folder changed"):
            remove(self.inventory, preview, settings_file=self.config, platforms=platforms)
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual((self.root / "Nintendo-sfc/Game.rom").read_bytes(), self.body)

    def test_offline_platform_cleanup_preview_requires_no_other_files(self):
        preview = self.preview()
        self.assertEqual(self.removal_preview(preview).empty_platform, self.rom.parent)
        for filename in ("Other.rom", "Game.sav", "notes.txt"):
            with self.subTest(filename=filename):
                other = self.rom.parent / filename
                other.write_bytes(b"keep")
                self.assertIsNone(self.removal_preview(preview).empty_platform)
                other.unlink()

    def test_multi_file_record_removal_only_removes_listed_members(self):
        folder = self.root / "snes/Set/Disc 1"
        folder.mkdir(parents=True)
        (folder / "track.bin").write_bytes(self.body)
        save = folder / "save.sav"
        save.write_bytes(b"save")
        game = dict(self.game, id=2, fs_name="Set", has_simple_single_file=False)
        game["files"] = [dict(self.game["files"][0], file_name="track.bin",
                              file_path="roms/snes/Set/Disc 1")]
        preflight(self.inventory, game, self.root, "snes")
        entry = self.inventory.entries(2)[0]
        self.remove(entry)
        self.assertFalse((folder / "track.bin").exists())
        self.assertEqual(save.read_bytes(), b"save")
        self.assertTrue(self.rom.exists())

    def test_empty_created_directories_are_removed(self):
        self.remove(self.preview())
        self.assertFalse(self.rom.parent.exists())

    def test_last_copy_removes_platform_folder_even_if_another_install_created_it(self):
        other = dict(self.game, id=2, fs_name="Other.rom",
                     files=[dict(self.game["files"][0], file_name="Other.rom")])
        self.download(other)

        self.remove(self.inventory.entries(1)[0])
        self.assertEqual((self.rom.parent / "Other.rom").read_bytes(), self.body)
        self.remove(self.inventory.entries(2)[0])

        self.assertFalse(self.rom.parent.exists())
        self.assertFalse((self.root / ".rommfolio-library-id").exists())

    def test_removing_adopted_multifile_rom_stops_at_the_platform_folder(self):
        parent = self.root / "Nintendo"
        platform = parent / "sfc"
        disc = platform / "Set" / "Disc 1"
        disc.mkdir(parents=True)
        (disc / "track.bin").write_bytes(self.body)
        game = dict(self.game, id=2, fs_name="Set", has_simple_single_file=False,
                    files=[dict(self.game["files"][0], file_name="track.bin", file_path="roms/snes/Set/Disc 1")])
        preflight(self.inventory, game, self.root, "Nintendo/sfc")

        entry = self.inventory.entries(2)[0]
        self.assertIsNone(self.removal_preview(entry).empty_platform)
        platforms = [{"id": 8, "fs_slug": "snes"}]
        write_overrides(self.config, {"snes": "Nintendo/sfc"})
        preview = self.removal_preview(entry, platforms)
        self.assertEqual(preview.empty_platform, platform)
        remove(self.inventory, preview, settings_file=self.config, platforms=platforms)

        self.assertFalse(platform.exists())
        self.assertTrue(parent.is_dir())
        self.assertTrue(self.rom.is_file())

    def test_interrupted_removal_of_download_stops_at_nested_platform_without_mapping(self):
        folder = "Nintendo/sfc"
        download(self.inventory, self.client, dict(self.game, id=2), self.root, folder,
                 Event(), None, settings_file=self.config, selection=self.selection())
        entry, = self.inventory.entries(2)
        with (
            patch("rommfolio.library.local_library.os.fsync", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.remove(entry)

        reopened = Inventory(self.inventory.file)
        refresh(reopened, self.config)
        self.assertFalse((self.root / folder).exists())
        self.assertTrue((self.root / "Nintendo").is_dir())
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertFalse(reopened.has_pending_work())

    def test_removal_journals_the_mapped_platform_folder_for_recovery(self):
        self.change("Nintendo-sfc")
        platform = self.root / "Nintendo-sfc"
        platforms = [{"id": 8, "fs_slug": "snes"}]
        preview = self.removal_preview(self.preview(), platforms)
        with self.inventory.transaction() as db:
            db.execute("UPDATE created_dirs SET path='Nintendo'")

        with (
            patch("rommfolio.library.local_library.os.fsync", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            remove(self.inventory, preview, settings_file=self.config, platforms=platforms)

        refresh(self.inventory, self.config)
        self.assertFalse(platform.exists())
        self.assertTrue(platform.parent.is_dir())
        self.assertEqual(self.inventory.entries(), [])

    def test_refresh_keeps_record_after_manual_deletion_and_removal_clears_it(self):
        self.rom.unlink()
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        self.remove(self.preview())
        self.assertEqual(self.inventory.entries(), [])

    def test_modified_rom_is_never_deleted(self):
        self.rom.write_bytes(b"changed")
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        self.assertIn("left untouched", self.remove(self.preview()))
        self.assertEqual(self.rom.read_bytes(), b"changed")
        self.assertEqual(self.preview().state, "modified")

    def test_file_symlink_is_not_followed_or_deleted(self):
        save = self.root / "save.sav"
        save.write_bytes(self.body)
        self.rom.unlink()
        self.rom.symlink_to(save)
        self.remove(self.preview())
        self.assertTrue(self.rom.is_symlink())
        self.assertEqual(save.read_bytes(), self.body)

    def test_inaccessible_folder_preserves_inventory(self):
        offline = self.root.with_name("offline")
        self.root.rename(offline)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        with self.assertRaises(OSError):
            self.remove(self.preview())
        offline.rename(self.root)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")

    def test_reused_install_id_cannot_authorize_another_game(self):
        preview = self.removal_preview(self.preview())
        with self.inventory.transaction() as db:
            db.execute("UPDATE installs SET rom_id=99")
        with self.assertRaisesRegex(ValueError, "changed"):
            remove(self.inventory, preview, settings_file=self.config, platforms=())
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(self.rom.read_bytes(), self.body)

    def test_validate_all_fingerprints_before_staging_any_member(self):
        with self.inventory.transaction() as db:
            db.execute("""INSERT INTO members SELECT install_id,'snes/Other','snes/other',
                          size,'','' FROM members""")
        with self.assertRaisesRegex(ValueError, "trusted fingerprint"):
            self.remove(self.preview())
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertFalse(self.inventory.has_pending_work())

    def test_partial_removal_verifies_only_staged_files_once_and_restores_mismatch(self):
        other = self.rom.with_name("Other")
        other.write_bytes(b"x" * len(self.body))
        with self.inventory.transaction() as db:
            db.execute("""INSERT INTO members SELECT install_id,'snes/Other','snes/other',
                          size,algorithm,digest FROM members""")
        checked = []

        def verify(fd, before, member, *, progress):
            self.assertFalse((self.root / member.path).exists())
            self.assertEqual(self.preview().state, "removing")
            checked.append(member.path)
            return verify_open_member(fd, before, member, progress=progress)

        with patch("rommfolio.library.local_library.verify_open_member", side_effect=verify):
            message = self.remove(self.preview())
        self.assertEqual(checked, ["snes/Game.rom", "snes/Other"])
        self.assertIn("snes/Other", message)
        self.assertFalse(self.rom.exists())
        self.assertEqual(other.read_bytes(), b"x" * len(self.body))
        self.assertEqual(self.preview().state, "modified")
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(history_entries(self.inventory), [])
