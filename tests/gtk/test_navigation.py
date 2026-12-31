import unittest
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

from rommfolio.library.results import InstallationResult, InstallationStatus

from ._fixtures import GtkWindowFixture


class GtkNavigationTests(GtkWindowFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.window.client = SimpleNamespace(server="romm.example")
        self.window.platforms = [{"id": 1, "title": "SNES", "count": 9}]
        self.window.hidden_platforms = set()
        self.window.platforms_view.refresh()
        self.window.games_view.listing.platform_pos = 0
        self.window.games_view.listing.heading = ""
        self.rows = [{"id": i, "title": f"Game {i}"} for i in range(9)]
        self.window.show_rows("", self.rows, 5)

    def test_main_menu_handles_back_dialogs_and_preferences(self):
        from rommfolio.ui.gtk import Adw

        window = self.window
        nav = window.navigation
        nav.rows[self.View.GAMES].grab_focus()
        window.input.move("up")
        self.assertIsNotNone(nav.menu.get_focus_child())
        window.input.activate()
        self.wait_for(nav.menu.get_popover().get_mapped, "open main menu")
        self.assertFalse(nav.switch_view(1))
        self.assertFalse(window.turn_page(1))
        nav.back(from_controller=True)
        self.assertFalse(nav.menu.get_active())
        self.assertEqual(window.view, self.View.GAMES)

        for steps, title in ((1, "Keyboard Shortcuts"), (2, "About Rommfolio")):
            nav.menu.grab_focus()
            window.input.activate()
            self.wait_for(nav.menu.get_popover().get_mapped, "open main menu")
            for _ in range(steps):
                window.input.move("down")
            window.input.activate()
            self.wait_for(lambda: window.dialogs.active is not None, title)
            dialog = self.wait_for_dialog()
            if title == "About Rommfolio":
                self.assertIsInstance(dialog, Adw.AboutDialog)
            else:
                self.assertIsInstance(dialog, Adw.ShortcutsDialog)
            nav.back(from_controller=True)
            self.wait_for(lambda: window.dialogs.active is None, "close dialog")
            self.assertEqual(window.library_grid.selection.get_selected(), 5)

        nav.menu.grab_focus()
        window.input.activate()
        self.wait_for(nav.menu.get_popover().get_mapped, "open main menu")
        self.send_input("Return")
        self.wait_for(lambda: window.view == self.View.SETTINGS, "settings page")

    def test_shortcuts_respect_editable_focus_and_modal_windows(self):
        from rommfolio.ui.gtk import Adw

        window = self.window
        search = window.games_view.search_entry
        search.set_text("SNES")
        self.send_input("Ctrl+f")
        self.wait_for(lambda: search.get_selection_bounds() == (0, 4), "selected search text")
        self.assertIs(window.input.focused_search_control(), search)
        for key in ("q", "e", "[", "]", "Ctrl+a"):
            self.send_input(key)
        self.wait_for(lambda: search.get_text() == "qe[]" and search.get_selection_bounds() == (0, 4),
                      "normal text editing")
        window.turn_page = Mock()
        window.games_view.jump_to_edge = Mock()
        for key in ("PageUp", "PageDown", "Ctrl+Home", "Ctrl+End", "Ctrl+PageDown"):
            self.send_input(key)
        self.send_input("Ctrl+,")
        self.wait_for(lambda: window.dialogs.active is not None, "preferences")
        self.assertIs(self.wait_for_dialog(), window.settings_view.dialog)
        window.turn_page.assert_not_called()
        window.games_view.jump_to_edge.assert_not_called()
        self.send_input("Ctrl+f")
        self.send_input("Ctrl+Shift+/")
        self.send_input("Ctrl+w")
        self.wait_for(lambda: window.view == self.View.GAMES, "return to search")
        self.assertIs(window.input.focused_search_control(), search)
        self.assertEqual(search.get_text(), "qe[]")

        self.send_input("Ctrl+Shift+/")
        self.wait_for(lambda: window.dialogs.active is not None, "shortcuts")
        self.assertIsInstance(self.wait_for_dialog(), Adw.ShortcutsDialog)
        self.send_input("Alt+Left")
        self.wait_for(lambda: window.dialogs.active is None, "close shortcuts")
        self.assertIs(window.input.focused_search_control(), search)
        self.send_input("Ctrl+Shift+/")
        self.wait_for(lambda: window.dialogs.active is not None, "reopen shortcuts")
        self.send_input("Ctrl+q")
        self.wait_for(lambda: not window.get_visible(), "quit with dialog open")

    def press_button(self, code):
        event = SimpleNamespace(get_button=lambda: (True, code))
        for pressed in (True, False):
            self.window.input.controller.button(None, event, pressed)

    def test_controller_scroll_preferences_and_dialog_text(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        window.dialogs.server_changes([str(i) for i in range(100)], Mock())
        dialog = self.wait_for_dialog()
        adjustment = dialog.get_extra_child().get_vadjustment()
        self.wait_for(lambda: adjustment.get_page_size() > 0, "dialog text")
        focus = dialog.get_focus()
        window.input.scroll(0, 2)
        assert adjustment.get_value() > 0 and dialog.get_focus() == focus
        dialog.close()
        self.wait_for(lambda: window.dialogs.active is None, "dialog closed")
        window.navigation.open_preferences()
        dialog = self.wait_for_dialog()
        window.settings_view.focus_first()
        focus = dialog.get_focus()
        adjustment = focus.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
        self.wait_for(lambda: adjustment.get_page_size() > 0, "preferences")
        window.input.scroll(0, 2)
        assert adjustment.get_value() > 0 and dialog.get_focus() == focus
        viewport = focus.get_ancestor(Gtk.Viewport)
        self.wait_for(lambda: focus.compute_bounds(viewport)[1].get_y() < 0, "preference offscreen")
        window.input.move("up")
        self.wait_for(lambda: 0 <= focus.compute_bounds(viewport)[1].get_y() < viewport.get_height(),
                      "first preference revealed")

    def test_controller_scroll_details(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        detail = window.detail_view
        detail.show(GameDetail({"id": 1, "name": "Game", "fs_name": "Game", "summary": "Line\n" * 150}, "/roms",
                               InstallationResult(InstallationStatus.READY, "Ready")))
        adjustment = detail.scroll.get_vadjustment()
        self.wait_for(lambda: adjustment.get_upper() > adjustment.get_page_size() > 0, "long description")
        focus = window.get_focus()
        window.input.scroll(0, 2)
        assert adjustment.get_value() > 0 and window.get_focus() == focus

    def test_controller_top_button_toggles_sidebar(self):
        window = self.window
        nav = window.navigation
        self.wait_for(window.is_active, "controller input")
        for narrow in (False, True):
            nav.reflow(narrow)
            nav.focus_sidebar()
            self.press_button(308)
            self.wait_for(lambda: not nav.pinned.get_mapped(), "hidden sidebar")
            assert window.get_focus().is_ancestor(window.library_grid.scroll)
            self.press_button(308)
            self.wait_for(nav.pinned.get_mapped, "visible sidebar")
            assert window.get_focus() == nav.selected_row()

    def test_controller_menu_restores_focus_and_opens_preferences(self):
        window = self.window
        nav = window.navigation
        self.wait_for(window.is_active, "controller input")

        nav.selected_row().grab_focus()
        for hidden in (False, True):
            if hidden:
                nav.sidebar_button.emit("clicked")
                self.wait_for(lambda: not nav.pinned.get_mapped(), "hidden sidebar")
                window.library_grid.focus_selected()
            origin = window.get_focus()
            assert origin.is_ancestor(window.library_grid.scroll) if hidden else origin == nav.selected_row()
            self.press_button(314)  # Select
            assert not nav.menu.get_active()
            self.press_button(315)  # Start
            self.wait_for(nav.menu.get_popover().get_mapped, "controller menu")
            self.press_button(545)  # Down
            self.press_button(315 if hidden else 305)  # Start again or B
            self.wait_for(lambda origin=origin: not nav.menu.get_active() and window.get_focus() == origin,
                          "menu return")

        self.press_button(315)
        self.wait_for(nav.menu.get_popover().get_mapped, "reopened menu")
        self.press_button(545)
        self.press_button(544)  # Up to Preferences
        self.press_button(304)  # A
        self.wait_for(lambda: window.view == self.View.SETTINGS, "controller preferences")

    def test_f10_opens_the_main_menu(self):
        self.send_input("F10")
        self.wait_for(self.window.navigation.menu.get_popover().get_mapped, "main menu")
        self.send_input("Escape")
        self.wait_for(lambda: not self.window.navigation.menu.get_active(), "closed menu")

    def test_up_after_free_scroll_enters_bottom_row_then_moves_normally(self):
        window = self.window
        grid = window.library_grid
        self.resize_window(1100, 740)
        self.seed_games([dict(id=i, name=f"Game {i:03}") for i in range(24)])
        window.games_view.reset()
        window.games_view.load()
        self.wait_for(lambda: len(grid.rows) == 24 and grid.columns > 1 and window.is_active(), "grid")
        adjustment = grid.scroll.get_vadjustment()

        for list_view in (False, True):
            window.games_view.sort_controls.layout.widget.set_active(int(list_view))
            self.wait_for(lambda list_view=list_view: (grid.table is not None) == list_view
                          and grid.scroll.get_child().get_width() > 0, "layout")
            columns = 1 if list_view else grid.columns
            grid.select_and_scroll(0)
            grid.grab_focus()
            self.wait_for(lambda: adjustment.get_value() == 0 and not grid.reflow_pending, "first row")
            window.input.controller.axis(None, SimpleNamespace(get_absolute=lambda: (True, 4, 1)))
            self.wait_for(lambda: 23 in grid.visible_positions()[1]
                          and adjustment.get_value() >= adjustment.get_upper() - adjustment.get_page_size(),
                          "last row")
            window.input.controller.axis(None, SimpleNamespace(get_absolute=lambda: (True, 4, 0)))
            assert grid.selection.get_selected() == 0
            # Leave only a few pixels of the last tile visible at the bottom.
            bottom = grid.scroll.get_child().get_height()
            y = next(y for i, y, _ in grid.tile_bounds(mapped_only=True) if i == 23)
            window.input.scroll(0, (y - bottom + 3) / adjustment.get_page_size())
            self.wait_for(lambda bottom=bottom: any(i == 23 and 0 < bottom - y <= 4
                          for i, y, _ in grid.tile_bounds(mapped_only=True)), "sliver of last row")
            self.press_button(544)
            assert grid.selection.get_selected() == 23
            self.wait_for(lambda: 23 in grid.visible_positions()[1], "last row revealed")
            assert window.get_focus().is_ancestor(grid.scroll)
            self.press_button(544)
            assert grid.selection.get_selected() == 23 - columns

            # A clipped selection still provides a reference for normal movement.
            self.press_button(545)
            assert grid.selection.get_selected() == 23
            height = next(end - y for i, y, end in grid.tile_bounds(mapped_only=True) if i == 23)
            window.input.scroll(0, -height / (2 * adjustment.get_page_size()))
            self.wait_for(lambda: any(i == 23 and y < grid.scroll.get_child().get_height() < end
                                      for i, y, end in grid.tile_bounds(mapped_only=True)), "clipped last row")
            self.press_button(545)
            assert grid.selection.get_selected() == 23

    def test_triggers_pick_visible_edges_after_free_scrolling_then_page(self):
        window = self.window
        screen, grid = window.games_view, window.library_grid
        self.resize_window(1100, 740)
        self.seed_games([dict(id=i, name=f"Game {i:03}") for i in range(300)])
        screen.reset()
        screen.load()
        self.wait_for(lambda: window.is_active() and len(grid.rows) == 300, "games")
        adjustment = grid.scroll.get_vadjustment()

        def visible():
            bottom = grid.scroll.get_child().get_height()
            top = bottom - adjustment.get_page_size()
            return [i for i, y, end in grid.tile_bounds(mapped_only=True) if top <= y and end <= bottom]

        for list_view in (False, True):
            screen.sort_controls.layout.widget.set_active(int(list_view))
            self.wait_for(lambda list_view=list_view: (grid.table is not None) == list_view
                          and grid.scroll.get_child().get_width() > 0 and visible(), "results layout")
            grid.select_and_scroll(0)
            grid.grab_focus()
            self.wait_for(lambda: adjustment.get_value() == 0, "top")
            self.wait_for(lambda: 0 in visible(), "first game")
            window.input.controller.axis(None, SimpleNamespace(get_absolute=lambda: (True, 4, 1)))
            self.wait_for(lambda: adjustment.get_value() > 3 * adjustment.get_page_size() and visible(),
                          "scrolled viewport")
            window.input.controller.axis(None, SimpleNamespace(get_absolute=lambda: (True, 4, 0)))
            assert grid.selection.get_selected() == 0
            for button, edge, step in ((312, 0, -1), (313, -1, 1)):
                # Leave just three pixels of the target row in view.
                target = visible()[edge]
                y, end = next((y, end) for i, y, end in grid.tile_bounds(mapped_only=True) if i == target)
                bottom = grid.scroll.get_child().get_height()
                top = bottom - adjustment.get_page_size()
                offset = end - top - 3 if step < 0 else y - bottom + 3
                adjustment.set_value(adjustment.get_value() + offset)
                self.wait_for(lambda target=target, edge=edge: target not in visible()
                              and grid.visible_positions()[0][edge] == target, "clipped edge")
                self.press_button(button)
                assert grid.selection.get_selected() == target
                self.wait_for(lambda target=target: target in visible(), "edge revealed")
                assert window.get_focus().is_ancestor(grid.scroll)
                # A free scroll can also clip the current selection.
                adjustment.set_value(adjustment.get_value() - step * 12)
                self.wait_for(lambda target=target: target not in visible(), "clipped selection")
                self.press_button(button)
                self.wait_for(lambda target=target: target in visible(), "selection revealed")
                assert grid.selection.get_selected() == target
                self.press_button(button)
                self.wait_for(lambda target=target, step=step: grid.selection.get_selected() in visible()
                              and (grid.selection.get_selected() - target) * step > 0, "page")

    def test_keyboard_game_and_view_navigation(self):
        window = self.window
        grid = window.library_grid
        self.seed_games([dict(id=i, name=f"Game {i:03}") for i in range(100)])
        window.games_view.reset()
        window.games_view.load()
        self.wait_for(lambda: window.is_active() and len(grid.rows) == 100 and grid.visible_positions()[0], "games")
        grid.focus_selected()
        for key, index in (("Ctrl+End", 99), ("Ctrl+Home", 0)):
            self.send_input(key)
            self.wait_for(lambda index=index: grid.selection.get_selected() == index
                          and index in grid.visible_positions()[0], key)
        self.send_input("PageDown")
        self.wait_for(lambda: grid.selection.get_selected() > 0, "page down")
        self.send_input("PageUp")
        self.wait_for(lambda: grid.selection.get_selected() == grid.visible_positions()[0][0], "page up")
        self.send_input("Ctrl+PageDown")
        self.wait_for(lambda: window.view == self.View.DOWNLOADS, "Downloads")
        self.send_input("Ctrl+PageUp")
        self.wait_for(lambda: window.view == self.View.GAMES, "Games")

    def test_page_actions_are_shared_with_controller_and_respect_disabled_state(self):
        window = self.window
        window.turn_page = Mock()
        self.wait_for(window.is_active, "controller input")

        window.lookup_action("next-page").set_enabled(False)
        self.press_button(313)  # Right trigger
        self.send_input("PageDown")
        self.send_input("PageUp")
        self.wait_for(lambda: window.turn_page.called, "previous page")
        window.turn_page.assert_called_once_with(-1)
        self.press_button(312)  # Left trigger
        self.assertEqual(window.turn_page.call_count, 2)
        self.send_input("Ctrl+PageDown")
        self.wait_for(lambda: window.view == self.View.DOWNLOADS, "Downloads")
        self.assertFalse(window.lookup_action("search").get_enabled())
        self.press_button(310)  # Left bumper
        self.wait_for(lambda: window.view == self.View.GAMES, "Games")
        self.assertTrue(window.lookup_action("search").get_enabled())

    def test_detail_edges_browse_games_and_back_focuses_the_last_game(self):
        from rommfolio.ui.detail import GameDetail
        from rommfolio.ui.gtk import Gdk

        window = self.window
        detail = window.detail_view
        detail.inspect = Mock(side_effect=lambda ident, selection: GameDetail(
            {"id": ident, "fs_name": f"Game {ident}.rom"}, "/roms",
            InstallationResult(InstallationStatus.READY, "Ready")))

        grid = window.library_grid

        def wait_for_game(ident):
            self.wait_for(lambda: window.view == self.View.DETAIL and detail.current.game["id"] == ident,
                          f"game {ident} details")

        for list_view in (False, True):
            with self.subTest(list_view=list_view):
                window.games_view.sort_controls.layout.set_value(list_view)
                window.show_rows("", self.rows, 0)
                if not list_view:
                    self.wait_for(lambda: grid.columns > 2, "game layout")
                self.send_input("Down" if list_view else "Right")
                self.wait_for(lambda: grid.selection.get_selected() == 1, "arrow selects next game")
                self.send_input("Return")
                wait_for_game(1)
                window.input.move("left")
                wait_for_game(0)
                window.input.move("left")
                self.assertIs(window.view, self.View.DETAIL)
                self.assertEqual(detail.current.game["id"], 0)

                window.input.move("right")
                self.assertIs(window.get_focus(), detail.download_button)
                self.assertTrue(window.input.key_pressed(None, Gdk.KEY_Right, 0, Gdk.ModifierType(0)))
                wait_for_game(1)
                window.input.move("right")
                window.input.move("right")
                wait_for_game(2)

                self.assertTrue(window.navigation.back_button.get_mapped())
                window.navigation.back_button.emit("clicked")
                self.assertIs(window.view, self.View.GAMES)
                self.assertEqual(grid.selection.get_selected(), 2)
                self.assertTrue(window.get_focus().is_ancestor(grid.scroll))

                self.press_button(544 if list_view else 546)  # D-pad Up or Left
                self.assertEqual(grid.selection.get_selected(), 1)
                self.press_button(304)  # A
                wait_for_game(1)
                window.navigation.back()

    def test_click_selects_then_opens_once_in_both_layouts(self):
        from rommfolio.ui.detail import GameDetail
        from rommfolio.ui.gtk import Gtk

        window = self.window
        grid = window.library_grid

        def check_clicks(list_view, position, pause):
            window.games_view.sort_controls.layout.set_value(list_view)
            window.show_rows("", self.rows, 0)
            cells = grid.table.names if list_view else grid.bound_tiles

            # The grid starts with one column. Wait for the second tile to
            # move beside the first before aiming the pointer at its center.
            def laid_out():
                if position not in cells or not cells[position].widget.get_width():
                    return False
                # Back can leave the previous list allocation visible until
                # scroll_to(0) runs. Its old center may miss the row entirely.
                if list_view:
                    return grid.scroll.get_vadjustment().get_value() == 0
                return cells[position].widget.get_width() < grid.grid.get_width() / 2

            self.wait_for(laid_out, "game cell layout")
            detail = GameDetail(
                {"id": position, "fs_name": f"Game {position}.rom"}, "/roms",
                InstallationResult(InstallationStatus.READY, "Ready"))
            window.detail_view.inspect = Mock(return_value=detail)
            self.hover(cells[position].widget)
            self.wait_for(lambda: cells[position].widget.get_state_flags() & Gtk.StateFlags.PRELIGHT,
                          "pointer over another game")
            self.assertEqual(grid.selection.get_selected(), 0)
            self.send_input("click")
            if pause:
                self.wait_for(lambda: grid.selection.get_selected() == position, "first click selects")
                window.navigation.selected_row().grab_focus()
                deadline = monotonic() + Gtk.Settings.get_default().props.gtk_double_click_time / 1000
                self.wait_for(lambda: monotonic() > deadline, "double-click interval to expire")
                self.assertIs(window.view, self.View.GAMES)
                window.detail_view.inspect.assert_not_called()
            self.send_input("click")
            self.wait_for(lambda: window.view == self.View.DETAIL, "game details after second click")
            self.assertEqual(grid.selection.get_selected(), position)
            window.detail_view.inspect.assert_called_once_with(position, window.inventory.selection())

        for list_view, position in ((False, 1), (True, 2)):
            for pause in (False, True):
                with self.subTest(list_view=list_view, pause=pause):
                    check_clicks(list_view, position, pause)
                    window.navigation.back()
                    self.assertEqual(grid.selection.get_selected(), position)

    def test_restoring_games_keeps_sidebar_focus_and_restores_the_grid_focus_target(self):
        window = self.window
        rows = window.navigation.rows
        window.navigation.switch_view(1)
        self.wait_for(lambda: window.view == self.View.DOWNLOADS, "Downloads view")
        window.navigation.switch_view(-1)
        self.wait_for(lambda: window.view == self.View.GAMES, "restored games")

        grid = window.library_grid
        self.assertEqual(grid.selection.get_selected(), 5)
        self.assertEqual(window.get_focus(), rows[1])
        grid.grab_focus()  # Do not set a new focus target before entering the grid.
        tile = grid.bound_tiles[5].widget
        focus = window.get_focus()
        self.assertIsNotNone(focus)
        self.assertTrue(focus in (tile, tile.get_parent()) or focus.is_ancestor(tile),
                        f"Focus landed on {focus!r}, not the restored tile")

    def test_clicking_detail_back_returns_to_games(self):
        from rommfolio.ui.detail import GameDetail
        from rommfolio.ui.gtk import Adw

        window = self.window
        nav = window.navigation
        detail = GameDetail(
            {"id": 5, "name": "Game 5", "fs_name": "game.rom"}, "/roms",
            InstallationResult(InstallationStatus.READY, "Ready"))

        window.detail_view.show(detail)
        self.wait_for(lambda: nav.back_button.get_width() > 0, "header layout")
        assert isinstance(nav.history, Adw.NavigationView)
        assert nav.history.get_visible_page() == nav.details
        assert nav.title.get_title() == "Game 5"
        assert nav.platform_list.get_selected_row() == nav.rows[1]
        self.hover(nav.back_button)
        self.send_input("click")
        self.wait_for(lambda: window.view == self.View.GAMES, "return to games")
        assert nav.history.get_visible_page() == nav.root
        assert nav.title.get_title() == "SNES"
