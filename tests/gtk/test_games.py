import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from _catalogue_fixtures import seed_catalogue

from rommfolio.config import read_config

from ._fixtures import GtkWindowFixture, label_texts


class GtkGamesTests(GtkWindowFixture, unittest.TestCase):
    def test_tab_traverses_controls_and_leaves_game_results_in_both_directions(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        screen = window.games_view
        controls = screen.sort_controls
        grid = window.library_grid
        self.seed_games([{"id": i, "name": f"Game {i}"} for i in range(9)])
        screen.reset()
        screen.load()
        self.wait_for(lambda: screen.controls.get_width() > 0 and grid.scroll.get_height() > 0,
                      "game controls and results")
        for list_view in (False, True):
            with self.subTest(list_view=list_view):
                controls.layout.widget.set_active(int(list_view))
                self.wait_for(lambda list_view=list_view: (grid.table is not None) == list_view
                              and grid.scroll.get_child().get_width() > 0,
                              "results layout")
                order = [screen.search_entry, screen.filters.button, controls.layout.widget]
                if list_view:
                    order.append(controls.cover_toggle)
                else:
                    order.extend((controls.menu_button, controls.order.widget, controls.size.control))
                order.extend((grid.scroll, screen.letter_rail.buttons["G"]))
                screen.search_entry.grab_focus()
                for direction, targets in ((Gtk.DirectionType.TAB_FORWARD, order[1:]),
                                           (Gtk.DirectionType.TAB_BACKWARD, reversed(order[:-1]))):
                    for target in targets:
                        window.emit("move-focus", direction)
                        focus = window.get_focus()
                        self.assertTrue(focus == target or focus.is_ancestor(target), (direction, target, focus))

    def test_grid_size_reflows_preserves_selection_and_shares_the_compact_control(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        screen, grid = window.games_view, window.library_grid
        controls = screen.sort_controls
        size = controls.size
        self.resize_window(1300, 720)
        self.seed_games([dict(id=i, name=f"Game {i:02}") for i in range(60)])
        screen.reset()
        screen.load(limit=60)
        self.wait_for(lambda: len(grid.rows) == 60 and size.scale.get_mapped()
                      and grid.artwork_width > 112, "automatic size")
        for widget in (size.scale, size.button, size.popup_scale):
            assert Gtk.test_accessible_has_property(widget, Gtk.AccessibleProperty.LABEL)
        default = grid.artwork_width
        grid.select_and_scroll(40)
        size.scale.grab_focus()
        self.send_input("Left")
        self.wait_for(lambda: grid.artwork_width < default, "keyboard adjustment")
        self.send_input("Right")
        self.wait_for(lambda: grid.artwork_width == default, "keyboard reset")
        bounds = size.scale.compute_bounds(window)[1]
        y = bounds.get_y() + bounds.get_height() / 2
        notch = bounds.get_x() + bounds.get_width() / 2
        self.move_pointer(notch, y)
        self.wait_for(lambda: size.scale.get_state_flags() & Gtk.StateFlags.PRELIGHT, "hover slider")
        self.send_input("press")
        try:
            self.move_pointer(bounds.get_x(), y)
            self.wait_for(lambda: size.scale.get_value() == -4 and abs(grid.artwork_width - default * 0.60) <= 1,
                          "drag smaller")
            assert not size.scale.get_prev_sibling().get_sensitive()
            columns = grid.columns
            self.move_pointer(bounds.get_x() + bounds.get_width(), y)
            self.wait_for(lambda: size.scale.get_value() == 4 and abs(grid.artwork_width - 1.68 * default) <= 2
                          and grid.columns < columns, "drag larger")
            assert not size.scale.get_next_sibling().get_sensitive()
        finally:
            self.send_input("release")
        self.wait_for(lambda: any(i == 40 and y >= 0 and bottom <= grid.scroll.get_height()
                                  for i, y, bottom in grid.tile_bounds(mapped_only=True)), "selected game visible")
        assert grid.selection.get_selected() == 40 and window.get_focus() == size.scale
        self.move_pointer(notch, y)
        self.send_input("press")
        self.send_input("release")
        self.wait_for(lambda: size.scale.get_value() == 0 and grid.artwork_width == default, "default notch")
        self.hover(size.scale.get_next_sibling())
        self.send_input("click")
        self.wait_for(lambda: size.popup_scale.get_value() == 1 and grid.artwork_width > default, "increase size")
        window.set_default_size(500, 600)
        self.wait_for(size.button.get_mapped, "compact control")
        size.popup_scale.set_value(-4)
        self.wait_for(lambda: grid.artwork_width == 80, "minimum cover width")
        size.popup_scale.set_value(4)
        self.wait_for(lambda: grid.columns == 1 and default < grid.artwork_width < grid.scroll.get_width()
                      and grid.artwork_width * 9 // 8 < grid.scroll.get_height(), "large cover fits compact grid")
        size.popup_scale.set_value(0)
        self.wait_for(lambda: window.input.focused_sort_button() == size.button, "compact focus")
        window.input.activate()
        self.wait_for(lambda: window.get_focus() == size.popup_scale, "slider focus")
        window.input.move("right")
        size.popup_scale.get_prev_sibling().emit("clicked")
        assert size.scale.get_value() == 0
        window.input.move("right")
        window.navigation.back(from_controller=True)
        self.wait_for(lambda: not size.popover.get_mapped() and window.input.focused_sort_button() == size.button,
                      "focus returns to size button")
        self.wait_for(lambda: not window.tasks.pending(("preference", "grid size")), "size saved")
        assert read_config(window.config_file)["grid_size"] == 1
        window.input.activate()
        self.wait_for(size.popover.get_mapped, "reopened slider")
        self.send_input("Escape")
        self.wait_for(lambda: not size.popover.get_mapped() and window.input.focused_sort_button() == size.button,
                      "Escape restores focus")
        self.wait_for(lambda: screen.letter_rail.selected == "G", "visible letters after grid resize")
        window.input.move("down")
        assert window.input.focused_letter_button() is not None
        window.input.move("left")
        assert window.get_focus().is_ancestor(grid.scroll) and grid.selection.get_selected() == 40
        controls.layout.widget.set_active(1)
        assert not size.widget.get_visible()
        controls.layout.widget.set_active(0)
        assert size.widget.get_visible() and size.popup_scale.get_value() == 1

    def test_grouped_toolbar_preserves_browsing_across_resizes(self):
        from rommfolio.romm.browsing import GROUPED_TITLE
        from rommfolio.ui.gtk import Gtk
        from rommfolio.ui.styles import FOCUS_CSS

        window = self.window
        # The application's letter rail is narrower than unstyled GTK buttons.
        display = window.get_display()
        provider = Gtk.CssProvider()
        provider.load_from_string(FOCUS_CSS)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, provider)
        screen = window.games_view
        grid = window.library_grid
        controls = screen.sort_controls
        self.seed_games([dict(id=i, name=f"Alpha {i}", metadatum={"genres": ["Sport"]}) for i in range(3)])
        screen.reset()
        controls.set_preferences(GROUPED_TITLE, True)
        screen.load(filters={"genres": "Sport"})
        self.wait_for(lambda: len(grid.rows) == 3, "grouped games")
        grid.selection.set_selected(1)
        controls.order.widget.grab_focus()
        focus = window.get_focus()

        def laid_out():
            toolbar = controls.toolbar
            ok, order = controls.order.widget.compute_bounds(toolbar)
            return (ok and window.get_width() == width and order.get_width() > 0
                    and window.get_focus() == focus and window.get_height() == 480
                    and order.get_y() == 0
                    and order.get_y() + order.get_height() <= toolbar.get_height())

        for width in (420, 550, 1200):
            window.set_default_size(320 if width == 420 else width, 320)
            self.wait_for(laid_out, f"Games toolbar at {width}px")
            self.assertLessEqual(controls.widget.measure(Gtk.Orientation.HORIZONTAL, -1).minimum,
                                 controls.toolbar.get_width())
            order = controls.order.widget.compute_bounds(controls.toolbar)[1]
            for button in (controls.layout.widget, controls.menu_button):
                self.assertEqual(button.compute_bounds(controls.toolbar)[1].get_y(), order.get_y())
            self.assertLessEqual(order.get_x() + order.get_width(), controls.toolbar.get_width())
            self.assertEqual(controls.preferences, (GROUPED_TITLE, True))
            self.assertEqual(screen.listing.applied_filters, {"genres": "Sport"})
            self.assertEqual(grid.selection.get_selected(), 1)

    def test_platform_opens_with_empty_model_and_sort_replaces_only_results(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        first_batch = Event()
        sorted_batch = Event()
        self.addCleanup(first_batch.set)
        self.addCleanup(sorted_batch.set)

        reads = self.delay_pages(first_batch, sorted_batch)
        window.client = SimpleNamespace(server="romm.example")
        seed_catalogue(window.client, [dict(id=1, name="Alpha"), dict(id=2, name="Beta")])
        window.platforms = [{"id": 1, "title": "NES", "count": 2}]
        window.hidden_platforms = set()
        window.navigation.open_games(1)
        self.wait_for(lambda: reads.call_count == 1, "first query")
        self.assertEqual(grid.selection.get_n_items(), 0)
        self.assertEqual(window.view, self.View.GAMES)
        self.assertEqual(window.navigation.title.get_title(), "NES")
        self.assertEqual(grid.rows, [])
        self.assertEqual(window.status_bar.get_message(), "")

        first_batch.set()
        self.wait_for(lambda: len(grid.rows) == 2, "first game batch")
        self.assertEqual([row["id"] for row in grid.rows], [1, 2])

        window.status_bar.set_message("Existing status")
        screen.sort_controls.order.widget.set_active(1)
        self.wait_for(lambda: reads.call_count == 2, "sort request")
        self.assertEqual(window.view, self.View.GAMES)
        self.assertTrue(screen.sort_controls.widget.get_sensitive())
        self.assertEqual(window.status_bar.get_message(), "Existing status")
        self.assertEqual([row["id"] for row in grid.rows], [1, 2])

        sorted_batch.set()
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2, 1], "sorted cells")
        self.assertEqual(window.status_bar.get_message(), "Existing status")

    def test_saved_list_layout_loads_metadata_in_place(self):
        window = self.window
        grid = window.library_grid
        ready = Event()
        self.addCleanup(ready.set)
        cover = str(Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png")

        reads = self.delay_pages(ready)
        window.client = SimpleNamespace(server="romm.example")
        self.enterContext(patch("rommfolio.romm.artwork.cached_cover",
                                side_effect=lambda file: cover if file.name == "1" else None))
        seed_catalogue(window.client, [dict(id=1, name="Alpha", path_cover_small="/cover.png")])
        window.platforms = [{"id": 1, "title": "NES", "count": 1}]
        window.hidden_platforms = set()
        window.games_view.restore_preferences({"games_layout": "list"})
        window.navigation.open_games(1)
        self.wait_for(lambda: reads.call_count == 1 and grid.table.widget.get_height() > 0,
                      "initial list view headers")
        table = grid.table
        model = grid.selection.get_model()
        self.assertEqual(model.get_n_items(), 0)
        self.assertEqual(grid.rows, [])
        self.assertFalse(table.names)

        ready.set()
        self.wait_for(lambda: 0 in table.names and table.names[0].picture.get_paintable() is not None,
                      "list row and cover")
        self.assertIs(grid.table, table)
        self.assertIs(grid.selection.get_model(), model)

        toggle = window.games_view.sort_controls.cover_toggle
        height = table.names[0].widget.get_height()
        toggle.grab_focus()
        # GTK may dispatch a queued frame before the toggle finishes activating.
        cover_states = []
        with patch.object(grid.artwork, "load", side_effect=lambda *a, **kw: cover_states.append(grid.list_covers)):
            window.input.activate()
            self.wait_for(lambda: 0 in table.names and table.names[0].picture is None
                          and 0 < table.names[0].widget.get_height() < height, "compact list")
            grid.update_artwork()
            assert False not in cover_states
        self.wait_for(lambda: not window.tasks.pending(("preference", "list cover art")), "saved cover setting")
        config = read_config(window.config_file)
        assert config["list_covers"] is False
        window.games_view.restore_preferences({"games_layout": "list"})
        self.wait_for(lambda: 0 in table.names and table.names[0].picture is not None
                      and table.names[0].picture.get_paintable() is not None, "restored list cover")
        window.games_view.restore_preferences({**config, "games_layout": "list"})
        assert not toggle.get_active()
        assert grid.selection.get_model() is model

    def test_game_list_shares_extra_width_without_squeezing_narrow_columns(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        grid = window.library_grid
        title = "A particularly long game title " * 12
        self.seed_games([dict(id=1, name=title), dict(id=2, name="Beta")])
        window.set_default_size(1500, 700)
        screen = window.games_view
        screen.reset()
        screen.sort_controls.layout.set_value(True)
        screen.load()
        self.wait_for(lambda: grid.table and 0 in grid.table.names and grid.scroll.get_width() > 1000, "list")
        window.navigation.sidebar_button.emit("clicked")
        table = grid.table
        viewport = grid.scroll.get_hadjustment()
        cell = table.names[0]
        self.wait_for(lambda: viewport.get_page_size() > 1300 and 450 < cell.widget.get_width() <= 500,
                      "capped Title column")
        assert cell.title.get_layout().is_ellipsized()
        assert cell.title.get_tooltip_text() == title
        assert viewport.get_upper() == viewport.get_page_size()
        region = table.text_cells["regions"][0].get_child()
        wide = region.get_width()

        table.widget.sort_by_column(table.columns["regions"], Gtk.SortType.ASCENDING)
        self.wait_for(lambda: screen.browser.preferences == ("regions", False), "region sort")
        settled = Event()
        grid.after_layout(settled.set)
        self.wait_for(settled.is_set, "sorted columns")
        assert table.text_cells["regions"][0].get_child().get_width() == wide
        region = table.text_cells["regions"][0].get_child()
        cell = table.names[0]

        window.set_default_size(1100, 700)
        self.wait_for(lambda: 900 < viewport.get_page_size() < 1100 and region.get_width() < wide,
                      "resized metadata")
        minimum = sum(width for _, _, width in table.METADATA)
        expected = min(viewport.get_page_size() * 0.4, viewport.get_page_size() - minimum)
        assert abs(cell.widget.get_width() - expected) < 30

        window.set_default_size(500, 700)
        self.wait_for(lambda: viewport.get_page_size() < 500 and viewport.get_upper() > viewport.get_page_size()
                      and table.columns["regions"].get_fixed_width() == 104, "horizontal scrolling")

    def test_game_list_shows_metadata_sorts_locally_and_keeps_selection_when_toggling(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        screen = window.games_view
        grid = window.library_grid
        cover = str(Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png")
        games = [
            {"id": 1, "name": "Alpha", "regions": ["Japan"]},
            {"id": 2, "name": "Beta", "path_cover_small": "/covers/beta.png",
             "metadatum": {"first_release_date": 915148800000, "average_rating": 87.5},
             "regions": ["Europe"], "fs_size_bytes": 4_600_000,
             "created_at": "2026-01-02T18:00:00Z"},
        ]

        games[1]["hltb_metadata"] = {"main_story": 7500}
        window.client = SimpleNamespace(server="romm.example")
        self.enterContext(patch("rommfolio.romm.artwork.cached_cover",
                                side_effect=lambda file: cover if file.name == "2" else None))
        seed_catalogue(window.client, games)
        window.platforms = [{"id": 1, "title": "NES"}]
        screen.reset()
        screen.load()
        self.wait_for(lambda: window.view == self.View.GAMES, "game grid")
        grid.select_and_scroll(1)
        controls = screen.sort_controls
        layout = controls.layout
        self.assertEqual(controls.mode_menu.label.get_text(), "Sort by:")
        self.assertEqual([toggle.get_tooltip() for toggle in layout.widget.get_toggles()], ["Grid View", "List View"])
        self.assertFalse(layout.value)
        layout.widget.set_active(1)
        self.wait_for(lambda: window.view == self.View.GAMES and grid.table is not None,
                      "game list metadata")

        table = grid.table
        self.assertEqual([column.get_title() for column in table.columns.values()],
                         ["Title", "Platform", "Region", "Released", "Rating", "HLTB", "Size", "Added"])
        self.assertFalse(controls.mode_menu.widget.get_visible())
        self.assertFalse(screen.sort_controls.order.widget.get_visible())
        self.assertEqual(screen.sort_controls.buttons, (layout.widget, controls.cover_toggle))
        self.assertTrue(layout.value)
        self.assertIsNotNone(table.columns["regions"].get_sorter())
        self.assertEqual(grid.rows[grid.selection.get_selected()]["id"], 2)
        self.wait_for(lambda: 1 in table.names and table.names[1].picture.get_paintable() is not None,
                      "list cover")

        self.assertTrue({"Beta", "1999", "Europe", "88", "2h 5m", self.GLib.format_size(4_600_000), "2026-01-02", "—"}
                        .issubset(label_texts(table.widget)))
        self.wait_for(lambda: not window.tasks.pending(("preference", "game layout")), "saved layout")
        self.assertEqual(read_config(window.config_file)["games_layout"], "list")

        table.widget.sort_by_column(table.columns["fs_size_bytes"], Gtk.SortType.DESCENDING)
        self.wait_for(lambda: window.view == self.View.GAMES and screen.browser.preferences == ("fs_size_bytes", True),
                      "game list sorted by size")
        self.assertEqual(grid.rows[0]["id"], 2)
        self.assertEqual(table.sorter.get_primary_sort_column(), table.columns["fs_size_bytes"])

        table.widget.sort_by_column(table.columns["regions"], Gtk.SortType.ASCENDING)
        self.wait_for(lambda: window.view == self.View.GAMES and screen.browser.preferences == ("regions", False),
                      "game list sorted by region")
        self.assertEqual([row["id"] for row in grid.rows], [2, 1])

        browser = screen.browser
        layout.widget.set_active(0)
        self.assertIsNone(grid.table)
        self.assertTrue(controls.mode_menu.widget.get_visible())
        self.assertTrue(screen.sort_controls.order.widget.get_visible())
        self.assertEqual(grid.rows[grid.selection.get_selected()]["id"], 2)
        self.assertIs(screen.browser, browser)

        order = screen.sort_controls.order
        self.assertEqual([toggle.get_tooltip() for toggle in order.widget.get_toggles()], ["Ascending", "Descending"])
        self.assertFalse(order.value)
        order.widget.set_active(1)
        self.wait_for(lambda: window.view == self.View.GAMES and screen.browser.preferences == ("regions", True),
                      "game grid sorted descending")
        self.assertEqual([row["id"] for row in grid.rows], [1, 2])
        self.assertTrue(order.value)
