import unittest
from unittest.mock import Mock, patch

from ._fixtures import GtkWidgetFixture, GtkWindowFixture


class GtkFilterTests(GtkWidgetFixture, unittest.TestCase):
    def test_filter_access_keys_target_distinct_fields_and_focus_hours(self):
        from rommfolio.ui.filters import GameFilterPanel
        from rommfolio.ui.gtk import Gdk

        panel = GameFilterPanel(opened=Mock(), reset=Mock(), apply=Mock())
        window = self.host(panel.split)
        panel.button.set_active(True)
        self.wait_for(panel.widget.get_mapped, "filter pane")
        keys = {}
        for field in (*panel.dropdowns.values(), panel.players, *panel.hours.values()):
            label, = field.list_mnemonic_labels()
            key = Gdk.keyval_to_lower(label.get_mnemonic_keyval())
            self.assertNotEqual(key, Gdk.KEY_VoidSymbol)
            self.assertNotIn(key, keys)
            keys[key] = label
        self.assertTrue(keys[Gdk.KEY_h].mnemonic_activate(False))
        self.assertTrue(window.get_focus().is_ancestor(panel.hours["hltb_main_story_min"]))
        self.assertTrue(keys[Gdk.KEY_u].mnemonic_activate(False))
        self.assertTrue(window.get_focus().is_ancestor(panel.hours["hltb_main_story_max"]))
        panel.close()

    def test_player_count_restores_validates_and_clears(self):
        from rommfolio.ui.filters import GameFilterPanel
        from rommfolio.ui.gtk import Gtk

        apply = Mock()
        panel = GameFilterPanel(opened=Mock(), reset=Mock(), apply=apply)
        panel.reset({"players": 3}, {})
        assert panel.players.get_text() == "3"
        announce = self.enterContext(patch.object(panel.widget, "announce"))
        panel.players.set_text("0")
        self.wait_for(lambda: panel.timer is None, "invalid group size")
        assert panel.validation_message.get_visible()
        assert Gtk.test_accessible_has_state(panel.players, Gtk.AccessibleState.INVALID)
        panel.read_filters()
        announce.assert_called_once_with(panel.validation_message.get_text(), Gtk.AccessibleAnnouncementPriority.MEDIUM)
        apply.assert_not_called()
        panel.players.set_text("2")
        self.wait_for(lambda: panel.timer is None, "group size")
        apply.assert_called_once_with({"players": 2})
        assert not panel.validation_message.get_visible()
        assert not Gtk.test_accessible_has_state(panel.players, Gtk.AccessibleState.INVALID)
        panel.players.set_text("")
        self.wait_for(lambda: panel.timer is None, "clear group size")
        apply.assert_called_with({})

    def test_apply_keeps_a_pending_choice_across_refresh_and_rejects_invalid_hours(self):
        from rommfolio.ui.filters import GameFilterPanel

        apply = Mock()
        panel = GameFilterPanel(opened=Mock(), reset=Mock(), apply=apply)
        panel.reset({}, {"genres": ["Adventure", "Strategy"]})
        panel.dropdowns["genres"].set_selected(2)
        apply.assert_called_once_with({"genres": "Strategy"})
        apply.reset_mock()
        panel.set_choices({"genres": ["Adventure"]})
        panel.hours["hltb_main_story_min"].set_text("3")
        panel.hours["hltb_main_story_max"].set_text("1")
        self.wait_for(lambda: panel.timer is None, "debounced hours")
        self.assertTrue(panel.validation_message.get_visible())
        apply.assert_not_called()

        panel.hours["hltb_main_story_max"].set_text("")
        self.wait_for(lambda: panel.timer is None, "debounced hours")
        apply.assert_called_once_with({"genres": "Strategy", "hltb_main_story_min": 10800})

    def test_length_bounds_share_one_active_filter(self):
        from rommfolio.ui.filters import GameFilterPanel

        panel = GameFilterPanel(opened=Mock(), reset=Mock(), apply=Mock())
        lower = {"hltb_main_story_min": 0}
        upper = {"hltb_main_story_max": 3600}
        for filters in (lower, upper, lower | upper):
            panel.set_active_filters(filters)
            assert panel.count.get_text() == "1"
            assert panel.dots["hltb"].get_opacity() == 1


class GtkFilterWindowTests(GtkWindowFixture, unittest.TestCase):
    def test_filter_pane_navigation_in_both_layouts_and_widths(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        games = window.games_view
        panel = games.filters
        grid = window.library_grid
        self.seed_games([dict(id=i, name=f"Alpha {i}", metadatum={"genres": ["Sport"]})
                         for i in range(100)])
        games.reset()
        games.load(limit=60)
        self.wait_for(lambda: len(grid.rows) == 100 and grid.scroll.get_height(), "games")
        assert not panel.button.get_active()

        def settle():
            ready = []
            grid.after_layout(lambda: grid.after_layout(lambda: ready.append(True)))
            self.wait_for(lambda: ready, "grid reflow")

        def popup():
            return window.get_focus().get_ancestor(Gtk.Popover)

        def press(code):
            event = Mock()
            event.get_button.return_value = True, code
            window.input.controller.button(None, event, True)
            window.input.controller.button(None, event, False)

        def check_layout(width, layout):
            games.sort_controls.layout.widget.set_active(layout)
            self.wait_for(lambda: grid.scroll.get_child().get_width() and (grid.table is not None) == bool(layout),
                          "game layout")
            settle()
            grid.selection.set_selected(3)
            adjustment = grid.scroll.get_vadjustment()
            adjustment.set_value(200)
            settle()
            assert adjustment.get_value() == 200
            initial_width = panel.split.get_width()
            rows, batch = grid.rows, grid.batch_info
            self.send_input("F9")
            dropdown = panel.dropdowns["genres"]
            self.wait_for(lambda: panel.button.get_active() and dropdown.get_sensitive()
                          and panel.widget.get_width() > 0, "filter choices")
            assert not panel.button.get_visible()
            assert window.get_focus() == panel.reset_button
            press(545)  # D-pad down
            assert window.get_focus().is_ancestor(panel.installation.widget)
            press(545)  # D-pad down
            assert window.get_focus().is_ancestor(panel.dropdowns["platform_id"])
            press(545)
            assert window.get_focus().is_ancestor(dropdown)
            self.wait_for(lambda: panel.split.get_content().get_width() <= initial_width - 300
                          or panel.split.get_collapsed(), "open split")
            self.send_input("Return")
            self.wait_for(popup, "open dropdown with Enter")
            self.wait_for(lambda: popup().get_width() > 0, "allocated popup")
            self.send_input("Escape")
            self.wait_for(lambda: not popup(), "close only dropdown")
            assert panel.button.get_active()
            press(304)  # A
            self.wait_for(popup, "open dropdown with A")
            press(305)  # B
            self.wait_for(lambda: not popup(), "close dropdown with B")
            settle()  # Let the compositor release the native popup grab before sending keyboard input.
            assert panel.button.get_active()
            if layout:
                self.send_input("Escape" if width == 420 else "F9")
            else:
                press(305)  # B
            self.wait_for(lambda: window.get_focus() == panel.button, "return to Filters")
            assert panel.button.get_visible()
            assert not panel.button.get_active()
            self.wait_for(lambda: panel.split.get_content().get_width() == initial_width, "closed split")
            settle()
            self.assertAlmostEqual(adjustment.get_value(), 200, delta=2)
            assert grid.rows is rows and grid.batch_info is batch and grid.selection.get_selected() == 3

        for width in (1200, 420):
            window.set_default_size(width, 650)
            self.wait_for(lambda width=width: window.get_width() == width
                          and panel.split.get_collapsed() == (width == 420),
                          "adaptive filter split")
            for layout in (0, 1):
                check_layout(width, layout)

    def test_live_filters_keep_focus_and_separate_empty_recovery_actions(self):
        window = self.window
        games, grid = window.games_view, window.library_grid
        panel = games.filters
        self.seed_games([dict(id=i, name=f"Quest {i}", metadatum={"genres": ["Sport"]}) for i in range(25)]
                        + [dict(id=30, name="Other", metadatum={"genres": ["Puzzle"]})])
        games.reset()
        games.open_platform(0)
        self.wait_for(lambda: grid.rows and grid.scroll.get_height(), "games")
        games.search_entry.set_text("Quest")
        self.wait_for(lambda: games.browser.search == "Quest", "search")
        self.hover(panel.button)
        self.send_input("click")
        genre = panel.dropdowns["genres"]
        self.wait_for(genre.get_sensitive, "genre choices")
        genre.grab_focus()
        genre.set_selected(panel.values["genres"].index("Puzzle"))
        self.wait_for(grid.empty.get_mapped, "no matching games")
        assert panel.dots["genres"].get_opacity() == 1
        assert window.get_focus().is_ancestor(genre)
        assert grid.empty.get_title() == "No games match this search and these filters"
        assert grid.position_summary.get_text() == "Game 0 of 0 (25 filtered out)"
        assert [button.get_label() for button in grid.empty_buttons] == ["Clear Search", "Reset Filters"]
        panel.close_button.emit("clicked")
        assert panel.button.get_tooltip_text() == "Filters: 1 active (F9)"
        grid.empty_buttons[0].grab_focus()
        window.input.move("right")
        assert window.get_focus() == grid.empty_buttons[1]
        window.input.activate()
        self.wait_for(lambda: grid.rows and not games.browser.query.filters, "search without filters")
        assert not any(dot.get_opacity() for dot in panel.dots.values())
        assert games.search_text == "Quest"
        assert grid.position_summary.get_text() == "Game 1 of 25"

    def test_empty_search_keeps_focus_and_reset_restores_the_chosen_layout(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        self.seed_games([dict(id=1, name="Alpha")])
        screen.reset()
        screen.open_platform(0)
        self.wait_for(lambda: len(grid.rows) == 1, "initial game")
        screen.search_entry.grab_focus()
        screen.search_entry.set_text("missing")
        self.wait_for(grid.empty.get_mapped, "empty game search")
        self.assertEqual(grid.empty.get_title(), "No games match this search")
        self.assertFalse(grid.scroll.get_visible())
        self.assertIs(window.input.focused_search_control(), screen.search_entry)

        layout = screen.sort_controls.layout
        layout.widget.set_active(1)
        self.assertTrue(grid.empty.get_visible())
        self.assertIs(window.input.focused_sort_button(), layout.widget)
        with patch.object(screen, "load", wraps=screen.load) as load:
            window.input.move("down")
            self.assertIs(window.get_focus(), grid.empty_buttons[0])
            window.input.activate()
            self.wait_for(lambda: grid.table.widget.get_mapped() and len(grid.rows) == 1, "clear game search")
            self.assertEqual(screen.search_entry.get_text(), "")
            self.assertIs(window.input.focused_search_control(), screen.search_entry)
            screen.apply_filters({"genres": "Missing"})
            self.wait_for(grid.empty.get_mapped, "unmatched filters")
            load.reset_mock()
            grid.empty_buttons[0].emit("clicked")
            self.wait_for(lambda: grid.table.widget.get_mapped() and len(grid.rows) == 1, "reset game list")
            load.assert_called_once_with(filters={}, live_search="")
        self.assertFalse(grid.empty.get_visible())
        self.assertIs(window.get_focus(), screen.filters.button)
