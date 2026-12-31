"""Transfer attempts and history without a window or a GTK event loop."""
import hashlib
import os
import shutil
import sqlite3
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import InventoryFixture, history_entries, set_library, stage_with_save

from rommfolio.library.destinations import write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.operations import refresh, rescan_library
from rommfolio.library.results import InstallationStatus
from rommfolio.library.transfers import DownloadRequest, Transfer
from rommfolio.library.verification import file_manifest
from rommfolio.romm.client import RommHttpError


class TransferTests(InventoryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.settings = self.root.parent / "platform-folders.json"
        self.platform = {"id": 7, "title": "SNES", "fs_slug": "snes"}
        self.game.update(platform_id=7, path_cover_small="cover.png", fs_size_bytes=8)
        self.client = SimpleNamespace(server="server", api=Mock(return_value=self.game),
                                      stream_rom=Mock(side_effect=self.stream))

    def stream(self, game, output, cancel, progress, file=None):
        output.write(self.content)
        progress(len(self.content), len(self.content))

    def request(self):
        return DownloadRequest.from_game(self.game, self.platform, self.inventory.selection())

    def start(self, request=None):
        return Transfer(self.inventory, self.client, self.settings, self.root.parent / "config.json",
                        request or self.request())

    def event(self):
        event, = history_entries(self.inventory)
        return event

    def use_folder_game(self):
        template = self.game["files"][0]
        self.game.update(fs_name="Game", has_simple_single_file=False, files=[
            dict(template, id=1, file_path="roms/snes/Game/Disc 1"),
            dict(template, id=2, file_path="roms/snes/Game/Disc 2"),
        ])

    def missing_request(self):
        members = file_manifest(self.game, "snes")
        with self.inventory.transaction() as db:
            self.inventory.record_installation(db, self.game, members, "snes", state="missing")
        entry, = self.inventory.library_problems()
        return DownloadRequest.redownload(entry, self.platform, self.inventory.selection())

    def test_download_reports_automatic_recovery(self):
        save = stage_with_save(self.inventory)
        outcome = self.start().run(Mock())
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED)
        self.assertTrue(outcome.has_warnings)
        self.assertIn(save.parent.name, outcome.result.message)
        self.assertIn(save.parent.name, self.event().message)
        self.assertEqual(save.read_bytes(), b"save")

    def test_download_permission_denied_before_or_during_transfer(self):
        for operation in (self.client.api, self.client.stream_rom):
            with self.subTest(operation=operation), patch.object(
                    operation, "side_effect", RommHttpError(403, "Forbidden")):
                result = self.start().run(Mock()).result
                self.assertEqual(result.status, InstallationStatus.ERROR)
                self.assertIn("download permissions", result.message)
                self.assertFalse(self.inventory.has_pending_work())
                self.assertFalse((self.root / "snes/game.rom").exists())

    def test_redownload_rejects_changed_entry_after_live_fetch_and_does_not_overwrite(self):
        request = self.missing_request()
        self.put_rom(b"keep")
        outcome = self.start(request).run(Mock())
        self.assertEqual(outcome.result.status, InstallationStatus.CONFLICT)
        path = self.root / "snes/game.rom"
        self.assertEqual(path.read_bytes(), b"keep")
        path.unlink()

        def changed(_):
            with self.inventory.transaction() as db:
                db.execute("UPDATE installs SET state='modified'")
            return self.game

        self.client.api.side_effect = changed
        outcome = self.start(request).run(Mock())
        self.assertIn("Installation changed", outcome.result.message)
        self.assertFalse(path.exists())
        self.client.stream_rom.assert_not_called()

    def test_redownload_rejects_existing_game_directory_and_reports_unavailable_game(self):
        self.use_folder_game()
        request = self.missing_request()
        folder = self.root / "snes/Game"
        folder.mkdir(parents=True)
        save = folder / "game.sav"
        save.write_bytes(b"save")
        outcome = self.start(request).run(Mock())
        self.assertEqual(outcome.result.status, InstallationStatus.CONFLICT)
        self.assertIn("not be merged", outcome.result.message)
        self.client.api.side_effect = RommHttpError(404, "Not found")
        outcome = self.start(request).run(Mock())
        self.assertIn("unavailable", outcome.result.message)
        self.client.stream_rom.assert_not_called()
        self.assertEqual(list(folder.iterdir()), [save])
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(self.inventory.entries(), [request.missing])

    def test_single_file_replacement(self):
        self.check_replacement()

    def test_folder_replacement(self):
        self.use_folder_game()
        self.check_replacement()

    def restart(self):
        self.inventory = Inventory(self.inventory.file)
        self.inventory.history.prepare(0)
        refresh(self.inventory, self.settings)
        self.assertFalse(self.inventory.has_pending_work())

    def check_deferred_recovery(self):
        self.inventory = Inventory(self.inventory.file)
        self.inventory.history.prepare(0)
        entries = self.inventory.entries()
        history = history_entries(self.inventory)

        def pending_attempt():
            with self.inventory.transaction() as db:
                (operation, install_id), = db.execute("SELECT id,install_id FROM operations")
                return (operation, self.inventory.download_members(db, operation, install_id),
                        self.inventory.claimed_path_keys(db, -1))

        attempt = pending_attempt()
        operation, members, claims = attempt
        self.assertCountEqual(claims, [member.path.lower() for member in members])
        blocked = self.root / members[-1].path
        open_file = os.open

        def deny_member(path, flags, *args, dir_fd=None):
            if path == blocked.name and os.path.samestat(os.fstat(dir_fd), blocked.parent.stat()):
                raise PermissionError(path)
            return open_file(path, flags, *args, dir_fd=dir_fd)

        with patch("os.open", side_effect=deny_member):
            refresh(self.inventory, self.settings)
        self.assertTrue(self.inventory.has_pending_work())
        self.assertEqual(pending_attempt(), attempt)
        self.assertEqual(self.inventory.entries(), entries)
        self.assertEqual(history_entries(self.inventory), history)
        for member in members:
            self.assertEqual((self.root / member.path).read_bytes(), self.content)

        with patch.object(self.inventory, "complete_operation", wraps=self.inventory.complete_operation) as complete:
            refresh(self.inventory, self.settings)
            refresh(self.inventory, self.settings)
            complete.assert_called_once_with(operation)
        self.assertFalse(self.inventory.has_pending_work())

    def test_inaccessible_published_file(self):
        self.check_new_installation()

    def test_inaccessible_published_set_member(self):
        self.use_folder_game()
        self.check_new_installation()

    def check_new_installation(self):
        with patch.object(self.inventory, "complete_operation", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.start().run(Mock())
        self.check_deferred_recovery()
        entry, = self.inventory.entries()
        self.assertEqual(entry.state, "installed")
        self.assertEqual(self.event().state, "downloaded")

    def test_stream_failure_and_interruption_leave_no_new_installation(self):
        for folder in (False, True):
            with self.subTest(folder=folder):
                if folder:
                    self.use_folder_game()
                self.client.stream_rom.side_effect = OSError("stream failed")
                self.start().run(Mock())
                self.assertEqual(self.event().state, "failed")
                self.assertIn("stream failed", self.event().message)
                self.assertEqual(self.inventory.entries(), [])
                with patch.object(self.inventory, "release", side_effect=SystemExit), self.assertRaises(SystemExit):
                    self.start().run(Mock())
                # An unrelated destination appearing after the crash is not ours to claim.
                other = self.root / "snes" / ("Game/Disc 1/game.rom" if folder else "game.rom")
                other.parent.mkdir(parents=True, exist_ok=True)
                other.write_bytes(b"other")
                self.restart()
                self.assertEqual(other.read_bytes(), b"other")
                self.assertEqual(self.event().message, "Download interrupted.")
                self.assertEqual(self.inventory.entries(), [])

    def check_replacement(self):
        for file in self.game["files"]:
            file.pop("sha1_hash")
        installed = self.start().run(Mock()).local
        target = self.root / "snes" / self.game["fs_name"]
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        unrelated = target.with_name("other.rom")
        unrelated.write_bytes(b"keep")
        rescan_library(self.inventory, self.settings, self.client, [], selection=self.inventory.selection())
        missing, = self.inventory.entries()
        self.assertEqual(missing.state, "missing")
        self.assertEqual(missing.members, installed.members)

        self.game.update(name="Replacement", path_cover_small="new.png")
        self.content = b"x" * len(self.content)
        attempt = self.start()
        attempt.run(lambda *_: attempt.cancel())
        self.assertEqual(self.inventory.entries(), [missing])
        self.assertEqual(history_entries(self.inventory)[0].message, "Download canceled.")

        self.assertIs(self.preflight(dict(self.game, id=2)).status, InstallationStatus.CONFLICT)

        def fail(game, output, cancel, progress, file=None):
            if file and file["id"] == 1:
                return self.stream(game, output, cancel, progress)
            output.write(b"partial")
            raise OSError("stream failed")

        self.client.stream_rom.side_effect = fail
        self.start().run(Mock())
        self.assertEqual(self.inventory.entries(), [missing])
        failed, original = history_entries(self.inventory)
        self.assertEqual((failed.state, original.state), ("failed", "downloaded"))
        self.assertIn("stream failed", failed.message)
        self.assertFalse(self.inventory.has_pending_work())

        # Stop before the reservation is released, then restart without the live manifest.
        with patch.object(self.inventory, "release", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.start().run(Mock())
        self.restart()
        self.assertEqual(self.inventory.entries(), [missing])
        self.assertEqual(history_entries(self.inventory)[0].message, "Download interrupted.")
        self.assertFalse(target.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")

        # Same size, different bytes: only the attempt's new fingerprints can verify publication.
        self.client.stream_rom.side_effect = self.stream
        with patch.object(self.inventory, "complete_operation", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.start().run(Mock())
        self.assertEqual(self.inventory.entries(), [missing])
        self.check_deferred_recovery()
        recovered, = self.inventory.entries()
        self.assertEqual((recovered.install_id, recovered.state), (missing.install_id, "installed"))
        self.assertEqual((recovered.title, recovered.cover_path), ("Replacement", "new.png"))
        self.assertEqual(len(recovered.members), len(missing.members))
        for member in recovered.members:
            self.assertEqual(member.digest, hashlib.sha256(self.content).hexdigest())
            self.assertEqual((self.root / member.path).read_bytes(), self.content)
        latest, original = history_entries(self.inventory)
        self.assertEqual((latest.state, original.state), ("downloaded", "downloaded"))
        self.assertEqual(latest.size, len(self.content) * len(recovered.members))
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_request_snapshots_identity_and_display_but_fetches_live_files_only_at_execution(self):
        game = dict(self.game, name="Original", files=[])
        platform = self.platform.copy()
        request = DownloadRequest.from_game(game, platform, self.inventory.selection())
        game.update(id=99, name="Other")
        platform.update(id=99, fs_slug="other")
        with self.assertRaises(FrozenInstanceError):
            request.rom_id = 99
        self.assertEqual(history_entries(self.inventory), [])
        attempt = self.start(request)
        self.client.api.assert_not_called()
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(self.event().title, "Original")
        outcome = attempt.run(Mock())
        self.client.api.assert_called_once_with("roms/1")
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED)
        self.assertEqual((self.root / "snes/game.rom").read_bytes(), self.content)
        with self.assertRaisesRegex(RuntimeError, "already started"):
            attempt.run(Mock())

    def test_request_rejects_a_different_platform(self):
        platform = dict(self.platform, id=8)
        selection = self.inventory.selection()
        with self.assertRaisesRegex(ValueError, "platform"):
            DownloadRequest.from_game(self.game, platform, selection)
        self.client.api.side_effect = OSError("Offline")
        self.start().run(Mock())
        with self.assertRaisesRegex(ValueError, "platform"):
            DownloadRequest.retry(self.event(), platform, selection)

    def test_changed_manifest_fails_before_reservation_including_on_retry(self):
        for retry, changed in ((False, {"id": 2}), (True, {"platform_id": 9})):
            with self.subTest(changed=changed):
                request = (DownloadRequest.retry(self.event(), self.platform, self.inventory.selection())
                           if retry else self.request())
                attempt = self.start(request)
                self.client.api.return_value = {**self.game, **changed}
                with patch("rommfolio.library.operations.run_preflight") as preflight:
                    outcome = attempt.run(Mock())
                preflight.assert_not_called()
                self.assertIs(outcome.result.status, InstallationStatus.ERROR)
                self.client.api.assert_called_with("roms/1")
                self.assertEqual(list(self.root.iterdir()), [])
                self.assertEqual(self.inventory.entries(), [])
                event = self.event()
                self.assertEqual((event.rom_id, event.platform_id, event.state), (1, 7, "failed"))
                self.assertEqual(event.message, outcome.result.message)
                self.assertIn("changed", event.message)
                self.assertIn("review", event.message.lower())

    def test_single_file_reservation_matches_staging_after_recovered_move(self):
        self.check_recovered_download(["Nintendo/game.rom"])

    def test_folder_reservation_matches_staging_after_recovered_move(self):
        self.use_folder_game()
        self.check_recovered_download(["Nintendo/Game/Disc 1/game.rom", "Nintendo/Game/Disc 2/game.rom"])

    def check_recovered_download(self, expected_paths):
        (self.root / "snes").mkdir()
        with self.inventory.transaction() as db:
            self.inventory.record_move(db, ("move", "snes", "snes", "Nintendo"))
        attempt = self.start()
        self.assertEqual(attempt.folder, str(self.root / "snes"))
        staged = []
        reservations = []

        def stream(game, output, cancel, progress, file=None):
            pending, = self.inventory.entries()
            reservations.append(pending)
            staged.append(output.member)
            output.write(self.content)

        self.client.stream_rom.side_effect = stream
        outcome = attempt.run(Mock())
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED, outcome.result.message)
        self.assertEqual([member.path for member in staged], expected_paths)
        for entry in reservations:
            self.assertEqual(entry.state, "pending")
            self.assertEqual(entry.members, staged)
        self.assertEqual(outcome.local.members, staged)
        for path in expected_paths:
            self.assertEqual((self.root / path).read_bytes(), self.content)
        self.assertTrue((self.root / "snes").is_dir())
        self.assertFalse(self.inventory.has_pending_work())

    def test_retry_replaces_failure_and_uses_current_destination_and_actual_size(self):
        self.client.api.side_effect = OSError("Offline")
        self.start().run(Mock())
        failed = self.event()
        self.assertEqual(failed.state, "failed")
        self.assertIn("Offline", failed.message)

        request = DownloadRequest.retry(failed, self.platform, self.inventory.selection())
        write_overrides(self.settings, {"snes": "Nintendo"})
        self.client.api.side_effect = None
        retry = self.start(request)
        self.assertEqual(self.event().state, "active")
        outcome = retry.run(Mock())

        self.assertEqual(self.client.api.call_count, 2)
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED)
        self.assertEqual(outcome.local.members[0].path, "Nintendo/game.rom")
        self.assertEqual((self.root / "Nintendo/game.rom").read_bytes(), self.content)
        event = self.event()
        self.assertEqual((event.id, event.state, event.size), (retry.history_id, "downloaded", len(self.content)))
        self.assertEqual((event.title, event.cover_path), (failed.title, failed.cover_path))

    def test_verified_existing_files_commit_history_before_post_install_work(self):
        self.put_rom(self.content)
        attempt = self.start()
        with patch.object(self.inventory.history, "finish", side_effect=OSError("disk full")):
            result = attempt.run(Mock())
        assert result.local.state == "installed"
        assert self.event().state == "downloaded"
        self.client.stream_rom.assert_not_called()

    def test_clear_during_download_allows_publication_without_recreating_history(self):
        attempt = self.start()
        outcome = attempt.run(lambda *_: self.inventory.history.clear())
        self.assertEqual(outcome.local.state, "installed")
        self.assertEqual((self.root / "snes/game.rom").read_bytes(), self.content)
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(history_entries(self.inventory), [])

    def test_detail_read_failure_preserves_committed_download(self):
        attempt = self.start()
        with patch.object(self.inventory, "entries", side_effect=sqlite3.OperationalError("read failed")):
            outcome = attempt.run(Mock())
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED)
        self.assertIsNone(outcome.local)
        self.assertIn("refresh", outcome.result.message.lower())
        self.assertNotIn("retry", outcome.result.message.lower())
        event = self.event()
        self.assertEqual((event.id, event.state, event.size), (attempt.history_id, "downloaded", len(self.content)))
        self.assertEqual(event.message, outcome.result.message)
        entry, = self.inventory.entries()
        self.assertEqual(entry.state, "installed")
        self.assertEqual((self.root / entry.members[0].path).read_bytes(), self.content)
        self.assertFalse(self.inventory.has_pending_work())

    def test_history_write_error_does_not_turn_an_installation_into_a_retry(self):
        attempt = self.start()
        with patch.object(self.inventory.history, "finish", side_effect=OSError("disk full")):
            outcome = attempt.run(Mock())
        self.assertIs(outcome.result.status, InstallationStatus.INSTALLED)
        self.assertIn("Could not update download history", outcome.result.message)
        self.assertEqual(outcome.local.state, "installed")
        self.assertEqual((self.root / "snes/game.rom").read_bytes(), self.content)

    def test_cancellation_during_stream_releases_reservation_and_records_failure(self):
        transfer = self.start()

        def cancel(received, total):
            self.assertEqual(self.event().state, "active")
            transfer.cancel()

        outcome = transfer.run(cancel)
        self.assertIs(outcome.result.status, InstallationStatus.ERROR)
        self.assertEqual((self.event().state, self.event().message), ("failed", "Download canceled."))
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(self.inventory.entries(), [])
        self.assertFalse(any(path.is_file() for path in self.root.rglob("*")))

    def test_single_file_selection_rechecked_before_history_and_after_manifest_fetch(self):
        self.check_selection_changes()

    def test_folder_selection_rechecked_before_history_and_after_manifest_fetch(self):
        self.use_folder_game()
        self.check_selection_changes()

    def check_selection_changes(self):
        stale = self.request()
        set_library(self.inventory, self.root)
        with self.assertRaisesRegex(ValueError, "library changed"):
            self.start(stale)
        self.assertEqual(history_entries(self.inventory), [])

        def fetch(path):
            set_library(self.inventory, self.root)
            return self.game

        self.client.api.side_effect = fetch
        outcome = self.start().run(Mock())
        self.assertIs(outcome.result.status, InstallationStatus.ERROR)
        self.assertIn("library changed", self.event().message)
        failed = self.event()
        retry = DownloadRequest.retry(failed, self.platform, self.inventory.selection())
        set_library(self.inventory, self.root)
        with self.assertRaisesRegex(ValueError, "library changed"):
            self.start(retry)
        self.assertEqual(self.event(), failed)
        self.assertEqual(self.event().state, "failed")
        self.client.stream_rom.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
