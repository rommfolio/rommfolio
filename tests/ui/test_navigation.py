import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from ._fakes import MockWindowFixture, run_inline


class NavigationTests(MockWindowFixture, unittest.TestCase):
    def test_controller_back_accepts_search_but_cancels_folder_edit(self):
        for view in (self.module.View.GAMES, self.module.View.SETTINGS):
            with self.subTest(view=view):
                window = self.window()
                window.view = view
                window.controller_keyboard = Mock()
                window.navigation.back(from_controller=True)
                expected = call.accept() if view == self.module.View.GAMES else call.cancel()
                self.assertEqual(window.controller_keyboard.mock_calls, [expected])

    def test_keeps_loaded_rows_on_resume(self):
        window = self.window()
        window.platforms = [{"id": 1, "title": "NES", "count": 20}]
        window.hidden_platforms = set()
        window.games_view.load = Mock()
        window.show_rows = Mock()
        window.request = run_inline
        rows = [{"id": n} for n in range(1, 9)]
        window.navigation.paused_games = self.navigation.GamesViewState(
            0, "NES", rows, position=7, batch_info=self.module.BatchInfo(total=8))

        window.navigation.resume_games(focus_content=False)

        window.games_view.load.assert_not_called()
        window.show_rows.assert_called_once_with("NES", rows, 7,
                                                 focus_content=False, batch_info=self.module.BatchInfo(total=8))
        self.assertIsNone(window.navigation.paused_games)

    def test_escape_and_controller_back_prompt_to_quit_from_sidebar(self):
        for tab in self.navigation.PRIMARY_VIEWS:
            with self.subTest(tab=tab):
                window = self.window()
                window.view = tab
                window.get_focus.return_value = window.navigation.rows[tab]
                window.dialogs.confirm_quit = Mock()
                self.assertTrue(window.input.key_pressed(None, self.Gdk.KEY_Escape, None, None))
                window.navigation.back(from_controller=True)
                self.assertEqual(window.dialogs.confirm_quit.call_count, 2)
                self.assertIs(window.view, tab)
                window.library_grid.artwork.stop.assert_not_called()

    def test_restored_grid_sets_cell_focus_target_without_stealing_nav_focus(self):
        window = self.window()
        library = self.module.Library
        view = self.module.View
        window.library_grid.grid = Mock()
        window.library_grid.selection.get_selected.return_value = 0
        window.update_chrome = Mock()
        calls = Mock()
        calls.attach_mock(window.navigation.rows[view.GAMES].grab_focus, "focus_nav")
        calls.attach_mock(window.library_grid.selection.set_selected, "select_cell")
        calls.attach_mock(window.library_grid.grid.scroll_to, "focus_cell")

        flags = SimpleNamespace(FOCUS=1)
        rows = [{"id": index, "title": str(index)} for index in range(12)]
        with patch.object(self.module.Gtk, "StringList", create=True), patch.object(
                self.module.Gtk, "ListScrollFlags", flags, create=True):
            library.show_rows(window, "", rows, 9, focus_content=False,
                              batch_info=self.module.BatchInfo(total=12))

        self.assertEqual(calls.mock_calls, [call.focus_nav(), call.select_cell(9),
                                           call.focus_cell(9, flags.FOCUS, None)])
        window.library_grid.grid.grab_focus.assert_not_called()
        window.library_grid.heading.set_visible.assert_called_once_with(False)
        window.library_grid.selection.get_selected.return_value = 9
        window.library_grid.update_game_position()
        window.library_grid.position_summary.set_text.assert_called_with("Game 10 of 12")
        window.library_grid.position_summary.set_visible.assert_called_with(True)

    def test_return_from_downloads_restores_game_list_and_selection(self):
        view = self.module.View
        window = self.window()
        window.view = view.GAMES
        window.games_view.listing.platform_pos = 1
        window.games_view.listing.heading = "SNES · Games 101–105 of 105"
        window.platforms = [{"id": 10}, {"id": 20, "title": "SNES", "count": 105}]
        window.hidden_platforms = set()
        rows = [
            {"title": "One", "id": 101, "installation_state": "installed"},
            {"title": "Two", "id": 102},
        ]
        window.library_grid.rows = rows
        batch_info = self.module.BatchInfo(total=105)
        window.library_grid.batch_info = batch_info
        window.library_grid.selection = Mock()
        window.library_grid.selection.get_selected.return_value = 1
        window.inventory.statuses = Mock(return_value={102: "installed"})
        window.navigation.open_games = Mock()
        window.show_rows = Mock()
        window.request = run_inline

        window.navigation.switch_view(1)
        window.view = view.DOWNLOADS
        window.library_grid.rows = []
        window.library_grid.selection.get_selected.return_value = 0
        window.navigation.switch_view(-1)

        window.navigation.open_games.assert_not_called()
        window.inventory.statuses.assert_called_once_with([101, 102])
        window.show_rows.assert_called_once_with(
            window.games_view.listing.heading, rows, 1, focus_content=False, batch_info=batch_info)
        self.assertEqual(window.games_view.listing.platform_pos, 1)
        self.assertNotIn("installation_state", rows[0])
        self.assertEqual(rows[1]["installation_state"], "installed")
        self.assertIsNone(window.navigation.paused_games)

    def test_return_from_downloads_drops_hidden_platform_without_installations(self):
        window = self.window()
        window.platforms = [{"id": 20, "title": "SNES", "count": 105}]
        window.hidden_platforms = {20}
        window.navigation.paused_games = self.navigation.GamesViewState(0, "SNES", [], 2)
        window.navigation.open_games = Mock()
        window.request = Mock()

        window.navigation.resume_games()

        window.navigation.open_games.assert_called_once_with()
        window.request.assert_not_called()
        self.assertIsNone(window.navigation.paused_games)
