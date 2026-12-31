import unittest
from threading import Event
from types import SimpleNamespace

from ._fixtures import GtkWindowFixture


class GtkLetterNavigationTests(GtkWindowFixture, unittest.TestCase):
    def test_controller_regions_and_scrolling(self):
        window = self.window
        screen, grid = window.games_view, window.library_grid
        controls = screen.sort_controls
        self.seed_games([{"id": i, "name": f"{chr(65 + i // 10)} {i:03}"} for i in range(250)])
        screen.reset()
        screen.load()
        self.wait_for(lambda: grid.rows and screen.letter_rail.selected, "games and letters")
        rail = screen.letter_rail
        first = rail.buttons["A"]

        def stick(value):
            for axis in (3, 4):
                event = SimpleNamespace(get_absolute=lambda axis=axis: (True, axis, value))
                window.input.controller.axis(None, event)

        def fully_visible():
            bottom = grid.scroll.get_child().get_height()
            top = bottom - grid.scroll.get_vadjustment().get_page_size()
            return [i for i, y, end in grid.tile_bounds(mapped_only=True) if top <= y and end <= bottom]

        def selection_visible():
            return grid.selection.get_selected() in fully_visible()

        for width in (1100, 420):
            self.resize_window(width, 560)
            for list_view in (False, True):
                controls.layout.widget.set_active(int(list_view))
                self.wait_for(lambda list_view=list_view: (grid.table is not None) == list_view
                              and grid.scroll.get_child().get_width() > 0, "game layout")
                grid.select_and_scroll(1)
                grid.grab_focus()
                self.wait_for(selection_visible, f"initial selection {width} {list_view}")
                focus = window.get_focus()
                stick(1)
                self.wait_for(lambda: grid.scroll.get_vadjustment().get_value() > 1000,
                              f"offscreen selection {width} {list_view}")
                stick(0)
                assert not window.input.scroll_tick
                assert not selection_visible()
                if list_view and width == 420:
                    assert grid.scroll.get_hadjustment().get_value() > 0
                assert window.get_focus() == focus and grid.selection.get_selected() == 1
                # Clip the top row to a sliver. Down should reveal it, not skip it.
                adjustment = grid.scroll.get_vadjustment()
                top = grid.scroll.get_child().get_height() - adjustment.get_page_size()
                expected, end = next((i, end) for i, _, end in grid.tile_bounds(mapped_only=True) if end > top)
                window.input.scroll(0, (end - top - 3) / adjustment.get_page_size())
                self.wait_for(lambda i=expected, top=top: any(pos == i and 0 < end - top <= 4
                              for pos, _, end in grid.tile_bounds(mapped_only=True)), "sliver of top row")
                for value in (1, 0):
                    event = SimpleNamespace(get_absolute=lambda value=value: (True, 1, value))
                    window.input.controller.axis(None, event)
                assert grid.selection.get_selected() == expected
                self.wait_for(selection_visible, f"visible selection {width} {list_view}")
                assert fully_visible()[0] == expected
                assert grid.scroll.get_hadjustment().get_value() == 0
                selected = grid.selection.get_selected()
                screen.filters.button.grab_focus()
                window.input.controller.move("down")
                assert window.get_focus() == first
                window.input.controller.move("up")
                assert window.get_focus() == screen.filters.button
                controls.buttons[-1].grab_focus()
                window.input.move("down")
                assert window.input.focused_letter_button() is not None
                first.grab_focus()
                window.input.scroll(0, 2)
                assert rail.viewport.get_vadjustment().get_value() > 0
                assert window.get_focus() == first
                window.input.move("up")
                assert window.input.focused_sort_button() == controls.buttons[-1]
                window.input.move("down")
                window.input.move("left")
                assert window.get_focus().is_ancestor(grid.scroll)
                assert grid.selection.get_selected() == selected
                controls.set_preferences("regions", False)
                screen.load()
                self.wait_for(lambda: not first.get_mapped() and grid.rows, "hidden rail")
                grid.select_and_scroll(3)
                screen.filters.button.grab_focus()
                window.input.controller.move("down")
                assert window.input.focused_sort_button() == controls.layout.widget
                controls.buttons[-1].grab_focus()
                window.input.move("down")
                assert window.get_focus().is_ancestor(grid.scroll)
                assert grid.selection.get_selected() == 3
                controls.set_preferences("name", False)
                screen.load()
                self.wait_for(lambda: first.get_mapped() and rail.selected, "restored letters")

    def test_ctrl_end_and_home_reach_unloaded_games(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        self.seed_games([{"id": i, "name": f"Game {i:03}"} for i in range(200)])
        screen.reset()
        screen.load()
        self.wait_for(lambda: window.view == self.View.GAMES, "initial games")
        for key, target in (("Ctrl+End", 199), ("Ctrl+Home", 0)):
            self.send_input(key)
            self.wait_for(lambda target=target: grid.rows[grid.selection.get_selected()].get("id") == target,
                          f"selected game {target}")
            self.assertTrue(window.get_focus().is_ancestor(grid.scroll))

    def test_plain_title_jump_selects_the_tile_and_restores_letter_button_focus(self):
        window = self.window
        titles = "A" * 5 + "B" * 50 + "C" * 15
        games = [{"id": index, "name": f"{letter} {index:02d}"} for index, letter in enumerate(titles)]

        self.seed_games(games)
        screen = window.games_view
        screen.reset()
        screen.load(limit=40)
        self.wait_for(lambda: window.view == self.View.GAMES, "initial game batch")
        grid = window.library_grid
        self.assertEqual(len(grid.rows), len(games))

        buttons = screen.letter_rail.buttons
        buttons["B"].emit("clicked")
        self.assertEqual(grid.selection.get_selected(), 5)
        self.assertEqual(window.get_focus(), buttons["B"])

        buttons["C"].emit("clicked")
        self.wait_for(lambda: grid.rows[grid.selection.get_selected()].get("id") == 55, "unloaded letter target")
        self.assertEqual(window.get_focus(), buttons["C"])
        self.assertEqual(grid.selection.get_selected(), 55)

    def test_letter_jump_stops_touchpad_momentum_before_seeking(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        adjustment = grid.scroll.get_vadjustment()
        self.seed_games([{"id": i, "name": f"{'A' if i < 500 else 'Z'} {i:03}"} for i in range(600)])
        screen.reset()
        screen.load()
        self.wait_for(lambda: window.view == self.View.GAMES and adjustment.get_page_size() > 0, "games")
        self.hover(grid.scroll)
        for _ in range(5):
            before = adjustment.get_value()
            self.send_input("finger 20")
            self.wait_for(lambda before=before: adjustment.get_value() > before, "touchpad motion")
        released = adjustment.get_value()
        self.send_input("finger 0")
        self.wait_for(lambda: adjustment.get_value() > released, "kinetic scrolling")

        button = screen.letter_rail.buttons["Z"]
        button.emit("clicked")

        def jump_visible():
            if window.tasks.loading_more or screen.letter_sync_pending or grid.rows[500].get("id") != 500:
                return False
            return any(index == 500 and 0 <= top < adjustment.get_page_size()
                       for index, top, _ in grid.tile_bounds(mapped_only=True))

        self.wait_for(jump_visible, "loaded Z tile in the viewport after kinetic scrolling")
        assert grid.selection.get_selected() == 500
        assert window.get_focus() == button

    def test_scrolling_up_after_a_letter_jump_keeps_the_visible_game_in_place(self):
        window = self.window
        grid = window.library_grid
        screen = window.games_view
        target = 120
        middle = 60
        titles = "A" * middle + "M" * (target - middle) + "Z" * 80
        games = [{"id": i, "name": f"{letter} {i:03d}"} for i, letter in enumerate(titles)]

        self.seed_games(games)
        screen.reset()
        screen.listing.set_scope(0, installed_scope=False)

        def tile_top(position):
            return next((top for index, top, _ in grid.tile_bounds(mapped_only=True) if index == position), None)

        def check_layout(list_view):
            screen.sort_controls.layout.set_value(list_view)
            screen.load(limit=40)
            self.wait_for(lambda: not window.tasks.replacing and len(grid.rows) >= 40 and grid.rows[0].get("id") == 0,
                          "initial page")
            self.wait_for(lambda: not window.tasks.loading_more and grid.rows[48].get("id") == 48,
                          "first neighboring batch")
            ready = Event()
            with self.delay_pages(ready):
                screen.select_letter("Z")
                assert window.tasks.loading_more  # Don't wait for GTK layout to start the read.
                window.open_row(target)
                assert window.view == self.View.GAMES
                self.wait_for(lambda: tile_top(target) is not None and not screen.letter_sync_pending
                              and window.tasks.loading_more, "unloaded letter target")
                old_top = tile_top(target)
                ready.set()
                self.wait_for(lambda: grid.rows[target].get("id") == target
                              and grid.rows[target - 1].get("id") == target - 1
                              and not window.tasks.loading_more, "target and preceding game")
            assert abs(tile_top(target) - old_top) <= 2
            self.assertEqual(grid.selection.get_selected(), target)
            cells = grid.table.names if list_view else grid.bound_tiles
            self.assertEqual(cells[target].title.get_text(), games[target]["name"])
            self.assertEqual(grid.position_summary.get_text(), f"Game {target + 1} of {len(games)}")

            grid.select_and_scroll(96)
            grid.grab_focus()
            self.assertFalse(grid.move("up"))
            self.assertEqual(grid.selection.get_selected(), 96 - (1 if list_view else grid.columns))

            screen.select_letter("M")
            self.wait_for(lambda: grid.rows[grid.selection.get_selected()].get("id") == middle
                          and tile_top(grid.selection.get_selected()) is not None
                          and not window.tasks.loading_more, "page at M")
            self.assertTrue(window.turn_page(-1))
            self.wait_for(lambda: grid.selection.get_selected() < middle,
                          "Page Up to select a game from the previous page")

        for list_view in (False, True):
            with self.subTest(list_view=list_view):
                check_layout(list_view)

    def test_plain_title_rail_follows_selection_and_scrolling_in_both_layouts(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        titles = "AB" + "C" * 38 + "N" * 40
        games = [{"id": i, "name": f"{letter} {i:02d}"} for i, letter in enumerate(titles)]
        self.seed_games(games)
        screen.reset()

        def visible(index):
            page_top = grid.scroll.get_height() - grid.scroll.get_vadjustment().get_page_size()
            return any(position == index and top < grid.scroll.get_height() and bottom > page_top
                       for position, top, bottom in grid.tile_bounds(mapped_only=True))

        def highlighted(letter):
            return screen.letter_rail.buttons[letter].has_css_class("suggested-action")

        def check_layout(list_view):
            screen.sort_controls.layout.set_value(list_view)
            screen.sort_controls.update_layout_controls()
            screen.load(limit=41)
            self.wait_for(lambda: (grid.table is not None) == list_view and len(grid.rows) == len(games)
                          and visible(0) and not screen.letter_sync_pending, "first alphabetical game")
            screen.letter_rail.buttons["C"].emit("clicked")
            self.wait_for(lambda: screen.letter_rail.selected == "C" and not screen.letter_sync_pending,
                          "jump to C")
            assert highlighted("C")
            assert highlighted("A") == visible(0)
            assert highlighted("B") == visible(1)
            assert not highlighted("N")

            screen.letter_rail.buttons["N"].emit("clicked")
            previous = 39 if list_view else 40 - 40 % grid.columns - 1
            self.wait_for(lambda: visible(40) and not visible(previous) and highlighted("N")
                          and not screen.letter_sync_pending, "first N game in the top row")
            assert highlighted("C") == visible(39)

            grid.select_and_scroll(42)
            grid.grab_focus()
            adjustment = grid.scroll.get_vadjustment()
            self.wait_for(lambda: adjustment.get_value() > 0 and visible(42)
                          and not screen.letter_sync_pending and highlighted("N"),
                          "letter follows selected game")
            assert not highlighted("A")
            assert highlighted("C") == visible(39)

            adjustment.set_value(adjustment.get_lower())
            self.wait_for(lambda: visible(0) and highlighted("A"), "letter follows the visible games")
            self.assertEqual(grid.selection.get_selected(), 42)
            self.assertFalse(highlighted("N"))
            if list_view:
                window.input.move("right")
                self.assertIs(window.get_focus(), screen.letter_rail.buttons["A"])

        for list_view in (False, True):
            with self.subTest(list_view=list_view):
                check_layout(list_view)
