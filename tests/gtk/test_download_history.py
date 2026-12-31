"""Downloads history, focus and game details."""
import hashlib
import unittest
from pathlib import Path
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import (
    active_transfer,
    configure_window_library,
    history_entries,
    preflight,
)

from rommfolio.ui.tasks import BackgroundTasks

from ._fixtures import GtkWindowFixture


class GtkDownloadHistoryTests(GtkWindowFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.window.client = SimpleNamespace(server="romm.example")

    def test_history_reflow_keeps_live_progress_and_scrolled_focus(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES & <Friends>"}
        window.platforms = [platform]
        for ident in range(30):
            event = window.inventory.history.start({"id": ident, "name": str(ident)}, platform, 10)
            window.inventory.history.finish(event, "downloaded", "")
        active = window.inventory.history.start({"id": 31, "name": "A & <B>"}, platform, None)
        downloads.show()
        self.wait_for_history()
        first = downloads.list.get_row_at_index(0)
        row = downloads.list.get_row_at_index(12)
        adjustment = downloads.scroll.get_vadjustment()
        self.wait_for(lambda: row.get_height() > 0, "wide history")
        first.grab_focus()
        window.input.scroll(0, 2)
        assert adjustment.get_value() > 0 and window.get_focus() == first
        window.input.move("down")
        self.wait_for(lambda: adjustment.get_value() < 100, "focused download revealed")
        assert window.get_focus() == downloads.list.get_row_at_index(1)
        adjustment.set_value(row.compute_bounds(downloads.list)[1].get_y())
        downloads.list.select_row(row)
        row.grab_focus()
        selected = downloads.selection
        for width in (420, 1200):
            previous_height = row.get_height()
            window.set_default_size(width, 600)
            self.wait_for(lambda width=width, height=previous_height:
                          window.get_width() == width and row.get_height() != height,
                          "history reflow")
            self.wait_for(lambda: abs(row.compute_bounds(downloads.viewport)[1].get_y()) < 2, "scroll anchor")
            self.assertEqual(first.platform.get_mapped(), width == 1200)
            self.assertTrue(first.size.get_mapped() and first.status.get_mapped())
            self.assertIs(window.get_focus(), row)
            self.assertEqual(downloads.selection, selected)
            self.assertLessEqual(downloads.history.measure(Gtk.Orientation.HORIZONTAL, -1).minimum,
                                 downloads.layout.get_width())
            if width == 420:
                self.assertEqual(first.get_title(), "A & <B>")
                self.assertEqual(first.get_subtitle(), platform["title"] + "\n" + first.added.get_text())
                downloads.progress(SimpleNamespace(history_id=active, received=500, total=1000,
                                                   canceling=False, verifying=None))
            self.assertEqual(first.size.get_text(), self.GLib.format_size(1000))
            self.assertEqual(first.status.get_text(), "50%")

        window.navigation.focus_sidebar()
        window.input.move("right")
        assert window.get_focus() == row
        assert downloads.selection == selected

    def test_finished_history_supersedes_progress_before_worker_returns(self):
        window = self.window
        downloads = window.downloads_view
        window.platforms = []
        history = window.inventory.history
        ident = history.start({"id": 1, "name": "Game"}, {"id": 1, "title": "NES"}, 10)
        downloads.show()
        self.wait_for_history()
        downloads.activate()
        dialog = self.wait_for_dialog()
        transfer = SimpleNamespace(history_id=ident, received=10, total=10, canceling=False, verifying=0.75)
        with patch.object(window.download_manager, "active", transfer):
            history.finish(ident, "downloaded", "")
            downloads.changed()
            self.wait_for_history()
            downloads.progress(transfer)
            status = self.download_action_status(dialog)
            self.assertEqual(status.get_text(), "ROM Downloaded")

    def test_empty_history_keeps_focus_in_sidebar(self):
        window = self.window
        window.platforms = []
        window.hidden_platforms = set()
        window.downloads_view.show()
        self.wait_for_history()
        self.assertIs(window.get_focus(), window.navigation.rows[self.View.DOWNLOADS])
        window.navigation.rows[self.View.GAMES].activate()
        self.assertEqual(window.view, self.View.GAMES)

    def test_on_demand_history_uses_current_catalogue_not_recorded_urls(self):
        from _catalogue_fixtures import seed_catalogue

        from rommfolio.romm.client import RommClient

        window = self.window
        client = window.client = RommClient("https://example.org", "synthetic")
        self.enterContext(patch.dict("os.environ", XDG_CACHE_HOME=str(window.config_file.parent)))
        seed_catalogue(client, [{"id": 1, "path_cover_small": "/assets/current"}])
        image = Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png"
        client.read_artwork = Mock(return_value=(image.read_bytes(), None, None))
        for ident in (1, 2):
            game = {"id": ident, "name": "Game", "path_cover_small": "/assets/recorded"}
            window.inventory.history.start(game, {"id": 1, "title": "NES"}, 10)
        window.library_grid.set_cover_downloads(True)
        window.downloads_view.show()
        self.wait_for(lambda: any(row.get("cover") for row in window.downloads_view.covers), "history cover")
        client.read_artwork.assert_called_once()
        assert client.read_artwork.call_args.args[0] == "/assets/current"

    def test_first_cover_when_empty_history_is_already_visible(self):
        window = self.window
        downloads = window.downloads_view
        window.platforms = []
        lookup = self.enterContext(patch("rommfolio.romm.artwork.cached_cover", return_value=None))
        downloads.show()
        self.wait_for_history()
        self.wait_for(lambda: downloads.empty.get_mapped(), "empty history layout")

        game = {"id": 1, "name": "New", "path_cover_small": "/new.png"}
        window.inventory.history.start(game, {"id": 1, "title": "NES"}, 10)
        downloads.changed()
        self.wait_for(lambda: lookup.called, "new row artwork")

    def test_cover_delivery_after_scrolling_and_inserting_a_transfer(self):
        window = self.window
        window.set_default_size(420, 600)
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES"}
        window.platforms = [platform]
        from rommfolio.ui.images import artwork_texture

        texture = artwork_texture(Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png")
        for ident in range(45):
            game = {"id": ident, "name": str(ident), "path_cover_small": f"/{ident}.png"}
            event = window.inventory.history.start(game, platform, 10)
            window.inventory.history.finish(event, "downloaded", "")

        downloads.show()
        tasks = downloads.artwork.tasks
        self.wait_for(lambda: 0 in tasks, "first cover request")
        rows = downloads.covers
        first = downloads.list.get_row_at_index(0).picture
        token = tasks[0]
        downloads.set_cover(rows, 0, texture, token)
        self.assertIsNotNone(first.get_paintable())
        self.assertNotIn(44, tasks)

        adjustment = downloads.scroll.get_vadjustment()
        adjustment.set_value(adjustment.get_upper())
        self.assertIn(44, tasks)
        self.assertTrue(token.is_set())
        downloads.set_cover(rows, 0, texture, token)
        self.assertIsNone(first.get_paintable())
        self.assertNotIn("cover", rows[0])

        adjustment.set_value(0)
        pending = tasks[0]
        window.inventory.history.start({"id": 45, "name": "New"}, platform, 10)
        downloads.changed()
        self.wait_for(lambda: downloads.artwork.rows is not rows and 1 in tasks, "shifted cover")
        downloads.set_cover(rows, 0, texture, pending)
        self.assertIsNone(first.get_paintable())
        downloads.set_cover(downloads.covers, 1, texture, tasks[1])
        self.assertIs(downloads.list.get_row_at_index(1).picture, first)
        self.assertIsNotNone(first.get_paintable())
        self.assertIsNone(downloads.list.get_row_at_index(0).picture.get_paintable())

    def test_paging_while_transfers_start_finish_and_are_dismissed(self):
        window = self.window
        window.set_default_size(420, 600)
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES"}
        window.platforms = [platform]
        for ident in range(65):
            event = window.inventory.history.start({"id": ident, "name": str(ident)}, platform, 10)
            window.inventory.history.finish(event, "downloaded", "")
        downloads.show()
        self.wait_for_history()
        self.assertTrue(downloads.more)
        first_page = len(downloads.entries)
        adjustment = downloads.scroll.get_vadjustment()
        self.wait_for(lambda: adjustment.get_upper() > adjustment.get_page_size(), "scrollable history")
        adjustment.set_value(adjustment.get_upper())
        self.wait_for(lambda: len(downloads.entries) > first_page, "older downloads")
        self.assertFalse(downloads.more)
        self.assertEqual(downloads.entries, history_entries(window.inventory))
        last = downloads.list.get_row_at_index(64)
        downloads.list.select_row(last)
        last.grab_focus()

        active = window.inventory.history.start({"id": 66, "name": "Running"}, platform, 10)
        downloads.changed()
        self.wait_for_history()
        running = downloads.list.get_row_at_index(0)
        self.assertFalse(running.dismiss_button.get_visible())
        failed = window.inventory.history.start({"id": 67, "name": "Failed"}, platform, 10)
        window.inventory.history.finish(failed, "failed", "Network error")
        downloads.changed()
        self.wait_for_history()
        self.assertEqual([event.id for event in downloads.entries[:2]], [active, failed])
        self.assertIs(downloads.list.get_selected_row(), last)
        self.assertIs(window.get_focus(), last)

        window.inventory.history.finish(active, "downloaded", "", 1000)
        downloads.changed()
        self.wait_for_history()
        self.assertIs(downloads.list.get_row_at_index(1), running)
        self.assertEqual(downloads.progress_cells[active][1].get_text(), "ROM Downloaded")
        self.assertIs(window.get_focus(), last)
        dismissed = downloads.entries[0]
        self.assertTrue(running.dismiss_button.get_visible())
        running.dismiss_button.emit("clicked")
        dialog = self.wait_for_dialog()
        self.assertIn("Running", dialog.get_body())
        self.assertEqual(dialog.get_focus().get_child().get_text(), "Cancel")
        window.input.activate()
        self.assertEqual(downloads.entries, history_entries(window.inventory))
        self.assertIn(active, downloads.progress_cells)

        running.dismiss_button.emit("clicked")
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: active not in downloads.progress_cells, "dismiss finished download")
        self.wait_for_history()
        self.assertIs(downloads.list.get_selected_row(), last)
        downloads.list.get_row_at_index(0).dismiss_button.emit("clicked")
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: dismissed not in downloads.entries, "dismissal")
        self.wait_for_history()
        self.assertNotIn(failed, downloads.progress_cells)
        self.assertEqual(downloads.entries, history_entries(window.inventory))
        self.assertIs(downloads.list.get_selected_row(), last)
        self.assertIs(window.get_focus(), last)

    def test_delayed_pages_cannot_restore_cleared_or_stale_session_history(self):
        window = self.window
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES"}
        window.platforms = [platform]
        for ident in range(4):
            event = window.inventory.history.start({"id": ident, "name": str(ident)}, platform, 10)
            window.inventory.history.finish(event, "downloaded", "")

        # Deliver completed worker results out of order.
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)

        def pending_page():
            downloads.load_history(extend=True)
            return callbacks.get(timeout=5)

        with patch("rommfolio.ui.downloads.HISTORY_BATCH", 2):
            downloads.show()
            callbacks.get(timeout=5)()
            original = downloads.entries.copy()
            self.assertEqual(len(original), 2)
            stale_page = pending_page()
            active = window.inventory.history.start({"id": 6, "name": "New"}, platform, 10)
            downloads.changed()
            callbacks.get(timeout=5)()
            stale_page()
            self.assertEqual(downloads.entries[0].id, active)
            self.assertEqual(downloads.entries[1:], original)

            stale_page = pending_page()
            window.inventory.history.finish(active, "failed", "Network error")
            downloads.changed()
            stale_page()
            callbacks.get(timeout=5)()
            self.assertEqual(downloads.entries[0].state, "failed")
            self.assertEqual(downloads.entries[1:], original)

            stale_page = pending_page()
            downloads.dismiss(downloads.entries[0])
            callbacks.get(timeout=5)()
            stale_page()
            callbacks.get(timeout=5)()
            self.assertEqual(downloads.entries, original)

            stale_page = pending_page()
            with patch.object(window.dialogs, "confirm", side_effect=lambda title, body, clear, **kwargs: clear()):
                downloads.confirm_clear_history()
            callbacks.get(timeout=5)()
            stale_page()
            callbacks.get(timeout=5)()
            self.assertEqual(downloads.entries, [])
            self.assertIsNone(downloads.list.get_row_at_index(0))

            window.inventory.history.start({"id": 5, "name": "Other"}, platform, 10)
            window.client = SimpleNamespace(server="other")
            downloads.show()
            callbacks.get(timeout=5)()
            self.assertEqual(downloads.selection.title, "Other")
            downloads.changed()
            stale_refresh = callbacks.get(timeout=5)
            window.inventory.history.clear()
            window.client = SimpleNamespace(server="romm.example")
            downloads.show()
            self.assertEqual(downloads.entries, [])
            stale_refresh()
            callbacks.get(timeout=5)()
            self.assertEqual(downloads.entries, [])

    def test_delayed_history_edits_are_ordered_with_start_and_finish_without_blocking_gtk(self):
        window = self.window
        configure_window_library(window, window.settings_file.parent)
        inventory = window.inventory
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = [platform]
        for ident in (1, 2):
            event = inventory.history.start({"id": ident, "name": str(ident)}, platform, 10)
            inventory.history.finish(event, "failed", "Offline")
        downloads.show()
        self.wait_for_history()
        started, release = Event(), Event()
        self.addCleanup(release.set)
        writes = []

        def track(method):
            def write(*args):
                writes.append(method.__name__)
                if method.__name__ == "dismiss":
                    started.set()
                    release.wait(5)
                return method(*args)
            return write

        for name in ("dismiss", "clear", "start", "finish"):
            self.enterContext(patch.object(inventory.history, name, side_effect=track(getattr(inventory.history, name))))
        window.client.api = Mock(side_effect=OSError("Offline"))
        downloads.dismiss(downloads.entries[0])
        self.wait_for(started.is_set, "delayed dismissal")
        with patch.object(window.dialogs, "confirm", side_effect=lambda title, body, clear, **kwargs: clear()):
            downloads.confirm_clear_history()
            downloads.retry(downloads.entries[1])
            downloads.confirm_clear_history()
        self.assertTrue(window.status_bar.transfer.get_visible())
        self.assertEqual(writes, ["dismiss"])
        release.set()
        self.wait_for(lambda: window.download_manager.active is None, "ordered transfer")
        self.wait_for_history()
        self.assertEqual(writes, ["dismiss", "clear", "start",
                                  "clear", "finish"])
        window.client.api.assert_called_once_with("roms/1")
        self.assertEqual(history_entries(inventory), [])
        self.assertEqual(downloads.entries, [])

    def test_late_clear_completion_does_not_empty_a_new_session(self):
        self.window.platforms = []
        window = self.window
        downloads = window.downloads_view
        window.inventory.history.start({"id": 1, "name": "Original"}, {"id": 1}, 10)
        downloads.show()
        self.wait_for_history()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        with patch.object(window.dialogs, "confirm", side_effect=lambda title, body, clear, **kwargs: clear()):
            downloads.confirm_clear_history()
        cleared = callbacks.get(timeout=5)
        window.inventory.history.start({"id": 2, "name": "other"}, {"id": 1}, 10)
        window.client = SimpleNamespace(server="other")
        downloads.show()
        callbacks.get(timeout=5)()
        cleared()
        self.assertEqual(downloads.selection.title, "other")
        self.assertEqual(downloads.entries, history_entries(window.inventory))

    def test_downloads_row_focuses_history_without_widening_games(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        window.platforms = [{"id": 1, "title": "NES"}]
        window.hidden_platforms = set()
        event_id = window.inventory.history.start(
            {"id": 1, "name": "Game"}, window.platforms[0], 1024)
        window.inventory.history.finish(event_id, "downloaded", "")
        window.show_rows("", [])
        minimum = window.navigation.pages.measure(Gtk.Orientation.HORIZONTAL, -1).minimum

        window.navigation.rows[self.View.DOWNLOADS].activate()
        self.wait_for(lambda: window.view == self.View.DOWNLOADS, "Downloads view")
        self.wait_for_history()

        self.assertEqual(window.downloads_view.selection.title, "Game")
        self.assertTrue(window.get_focus().is_ancestor(window.downloads_view.list))

        window.show_rows("", [])
        self.assertEqual(window.navigation.pages.measure(Gtk.Orientation.HORIZONTAL, -1).minimum, minimum)

    def test_dismissing_last_failure_focuses_downloads_row(self):
        window = self.window
        downloads = window.downloads_view
        window.platforms = []
        event = window.inventory.history.start({"id": 1, "name": "Game"}, {"id": 1}, 10)
        window.inventory.history.finish(event, "failed", "Offline")
        downloads.show()
        self.wait_for_history()
        window.input.activate()
        dialog = self.wait_for_dialog()
        window.input.move("left")
        self.assertEqual(dialog.get_focus().get_child().get_text(), "Dismiss")
        window.input.activate()
        self.wait_for(downloads.empty.get_mapped, "empty history after dismissal")
        self.wait_for_history()
        self.assertEqual(history_entries(window.inventory), [])
        self.assertIs(window.get_focus(), window.navigation.rows[self.View.DOWNLOADS])

    def test_clear_history_confirms_and_preserves_installations(self):
        window = self.window
        downloads = window.downloads_view
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = [platform]
        for ident, state in enumerate(("downloaded", "removed", "failed"), 1):
            event_id = window.inventory.history.start({"id": ident, "name": "Game"}, platform, 1024)
            window.inventory.history.finish(event_id, state, "")
        with window.inventory.transaction() as db:
            db.execute("INSERT INTO installs(id,rom_id,state,title) VALUES(1,1,'installed','Game')")

        game = {"id": 4, "name": "Running Game"}
        active = active_transfer(window, game, platform)
        self.addCleanup(setattr, window.download_manager, "active", None)
        downloads.show()
        self.wait_for_history()
        button = downloads.clear_history_button
        self.assertFalse(downloads.empty.get_mapped())
        last = downloads.list.get_row_at_index(3)
        downloads.list.select_row(last)
        last.grab_focus()
        window.input.move("down")
        self.assertIs(window.get_focus(), button)
        window.input.activate()
        dialog = self.wait_for_dialog()
        self.assertEqual(dialog.get_focus().get_child().get_text(), "Cancel")
        self.assertIs(dialog.get_focus(), dialog.get_default_widget())
        window.input.activate()
        self.assertEqual(len(history_entries(window.inventory)), 4)

        button.emit("clicked")
        self.focus_confirmation()
        window.input.activate()
        self.assertIsNone(window.dialogs.active)
        self.wait_for(lambda: len(downloads.entries) == 1, "only active work remains")
        self.wait_for_history()
        assert downloads.selection.id == active.history_id
        self.assertEqual(history_entries(window.inventory), [])
        self.assertEqual(window.inventory.statuses([1]), {1: "installed"})
        self.assertIs(window.download_manager.active, active)
        self.assertFalse(active.canceling)
        active.cancel()
        window.download_manager.finish(active.run(Mock()))
        self.assertEqual(history_entries(window.inventory), [])

    def test_history_row_opens_details_and_back_restores_the_same_event_after_reordering(self):
        window = self.window
        self.resize_window(420, 600)
        downloads = window.downloads_view
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        platform = window.platforms[0]
        data = (Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png").read_bytes()
        window.client = self.new_client()
        window.client.screenshot = Mock(return_value=data)
        window.client.api = Mock(side_effect=lambda path: {
            "merged_screenshots": [f"/assets/game/screenshots/{i}.png" for i in range(6)],
            "id": int(path.rsplit("/", 1)[1]), "name": "Selected game", "fs_name": "game.rom",
            "platform_id": 1, "summary": "Full game details",
        })

        def completed(ident):
            event_id = window.inventory.history.start(
                {"id": ident, "name": f"Game {ident}"}, platform, 1024)
            window.inventory.history.finish(event_id, "downloaded", "")
            return event_id

        selected = completed(1)
        for ident in range(2, 25):
            completed(ident)
        downloads.show()
        self.wait_for_history()
        row = downloads.list.get_row_at_index(23)
        adjustment = downloads.scroll.get_vadjustment()
        self.wait_for(lambda: row.get_height() > 0 and adjustment.get_upper() > adjustment.get_page_size(),
                      "history scroll layout")
        downloads.list.select_row(row)
        row.grab_focus()
        self.wait_for(lambda: adjustment.get_value() > 0, "selected older history row in view")
        original_scroll = adjustment.get_value()
        window.input.activate()
        self.open_game_details_action()
        nav = window.navigation
        assert window.dialogs.active is None
        assert nav.history.get_visible_page() == nav.details
        assert nav.pinned.get_selected_row() == nav.rows[self.View.DOWNLOADS]
        self.assertEqual(window.navigation.pages.get_visible_child_name(), "downloads")
        self.wait_for(lambda: window.detail_view.description.get_text() == "Full game details", "game metadata")
        window.client.api.assert_called_once_with("roms/1")

        strip = window.detail_view.screenshots
        self.wait_for(lambda: strip.next.get_mapped() and strip.slots > 0, "detail screenshot paging")
        strip.next.grab_focus()
        for _ in range(len(strip.paths) - strip.slots):
            window.input.activate()
        self.assertIs(window.get_focus(), strip.previous)

        newest = completed(25)
        window.navigation.back(from_controller=True)
        self.wait_for(lambda: nav.history.get_visible_page() == nav.root, "details dismissed")
        self.wait_for_history()
        self.assertIs(window.view, self.View.DOWNLOADS)
        self.assertEqual(downloads.entries[0].id, newest)
        self.assertEqual(downloads.selection.id, selected)
        window.navigation.back()
        self.assertEqual(window.get_focus(), downloads.list.get_selected_row())
        self.wait_for(lambda: adjustment.get_value() >= original_scroll, "restored history scroll")

    def test_removing_and_redownloading_in_history_details_adds_new_entries(self):
        from rommfolio.ui.gtk import Gtk

        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        settings.set_property("gtk-xft-dpi", 192 * 1024)  # Double text size to exercise wrapped actions.
        window = self.window
        downloads = window.downloads_view
        window.set_default_size(420, 480)
        self.wait_for(lambda: window.get_width() == 420 and window.get_height() == 480, "minimum window")

        def fits(button):
            ok, bounds = button.compute_bounds(window)
            return (button.get_mapped() and button.get_width() > 0 and ok
                    and 0 <= bounds.get_x() <= 420 - bounds.get_width()
                    and 0 <= bounds.get_y() <= 480 - bounds.get_height())

        root = window.settings_file.parent / "roms"
        rom = root / "nes" / "game.rom"
        rom.parent.mkdir(parents=True)
        rom.write_bytes(b"ROM")
        configure_window_library(window, root, {})
        window.rom_root = root
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = [{"id": 2, "title": "SNES", "fs_slug": "snes"}, platform]
        game = {
            "id": 4, "name": "Game", "fs_name": rom.name, "fs_path": "roms/nes", "platform_id": 1,
            "has_simple_single_file": True,
            "files": [{"file_name": rom.name, "file_path": "roms/nes", "file_size_bytes": 3,
                       "sha1_hash": hashlib.sha1(b"ROM").hexdigest()}],
        }
        window.client.api = Mock(return_value=game)
        window.client.stream_rom = lambda _game, output, *_: output.write(b"ROM")
        preflight(window.inventory, game, root, "nes")
        event_id = window.inventory.history.start(game, platform, 3)
        window.inventory.history.finish(event_id, "downloaded", "")
        downloads.show()
        self.wait_for_history()
        downloads.list.emit("row-activated", downloads.list.get_selected_row())
        self.open_game_details_action()
        self.wait_for(lambda: window.detail_view.remove_button.get_sensitive()
                      and window.detail_view.remove_button.get_height() > 0, "local copy in details")
        nav = window.navigation
        self.wait_for(lambda: fits(nav.back_button) and window.get_focus() is not None, "detail layout")
        window.detail_view.remove_button.grab_focus()
        self.wait_for(lambda: fits(nav.back_button) and fits(window.detail_view.remove_button),
                      "Back and Remove Local Files in narrow details")
        self.assertIs(window.get_focus(), window.detail_view.remove_button)
        window.input.activate()
        self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "removal confirmation")
        assert window.dialogs.active is None
        assert window.removal_view.widget.is_ancestor(nav.details)
        assert nav.title.get_title() == "Remove Local Files"
        self.wait_for(lambda: fits(window.removal_view.cancel_button) and fits(window.removal_view.confirm_button),
                      "both removal controls at minimum size")
        self.assertIs(window.get_focus(), window.removal_view.cancel_button)
        self.send_input("Escape")
        self.wait_for(lambda: window.view == self.View.DETAIL, "Escape back to details")
        self.assertIs(window.get_focus(), window.detail_view.remove_button)
        self.assertTrue(rom.exists())
        self.assertIs(window.view, self.View.DETAIL)
        window.detail_view.remove_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "reopened removal confirmation")
        window.removal_view.confirm_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.DETAIL and not rom.exists(), "removed local copy")
        window.navigation.back()
        self.wait_for_history()
        self.assertEqual(downloads.entries[0].state, "removed")
        self.assertEqual(downloads.selection.id, event_id)
        assert nav.history.get_visible_page() == nav.root

        window.navigation.back()
        removed_id = downloads.entries[0].id
        row = downloads.list.get_row_at_index(0)
        downloads.list.select_row(row)
        downloads.list.emit("row-activated", row)
        actions_popup = self.wait_for_dialog()
        actions = actions_popup.get_child().get_last_child()
        details = next(button for button in actions if button.get_child().get_text() == "Game Details")
        self.wait_for(lambda: fits(details), "narrow actions")
        details.emit("clicked")
        assert window.dialogs.active is None
        self.wait_for(lambda: window.view == self.View.DETAIL and window.detail_view.download_button.get_sensitive(),
                      "download action in removal details")
        window.detail_view.download_button.grab_focus()
        window.detail_view.download_button.emit("clicked")
        self.assertIsNot(self.wait_for_dialog(), actions_popup)
        window.navigation.back(from_controller=True)
        assert window.dialogs.active is None
        self.assertIs(window.get_focus(), window.detail_view.download_button)
        window.input.activate()
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: window.download_manager.active is None and rom.exists(), "download in correct platform")
        window.navigation.back()
        self.wait_for_history()
        self.assertEqual(downloads.entries[0].state, "downloaded")
        self.assertNotEqual(downloads.entries[0].id, event_id)
        self.assertEqual(downloads.selection.id, removed_id)
        actions = self.wait_for_dialog().get_child().get_last_child()
        details = next(button for button in actions if button.get_child().get_text() == "Game Details")
        self.wait_for(lambda: fits(details) and window.get_focus() == details, "Back to Game Details action")
        window.navigation.back()
        self.assertIsNone(window.dialogs.active)
        self.wait_for(lambda: window.get_focus() == downloads.list.get_selected_row(), "Back to history")
