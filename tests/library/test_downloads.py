import errno
import hashlib
import io
import os
import sqlite3
import unittest
import zlib
from contextlib import closing, suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest
from _inventory_fixtures import LibraryFixture, preflight
from _loopback import loopback_server

from rommfolio.library.filesystem import operation_lock, publish
from rommfolio.library.operations import download
from rommfolio.library.recovery import recover_downloads as recover
from rommfolio.library.results import DownloadCancelled, InstallationStatus
from rommfolio.romm.client import RommClient


@pytest.mark.usefixtures("loopback_http")
class DownloadTests(LibraryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.selection = self.inventory.selection()
        self.body = b"ROM contents" * 100000  # Larger than the transfer buffer.
        self.game = {
            "id": 42, "fs_name": "Test #1.rom", "fs_path": "roms/snes",
            "has_simple_single_file": True,
            "files": [{"file_name": "Test #1.rom", "file_path": "roms/snes",
                       "file_size_bytes": len(self.body),
                       "sha1_hash": hashlib.sha1(self.body).hexdigest()}],
        }
        fixture = self
        self.reply = self.body
        self.status = 200

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.request_path = self.path
                fixture.authorization = self.headers.get("Authorization")
                self.send_response(fixture.status)
                # Test missing Content-Length, too: manifest size must still be enforced.
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(fixture.reply)

            def log_message(self, *args):
                pass

        server = self.enterContext(loopback_server(Handler))
        self.client = RommClient(f"https://127.0.0.1:{server.server_port}", "test-key")
        self.addCleanup(self.client.close)
        self.cancel = Event()
        self.final = self.root / "snes" / self.game["fs_name"]

    def run_download(self, progress=lambda *_: None, *, verify_on_disk=False):
        return download(self.inventory, self.client, self.game, self.root, "snes", self.cancel, progress,
                        settings_file=self.config, selection=self.selection, verify_on_disk=verify_on_disk)

    def test_streams_to_part_and_records_verified_install(self):
        updates = []
        def progress(received, total):
            self.assertFalse(self.final.exists())
            self.assertEqual(len(list(self.root.rglob("*.part"))), 1)
            updates.append(received)
        result = self.run_download(progress)
        self.assertEqual(result.status, InstallationStatus.INSTALLED)
        self.assertEqual(result.message, "Download complete.")
        self.assertGreater(len(updates), 1)
        self.assertEqual(self.final.read_bytes(), self.body)
        self.assertIn("Test%20%231.rom", self.request_path)
        self.assertEqual(self.authorization, "Bearer test-key")
        self.assert_no_pending()
        with closing(self.inventory.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM installs").fetchone()[0], "installed")

    def test_cancel_during_read_back_discards_the_staged_rom(self):
        updates = []

        def verify(checked, total):
            updates.append((checked, total))
            if checked:
                self.cancel.set()

        with self.assertRaises(DownloadCancelled):
            download(self.inventory, self.client, self.game, self.root, "snes", self.cancel, lambda *_: None,
                     settings_file=self.config, selection=self.selection, verify_on_disk=True, verification=verify)
        self.assertEqual(updates[0], (0, len(self.body)))
        self.assertTrue(0 < updates[-1][0] < len(self.body))
        self.assertFalse(self.final.exists())
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertFalse(self.inventory.has_pending_work())

    def test_read_back_rejects_flushed_corruption_without_a_server_checksum(self):
        self.game["files"][0].pop("sha1_hash")
        fsync = os.fsync

        def corrupt(fd):
            fsync(fd)
            if Path(os.readlink(f"/proc/self/fd/{fd}")).suffix == ".part":
                os.pwrite(fd, b"!", 0)

        with (
            patch("rommfolio.library.verification.os.fsync", side_effect=corrupt),
            self.assertRaisesRegex(ValueError, "on-disk integrity"),
        ):
            self.run_download(verify_on_disk=True)
        self.assertFalse(self.final.exists())
        self.assertEqual(self.inventory.entries(), [])
        self.assert_no_pending()

    def test_stream_checks_md5_then_crc_without_read_back(self):
        file = self.game["files"][0]
        file.pop("sha1_hash")
        file["crc_hash"] = "00000000"
        file["md5_hash"] = hashlib.md5(self.body).hexdigest()
        with patch("rommfolio.library.verification.inspect_member", side_effect=AssertionError("read-back")):
            self.run_download()
            self.assertEqual(self.inventory.entries()[0].members[0].algorithm, "md5")
            self.game.update(id=43, fs_name="second.rom")
            file.update(file_name="second.rom")
            file.pop("md5_hash")
            with self.assertRaisesRegex(ValueError, "integrity"):
                self.run_download()
            file["crc_hash"] = f"{zlib.crc32(self.body):08x}"
            self.run_download()
            self.assertEqual(self.final.with_name("second.rom").read_bytes(), self.body)

    def test_selected_member_uses_file_id_and_its_own_size(self):
        file = dict(self.game["files"][0], id=708)
        output = io.BytesIO()
        self.client.stream_rom(self.game, output, self.cancel, lambda *_: None, file=file)
        self.assertTrue(self.request_path.endswith("?file_ids=708"))
        self.assertEqual(self.authorization, "Bearer test-key")
        self.assertEqual(output.getvalue(), self.body)

    def test_cancel_and_retry_from_scratch(self):
        with self.assertRaises(DownloadCancelled):
            self.run_download(lambda *_: self.cancel.set())
        self.assertFalse(self.final.exists())
        self.assert_no_pending()
        self.cancel.clear()
        self.run_download()
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_short_oversized_and_bad_hash_never_published(self):
        for body in (self.body[:-1], self.body + b"x", b"x" * len(self.body)):
            with self.subTest(size=len(body)):
                self.reply = body
                with self.assertRaises(ValueError):
                    self.run_download()
                self.assertFalse(self.final.exists())
                self.assert_no_pending()

    def test_http_failure_and_redirect_are_not_followed(self):
        for status in (401, 302):
            self.status = status
            with self.assertRaises(ValueError):
                self.run_download()
            self.assert_no_pending()
            self.assertFalse(self.final.exists())

    def test_destination_appearing_during_transfer_is_not_overwritten(self):
        def progress(*_):
            self.final.write_bytes(b"keep this")
        with self.assertRaises(FileExistsError):
            self.run_download(progress)
        self.assertEqual(self.final.read_bytes(), b"keep this")
        self.assert_no_pending()

    def test_last_instant_collision_is_rejected_by_atomic_publish(self):
        def competing_writer(parent_fd, temporary, name):
            self.final.write_bytes(b"another writer")
            publish(parent_fd, temporary, name)
        with (
            patch("rommfolio.library.downloads.publish", side_effect=competing_writer),
            self.assertRaises(FileExistsError),
        ):
            self.run_download()
        self.assertEqual(self.final.read_bytes(), b"another writer")
        self.assert_no_pending()

    def test_symlink_swap_cannot_redirect_download(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        swapped = False
        def swap(*_):
            nonlocal swapped
            if not swapped:
                self.final.parent.rename(self.root / "original")
                self.final.parent.symlink_to(outside, target_is_directory=True)
                swapped = True
        with self.assertRaises(NotADirectoryError):
            self.run_download(swap)
        self.assertEqual(list(outside.iterdir()), [])
        self.assert_no_pending()

    def test_disk_write_failure_is_retryable(self):
        def fail(game, output, cancel, progress):
            output.write(b"partial")
            raise OSError(errno.ENOSPC, "No space left")
        with patch.object(self.client, "stream_rom", side_effect=fail), self.assertRaises(OSError):
            self.run_download()
        self.assertFalse(self.final.exists())
        self.assert_no_pending()
        self.run_download()

    def test_published_file_survives_database_failure_and_recovers(self):
        with (
            patch.object(self.inventory, "complete_operation", side_effect=sqlite3.OperationalError("disk full")),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.run_download()
        self.assertEqual(self.final.read_bytes(), self.body)
        with operation_lock(self.inventory.lock_file):
            recover(self.inventory, self.root)
        self.assert_no_pending()
        self.assertEqual(preflight(self.inventory, self.game, self.root, "snes").status,
                         InstallationStatus.INSTALLED)

    def test_recovery_preserves_but_does_not_adopt_replaced_download(self):
        with (
            patch.object(self.inventory, "complete_operation", side_effect=sqlite3.OperationalError("disk full")),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.run_download()
        self.assertEqual(self.inventory.statuses([42]), {42: "pending"})
        replacement = b"x" * len(self.body)
        self.final.write_bytes(replacement)
        with operation_lock(self.inventory.lock_file):
            recover(self.inventory, self.root)
            recover(self.inventory, self.root)
        self.assertEqual(self.final.read_bytes(), replacement)
        self.assertEqual(self.inventory.statuses([42]), {})
        self.assert_no_pending()

    def test_crashed_partial_is_cleaned_on_recovery(self):
        operation = preflight(self.inventory, self.game, self.root, "snes").operation
        self.final.parent.mkdir()
        part = self.final.parent / f".rommfolio-{operation}.part"
        part.write_bytes(b"partial")
        with operation_lock(self.inventory.lock_file):
            recover(self.inventory, self.root)
        self.assertFalse(self.final.exists())
        self.assert_no_pending()
        self.run_download()

    def test_mapping_change_preserves_original_install_record(self):
        self.run_download()
        result = preflight(self.inventory, self.game, self.root, "another-folder")
        self.assertIn("different path", result.message)
        self.assertIsNone(result.operation)
        with closing(self.inventory.connect()) as db:
            self.assertEqual(db.execute("SELECT path FROM members").fetchone()[0],
                             "snes/Test #1.rom")
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_without_server_hash_stores_local_fingerprint(self):
        self.game["files"][0]["sha1_hash"] = None
        self.run_download()
        result = preflight(self.inventory, self.game, self.root, "snes")
        self.assertEqual(result.status, InstallationStatus.INSTALLED)
        self.final.write_bytes(b"x" * len(self.body))
        result = preflight(self.inventory, self.game, self.root, "snes")
        self.assertEqual(result.status, InstallationStatus.CONFLICT)
