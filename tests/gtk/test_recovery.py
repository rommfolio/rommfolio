import hashlib
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from _catalogue_fixtures import seed_catalogue
from _inventory_fixtures import ROM_CONTENT, checksummed_game, configure_window_library, preflight

from rommfolio.library.filesystem import operation_lock
from rommfolio.library.results import LibrarySwitchCancelled
from rommfolio.library.verification import file_manifest

from ._fixtures import GtkWindowFixture


class GtkRecoveryTests(GtkWindowFixture, unittest.TestCase):
    def test_move_from_preferences_and_resume_after_interruption(self):
        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.settings_file.parent / "roms"
        target = root.with_name("new")
        target.mkdir()
        rom = root / "snes/game.rom"
        rom.parent.mkdir(parents=True)
        rom.write_bytes(ROM_CONTENT)
        configure_window_library(window, root)
        inventory = window.inventory
        game = checksummed_game()
        with inventory.transaction() as db:
            inventory.record_installation(db, game, file_manifest(game, "snes"), "snes", state="installed")
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [], set()
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(panel.rescan_button.get_sensitive, "available folder")
        with (patch("rommfolio.ui.folders.choose_base_folder",
                    side_effect=lambda parent, old, select, report: select(target)),
              patch("rommfolio.library.relocation._remove_member", side_effect=OSError("unplugged"))):
            window.folder_settings.choose_folder()
            dialog = self.wait_for_dialog()
            self.assertEqual(dialog.get_default_response(), "cancel")
            self.focus_confirmation()
            window.input.move("right")
            if dialog.get_focus().get_label() == dialog.get_response_label("confirm"):
                window.input.move("up")
            self.assertEqual(dialog.get_focus().get_label(), dialog.get_response_label("alternative"))
            window.input.activate()
            self.wait_for(panel.recovery_button.get_visible, "resume move")
        self.assertEqual(window.rom_root, root)
        self.assertTrue(rom.is_file())
        panel.recovery_button.activate()
        self.wait_for(lambda: window.rom_root == target and not panel.recovery_button.get_visible(), "move complete")
        self.assertFalse(rom.exists())
        self.assertEqual((target / "snes/game.rom").read_bytes(), ROM_CONTENT)
        self.assertFalse(inventory.has_pending_work())

    def test_offline_recovery_after_storage_returns_unblocks_read_only_rescan(self):
        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.settings_file.parent / "roms"
        root.mkdir()
        configure_window_library(window, root)
        platform = {"id": 1, "title": "SNES", "fs_slug": "snes", "count": 1}
        game = dict(id=42, name="Game", platform_id=1, fs_name="game.rom", fs_path="roms/snes",
                    has_simple_single_file=True, files=[dict(file_name="game.rom", file_path="roms/snes",
                    file_size_bytes=3, sha1_hash=hashlib.sha1(b"rom").hexdigest())])
        window.client = SimpleNamespace(server="server")
        window.connection_view.unavailable = "Offline"
        window.platforms, window.hidden_platforms = [platform], set()
        seed_catalogue(window.client, [game])
        inventory = window.inventory
        event = inventory.history.start(game, platform, 3)
        preflight(inventory, game, root, "snes", history_id=event)
        inventory.history.finish(event, "failed", "Interrupted")
        rom = root / "snes/game.rom"
        rom.parent.mkdir()
        rom.write_bytes(b"rom")
        saved = rom.stat()
        unavailable = root.rename(root.with_name("disconnected"))
        window.library_folder_changed(root)
        window.downloads_view.show()
        bar = window.status_bar
        self.wait_for(bar.recovery.get_mapped, "pending recovery banner")
        bar.set_message("Checking local files…")
        bar.set_message("")
        bar.notify("Preferences saved.")
        bar.set_connection("Offline")
        bar.set_library_error("Library read failed")
        bar.set_library_error("")
        self.assertTrue(bar.connection.get_visible())
        self.assertTrue(bar.recovery.get_mapped())
        bar.recovery.emit("button-clicked")
        self.assertEqual(window.view, self.View.SETTINGS)
        panel = window.settings_view
        retry = panel.recovery_button
        self.wait_for(lambda: retry.get_visible() and not window.tasks.pending("folder-info"), "retry")
        self.assertFalse(panel.rescan_button.get_sensitive())
        _, mapping = panel.folder_fields[1]
        self.wait_for(mapping.get_sensitive, "folder mappings")
        mapping.set_text("Unapplied")
        retry.grab_focus()

        def recover():
            retry.activate()
            self.wait_for(lambda: not window.tasks.pending("local-recovery")
                          and not window.tasks.pending("folder-info")
                          and not window.tasks.pending("folder-mappings"), "recovery")
            self.assertEqual(mapping.get_text(), "Unapplied")
            self.assertEqual(retry.get_visible(), inventory.has_pending_work())
            self.assertIs(window.get_focus(), retry if retry.get_visible() else panel.folder_button)
            return window.status_bar.get_message()

        self.assertIn(retry.get_title(), recover())
        self.assertTrue(inventory.has_pending_work())
        unavailable.rename(root)
        with operation_lock(inventory.lock_file):
            self.assertIn("Another library operation", recover())
        self.assertTrue(inventory.has_pending_work())
        self.assertTrue(panel.rescan_button.get_sensitive())

        def scan():
            panel.rescan_button.activate()
            self.focus_confirmation()
            window.input.activate()
            self.wait_for(lambda: window.view == self.View.SETTINGS, "rescan")
            return window.status_bar.get_message()

        self.assertIn(retry.get_title(), scan())
        self.assertTrue(inventory.has_pending_work())
        retry.grab_focus()
        with patch.object(panel.dialog, "add_toast") as toast:
            self.assertEqual(recover(), "")
            self.assertEqual(toast.call_args.args[0].get_title(), "Local recovery complete.")
        self.assertFalse(inventory.has_pending_work())
        self.assertIn("1 verified", scan())
        self.assertEqual(rom.read_bytes(), b"rom")
        self.assertEqual(rom.stat().st_ctime_ns, saved.st_ctime_ns)
        warning = window.navigation.problems.button
        rom.unlink()
        self.assertIn("1 missing", scan())
        self.wait_for(warning.get_mapped, "missing download warning")
        rom.write_bytes(b"rom")
        self.assertIn("1 verified", scan())
        self.wait_for(lambda: not warning.get_visible(), "restored download")
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.DOWNLOADS, "return to Downloads")
        self.wait_for_history()
        self.assertFalse(bar.recovery.get_visible())
        self.assertTrue(bar.connection.get_visible())
        entry, = window.downloads_view.entries
        self.assertEqual((entry.id, entry.state), (event, "downloaded"))
        window.navigation.open_destination(self.View.GAMES)
        self.wait_for(lambda: window.platforms_view.counts.get(1) == 1, "updated platform count")

    def test_rescan_asks_once_per_click_return_or_controller_press(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        configure_window_library(window, window.settings_file.parent)
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = []
        window.hidden_platforms = set()
        window.platform_settings.show()
        row = window.settings_view.rescan_button
        self.wait_for(lambda: row.get_sensitive() and row.get_width() > 0, "available rescan")
        with patch.object(window.folder_settings, "_confirm_rescan") as confirm:
            def hover_rescan():
                # The dialog can still be moving into place after its first allocation.
                self.hover(row)
                return row.get_state_flags() & Gtk.StateFlags.PRELIGHT

            self.wait_for(hover_rescan, "rescan hover")
            self.send_input("click")
            self.wait_for(lambda: confirm.called, "mouse rescan")
            confirm.assert_called_once()
            row.grab_focus()
            self.send_input("Return")
            self.wait_for(lambda: confirm.call_count >= 2, "keyboard rescan")
            self.assertEqual(confirm.call_count, 2)
            window.input.activate()
            self.assertEqual(confirm.call_count, 3)
        window.settings_view.dialog.close()
        self.wait_for(lambda: window.view != self.View.SETTINGS and not window.tasks.pending("library-problems"),
                      "inventory refresh after closing Preferences")

    def test_rescan_posts_worker_progress_and_back_cancels(self):
        window = self.window
        window.set_default_size(420, 480)
        root = window.settings_file.parent / "roms"
        root.mkdir()
        configure_window_library(window, root)
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = []
        window.hidden_platforms = set()
        window.platform_settings.show()
        self.wait_for(lambda: not window.tasks.pending("settings"), "settings preferences")

        def scan(*args, selection, cancel, progress):
            progress("Verifying game.rom: 50%", 0.5)
            if not cancel.wait(5):
                raise AssertionError("Back did not cancel the worker")
            raise LibrarySwitchCancelled()

        with patch("rommfolio.ui.folders.rescan_library", side_effect=scan):
            self.wait_for(window.settings_view.rescan_button.get_sensitive, "available folder")
            window.settings_view.rescan_button.activate()
            self.focus_confirmation()
            window.input.activate()
            self.wait_for(lambda: "50%" in window.status_bar.get_message(), "scan progress")
            self.assertEqual(window.status_bar.fraction.get_fraction(), 0.5)
            button = window.status_bar.cancel_scan

            def fits():
                ok, bounds = button.compute_bounds(window)
                return (button.get_mapped() and button.get_height() > 0 and ok
                        and 0 <= bounds.get_x() <= 420 - bounds.get_width()
                        and 0 <= bounds.get_y() <= 480 - bounds.get_height())

            self.wait_for(fits, "visible scan cancellation at 420×480")
            self.assertTrue(button.is_sensitive())
            self.assertIs(window.get_focus(), button)
            window.navigation.back(from_controller=True)
            self.wait_for(lambda: window.view == self.View.SETTINGS, "scan cancellation")
            self.wait_for(window.settings_view.rescan_button.get_mapped, "return to Preferences")
            self.assertFalse(window.status_bar.busy.get_visible())
            self.wait_for(lambda: not window.tasks.pending("library-problems"), "post-scan problem query")
        self.assertEqual(window.status_bar.get_message(), "ROM library scan canceled.")

    def test_quitting_during_scan_waits_for_confirmation_and_worker(self):
        window = self.window
        configure_window_library(window, window.settings_file.parent)
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = []
        window.hidden_platforms = set()
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(lambda: panel.rescan_button.get_sensitive() and panel.rescan_button.get_width(), "rescan")
        started, canceled, release = Event(), Event(), Event()
        self.addCleanup(release.set)

        def scan(*args, selection, cancel, progress):
            started.set()
            if cancel.wait(5):
                canceled.set()
            release.wait(5)
            raise LibrarySwitchCancelled()

        with patch("rommfolio.ui.folders.rescan_library", side_effect=scan):
            panel.rescan_button.activate()
            self.focus_confirmation()
            window.input.activate()
            self.wait_for(started.is_set, "scan started")
            window.close()
            dialog = self.wait_for_dialog()
            self.assertIn("scan", dialog.get_body())
            window.navigation.back(from_controller=True)
            self.assertIs(window.dialogs.active, panel.dialog)
            self.assertFalse(canceled.is_set())
            window.lookup_action("quit").activate(None)
            self.focus_confirmation()
            window.input.activate()
            self.wait_for(canceled.is_set, "worker cancellation")
            self.assertTrue(window.get_visible())
            release.set()
            self.wait_for(lambda: not window.get_visible(), "quit after scan")
