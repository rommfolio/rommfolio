import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread, get_ident
from unittest.mock import Mock, patch

from _inventory_fixtures import configure_window_library

from rommfolio.config import save_connection, save_platform_preferences
from rommfolio.library.inventory import Inventory
from rommfolio.romm.catalogue import sync_catalogue
from rommfolio.romm.client import RommClient

from ._fixtures import GtkWindowFixture


class GtkStartupTests(GtkWindowFixture, unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / "rommfolio/inventory.sqlite3"

    def test_relaunch_restores_normal_size_and_maximization_not_screenshot_fullscreen(self):
        self.open_window(self.directory)
        window = self.window
        self.wait_for(lambda: window.view == self.View.CONNECT, "sign-in")
        self.resize_window(880, 620)
        window.maximize()
        self.wait_for(lambda: window.is_maximized() and window.get_width() > 880, "maximized window")
        strip = window.detail_view.screenshots
        strip.paths = ("/assets/one.png",)
        strip.textures[0] = None
        window.dialogs.show_screenshot(strip, 0)
        viewer = window.dialogs.modal_window
        self.wait_for(lambda: viewer.is_fullscreen() and viewer.get_width() > 0, "fullscreen screenshot")
        window.close()

        self.open_window(self.directory)
        window = self.window
        self.wait_for(lambda: window.is_maximized() and window.get_width() > 880, "restored maximization")
        assert not window.is_fullscreen()
        assert window.dialogs.modal_window is None
        window.unmaximize()
        self.wait_for(lambda: not window.is_maximized() and (window.get_width(), window.get_height()) == (880, 620),
                      "restored normal size")
        window.close()

        self.open_window(self.directory)
        window = self.window
        self.wait_for(lambda: (window.get_width(), window.get_height()) == (880, 620), "normal relaunch")
        assert not window.is_maximized()

    def test_tiled_relaunch_uses_allocated_size_instead_of_normal_default(self):
        from rommfolio.ui.gtk import Gdk

        self.open_window(self.directory)
        window = self.window
        self.wait_for(lambda: window.view == self.View.CONNECT and window.get_width(), "allocated window")
        size = window.get_width(), window.get_height()
        # Simulate tiling independently of desktop snap gestures.
        surface = window.get_surface()
        with (patch.object(surface, "get_state", return_value=Gdk.ToplevelState.TILED),
              patch.object(window, "get_default_size", return_value=(880, 620))):
            window.close()
        self.open_window(self.directory)
        self.wait_for(lambda: (self.window.get_width(), self.window.get_height()) == size, "tiled size")
        assert not self.window.is_maximized()

    def configure_library(self):
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=self.directory))
        self.open_window(self.directory)
        self.wait_for(lambda: self.window.view == self.View.CONNECT, "sign-in")
        self.url = "https://romm.example"
        configure_window_library(self.window, Path(self.directory))
        save_connection(self.window.config_file, self.url, "saved")
        save_platform_preferences(self.window.config_file, {2, 7}, set())
        self.window.close()

    def relaunch(self, ids, *, block_sync=False, token="saved", downloads=False, games=None):
        from rommfolio.ui import startup

        client = RommClient(self.url, "saved")
        platforms = [dict(id=i, name=f"Console {i}", rom_count=1) for i in ids]
        client.api = Mock(side_effect={"platforms": platforms}.__getitem__)
        if games is None:
            games = [dict(id=i, platform_id=i, fs_name=f"{i}.rom") for i in ids]
        client.games = Mock(return_value=dict(items=games, total=len(games), rom_id_index=[g["id"] for g in games]))
        sync_catalogue(client, manual=True)
        client.close()
        offline = RommClient(self.url, token)
        release = Event()

        def unreachable(path):
            if block_sync:
                release.wait(5)
            raise OSError("offline")

        offline.api = Mock(side_effect=unreachable)
        with patch.object(startup, "RommClient", return_value=offline):
            self.open_window(self.directory)
            window = self.window
            try:
                expected = self.View.DOWNLOADS if downloads else self.View.GAMES
                self.wait_for(lambda: window.view == expected and offline.api.called
                              and not window.tasks.replacing, "cached library before sync")
                if block_sync:
                    assert not release.is_set() and window.navigation.destination() == 7
                    assert window.tasks.pending("startup-sync")
            finally:
                release.set()
            self.wait_for(lambda: window.connection_view.unavailable, "offline library")
        return window

    def test_game_workspace_on_back_and_relaunch(self):
        self.configure_library()
        catalogue = [dict(id=i, platform_id=7, name=f"Quest {i}", fs_name=f"{i}.rom", fs_size_bytes=i,
                          metadatum={"genres": ["Sport" if i % 2 else "Puzzle"]}) for i in range(1, 91)]
        window = self.relaunch([7], games=catalogue)
        games, grid = window.games_view, window.library_grid
        games.list_sort_changed("fs_size_bytes", True)
        self.wait_for(lambda: games.browser.preferences == ("fs_size_bytes", True), "descending size")
        games.search_entry.set_text("Quest")
        self.wait_for(lambda: games.browser.search == "Quest", "search")
        games.apply_filters({"genres": "Sport"})
        self.wait_for(lambda: len(grid.rows) == 45, "filtered games")

        def check_back(list_view):
            games.sort_controls.layout.widget.set_active(list_view)
            grid.select_and_scroll(32)
            adjustment = grid.scroll.get_vadjustment()
            self.wait_for(lambda: adjustment.get_value() > 0 and not grid.reflow_pending
                          and not window.tasks.pending(("preference", "game layout")), "scrolled games")
            settled = []
            grid.after_layout(lambda: grid.after_layout(lambda: settled.append(True)))
            self.wait_for(lambda: settled, "layout settled")
            scroll = adjustment.get_value()
            window.open_row(32)
            self.wait_for(lambda: window.view == self.View.DETAIL, "offline details")
            window.navigation.back()
            self.wait_for(lambda: window.view == self.View.GAMES and games.pending_scroll is None, "back")
            assert games.search_text == "Quest" and games.selected_filters == {"genres": "Sport"}
            assert grid.selection.get_selected() == 32 and adjustment.get_value() == scroll

        check_back(False)
        check_back(True)
        games.filters.button.set_active(True)
        self.wait_for(games.filters_open, "open filters")
        window.close()
        window = self.relaunch([7], games=catalogue)
        games, grid = window.games_view, window.library_grid
        assert games.list_view and grid.table
        assert games.browser.preferences == ("fs_size_bytes", True)
        assert not games.search_text and not games.selected_filters and not games.filters_open()
        assert len(grid.rows) == 90
        assert grid.selection.get_selected() == 65 and grid.rows[65]["id"] == 25
        self.wait_for(lambda: any(i == 65 and top >= 0 and bottom <= grid.scroll.get_height()
                                  for i, top, bottom in grid.tile_bounds(mapped_only=True)), "restored game visible")

        games.sort_controls.layout.widget.set_active(False)
        self.wait_for(lambda: not window.tasks.pending(("preference", "game layout")), "saved grid")
        window.close()
        window = self.relaunch([7], games=catalogue[:-1])
        grid = window.library_grid
        assert grid.table is None and grid.selection.get_selected() == 64 and grid.rows[64]["id"] == 25
        self.wait_for(lambda: any(i == 64 and top >= 0 and bottom <= grid.scroll.get_height()
                                  for i, top, bottom in grid.tile_bounds(mapped_only=True)), "restored grid selection")

    def test_offline_library_destination_follows_platform_id_across_token_changes(self):
        from rommfolio.ui.platforms import INSTALLED_GAMES

        self.configure_library()
        window = self.relaunch([7])
        window.games_view.sort_controls.size.adjustment.set_value(3)
        self.wait_for(lambda: not window.tasks.pending(("preference", "grid size")), "grid size saved")
        window.navigation.open_destination(7)
        self.wait_for(lambda: not window.tasks.replacing and window.library_grid.rows, "platform")
        nav = window.navigation
        self.wait_for(lambda: nav.split.get_width() and not nav.split.get_collapsed(), "sidebar")
        nav.resize_start = nav.split.get_sidebar().get_width()
        nav.resize_sidebar(None, 50, 0)
        fraction = nav.split.get_sidebar_width_fraction()
        nav.sidebar_button.emit("clicked")
        assert nav.sidebar_hidden
        window.close()

        window = self.relaunch([2, 7], block_sync=True)
        nav = window.navigation
        assert nav.sidebar_hidden and nav.split.get_collapsed()
        nav.focus_sidebar()
        assert nav.split.get_sidebar_width_fraction() == fraction
        window.navigation.open_destination(self.View.DOWNLOADS)
        assert window.view == self.View.DOWNLOADS
        window.close()

        window = self.relaunch([2, 7], downloads=True)
        assert window.navigation.destination() == self.View.DOWNLOADS
        assert window.downloads_view.widget.get_mapped()
        assert not window.navigation.sidebar_hidden
        window.navigation.open_destination(7)
        self.wait_for(lambda: window.library_grid.rows and not window.tasks.replacing, "platform from Downloads")
        assert window.games_view.sort_controls.size.scale.get_value() == window.library_grid.size_step == 3
        assert window.navigation.destination() == 7
        assert window.games_view.listing.platform_pos == 1
        assert [row["id"] for row in window.library_grid.rows] == [7]
        window.open_row(0)
        self.wait_for(lambda: window.view == self.View.DETAIL, "offline details")
        window.close()

        window = self.relaunch([2, 7])
        assert window.navigation.destination() == 7
        window.close()
        window = self.relaunch([2])
        assert window.navigation.destination() == self.View.GAMES
        window.navigation.open_destination(INSTALLED_GAMES)
        self.wait_for(lambda: not window.tasks.replacing, "installed")
        window.platform_settings.show()
        assert window.view == self.View.SETTINGS
        window.close()

        window = self.relaunch([2])
        assert window.navigation.destination() == INSTALLED_GAMES
        window.close()
        save_connection(window.config_file, self.url, "rotated")
        window = self.relaunch([2], token="rotated")
        assert window.navigation.destination() == INSTALLED_GAMES

    def test_invalid_window_state_keeps_defaults_and_allows_startup(self):
        state = self.path.with_name("window.json")
        state.parent.mkdir()
        state.write_text('{"width": 999999999999, "height": 620, "maximized": "false"}')
        self.open_window(self.directory)
        self.wait_for(lambda: self.window.view == self.View.CONNECT, "sign-in with invalid window state")
        assert self.window.get_default_size() == (1060, 740)
        assert not self.window.is_maximized()

    def test_writer_lock_allows_retry_and_starts_one_session(self):
        from rommfolio.ui import startup
        from rommfolio.ui.gtk import Adw

        inventory = Inventory(self.path)
        connect = Inventory.connect
        threads = []

        def short_timeout(inventory):
            threads.append(get_ident())
            db = connect(inventory)
            db.execute("PRAGMA busy_timeout=200")
            return db

        with patch.object(startup, "refresh", wraps=startup.refresh) as recover:
            with inventory.transaction(immediate=True), patch.object(Inventory, "connect", short_timeout):
                self.open_window(self.directory)
                window = self.window
                panel = window.stack.get_visible_child()
                retry = panel.get_child().get_last_child()
                self.assertIsInstance(panel.get_paintable(), Adw.SpinnerPaintable)
                self.assertFalse(retry.get_mapped())
                self.wait_for(retry.get_mapped, "inventory retry")
                self.assertEqual(window.get_focus(), retry)
                self.assertEqual(panel.get_icon_name(), "dialog-error-symbolic")
                message = panel.get_child().get_first_child()
                self.assertTrue(message.get_selectable())
                self.assertIn(str(self.path), message.get_text())
                self.assertIn("locked", message.get_text())
                self.assertIsNone(window.view)
                self.assertEqual(len(threads), 1)
                self.assertNotEqual(threads[0], get_ident())
                recover.assert_not_called()

            retry.emit("clicked")
            self.assertIsInstance(panel.get_paintable(), Adw.SpinnerPaintable)
            self.assertFalse(retry.get_mapped())
            retry.emit("clicked")
            self.wait_for(lambda: window.view == self.View.CONNECT
                          and not window.tasks.pending("startup-recovery")
                          and not window.tasks.pending("library-problems"), "session after retry")
            recover.assert_called_once_with(window.inventory, window.settings_file, config_file=window.config_file)

    def test_close_during_open_discards_late_inventory(self):
        started, release = Event(), Event()
        worker = None

        def delayed_open(path):
            nonlocal worker
            worker = current_thread()
            started.set()
            release.wait(5)
            return Inventory(path)

        with patch("rommfolio.ui.window.Inventory", side_effect=delayed_open), \
                patch.object(self.GLib, "idle_add") as dispatch:
            self.open_window(self.directory)
        window = self.window
        try:
            self.wait_for(lambda: started.is_set() and window.get_width() > 0, "responsive startup window")
            window.close()
        finally:
            release.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
        dispatch.assert_not_called()
        self.assertIsNone(window.view)
        self.assertFalse(window.tasks.pending("open-inventory"))

    def test_incompatible_inventory_shows_reset_guidance_instead_of_retry(self):
        from rommfolio.ui.gtk import GLib, Gtk

        with Inventory(self.path).transaction() as db:
            db.execute("PRAGMA user_version=99")
        before = self.path.read_bytes()
        self.open_window(self.directory)
        self.wait_for(lambda: not self.window.tasks.pending("open-inventory"), "schema check")
        panel = self.window.stack.get_visible_child()
        self.assertEqual(panel.get_icon_name(), "dialog-error-symbolic")
        message = panel.get_child().get_first_child()
        self.assertTrue(message.get_selectable())
        self.assertIn("pending recovery journals", message.get_text())
        self.assertIn(str(self.path), message.get_text())
        self.assertNotIn(str(self.window.config_file), message.get_text())
        self.assertNotIn(str(self.window.settings_file), message.get_text())
        self.assertFalse(panel.get_child().get_last_child().get_visible())
        button = message.get_next_sibling()
        self.assertTrue(button.get_visible())
        with patch.object(Gtk.FileLauncher, "new") as new:
            button.emit("clicked")
            self.assertEqual(new.call_args.args[0].get_path(), str(self.path))
            launcher = new.return_value
            parent, _, finished = launcher.open_containing_folder.call_args.args
            self.assertIs(parent, self.window)
            self.assertFalse(button.get_sensitive())
            launcher.open_containing_folder_finish.side_effect = GLib.Error("File manager unavailable")
            finished(launcher, None)
            self.assertTrue(button.get_sensitive())
            self.assertIn("File manager unavailable", button.get_next_sibling().get_text())
            self.assertIn(str(self.path), message.get_text())
        self.assertEqual(self.path.read_bytes(), before)
