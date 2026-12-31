import hashlib
import os
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from _inventory_fixtures import LibraryFixture, preflight

from rommfolio.library.filesystem import operation_lock
from rommfolio.library.local_library import installation_folder, preview_removal, remove
from rommfolio.library.multi_downloads import clean_stage
from rommfolio.library.operations import download, refresh
from rommfolio.library.recovery import recover_downloads as recover
from rommfolio.library.results import DownloadCancelled, InstallationStatus
from rommfolio.library.verification import inspect_member


class MultiDownloadTests(LibraryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.selection = self.inventory.selection()
        self.contents = {
            "set.m3u": b'Disc 1/game.cue\nDisc 2/game.cue\n',
            "Disc 1/game.cue": b'FILE "track.bin" BINARY\n',
            "Disc 1/track.bin": b"disc one" * 1000,
            "Disc 2/game.cue": b'FILE "track.bin" BINARY\n',
            "Disc 2/track.bin": b"disc two" * 1000,
        }
        self.game = {"id": 9, "fs_name": "Game", "fs_path": "roms/psx",
                     "name": "Game", "has_simple_single_file": False, "files": []}
        for ident, (name, data) in enumerate(self.contents.items(), 1):
            self.game["files"].append({
                "id": ident, "file_name": Path(name).name,
                "file_path": str(Path("roms/psx/Game") / Path(name).parent),
                "file_size_bytes": len(data), "sha1_hash": hashlib.sha1(data).hexdigest(),
            })
        self.cancel = Event()
        self.client = SimpleNamespace(server="server", stream_rom=self.stream)
        self.selected = []
        self.final = self.root / "psx/Game"
        self.updates = []

    def stream(self, game, output, cancel, progress, file=None):
        self.selected.append(file["id"])
        name = str((Path(file["file_path"]) / file["file_name"]).relative_to("roms/psx/Game"))
        data = self.contents[name]
        output.write(data)
        progress(len(data), len(data))

    def run_download(self, progress=None, *, verify_on_disk=False):
        return download(self.inventory, self.client, self.game, self.root, "psx",
                        self.cancel, progress or (lambda current, total: self.updates.append((current, total))),
                        settings_file=self.config, selection=self.selection, verify_on_disk=verify_on_disk)

    def test_complete_nested_set_published_together_and_removes_without_save(self):
        def progress(current, total):
            self.assertFalse(self.final.exists())
            self.updates.append((current, total))
        result = self.run_download(progress)
        self.assertEqual(result.status, InstallationStatus.INSTALLED)
        for name, content in self.contents.items():
            self.assertEqual((self.final / name).read_bytes(), content)
        self.assertEqual(self.selected, [1, 2, 3, 4, 5])
        self.assertEqual(self.updates[-1], (sum(map(len, self.contents.values())),) * 2)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        with installation_folder(self.inventory, self.inventory.entries()[0], selection=self.selection) as folder:
            self.assertEqual(folder, self.final)
        save = self.final / "Disc 1/save.sav"
        save.write_bytes(b"save")
        preview = preview_removal(self.inventory, self.inventory.entries()[0], selection=self.selection,
                                  settings_file=self.config, platforms=())
        remove(self.inventory, preview, settings_file=self.config, platforms=())
        self.assertEqual(save.read_bytes(), b"save")
        self.assertFalse((self.final / "Disc 1/track.bin").exists())
        self.assert_no_pending()

    def test_cancel_and_retry(self):
        with self.assertRaises(DownloadCancelled):
            self.run_download(lambda *_: self.cancel.set())
        self.assertFalse(self.final.exists())
        self.assert_no_pending()
        self.cancel.clear()
        self.run_download()

    def test_cancel_preserves_and_reports_unrelated_files_beside_partial_member(self):
        def interrupt(game, output, cancel, progress, file):
            if file["file_name"] != "track.bin":
                return self.stream(game, output, cancel, progress, file)
            output.write(b"partial")
            stage, = self.final.parent.glob(".rommfolio-*.part")
            (stage / "Disc 1/save.sav").write_bytes(b"save")
            (stage / "replacement").write_bytes(b"replaced")
            (stage / "replacement").replace(stage / "set.m3u")
            (stage / "Disc 2").mkdir()
            (stage / "Disc 2/track.bin").write_bytes(b"not downloaded")
            cancel.set()

        self.client.stream_rom = interrupt
        with self.assertRaises(DownloadCancelled) as canceled:
            self.run_download()
        stage, = self.final.parent.glob(".rommfolio-*.part")
        self.assertIn(stage.name, str(canceled.exception))
        self.assertEqual((stage / "Disc 1/save.sav").read_bytes(), b"save")
        self.assertEqual((stage / "Disc 2/track.bin").read_bytes(), b"not downloaded")
        self.assertFalse((stage / "Disc 1/track.bin").exists())
        self.assertFalse((stage / "Disc 1/game.cue").exists())
        self.assertEqual((stage / "set.m3u").read_bytes(), b"replaced")
        self.assertFalse(self.inventory.has_pending_work())
        self.assertFalse(self.final.exists())

    def test_cancel_preserves_completed_member_edited_in_place(self):
        def interrupt(game, output, cancel, progress, file):
            if file["id"] == 1:
                return self.stream(game, output, cancel, progress, file)
            stage, = self.final.parent.glob(".rommfolio-*.part")
            playlist = stage / "set.m3u"
            before = playlist.stat()
            playlist.write_bytes(b"x" * before.st_size)
            os.utime(playlist, ns=(before.st_atime_ns, before.st_mtime_ns - 2_000_000_000))
            self.assertTrue(os.path.samestat(before, playlist.stat()))
            cancel.set()

        self.client.stream_rom = interrupt
        with self.assertRaises(DownloadCancelled) as canceled:
            self.run_download()
        stage, = self.final.parent.glob(".rommfolio-*.part")
        self.assertIn(stage.name, str(canceled.exception))
        self.assertEqual((stage / "set.m3u").read_bytes(), b"x" * len(self.contents["set.m3u"]))
        self.assertFalse((stage / "Disc 1").exists())

    def test_cleanup_failure_leaves_the_stage_journal_for_refresh(self):
        with (
            patch("rommfolio.library.multi_downloads.clean_stage", side_effect=OSError("cleanup failed")),
            self.assertRaisesRegex(OSError, "cleanup failed"),
        ):
            self.run_download(lambda *_: self.cancel.set())

        journal, = self.inventory.pending_download_sets()
        _, _, target, stage = journal
        self.assertEqual(self.root / target, self.final)
        self.assertFalse(self.final.exists())
        self.assertTrue((self.root / stage).is_dir())

        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries(), [])
        self.assert_no_pending()
        self.cancel.clear()
        self.assertEqual(self.run_download().status, InstallationStatus.INSTALLED)

    def test_read_back_verifies_each_staged_member_once_including_local_fingerprints(self):
        self.game["files"][0].pop("sha1_hash")
        with patch("rommfolio.library.verification.inspect_member", wraps=inspect_member) as inspect:
            self.run_download(verify_on_disk=True)
        checked = [call.args[1] for call in inspect.call_args_list]
        self.assertEqual([member.path.split(".part/")[1] for member in checked], list(self.contents))
        self.assertEqual(checked[0].digest, hashlib.sha256(self.contents["set.m3u"]).hexdigest())

    def test_bad_member_never_publishes_any_disc(self):
        self.contents["Disc 2/track.bin"] = b"X" * len(self.contents["Disc 2/track.bin"])
        with self.assertRaises(ValueError):
            self.run_download()
        self.assertFalse(self.final.exists())
        self.assert_no_pending()

    def test_missing_out_of_set_and_absolute_references_are_rejected(self):
        for text in (b'FILE "missing.bin" BINARY\n', b'FILE "../../../save.sav" BINARY\n',
                     b'FILE "/etc/passwd" BINARY\n'):
            with self.subTest(text=text):
                self.contents["Disc 1/game.cue"] = text
                file = self.game["files"][1]
                file["file_size_bytes"] = len(text)
                file["sha1_hash"] = hashlib.sha1(text).hexdigest()
                with self.assertRaises(ValueError):
                    self.run_download()
                self.assertFalse(self.final.exists())
                self.assert_no_pending()

    def test_unsafe_and_duplicate_paths_rejected_before_transfer(self):
        for name in ("../escape.bin", "/escape.bin", "game.cue"):
            with self.subTest(name=name):
                self.game["files"][2]["file_name"] = name
                with self.assertRaises(ValueError):
                    self.run_download()
                self.assertEqual(self.selected, [])
                self.assert_no_pending()

    def test_preflight_lists_each_directory_once_and_rechecks_the_next_pass(self):
        self.run_download()
        with patch("os.listdir", wraps=os.listdir) as listing:
            result = preflight(self.inventory, self.game, self.root, "psx")
        self.assertIs(result.status, InstallationStatus.INSTALLED)
        self.assertEqual(listing.call_count, 5)  # Root, platform, set and two discs.

        neighbor = self.final / "Disc 2/TRACK.bin"
        neighbor.write_bytes(b"keep")
        result = preflight(self.inventory, self.game, self.root, "psx")
        self.assertIs(result.status, InstallationStatus.CONFLICT)
        self.assertEqual(neighbor.read_bytes(), b"keep")

    def test_existing_folder_is_not_merged(self):
        self.final.mkdir(parents=True)
        save = self.final / "save.sav"
        save.write_bytes(b"save")
        self.assertEqual(self.run_download().status, InstallationStatus.CONFLICT)
        self.assertEqual(self.selected, [])
        self.assertEqual(save.read_bytes(), b"save")

    def test_atomic_publish_collision_preserves_other_folder(self):
        def race(*_):
            if not self.final.exists():
                self.final.mkdir()
                (self.final / "other").write_text("keep")
        with self.assertRaises(FileExistsError):
            self.run_download(race)
        self.assertEqual((self.final / "other").read_text(), "keep")
        self.assert_no_pending()

    def test_publication_rechecks_normalized_names_after_staging(self):
        neighbor = self.final.with_name("GAME")
        with self.assertRaises(FileExistsError):
            self.run_download(lambda *_: neighbor.mkdir(exist_ok=True))
        self.assertTrue(neighbor.is_dir())
        self.assertFalse(self.final.exists())
        self.assert_no_pending()

    def test_database_failure_after_publish_is_recovered(self):
        with (
            patch.object(self.inventory, "complete_operation", side_effect=OSError("database unavailable")),
            self.assertRaises(OSError),
        ):
            self.run_download()
        self.assertTrue(self.final.is_dir())
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        self.assert_no_pending()

    def test_no_hash_members_have_individual_local_fingerprints(self):
        for file in self.game["files"]:
            file["sha1_hash"] = None
        self.run_download()
        self.assertTrue(all(m.algorithm == "sha256" for m in self.inventory.entries()[0].members))
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")

    def interrupted_stage(self):
        operation = preflight(self.inventory, self.game, self.root, "psx").operation
        target = "psx/Game"
        stage = f"psx/.rommfolio-{operation}.part"
        with closing(self.inventory.connect()) as db, db:
            db.execute("INSERT INTO download_sets VALUES(?,?,?)", (operation, target, stage))
        folder = self.root / stage / "Disc 1"
        folder.mkdir(parents=True)
        (folder / "track.bin").write_bytes(b"partial")
        return self.root / stage

    def test_large_stage_lists_each_directory_once_on_cancel_and_recovery(self):
        files = self.game["files"]
        for ident in range(10, 210):
            name = f"track{ident}.bin"
            files.append(dict(files[2], id=ident, file_name=name))
            self.contents["Disc 1/" + name] = self.contents["Disc 1/track.bin"]

        counts = []

        def count_cleanup(*args, **kwargs):
            with patch("os.listdir", wraps=os.listdir) as listings:
                warning = clean_stage(*args, **kwargs)
            counts.append(listings.call_count)
            return warning

        def interrupt(game, output, cancel, progress, file):
            self.stream(game, output, cancel, progress, file)
            if file["id"] == 109:
                cancel.set()

        self.client.stream_rom = interrupt
        with patch("rommfolio.library.multi_downloads.clean_stage", side_effect=count_cleanup):
            with self.assertRaises(DownloadCancelled):
                self.run_download()
            self.assert_no_pending()

            stage = self.interrupted_stage()
            refresh(self.inventory, self.config)
            self.assertFalse(stage.exists())
        # Platform and stage, plus two discs on cancel and one after the crash.
        self.assertEqual(counts, [4, 3])

    def test_incomplete_stage_from_crash_is_removed_before_retry(self):
        self.interrupted_stage()
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries(), [])
        self.assert_no_pending()
        self.run_download()

    def test_recovery_preserves_and_reports_unexpected_stage_contents(self):
        stage = self.interrupted_stage()
        (stage / "save.sav").write_bytes(b"save")
        (stage / "extras").mkdir()
        external = self.root / "track.bin"
        external.write_bytes(b"unrelated")
        (stage / "Disc 2").symlink_to(self.root)
        (stage / "set.m3u").symlink_to(external)

        warning = refresh(self.inventory, self.config)
        self.assertIn(stage.name, warning)
        self.assertEqual((stage / "save.sav").read_bytes(), b"save")
        self.assertTrue((stage / "extras").is_dir())
        self.assertTrue((stage / "Disc 2").is_symlink())
        self.assertTrue((stage / "set.m3u").is_symlink())
        self.assertEqual(external.read_bytes(), b"unrelated")
        self.assertFalse((stage / "Disc 1").exists())
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(self.run_download().status, InstallationStatus.INSTALLED)
        self.assertEqual((stage / "save.sav").read_bytes(), b"save")

    def test_nested_single_file_is_installed_as_a_directory(self):
        self.game["files"] = [self.game["files"][2]]
        self.run_download()
        self.assertEqual((self.final / "Disc 1/track.bin").read_bytes(), self.contents["Disc 1/track.bin"])
        preview = preview_removal(self.inventory, self.inventory.entries()[0], selection=self.selection,
                                  settings_file=self.config, platforms=())
        remove(self.inventory, preview, settings_file=self.config, platforms=())
        self.assertFalse(self.final.exists())

    def test_unknown_member_ids_are_not_guessed(self):
        self.game["files"][0].pop("id")
        with self.assertRaises(ValueError):
            self.run_download()
        self.assertEqual(self.selected, [])
        self.assert_no_pending()

    def test_disconnected_drive_retains_pending_journal(self):
        with (
            patch.object(self.inventory, "complete_operation", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.run_download()
        offline = self.root.with_name("offline")
        self.root.rename(offline)
        with operation_lock(self.inventory.lock_file):
            recover(self.inventory, self.root)
        self.assertEqual(len(self.inventory.entries()), 1)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "pending")
        offline.rename(self.root)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.entries()[0].state, "installed")
        self.assert_no_pending()
