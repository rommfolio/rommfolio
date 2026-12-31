"""Exercise the library input routes without a graphical desktop."""
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from _catalogue_fixtures import seed_catalogue

from rommfolio.romm.browsing import GROUPED_TITLE, GameQuery

from ._fakes import MockWindowFixture


class InputTests(MockWindowFixture, unittest.TestCase):
    def test_scroll_distance_depends_on_elapsed_time_not_frame_count(self):
        controls = self.window().input
        controls.scroll_speed = (0, 1)
        controls.scroll = Mock()
        clock = Mock()
        for frames in (6, 12):
            controls.last_scroll_time = 0
            controls.scroll.reset_mock()
            for frame in range(1, frames + 1):
                clock.get_frame_time.return_value = round(frame * 100_000 / frames)
                controls.scroll_frame(None, clock)
            self.assertAlmostEqual(sum(call.args[1] for call in controls.scroll.call_args_list), 0.15)

    def test_settings_controller_moves_and_toggles_without_leaving_preferences(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        setup = self.settings_controls()
        setup.dialog = Mock()
        window.settings_view = setup
        first, second, continue_button, nav_button = (Mock() for _ in range(4))
        setup.platform_toggles = {1: first, 2: second}
        first.get_active.return_value = True
        second.get_active.return_value = False
        window.navigation.rows = {self.module.View.SETTINGS: nav_button}

        # A GTK control may own a focused descendant rather than focus itself.
        child = Mock()
        child.is_ancestor.side_effect = lambda control: control is first
        window.get_focus = Mock(return_value=child)
        window.input.activate()
        first.set_active.assert_called_once_with(False)
        window.input.move("down")
        second.grab_focus.assert_called_once_with()

        window.get_focus.return_value = second
        second.is_ancestor.return_value = False
        window.input.activate()
        second.set_active.assert_called_once_with(True)

        window.setup_view = setup
        window.view = self.module.View.SETUP
        setup.continue_button = continue_button
        window.input.move("down")
        setup.download_all_covers.grab_focus.assert_called_once_with()
        window.get_focus.return_value = setup.download_all_covers
        window.input.move("down")
        continue_button.grab_focus.assert_called_once_with()

        window.get_focus.return_value = continue_button
        continue_button.is_ancestor.return_value = False
        window.input.activate()
        continue_button.activate.assert_called_once_with()

        window.get_focus.return_value = first
        first.is_ancestor.return_value = False
        window.input.move("up")
        nav_button.grab_focus.assert_not_called()
        window.view = self.module.View.SETTINGS
        window.input.move("up")
        nav_button.grab_focus.assert_not_called()
        window.set_focus_visible.assert_called_with(True)

    def test_controller_keyboard_clicks_immediately_and_x_only_backspaces(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        window.controller_keyboard = Mock()
        window.get_focus = Mock(return_value=Mock())
        with patch.object(self.module.Gtk, "Button", Mock, create=True):
            window.input.activate()
        window.get_focus.return_value.emit.assert_called_once_with("clicked")
        window.input.press_x()
        window.controller_keyboard.backspace.assert_called_once_with()

        window.controller_keyboard = None
        for view in self.module.View:
            window.view = view
            window.input.press_x()

    def test_down_from_sort_controls_preserves_selection_without_rail(self):
        window = self.window()
        window.view = self.module.View.GAMES
        window.library_grid.selection.get_selected.return_value = 8
        window.library_grid.selection.get_n_items.return_value = 10
        window.get_focus = Mock(return_value=window.games_view.sort_controls.buttons[-1])

        with patch.object(self.module.Gtk, "ListScrollFlags", SimpleNamespace(FOCUS=1), create=True):
            window.input.move("down")

        window.library_grid.selection.set_selected.assert_called_once_with(8)
        window.library_grid.grid.scroll_to.assert_called_once_with(8, 1, None)
        window.library_grid.grid.grab_focus.assert_called_once_with()

    def test_switch_views_from_browsing_but_not_sign_in(self):
        window = self.window()
        view = self.module.View
        window.navigation.open_destination = Mock()
        window.view = view.GAMES
        self.assertTrue(window.navigation.switch_view(1))
        window.navigation.open_destination.assert_called_once_with(view.DOWNLOADS, focus_content=False)
        window.navigation.resume_games = Mock()

        window.view = view.DOWNLOADS
        self.assertTrue(window.navigation.switch_view(-1))
        window.navigation.resume_games.assert_called_once_with(focus_content=False)

        window.view = view.CONNECT
        window.navigation.open_destination.reset_mock()
        self.assertFalse(window.navigation.switch_view(1))
        window.navigation.open_destination.assert_not_called()

    def test_page_keys_move_within_the_grid_then_cross_letter_boundaries(self):
        window = self.window()
        library = self.module.Library
        window.view = self.module.View.GAMES
        window.library_grid.page_step = Mock()
        window.turn_page = MethodType(library.turn_page, window)
        window.games_view.select_letter = Mock()
        seed_catalogue(window.client, [dict(id=i, name=name) for i, name in enumerate("ABZ")])
        window.games_view.browser.load(GameQuery(1, sort=GROUPED_TITLE, letter="B"))
        for step, letter in ((-1, "A"), (1, "Z")):
            window.library_grid.page_step.return_value = True
            self.assertTrue(window.turn_page(step))
            window.library_grid.page_step.assert_called_with(step)
            window.games_view.select_letter.assert_not_called()
            window.library_grid.page_step.return_value = False
            self.assertTrue(window.turn_page(step))
            window.games_view.select_letter.assert_called_once_with(letter, last=step < 0)
            window.games_view.select_letter.reset_mock()
        window.controller_keyboard = Mock()
        self.assertFalse(window.turn_page(-1))
