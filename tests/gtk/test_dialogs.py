"""Exercise modal dialogs with GTK input and focus."""
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import history_entries

from ._fixtures import GtkWindowFixture, label_texts


class GtkDialogTests(GtkWindowFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.window.show_rows("", [])

    def show_problems(self, *, title="B", filename="one"):
        from _inventory_fixtures import set_library

        window = self.window
        problems = window.navigation.problems
        self.wait_for(lambda: not window.tasks.pending("startup-recovery")
                      and not window.tasks.pending("library-problems"), "initial problem query")
        self.assertFalse(problems.button.get_visible())
        root = window.settings_file.parent
        set_library(window.inventory, root)
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(id,rom_id,state,title,platform_id) VALUES (?,?,?,?,1)",
                           [(1, 10, "missing", "A"), (2, 20, "incomplete", title), (3, 30, "modified", "C")])
            db.executemany("INSERT INTO members VALUES (2,?,?,10,'sha1','')",
                           [(f"snes/{filename}", f"snes/{filename}"), ("snes/two", "snes/two")])
        window.library_folder_changed(root)
        self.wait_for(problems.button.get_mapped, "library warning")
        return problems

    def test_grouped_games_and_downloads_stay_navigable_with_problems_at_420px(self):
        from rommfolio.romm.browsing import GROUPED_TITLE
        from rommfolio.ui.gtk import Gdk, Gtk

        window = self.window
        problems = self.show_problems()
        games = [{"id": i, "name": f"Adventure {i}"} for i in range(1, 8)]
        self.seed_games(games)
        history = window.inventory.history
        event = history.start(games[0], window.platforms[0], 1024)
        history.finish(event, "downloaded", "")
        screen = window.games_view
        screen.reset()
        controls = screen.sort_controls
        controls.set_preferences(GROUPED_TITLE, False)
        screen.load()
        group = controls.order.widget
        self.wait_for(lambda: group.get_width() > 0 and len(window.library_grid.rows) == len(games),
                      "grouped toolbar")
        group.grab_focus()
        initial = window.get_focus()
        window.input.key_pressed(None, Gdk.KEY_Right, 0, Gdk.ModifierType(0))
        focus = window.get_focus()
        self.assertIsNot(focus, initial)
        window.set_default_size(420, 600)
        self.wait_for(lambda: window.get_width() == 420 and controls.toolbar.get_current_breakpoint()
                      and controls.menu_button.get_width() > 0 and window.navigation.sidebar_button.get_width() > 0,
                      "compact grouped games")
        self.assertIs(window.get_focus(), focus)
        self.assertFalse(controls.order.value)

        def click(button):
            self.hover(button)
            self.wait_for(lambda: button.get_state_flags() & Gtk.StateFlags.PRELIGHT, "pointer over button")
            self.send_input("click")

        click(window.navigation.sidebar_button)
        self.wait_for(window.navigation.pinned.get_mapped, "collapsed sidebar")
        click(window.navigation.rows[self.View.DOWNLOADS])
        downloads = window.downloads_view
        self.wait_for(lambda: downloads.entries and downloads.list.get_width() > 0, "populated Downloads")
        self.assertEqual(window.get_width(), 420)
        row = downloads.list.get_selected_row()
        row.grab_focus()
        window.input.move("up")
        window.input.move("right")
        self.assertIs(window.get_focus(), row)
        for width in (1200, 420):
            window.set_default_size(width, 600)
            self.wait_for(lambda width=width: window.get_width() == width
                          and problems.button.get_mapped() and window.get_focus() is row
                          and row.platform.get_mapped() == (width > 420),
                          "history reflow with warning")
        click(problems.button)
        self.wait_for(lambda: window.dialogs.active is not None, "problem dialog")
        window.navigation.back(from_controller=True)
        self.assertIs(window.get_focus(), problems.button)

    def test_problem_button_stays_reachable_across_breakpoints(self):
        from rommfolio.ui.gtk import Adw, Gtk

        window = self.window
        nav = window.navigation
        window.games_view.listing.set_scope(None, installed_scope=False)
        window.show_rows("", [])
        nav.menu.get_ancestor(Adw.HeaderBar).set_decoration_layout(":minimize,maximize,close")
        window.set_default_size(420, 600)
        self.wait_for(lambda: window.get_width() == 420, "narrow header")
        problems = self.show_problems()
        button = problems.button
        content = button.get_child()
        self.assertEqual(button.get_tooltip_text(), "Library Problems")
        self.assertTrue(Gtk.test_accessible_has_property(button, Gtk.AccessibleProperty.LABEL))

        def check_reachable(*buttons):
            for control in buttons:
                bounds = control.compute_bounds(window)[1]
                target = window.pick(bounds.get_x() + bounds.get_width() / 2,
                                     bounds.get_y() + bounds.get_height() / 2, Gtk.PickFlags.DEFAULT)
                self.assertTrue(target == control or target.is_ancestor(control))

        button.grab_focus()
        for width in (420, 800, 420):
            window.set_default_size(width, 600)
            label = "" if width == 420 else "Library Problems"
            self.wait_for(lambda width=width, label=label: window.get_width() == width
                          and content.get_label() == label
                          and content.get_width() == content.measure(Gtk.Orientation.HORIZONTAL, -1).natural,
                          "problem button layout")
            self.assertIs(window.get_focus(), button)
            check_reachable(button, nav.menu)

        problems.update([], problems.selection)
        self.assertIs(window.get_focus(), nav.sidebar_button)
        check_reachable(nav.sidebar_button)

    def test_wrapped_download_actions_follow_live_state_at_420px(self):
        window = self.window
        window.set_default_size(420, 480)
        self.wait_for(lambda: window.get_width() == 420, "narrow window")
        event = SimpleNamespace(state="active", message="", rom_id=1, id=1)
        with patch.object(window.downloads_view, "can_cancel", return_value=True):
            refresh = window.dialogs.download_actions("Game", lambda: event, lambda: "50%", Mock())
            dialog = self.wait_for_dialog()
            actions = dialog.get_child().get_last_child()
            details, retry, dismiss, cancel, close = actions
            self.assertIs(dialog.get_default_widget(), close)
            self.wait_for(lambda: dialog.get_focus() is close, "initial Close focus")

            def wrapped():
                return (close.get_width() > 0 and actions.get_width() <= 420
                        and close.compute_bounds(actions)[1].get_y() > details.compute_bounds(actions)[1].get_y())

            self.wait_for(wrapped, "wrapped active actions")
            window.input.move("up")
            self.assertIs(dialog.get_focus(), cancel)
            event.state = "failed"
            event.message = "Long error message " * 100
            refresh()
            self.assertIs(dialog.get_focus(), close)
            self.wait_for(lambda: wrapped() and dismiss.get_width() > 0, "wrapped failure actions")
            window.input.move("up")
            self.assertIs(dialog.get_focus(), dismiss)
            window.input.move("left")
            self.assertIs(dialog.get_focus(), retry)
            window.navigation.back(from_controller=True)
            self.assertIsNone(window.dialogs.active)

    def test_wrapped_problem_actions_return_to_selection_when_remove_disappears(self):
        window = self.window
        window.set_default_size(420, 600)
        problems = self.show_problems()
        problems.button.emit("clicked")
        dialog = self.wait_for_dialog()
        window.input.move("down")
        self.wait_for(lambda: problems.remove.compute_bounds(problems.actions)[1].get_y() > 0,
                      "wrapped removal")
        window.input.activate()
        self.assertIs(dialog.get_focus(), problems.recheck)
        window.input.move("down")
        self.assertIs(dialog.get_focus(), problems.remove)
        row = problems.rows.get_row_at_index(2)
        problems.rows.select_row(row)
        self.assertIs(dialog.get_focus(), row)
        window.navigation.back(from_controller=True)
        self.assertIs(window.get_focus(), problems.button)

    def test_problem_navigation_and_dismissal(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        filename = "a" * 200 + "&<1>.rom"
        problems = self.show_problems(title="B & <b>Game</b>", filename=filename)
        tab = window.navigation.rows[self.View.GAMES]
        tab.grab_focus()
        window.input.move("up")
        self.assertEqual(window.get_focus(), problems.button)
        window.input.activate()
        self.wait_for(problems.dialog.get_mapped, "problem list")
        window.input.move("down")
        selected = problems.rows.get_selected_row()
        self.assertEqual(selected.entry.install_id, 2)
        self.assertEqual(problems.dialog.get_focus(), selected)
        labels = list(label_texts(selected))
        self.assertIn("B & <b>Game</b> — Incomplete", labels)
        self.assertIn("\n".join(str(window.rom_root / "snes" / path) for path in (filename, "two")), labels)
        self.assertGreater(selected.measure(Gtk.Orientation.VERTICAL, 400).minimum,
                           selected.measure(Gtk.Orientation.VERTICAL, 800).minimum)
        self.assertTrue(problems.remove.get_visible())
        self.assertFalse(problems.redownload.get_visible())
        window.navigation.back(from_controller=True)
        self.assertEqual(window.get_focus(), problems.button)
        problems.button.emit("clicked")
        self.wait_for(lambda: problems.dialog is not None and problems.dialog.get_mapped(), "reopened problem list")
        self.wait_for_dialog()
        row = problems.rows.get_row_at_index(1)
        self.wait_for(lambda: row.get_width() > 0, "problem row layout")
        self.hover(row)
        self.wait_for(lambda: row.get_state_flags() & Gtk.StateFlags.PRELIGHT, "pointer over problem")
        self.send_input("click")
        self.wait_for(lambda: problems.rows.get_selected_row() == row, "single-click selection")
        self.assertEqual(problems.dialog.get_focus(), row)
        self.send_input("Return")
        self.wait_for(lambda: problems.dialog.get_focus().is_ancestor(problems.actions), "problem action focus")
        self.send_input("Escape")
        self.wait_for(lambda: window.dialogs.active is None, "dismiss problem list")
        self.assertEqual(window.get_focus(), problems.button)

    def test_problem_refresh_preserves_selection_on_changes_and_errors_until_last_row_clears(self):
        window = self.window
        problems = self.show_problems()
        tab = window.navigation.rows[self.View.GAMES]
        problems.button.emit("clicked")
        self.wait_for(problems.dialog.get_mapped, "problem list")
        window.input.move("down")
        with window.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='installed' WHERE id=1")
        window.folder_settings.refresh_after_recovery()
        self.wait_for(lambda: not window.tasks.pending("library-problems"), "updated problems")
        self.assertEqual(problems.rows.get_selected_row().get_index(), 0)
        self.assertEqual(problems.dialog.get_focus().entry.install_id, 2)
        with patch.object(window.inventory, "library_problems", side_effect=OSError("unreadable")):
            problems.refresh()
            self.wait_for(lambda: not window.tasks.pending("library-problems"), "read failure")
        self.assertTrue(window.status_bar.library_error.get_visible())
        self.assertIn("unreadable", problems.notice.get_text())
        self.assertEqual(problems.rows.get_selected_row().entry.install_id, 2)
        with window.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='installed'")
        window.status_bar.library_error.emit("button-clicked")
        self.wait_for(lambda: window.dialogs.active is None, "last problem resolved")
        self.assertFalse(problems.button.get_visible())
        self.assertFalse(window.status_bar.library_error.get_visible())
        self.assertEqual(window.get_focus(), tab)

    def test_late_problem_results_do_not_replace_newer_rows_or_leak_across_folders(self):
        from queue import Queue
        from threading import get_ident

        from _inventory_fixtures import set_library

        window = self.window
        problems = self.show_problems()
        callbacks = Queue()
        threads = []
        previous = problems.entries

        def read():
            threads.append(get_ident())
            return previous

        with patch.object(window.tasks, "_dispatch", callbacks.put):
            with patch.object(window.inventory, "library_problems", side_effect=read):
                problems.refresh()
                late = callbacks.get(timeout=2)
            self.assertEqual(len(threads), 1)
            self.assertNotEqual(threads[0], get_ident())
            with window.inventory.transaction() as db:
                db.execute("UPDATE installs SET state='installed' WHERE id=1")
            problems.refresh()
            callbacks.get(timeout=2)()
            late()
            self.assertEqual([entry.install_id for entry in problems.entries], [2, 3])
            problems.button.emit("clicked")
            # Opening the selected row also schedules a folder availability check.
            while window.tasks.pending("problem-folder"):
                callbacks.get(timeout=2)()
            problems.refresh()
            late = callbacks.get(timeout=2)
            set_library(window.inventory, None)
            window.library_folder_changed(None)
            self.assertFalse(problems.button.get_visible())
            self.assertIsNone(window.dialogs.active)
            late()
            callbacks.get(timeout=2)()
            self.assertFalse(problems.entries)

    def open_problem(self, state):
        from _inventory_fixtures import configure_window_library

        from rommfolio.library.verification import Member

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        window.platforms = [{"id": 1, "title": "SNES", "fs_slug": "snes"}]
        window.client = SimpleNamespace(server="server", api=Mock())
        window.connection_view.unavailable = "Offline"
        root = window.settings_file.parent / "roms"
        folder = root / "snes"
        if state == "incomplete":
            folder /= "Game"
        folder.mkdir(parents=True)
        configure_window_library(window, root)
        names = ["game.rom"] if state != "incomplete" else ["game.rom", "second.rom"]
        members = [Member(str((folder / name).relative_to(root)), 3, "sha1", hashlib.sha1(b"rom").hexdigest())
                   for name in names]
        with window.inventory.transaction() as db:
            window.inventory.record_installation(db, {"id": 42, "platform_id": 1, "name": "Game"},
                                                 members, "snes", state=state)
        window.library_folder_changed(root)
        problems = window.navigation.problems
        self.wait_for(problems.button.get_mapped, "warning")
        problems.button.emit("clicked")
        self.wait_for_dialog()
        self.wait_for(problems.folder.get_sensitive, "recorded folder")
        return problems, folder / "game.rom"

    def test_folder_launch_failure_and_missing_directory(self):
        from rommfolio.ui.gtk import Gtk

        problems, rom = self.open_problem("modified")

        def launch_finished():
            # Both failures refresh the inventory after clearing the busy flag.
            return not problems.busy and not any(self.window.tasks.pending(key) for key in (
                "library-problems", "platform-counts", "problem-folder"))

        with patch.object(Gtk.FileLauncher, "new") as new:
            launcher = new.return_value
            problems.folder.emit("clicked")
            self.wait_for(lambda: launcher.launch.called, "folder launch")
            launcher.launch_finish.side_effect = self.GLib.Error.new_literal(
                Gtk.DialogError.quark(), "No handler", Gtk.DialogError.FAILED)
            launcher.launch.call_args.args[-1](launcher, None)
            self.wait_for(launch_finished, "inventory refresh after failed launch")
            self.assertIn("No handler", problems.notice.get_text())

            rom.parent.rmdir()
            problems.folder.emit("clicked")
            self.wait_for(launch_finished, "inventory refresh after missing folder")
            new.assert_called_once()
            self.assertIn("Opening folder", problems.notice.get_text())

    def test_offline_controller_open_folder_and_recheck_restored_file(self):
        problems, rom = self.open_problem("modified")
        window = self.window
        self.assertFalse(problems.remove.get_visible())
        self.assertFalse(problems.redownload.get_visible())
        window.input.activate()
        self.assertEqual(problems.dialog.get_focus(), problems.folder)
        from rommfolio.library.filesystem import operation_lock
        from rommfolio.ui.gtk import Gtk

        with patch.object(Gtk.FileLauncher, "new") as new:
            launcher = new.return_value
            window.input.activate()
            self.wait_for(lambda: launcher.launch.called, "open folder")
            self.assertEqual(new.call_args.args[0].get_path(), str(rom.parent))
            parent, _, done = launcher.launch.call_args.args
            self.assertIs(parent, window)
            with self.assertRaisesRegex(ValueError, "in progress"), operation_lock(window.inventory.lock_file):
                pass
            launcher.launch_finish.side_effect = self.GLib.Error.new_literal(
                Gtk.DialogError.quark(), "Dismissed", Gtk.DialogError.DISMISSED)
            done(launcher, None)
            self.wait_for(lambda: not problems.busy, "cancel folder launch")
            self.assertNotIn("Dismissed", problems.notice.get_text())
        rom.write_bytes(b"rom")
        window.input.move("right")
        window.input.move("right")
        self.assertEqual(problems.dialog.get_focus(), problems.recheck)
        window.input.activate()
        self.wait_for(lambda: window.dialogs.active is None, "verified restoration")
        self.assertEqual(window.inventory.statuses([42]), {42: "installed"})
        self.assertEqual(window.get_focus(), window.navigation.rows[self.View.GAMES])
        window.client.api.assert_not_called()

    def test_incomplete_removal_defaults_to_cancel_and_preserves_changed_file_and_save(self):
        problems, rom = self.open_problem("incomplete")
        window = self.window
        rom.write_bytes(b"rom")

        def preview():
            problems.remove.emit("clicked")
            self.wait_for(lambda: problems.dialog.get_default_widget() is not None, "removal preview")
            no = problems.dialog.get_default_widget()
            self.assertEqual(no.get_child().get_text(), "Cancel")
            self.assertEqual(problems.dialog.get_focus(), no)
            text = problems.confirmation.preview.get_text()
            self.assertIn(str(rom), text)
            self.assertIn(str(rom.with_name("second.rom")), text)
            self.assertIn("empty", problems.confirmation.folders.get_text().lower())

        preview()
        window.input.activate()
        self.assertEqual(rom.read_bytes(), b"rom")
        self.assertFalse(window.inventory.has_pending_work())
        preview()
        rom.write_bytes(b"new")
        save = rom.with_suffix(".sav")
        save.write_bytes(b"save")
        window.input.move("right")
        window.input.activate()
        self.wait_for(lambda: problems.selected().state == "modified", "partial removal")
        self.assertEqual(rom.read_bytes(), b"new")
        self.assertEqual(save.read_bytes(), b"save")
        self.assertIn("Removal incomplete", window.status_bar.get_message())
        self.assertFalse(problems.remove.get_visible())
        window.client.api.assert_not_called()

    def test_missing_redownload_checks_availability_and_uses_live_manifest_without_history(self):
        problems, rom = self.open_problem("missing")
        window = self.window
        self.assertTrue(problems.redownload.get_visible())
        self.assertFalse(problems.redownload.get_sensitive())
        window.connection_view.unavailable = ""
        platform, = window.platforms
        window.platforms = []
        problems.update_actions()
        self.assertFalse(problems.redownload.get_sensitive())
        window.platforms = [platform]
        window.download_manager.active = Mock()
        problems.update_actions()
        self.assertFalse(problems.redownload.get_sensitive())
        window.download_manager.active = None
        problems.update_actions()
        self.assertTrue(problems.redownload.get_sensitive())
        self.assertEqual(history_entries(window.inventory), [])
        window.client.api.return_value = {
            "id": 42, "platform_id": 1, "fs_name": "game.rom", "fs_path": "roms/snes",
            "has_simple_single_file": True,
            "files": [{"file_name": "game.rom", "file_path": "roms/snes", "file_size_bytes": 3,
                       "sha1_hash": hashlib.sha1(b"new").hexdigest()}]}
        window.client.stream_rom = Mock(side_effect=lambda game, output, *_: output.write(b"new"))
        problems.redownload.emit("clicked")
        self.wait_for(lambda: window.download_manager.active is None and not problems.button.get_visible(),
                      "redownload")
        window.client.api.assert_called_once_with("roms/42")
        self.assertEqual(rom.read_bytes(), b"new")
        self.assertEqual(window.inventory.statuses([42]), {42: "installed"})
        self.assertEqual(window.view, self.View.GAMES)

    def test_problem_recheck_refreshes_filtered_game_list_without_losing_scope(self):
        from _catalogue_fixtures import seed_catalogue

        problems, rom = self.open_problem("missing")
        window = self.window
        window.navigation.back()
        seed_catalogue(window.client, [{"id": 42, "name": "Game"}, {"id": 43, "name": "Other"}])
        screen = window.games_view
        screen.reset()
        screen.listing.shared_filters = {"installed_only": "yes"}
        screen.open_platform(None)
        self.wait_for(lambda: window.view == self.View.GAMES and not window.tasks.replacing, "filtered games")
        self.assertFalse(window.library_grid.rows)
        rom.write_bytes(b"rom")
        problems.button.emit("clicked")
        problems.recheck.emit("clicked")
        self.wait_for(lambda: len(window.library_grid.rows) == 1 and not problems.button.get_visible(),
                      "restored game in installed filter")
        self.assertEqual(window.view, self.View.GAMES)
        self.assertTrue(screen.filters.installation.value)
        self.assertEqual(window.library_grid.rows[0]["installation_state"], "installed")
        self.assertEqual(window.get_focus(), window.navigation.rows[self.View.GAMES])
        window.client.api.assert_not_called()

    def test_incomplete_removal_keeps_game_folder_when_save_appears_after_preview(self):
        problems, rom = self.open_problem("incomplete")
        window = self.window
        rom.write_bytes(b"rom")
        problems.remove.emit("clicked")
        self.wait_for(lambda: problems.dialog.get_default_widget() is not None, "removal preview")
        save = rom.with_suffix(".sav")
        save.write_bytes(b"save")
        window.input.move("right")
        window.input.activate()
        self.wait_for(lambda: window.dialogs.active is None, "last problem removed")
        self.assertEqual(list(rom.parent.iterdir()), [save])
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(window.inventory.entries(42), [])
        self.assertFalse(window.inventory.has_pending_work())
        self.assertFalse(problems.button.get_visible())
        self.assertEqual(window.get_focus(), window.navigation.rows[self.View.GAMES])
        window.client.api.assert_not_called()

    def test_problem_removal_reports_pending_journal_and_keeps_save(self):
        problems, rom = self.open_problem("incomplete")
        window = self.window
        rom.write_bytes(b"rom")
        save = rom.with_suffix(".sav")
        save.write_bytes(b"save")
        problems.remove.emit("clicked")
        self.wait_for(lambda: problems.dialog.get_default_widget() is not None, "removal preview")
        window.input.move("right")
        with patch("rommfolio.library.local_library.publish", side_effect=OSError("storage lost")):
            window.input.activate()
            self.wait_for(lambda: window.dialogs.active is None, "pending removal")
        self.assertIn("Removal pending", window.status_bar.get_message())
        self.assertIn("Retry Local Recovery", window.status_bar.get_message())
        self.assertTrue(window.inventory.pending_removals())
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(rom.read_bytes(), b"rom")

    def test_server_changes_stay_available_until_explicit_acknowledgment(self):
        from rommfolio.romm.changes import FileChange

        window = self.window
        banner = window.status_bar.changes
        changes = [FileChange(i, f"Game {i}", "local", "changed") for i in range(2)]
        window.connection_view.set_changes(changes)
        self.assertIn("2 games", banner.get_title())
        self.assertIsNone(window.dialogs.active)
        banner.emit("button-clicked")
        dialog = self.wait_for_dialog()
        self.assertIn("Game 1", dialog.get_extra_child().get_child().get_child().get_text())
        window.navigation.back()
        self.assertTrue(banner.get_visible())
        with patch("rommfolio.ui.connection.acknowledge_changes") as save:
            banner.emit("button-clicked")
            self.wait_for_dialog().emit("response", "acknowledge")
            self.wait_for(lambda: not banner.get_visible(), "acknowledgment saved")
            save.assert_called_once_with(window.client, changes)

    def open_quit_dialog(self):
        self.window.navigation.focus_sidebar()
        self.window.navigation.back(from_controller=True)
        return self.wait_for_dialog()

    def test_escape_dismisses_quit_dialog_and_restores_focus(self):
        window = self.window
        tab = window.navigation.rows[self.View.GAMES]
        tab.grab_focus()
        dialog = self.open_quit_dialog()
        self.assertEqual(dialog.get_default_response(), "cancel")
        self.assertEqual(dialog.get_focus(), dialog.get_default_widget())
        self.send_input("Escape")
        self.wait_for(lambda: window.dialogs.active is None, "Escape to cancel")
        self.assertIs(window.get_focus(), tab)
        self.assertTrue(window.get_visible())

    def test_return_activates_only_the_focused_response_once(self):
        window = self.window
        confirm = Mock()
        window.dialogs.confirm("Rescan?", "Scan local files?", confirm, confirm_label="Rescan")
        self.focus_confirmation()
        with patch.object(window, "open_row") as open_row:
            self.send_input("Return")
            self.wait_for(lambda: window.dialogs.active is None, "Return to confirm")
            confirm.assert_called_once_with()
            open_row.assert_not_called()

    def test_controller_back_dismisses_and_quit_confirms(self):
        window = self.window
        self.open_quit_dialog()
        window.navigation.back(from_controller=True)
        self.assertIsNone(window.dialogs.active)
        self.assertTrue(window.get_visible())

        dialog = self.open_quit_dialog()
        window.input.move("right")
        self.assertEqual(dialog.get_focus().get_child().get_text(), "Quit")
        window.input.activate()
        self.wait_for(lambda: not window.get_visible(), "library window to close")
        self.assertIsNone(window.dialogs.active)

    def test_quit_during_download_keeps_dialog_and_focus_until_confirmed(self):
        window = self.window
        window.set_default_size(420, 480)
        self.wait_for(lambda: window.get_width() == 420, "compact window")
        transfer = window.download_manager.active = Mock()
        self.addCleanup(setattr, window.download_manager, "active", None)
        prompt = self.open_quit_dialog()
        self.assertIn("scratch", prompt.get_body())
        window.navigation.back(from_controller=True)
        transfer.cancel.assert_not_called()
        window.dialogs.show_shortcuts()
        previous = self.wait_for_dialog()
        focus = window.get_focus()
        window.close()
        dialog = self.wait_for_dialog()
        self.assertIs(dialog, window.dialogs.quit_dialog)
        self.assertIn("scratch", dialog.get_body())
        self.assertEqual(dialog.get_focus().get_child().get_text(), "Continue")
        window.close()
        self.assertIs(window.dialogs.active, dialog)
        window.input.activate()
        self.wait_for(lambda: window.get_focus() == focus, "previous focus")
        self.assertIs(window.dialogs.active, previous)
        transfer.cancel.assert_not_called()
        window.lookup_action("quit").activate(None)
        self.assertIs(self.wait_for_dialog(), window.dialogs.quit_dialog)
        window.download_manager.active = None
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: not window.get_visible(), "quit after download finished")
