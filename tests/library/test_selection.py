import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from rommfolio.library.destinations import read_overrides, write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import installation_folder, preview_removal, remove
from rommfolio.library.operations import download, refresh, rescan_library, select_library
from rommfolio.library.results import InstallationStatus, LibrarySwitchCancelled

from ._local_library import LocalLibraryFixture


class LibrarySelectionTests(LocalLibraryFixture, unittest.TestCase):
    def test_switching_libraries_adopts_only_verified_games_and_refresh_ignores_old_root(self):
        new_root = self.root.with_name("Games")
        folder = new_root / "Nintendo-SFC"
        folder.mkdir(parents=True)
        (folder / "Other.rom").write_bytes(self.body)
        (folder / "Wrong.rom").write_bytes(b"x" * len(self.body))
        overrides = {"snes": "Nintendo-SFC"}
        write_overrides(self.config, overrides)

        def detail(ident, filename):
            return dict(self.game, id=ident, fs_name=filename,
                        files=[dict(self.game["files"][0], file_name=filename)])

        catalog = [detail(2, "Other.rom"), detail(3, "Wrong.rom")]
        self.client.games = lambda *_args, **_kwargs: {"items": catalog, "total": len(catalog)}
        self.client.api = lambda path: catalog[int(path.rsplit("/", 1)[1]) - 2]
        platforms = [{"id": 8, "fs_slug": "snes"}]

        self.assertEqual(self.select_library(platforms, new_root), 1)
        self.assertEqual((self.selection().root, read_overrides(self.config)), (new_root, overrides))
        self.assertEqual(self.inventory.statuses([1, 2, 3]), {2: "installed"})
        self.assertEqual(self.inventory.platform_download_counts(), {8: 1})
        self.assertEqual([entry.rom_id for entry in self.inventory.installed_games()], [2])
        refresh(self.inventory, self.config)
        self.assertEqual([entry.rom_id for entry in self.inventory.entries()], [2])
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertEqual((folder / "Wrong.rom").read_bytes(), b"x" * len(self.body))

        # A failed scan does not select the candidate directory or change the current library.
        before_failure = self.selection(), self.inventory.entries()
        failed_root = new_root.with_name("Offline")
        (failed_root / "Nintendo-SFC").mkdir(parents=True)
        (failed_root / "Nintendo-SFC/Other.rom").write_bytes(self.body)
        with (
            patch.object(self.client, "games", side_effect=OSError("Server unavailable")),
            self.assertRaisesRegex(OSError, "Server unavailable"),
        ):
            self.select_library(platforms, failed_root)
        self.assertEqual((self.selection().root, read_overrides(self.config)), (new_root, overrides))
        self.assertEqual((self.selection(), self.inventory.entries()), before_failure)
        self.assertEqual((failed_root / "Nintendo-SFC/Other.rom").read_bytes(), self.body)

    def download_without_hash(self):
        filename = "WithoutHash.rom"
        manifest = dict(self.game["files"][0], file_name=filename, sha1_hash=None)
        game = dict(self.game, id=2, fs_name=filename, files=[manifest])
        self.download(game)
        return game

    def test_new_library_does_not_borrow_fingerprints_from_previous_folder(self):
        game = self.download_without_hash()

        exported = self.root.with_name("portal-path")
        (exported / "snes").mkdir(parents=True)
        (exported / "snes" / game["fs_name"]).write_bytes(self.body)
        self.client.games = lambda *_args, **_kwargs: {"items": [game], "total": 1}
        self.client.api = lambda _: game

        self.assertEqual(self.select_library([{"id": 8, "fs_slug": "snes"}], exported), 0)
        self.assertEqual(self.inventory.statuses([2]), {})

    def test_fresh_candidate_is_ready_before_the_current_inventory_is_replaced(self):
        hashless = self.download_without_hash()
        original = self.selection()
        original_entries = self.inventory.entries()
        candidate = self.root.with_name("candidate")
        (candidate / "snes").mkdir(parents=True)
        (candidate / "snes" / hashless["fs_name"]).write_bytes(self.body)
        (candidate / "snes/New.rom").write_bytes(self.body)
        new_game = dict(self.game, id=3, fs_name="New.rom",
                        files=[dict(self.game["files"][0], file_name="New.rom")])
        self.client.games = lambda *_args, **_kwargs: {"items": [hashless, new_game], "total": 2}
        self.client.api = lambda path: hashless if path == "roms/2" else new_game
        replace_library = self.inventory.replace_library

        def check_stage(staged, *, expected, cancel):
            self.assertEqual(self.selection(), original)
            self.assertEqual(self.inventory.entries(), original_entries)
            self.assertTrue(self.inventory.stored_fingerprints(2))
            self.assertEqual(staged.selection().root, candidate)
            self.assertEqual(staged.statuses([1, 2, 3]), {3: "installed"})
            self.assertEqual(staged.stored_fingerprints(2), {})
            self.assertFalse(staged.has_pending_work())
            return replace_library(staged, expected=expected, cancel=cancel)

        with patch.object(self.inventory, "replace_library", side_effect=check_stage) as publish_stage:
            result = select_library(self.inventory, self.config, self.client, [{"id": 8, "fs_slug": "snes"}],
                                    candidate, selection=original)
        publish_stage.assert_called_once()
        self.assertEqual((result.scan.verified, result.scan.skipped), (1, 1))
        self.assertEqual(self.inventory.statuses([1, 2, 3]), {3: "installed"})
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertEqual((self.root / "snes" / hashless["fs_name"]).read_bytes(), self.body)
        self.assertEqual((candidate / "snes" / hashless["fs_name"]).read_bytes(), self.body)
        self.assertEqual((candidate / "snes/New.rom").read_bytes(), self.body)

    def test_switching_back_rediscovers_files_without_reusing_forgotten_fingerprints(self):
        hashless = self.download_without_hash()
        old_hashless = self.root / "snes" / hashless["fs_name"]
        other = self.root.with_name("other-library")
        other.mkdir()
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game, hashless], "total": 2}
        self.client.api = lambda path: self.game if path == "roms/1" else hashless
        platforms = [{"id": 8, "fs_slug": "snes"}]

        original = self.selection()
        self.assertEqual(self.select_library(platforms, other), 0)
        empty = Inventory(self.inventory.file)
        self.assertEqual(empty.selection().root, other)
        self.assertEqual(empty.selection().generation, original.generation + 1)
        self.assertEqual(empty.entries(), [])
        result = select_library(self.inventory, self.config, self.client, platforms,
                                self.root, selection=self.selection())

        self.assertEqual((result.scan.verified, result.scan.skipped), (1, 1))
        self.assertEqual(self.inventory.statuses([1, 2]), {1: "installed"})
        self.assertEqual(self.inventory.stored_fingerprints(2), {})
        self.assertEqual(old_hashless.read_bytes(), self.body)

    def test_equivalent_folder_selection_rescans_and_keeps_trusted_fingerprints(self):
        game = self.download_without_hash()
        selection = self.selection()
        fingerprint = self.inventory.stored_fingerprints(2)
        self.assertTrue(fingerprint)
        equivalent = Path(f"/{self.root}/snes/..")
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game, game], "total": 2}

        with patch("rommfolio.library.operations.check_directory_writable") as write_probe:
            self.assertEqual(self.select_library([{"id": 8, "fs_slug": "snes"}], equivalent), 2)
        write_probe.assert_not_called()
        self.assertEqual(self.selection(), selection)
        self.assertEqual(self.inventory.stored_fingerprints(2), fingerprint)

        redirect = self.root / "redirect"
        redirect.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(NotADirectoryError):
            self.select_library([], redirect / "..")
        self.assertEqual(self.selection(), selection)

    def test_manually_relocated_folder_is_a_new_import(self):
        game = self.download_without_hash()
        selection = self.selection()
        relocated = self.root.with_name("relocated")
        self.root.rename(relocated)
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game, game], "total": 2}
        self.client.api = lambda path: self.game if path == "roms/1" else game

        self.assertEqual(self.select_library([{"id": 8, "fs_slug": "snes"}], relocated), 1)
        self.assertEqual(self.selection().root, relocated)
        self.assertGreater(self.selection().generation, selection.generation)
        self.assertEqual(self.inventory.statuses([1, 2]), {1: "installed"})
        self.assertEqual((relocated / "snes" / game["fs_name"]).read_bytes(), self.body)
        self.assertFalse(self.root.exists())

    def test_library_replacement_rolls_back_installations_and_selection_together(self):
        original = self.selection()
        entry = self.preview()
        new_root = self.root.with_name("other-library")
        new_root.mkdir()
        with self.inventory.transaction() as db:
            db.execute("""CREATE TRIGGER fail_selection BEFORE UPDATE ON library
                          BEGIN SELECT RAISE(ABORT,'selection failure'); END""")

        with self.assertRaisesRegex(sqlite3.IntegrityError, "selection failure"):
            self.select_library([], new_root)
        reopened = Inventory(self.inventory.file)
        self.assertEqual(reopened.selection(), original)
        self.assertEqual(reopened.entries(), [entry])
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertEqual(list(new_root.iterdir()), [])

    def test_canceled_candidate_scan_discards_the_stage_and_retains_completed_recovery(self):
        original = self.selection()
        with (
            patch("rommfolio.library.mappings.write_overrides", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.change("sfc")
        candidate = self.root.with_name("other-library")
        (candidate / "sfc").mkdir(parents=True)
        (candidate / "sfc" / self.rom.name).write_bytes(self.body)
        cancel = Event()
        stages = []

        def stage_directory(**kwargs):
            directory = TemporaryDirectory(**kwargs)
            stages.append(Path(directory.name))
            return directory

        def listing(*args, **kwargs):
            cancel.set()
            return {"items": [self.game], "total": 1}

        self.client.games = listing
        with (
            patch("rommfolio.library.operations.TemporaryDirectory", side_effect=stage_directory),
            patch.object(self.client, "api", create=True) as manifest,
            self.assertRaises(LibrarySwitchCancelled),
        ):
            select_library(self.inventory, self.config, self.client, [{"id": 8, "fs_slug": "snes"}],
                           candidate, selection=original, cancel=cancel)
        manifest.assert_not_called()
        self.assertEqual(len(stages), 1)
        self.assertFalse(stages[0].exists())
        reopened = Inventory(self.inventory.file)
        self.assertEqual(reopened.selection(), original)
        self.assertEqual(reopened.entries()[0].members[0].path, "sfc/Game.rom")
        self.assertFalse(reopened.has_pending_work())
        self.assertEqual(read_overrides(self.config), {"snes": "sfc"})
        self.assertEqual((self.root / "sfc" / self.rom.name).read_bytes(), self.body)
        self.assertEqual((candidate / "sfc" / self.rom.name).read_bytes(), self.body)

    def test_cancel_during_publication_rolls_back_new_root_and_inventory(self):
        original = self.selection()
        entries = self.inventory.entries()
        candidate = self.root.with_name("other-library")
        candidate.mkdir()
        cancel = Event()
        set_selection = self.inventory.set_selection

        def cancel_before_commit(db, root, generation):
            set_selection(db, root, generation)
            cancel.set()

        with (
            patch.object(self.inventory, "set_selection", side_effect=cancel_before_commit),
            self.assertRaises(LibrarySwitchCancelled),
        ):
            select_library(self.inventory, self.config, self.client, [], candidate,
                           selection=original, cancel=cancel)
        reopened = Inventory(self.inventory.file)
        self.assertEqual(reopened.selection(), original)
        self.assertEqual(reopened.entries(), entries)

    def test_select_library_through_flatpak_documents_portal(self):
        sandbox = self.root.parent / "sandbox"
        info = sandbox / ".flatpak-info"
        alias = sandbox / "run/user/1000/doc"
        mount = sandbox / "run/flatpak/doc"
        library = mount / "123abc/ROMs"
        selected = alias / "123abc/ROMs"
        alias.parent.mkdir(parents=True)
        (library / "snes").mkdir(parents=True)
        alias.symlink_to("../../flatpak/doc")
        info.touch()
        (library / "snes" / self.game["fs_name"]).write_bytes(self.body)
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game], "total": 1}
        self.client.api = lambda _: self.game
        platforms = [{"id": 8, "fs_slug": "snes"}]

        with patch.multiple("rommfolio.library.filesystem", _FLATPAK_INFO=info,
                            _PORTAL_ALIAS=alias, _PORTAL_MOUNT=mount):
            self.assertEqual(self.select_library(platforms, selected), 1)
            self.assertEqual((self.selection().root, read_overrides(self.config)), (selected, {}))
            self.assertEqual(self.inventory.statuses([1]), {1: "installed"})
            self.assertFalse((library / ".rommfolio-library-id").exists())

            (library / "redirect").symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(NotADirectoryError):
                self.select_library(platforms, selected / "redirect")
            alias.unlink()
            alias.symlink_to(mount.parent, target_is_directory=True)
            with self.assertRaises(NotADirectoryError):
                self.select_library(platforms, selected)
            self.assertEqual((self.selection().root, read_overrides(self.config)), (selected, {}))

    def test_active_library_never_accesses_old_folder_and_rejects_reused_removal_preview(self):
        other = self.root.with_name("other-library")
        other_copy = other / "snes" / self.rom.name
        other_copy.parent.mkdir(parents=True)
        other_copy.write_bytes(self.body)
        saves = [rom.with_suffix(".sav") for rom in (self.rom, other_copy)]
        for index, save in enumerate(saves):
            save.write_text(f"save {index}")

        def snapshot():
            files = []
            for path in (self.rom, other_copy, *saves):
                info = path.stat()
                files.append((path.read_bytes(), info.st_ino, info.st_mode, info.st_mtime_ns))
            return files

        original_files = snapshot()
        preview, selection = self.preview(), self.selection()
        confirmed = self.removal_preview(preview)
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game], "total": 1}
        self.client.api = lambda _: self.game
        platforms = [{"id": 8, "fs_slug": "snes"}]
        self.assertEqual(self.select_library(platforms, other), 1)
        current = self.selection()
        old_dir = self.root.stat()
        parent = self.root.parent.stat()

        def forbid_old_access(operation):
            def checked(path, *args, **kwargs):
                fd = path if isinstance(path, int) else kwargs.get("dir_fd")
                if fd is not None:
                    directory = os.fstat(fd)
                    self.assertFalse(os.path.samestat(directory, old_dir), "accessed the old ROM folder by fd")
                if not isinstance(path, int):
                    location = Path(os.fsdecode(path))
                    self.assertFalse(location.is_relative_to(self.root), f"accessed old path: {location}")
                    if fd is not None and not location.is_absolute() and os.path.samestat(directory, parent):
                        self.assertNotEqual(location.parts[:1], (self.root.name,), f"accessed old path: {location}")
                return operation(path, *args, **kwargs)
            return checked

        operations = ("open", "stat", "listdir", "scandir")
        with patch.multiple(os, **{name: forbid_old_access(getattr(os, name)) for name in operations}):
            reopened = Inventory(self.inventory.file)
            refresh(reopened, self.config)
            entry, = reopened.entries()
            self.assertEqual(entry.root, str(other))
            self.assertEqual((entry.install_id, entry.members), (preview.install_id, preview.members))
            self.assertEqual(rescan_library(reopened, self.config, self.client, platforms, selection=current).verified, 1)
            result = download(reopened, self.client, self.game, other, "snes", Event(), None,
                              settings_file=self.config, selection=current)
            self.assertEqual(result.status, InstallationStatus.INSTALLED)
            with self.assertRaisesRegex(ValueError, "selected ROM library changed"):
                remove(reopened, confirmed, settings_file=self.config, platforms=())

        self.assertEqual(self.select_library(platforms, self.root), 1)
        self.assertEqual(self.preview(), preview)  # Only the selection generation distinguishes the previews.
        with self.assertRaisesRegex(ValueError, "selected ROM library changed"):
            remove(self.inventory, confirmed, settings_file=self.config, platforms=())
        with self.assertRaisesRegex(ValueError, "selected ROM library changed"):
            preview_removal(self.inventory, preview, selection=selection, settings_file=self.config, platforms=())
        with (
            self.assertRaisesRegex(ValueError, "selected ROM library changed"),
            installation_folder(self.inventory, preview, selection=selection),
        ):
            self.fail("Opened a stale installation")
        self.assertEqual(snapshot(), original_files)
