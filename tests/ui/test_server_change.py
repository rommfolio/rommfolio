import hashlib
import os
import sqlite3
import stat
import unittest
from unittest.mock import Mock, patch

from _inventory_fixtures import (
    configure_window_library,
    history_entries,
    preflight,
    stage_with_save,
)

from rommfolio.config import (
    read_config,
    save_connection,
    save_history_retention,
    save_platform_preferences,
)
from rommfolio.library.destinations import LibrarySelection, read_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.operations import change_server, refresh
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.catalogue import catalogue_path
from rommfolio.romm.client import RommClient, RommHttpError

from ._fakes import ConnectionFixture


class ServerChangeTests(ConnectionFixture, unittest.TestCase):
    def configured_connection(self):
        window = self.connection_window("new-token")
        window.library_grid.set_rows = Mock()
        window.dialogs.confirm = Mock(side_effect=lambda title, body, accept, **kwargs: accept())
        base = window.config_file.parent
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(base / "cache")))
        root = base / "library"
        rom = root / "snes/game.rom"
        rom.parent.mkdir(parents=True)
        configure_window_library(window, root, {"snes": "Custom"})
        save_connection(window.config_file, "https://old.example", "old-token")
        save_platform_preferences(window.config_file, {8}, {8})
        save_history_retention(window.config_file, 30)
        platform = {"id": 8, "fs_slug": "snes"}
        game = dict(id=7, platform_id=8, name="Original", fs_name=rom.name, fs_path="roms/snes",
                    has_simple_single_file=True, files=[dict(file_name=rom.name, file_path="roms/snes",
                                                             file_size_bytes=3, sha1_hash=hashlib.sha1(b"ROM").hexdigest())])
        event = window.inventory.history.start(game, platform, 3)
        preflight(window.inventory, game, root, "snes", history_id=event)
        rom.write_bytes(b"ROM")  # Interrupted after publication.
        client = RommClient("https://romm.example", "new-token")
        client.platforms = Mock(return_value=[platform])
        client.api = Mock(side_effect={"roms/7": dict(game, name="Fresh")}.__getitem__)
        client.games = Mock(return_value={"items": [game], "total": 1})
        self.enterContext(patch.object(self.ui.connection, "RommClient", return_value=client))
        return window, client, rom

    def snapshot(self, window):
        inventory = window.inventory
        return (inventory.selection(), inventory.entries(), inventory.pending_single_files(),
                history_entries(inventory), read_config(window.config_file), read_overrides(window.settings_file))

    def test_first_connection_does_not_adopt_an_unbound_cache(self):
        window = self.connection_window("new-token")
        window.navigation.last_library = 8
        catalogue = catalogue_path()
        catalogue.parent.mkdir(parents=True)
        catalogue.write_bytes(b"old")
        cover = cover_path(artwork_root(), 7)
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"old")
        with patch.object(RommClient, "platforms", return_value=[]):
            window.connection_view.connect()
        self.assertFalse(catalogue.exists())
        self.assertFalse(cover.exists())
        self.assertIsNone(window.navigation.last_library)
        self.assertEqual(read_config(window.config_file)["connection"]["token"], "new-token")

    def test_server_change_reports_automatic_recovery(self):
        window, _, _ = self.configured_connection()
        save = stage_with_save(window.inventory)
        window.connection_view.connect()
        self.assertTrue(window.connection_view.token_saved)
        self.assertIn(save.parent.name, window.status_bar.set_message.call_args.args[0])
        self.assertEqual(save.read_bytes(), b"save")

    def test_url_reset_recovers_first_and_imports_again_with_default_mappings(self):
        window, client, rom = self.configured_connection()
        save = rom.with_suffix(".sav")
        save.write_bytes(b"save")
        old = RommClient("https://old.example", "old-token")
        window.navigation.last_library = 8
        catalogue = catalogue_path()
        catalogue.parent.mkdir(parents=True)
        catalogue.write_bytes(b"old")
        cover = cover_path(artwork_root(), 1)
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"old")
        unrelated = cover.with_name("other.rom")
        unrelated.write_bytes(b"keep")
        before = window.inventory.selection()

        def listing(*args, **kwargs):
            self.assertFalse(window.inventory.has_pending_work())
            self.assertEqual(history_entries(window.inventory)[0].state, "downloaded")
            return client.games.return_value

        client.games.side_effect = listing
        with patch("rommfolio.library.discovery.discovery_listing", side_effect=AssertionError("stale listing")):
            window.connection_view.connect()

        self.assertEqual(window.inventory.selection(), LibrarySelection(before.root, before.generation + 1))
        entry, = window.inventory.entries()
        self.assertEqual((entry.rom_id, entry.title, entry.state), (7, "Fresh", "installed"))
        self.assertEqual(history_entries(window.inventory), [])
        self.assertEqual(read_overrides(window.settings_file), {})
        self.assertEqual(read_config(window.config_file), {
            "connection": {"url": "https://romm.example", "token": "new-token"}, "history_retention_days": 30})
        self.assertFalse(any(path.exists() for path in (catalogue, cover)))
        self.assertIsNone(window.navigation.last_library)
        self.assertIsNot(old.cache_epoch, client.cache_epoch)
        self.assertEqual((rom.read_bytes(), save.read_bytes(), unrelated.read_bytes()), (b"ROM", b"save", b"keep"))
        self.assertIsNone(window.detail_view.current)

    def test_url_reset_stops_on_rejection_or_unreadable_publication_then_retries_offline(self):
        window, client, rom = self.configured_connection()
        inventory = window.inventory

        before = self.snapshot(window)
        client.platforms.side_effect = RommHttpError(401, "Unauthorized")
        with self.assertRaisesRegex(ValueError, "Credentials rejected"):
            window.connection_view.connect()
        window.dialogs.confirm.assert_not_called()
        self.assertEqual(self.snapshot(window), before)
        client.platforms.side_effect = None
        with (
            patch("rommfolio.library.preflight.inspect_member", side_effect=PermissionError("denied")),
            self.assertRaisesRegex(ValueError, "unfinished work"),
        ):
            window.connection_view.connect()
        self.assertEqual(self.snapshot(window), before)
        client.games.assert_not_called()
        self.assertEqual(rom.read_bytes(), b"ROM")
        self.assertIsNone(refresh(inventory, window.settings_file))
        self.assertEqual(inventory.statuses([7]), {7: "installed"})
        self.assertFalse(inventory.has_pending_work())

    def test_failed_fresh_scan_preserves_connection_inventory_history_and_preferences(self):
        window, client, rom = self.configured_connection()
        inventory = window.inventory
        refresh(inventory, window.settings_file)
        before = self.snapshot(window)
        client.games.side_effect = OSError("offline")
        with self.assertRaisesRegex(OSError, "offline"):
            window.connection_view.connect()
        self.assertEqual(self.snapshot(window), before)
        self.assertEqual(rom.read_bytes(), b"ROM")
        window.platforms_loaded.assert_not_called()

    def test_url_reset_rolls_back_settings_and_history_on_publication_failure(self):
        window, _, rom = self.configured_connection()
        inventory = window.inventory
        refresh(inventory, window.settings_file)
        before = self.snapshot(window)
        with inventory.transaction() as db:
            db.execute("""CREATE TRIGGER reject_reset BEFORE DELETE ON installs
                          BEGIN SELECT RAISE(ABORT, 'reset failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "reset failed"):
            window.connection_view.connect()
        self.assertEqual(self.snapshot(window), before)
        self.assertEqual(rom.read_bytes(), b"ROM")
        window.platforms_loaded.assert_not_called()

    def test_disconnect_sync_failure_stops_before_mapping_or_inventory_replacement(self):
        window, client, rom = self.configured_connection()
        inventory = window.inventory
        refresh(inventory, window.settings_file)
        before = self.snapshot(window)
        sync = os.fsync

        for fail_at in ("file", "directory"):
            calls = []

            def fail_sync(fd, calls=calls, fail_at=fail_at):
                info = os.fstat(fd)
                if stat.S_ISDIR(info.st_mode):
                    self.assertTrue(os.path.samestat(info, window.config_file.parent.stat()))
                    self.assertNotIn("connection", read_config(window.config_file))
                    calls.append("directory")
                else:
                    self.assertEqual(read_config(window.config_file), before[4])
                    self.assertGreater(info.st_size, 0)
                    calls.append("file")
                if calls[-1] == fail_at:
                    raise OSError("sync failed")
                sync(fd)

            with self.subTest(fail_at=fail_at), patch("os.fsync", side_effect=fail_sync), \
                    patch.object(inventory, "replace_library") as publish:
                with self.assertRaisesRegex(OSError, "sync failed"):
                    change_server(inventory, window.settings_file, window.config_file,
                                  client.server, client, client.platforms())
                publish.assert_not_called()
                self.assertEqual(calls, ["file"] if fail_at == "file" else ["file", "directory"])
                after = self.snapshot(window)
                self.assertEqual(after[:4], before[:4])
                self.assertEqual(after[5], before[5])
                self.assertEqual(rom.read_bytes(), b"ROM")

    def test_failed_final_connection_save_leaves_new_inventory_disconnected_on_restart(self):
        window, client, rom = self.configured_connection()
        with (
            patch("rommfolio.library.operations.save_connection", side_effect=OSError("save failed")),
            self.assertRaisesRegex(OSError, "save failed"),
        ):
            change_server(window.inventory, window.settings_file, window.config_file,
                          client.server, client, client.platforms())
        reopened = Inventory(window.inventory.file)
        entry, = reopened.entries()
        self.assertEqual(entry.title, "Fresh")
        self.assertEqual(read_config(window.config_file), {"history_retention_days": 30})
        window.inventory = reopened
        with patch.object(self.ui.startup, "RommClient") as restore:
            self.ui.startup.restore_session(window)
            restore.assert_not_called()
        self.assertIsNone(window.client)
        self.assertEqual(rom.read_bytes(), b"ROM")

    def test_new_token_on_equivalent_url_syncs_without_reset(self):
        window, client, rom = self.configured_connection()
        save_connection(window.config_file, "https://ROMM.example:443/", "old-token")
        inventory = window.inventory
        refresh(inventory, window.settings_file)
        before = inventory.selection(), inventory.entries(), history_entries(inventory)
        previous = window.client = RommClient("https://romm.example", "old-token")
        with patch.object(previous, "close", wraps=previous.close) as close:
            window.connection_view.connect()
        close.assert_called_once()
        self.assertIs(window.client, client)
        window.dialogs.confirm.assert_not_called()
        client.api.assert_not_called()
        client.games.assert_not_called()
        window.connection_view.start_sync.assert_called_once_with()
        self.assertEqual(before, (inventory.selection(), inventory.entries(), history_entries(inventory)))
        self.assertEqual(read_overrides(window.settings_file), {"snes": "Custom"})
        config = read_config(window.config_file)
        self.assertEqual(config["hidden_platforms"], [8])
        self.assertEqual(config["connection"]["token"], "new-token")
        self.assertEqual(rom.read_bytes(), b"ROM")

    def test_cancel_server_scan_before_publication_keeps_old_records(self):
        from threading import Event

        from rommfolio.library.results import LibrarySwitchCancelled

        window, client, rom = self.configured_connection()
        refresh(window.inventory, window.settings_file)
        before = self.snapshot(window)
        cancel = Event()
        with (
            patch("rommfolio.library.operations._scan_library", side_effect=lambda *a, **kw: cancel.set()),
            self.assertRaises(LibrarySwitchCancelled),
        ):
            change_server(window.inventory, window.settings_file, window.config_file,
                          "https://romm.example", client, client.platforms(), cancel=cancel)
        self.assertEqual(self.snapshot(window), before)
        self.assertEqual(rom.read_bytes(), b"ROM")
