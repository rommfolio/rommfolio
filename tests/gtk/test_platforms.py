"""Destination selection and adaptive sidebar behavior under GTK."""
import unittest
from pathlib import Path
from unittest.mock import Mock

from ._fixtures import GtkWindowFixture, label_texts


class GtkSidebarTests(GtkWindowFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.seed_games([{"id": 1, "name": "Game", "platform_id": 1}])
        self.window.platforms = [dict(id=i, title=f"Platform {i:02}") for i in range(1, 61)]
        self.nav = self.window.navigation
        self.nav.resume_games()
        self.wait_for(lambda: self.window.library_grid.rows and self.nav.scroll.get_height(), "All Games")

    def test_header_prompts_follow_input_without_moving_controls_or_focus(self):
        from rommfolio.ui.gtk import Gtk

        window, nav = self.window, self.nav
        stacks = (nav.sidebar_content, nav.menu_content)
        buttons = (nav.sidebar_button, nav.menu)

        def positions():
            return [button.compute_bounds(window)[1].get_x() for button in buttons]

        def hover_prompt_label(stack):
            label = stack.get_visible_child().get_last_child()
            self.wait_for(lambda: label.get_width() > 0, "prompt label")
            self.hover(label)

        assert all(stack.get_visible_child_name() == "desktop" for stack in stacks)
        for command, style in (("F8", "xbox"), ("scroll", "playstation"), ("click", "xbox")):
            nav.sidebar_button.grab_focus()
            before = positions()
            window.input.controller.on_input(style)
            hover_prompt_label(nav.sidebar_content)
            self.wait_for(lambda: nav.sidebar_button.get_state_flags() & Gtk.StateFlags.PRELIGHT,
                          "pointer over sidebar toggle")
            assert all(stack.get_visible_child_name() == style for stack in stacks)
            assert positions() == before
            assert window.get_focus() == nav.sidebar_button
            self.send_input(command)
            self.wait_for(lambda: all(stack.get_visible_child_name() == "desktop" for stack in stacks), command)

        self.wait_for(nav.split.get_collapsed, "sidebar hidden by clicking its label")
        window.input.controller.on_input("xbox")
        hover_prompt_label(nav.menu_content)
        self.send_input("click")
        self.wait_for(nav.menu.get_active, "menu opened by clicking its label")
        nav.menu.popdown()

    def test_controller_sidebar_scroll(self):
        nav, window = self.nav, self.window
        adjustment = nav.scroll.get_vadjustment()
        nav.rows[1].grab_focus()
        window.input.scroll(0, 2)
        assert adjustment.get_value() > 0 and window.get_focus() == nav.rows[1]
        window.input.move("down")
        self.wait_for(lambda: adjustment.get_value() < 100, "focused platform revealed")
        assert window.get_focus() == nav.rows[2]

    def test_controller_sidebar_round_trips(self):
        nav, window = self.nav, self.window
        move = window.input.controller.move
        layout = window.games_view.sort_controls.layout.widget
        settings = window.get_settings()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        for width, dpi in ((1100, 96), (420, 96), (900, 120)):
            settings.set_property("gtk-xft-dpi", dpi * 1024)
            self.resize_window(width, 600)
            for list_view in (False, True):
                layout.set_active(int(list_view))
                self.wait_for(lambda list_view=list_view: (window.library_grid.table is not None) == list_view
                              and window.library_grid.rows, "game layout")
                nav.focus_sidebar()
                self.wait_for(nav.pinned.get_mapped, "sidebar")
                move("up")
                assert window.get_focus() == nav.rows[self.View.GAMES]
                move("right")
                move("up")
                assert window.input.focused_search_control() == window.games_view.search_entry
                self.wait_for(layout.get_mapped, "search page")
                move("left")
                self.wait_for(nav.pinned.get_mapped, "sidebar before layout")
                if nav.split.get_collapsed():
                    self.wait_for(lambda: not layout.get_mapped(), "content hidden")
                assert window.get_focus() == nav.rows[self.View.GAMES]
                move("down")
                move("right")
                assert window.input.focused_sort_button() == layout
                self.wait_for(layout.get_mapped, "layout toggle visible")
                grid_button = window.get_focus()
                move("right")
                assert window.input.focused_sort_button() == layout and window.get_focus() != grid_button
                move("left")
                assert window.get_focus() == grid_button
                move("left")
                assert window.get_focus() == nav.rows["installed-games"]
                self.wait_for(nav.pinned.get_mapped, "return to sidebar")
                assert layout.get_active() == int(list_view)
                move("down")
                move("right")
                assert window.get_focus().is_ancestor(window.library_grid.scroll)
                self.wait_for(window.library_grid.scroll.get_mapped, "results visible")
                move("left")
                assert window.get_focus() == nav.rows[self.View.DOWNLOADS]
                assert nav.selected_row() == nav.rows[self.View.GAMES]
                move("right")

    def test_pinned_destinations_stay_put_while_platforms_scroll(self):
        nav = self.nav
        search = self.window.games_view.search_entry
        assert search.get_placeholder_text() == "Search All Games"
        assert not nav.split.get_collapsed()
        assert list(label_texts(nav.pinned)) == ["All Games", "—", "Installed Games", "0", "Downloads", "1"]
        assert not nav.transfer_count.get_visible()
        assert nav.pinned.get_selected_row() == nav.rows[self.View.GAMES]
        assert self.window.games_view.browser.query.platform_id is None
        adjustment = nav.scroll.get_vadjustment()
        _, bounds = nav.rows[16].compute_bounds(nav.platform_list)
        offset = bounds.get_y() - 80
        assert offset > 0
        nav.rows[16].grab_focus()
        adjustment.set_value(offset)
        assert adjustment.get_value() == offset
        assert nav.pinned.get_mapped()
        self.send_input("Return")
        self.wait_for(lambda: self.window.games_view.browser.query is not None
                      and self.window.games_view.browser.query.platform_id == 16, "platform games")
        assert nav.platform_list.get_selected_row() == nav.rows[16]
        assert search.get_placeholder_text() == "Search Platform 16 games"
        assert nav.pinned.get_selected_row() is None
        assert adjustment.get_value() == offset
        assert self.window.input.focused_search_control() == self.window.games_view.search_entry
        self.send_input("Escape")
        self.wait_for(lambda: self.window.get_focus() == nav.rows[16], "sidebar from empty platform")
        nav.rows["installed-games"].activate()
        self.wait_for(lambda: self.window.games_view.browser.query is not None, "installed games")
        assert self.window.games_view.browser.query.installed_scope
        assert search.get_placeholder_text() == "Search Installed Games"
        assert self.window.get_focus() == self.window.library_grid.empty_buttons[0]
        assert nav.platform_list.get_selected_row() is None

    def test_platform_icon_and_restriction_follow_publication_and_visibility(self):
        window, nav = self.window, self.nav
        icon = Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png"
        window.client.platform_icon = lambda slug, fs, cancel: str(icon) if slug == "snes" else None
        platforms = window.platforms_view
        self.wait_for(lambda: not window.tasks.pending("platform-counts"), "initial platform counts")
        platforms.counts = {1: 1}
        platforms.publish([dict(id=1, title="Console", icon_slugs=("snes", None), catalogue_count=1)])
        image, _, count = nav.rows[1].get_child()
        self.wait_for(lambda: image.get_paintable() is not None, "cached platform icon")
        assert count.get_text() == "1 / 1"
        assert nav.rows[self.View.GAMES].count.get_text() == "1"
        assert nav.rows["installed-games"].count.get_text() == "1"
        platforms.counts = {}
        platforms.refresh()
        assert count.get_text() == "0 / 1"
        assert nav.rows["installed-games"].count.get_text() == "0"
        platforms.counts = {1: 1, None: 2}
        window.hidden_platforms = {1}
        platforms.refresh()
        _, _, restriction, _ = nav.rows[1].get_child()
        assert nav.rows[1].is_sensitive()
        assert "hidden" in restriction.get_tooltip_text()
        assert nav.rows[self.View.GAMES].count.get_text() == "0"
        assert nav.rows["installed-games"].count.get_text() == "3"
        window.hidden_platforms.clear()
        platforms.publish([dict(id=1, title="Console", icon_slugs=("nes", None), catalogue_count=1)])
        image, _, _ = nav.rows[1].get_child()
        assert image.get_icon_name() == "applications-games-symbolic"

    def test_platform_sort_menu_regroups_without_changing_destination_and_saves_order(self):
        from rommfolio.config import read_config

        window, nav = self.window, self.nav
        platforms = window.platforms_view
        platforms.publish([dict(id=1, title="Zeta", family_name="A"),
                           dict(id=2, title="Alpha", family_name="B"),
                           dict(id=3, title="Beta", family_name="A")])

        def order():
            return [nav.platform_list.get_row_at_index(i).destination for i in range(3)]

        assert order() == [2, 3, 1]
        nav.rows[1].activate()
        self.wait_for(lambda: window.games_view.browser.query is not None, "platform games")
        query = window.games_view.browser.query
        nav.rows[2].grab_focus()
        window.input.move("up")
        assert nav.platform_sort.get_focus_child() is not None
        window.input.activate()
        self.wait_for(nav.platform_sort.get_popover().get_mapped, "platform sort menu")
        window.input.move("down")
        window.input.activate()
        self.wait_for(lambda: not nav.platform_sort.get_active(), "family grouping")
        assert order() == [3, 1, 2]
        assert nav.rows[3].get_header().get_text() == "A"
        assert nav.rows[3].get_header().get_mapped()
        assert nav.rows[1].get_header() is None
        window.lookup_action("platform-direction").activate(self.GLib.Variant("s", "desc"))
        assert order() == [2, 1, 3]
        assert nav.platform_list.get_selected_row() == nav.rows[1]
        assert window.games_view.browser.query is query
        self.wait_for(lambda: not window.tasks.pending(("preference", "platform order")), "saved sort")
        config = read_config(window.config_file)
        assert config["platform_sort"] == {"group": "family", "descending": True}
        platforms.restore_preferences({"platform_sort": {"group": "letter"}})
        assert platforms.order == ("flat", False)
        platforms.restore_preferences(config)
        assert window.lookup_action("platform-group").get_state().unpack() == "family"
        assert window.lookup_action("platform-direction").get_state().unpack() == "desc"

    def test_keyboard_sidebar_navigation(self):
        self.check_sidebar_navigation(self.send_input)

    def test_controller_sidebar_navigation(self):
        controller = self.window.input.controller
        codes = {"Left": 546, "Right": 547, "Up": 544, "Down": 545, "Return": 304, "Escape": 305}

        def press(key):
            event = Mock()
            event.get_button.return_value = True, codes[key]
            controller.button(None, event, True)
            controller.button(None, event, False)

        self.check_sidebar_navigation(press)

    def check_sidebar_navigation(self, press):
        from _catalogue_fixtures import seed_catalogue

        from rommfolio.library.results import InstallationResult, InstallationStatus
        from rommfolio.ui.detail import GameDetail

        window, nav = self.window, self.nav
        grid, games = window.library_grid, window.games_view
        grid.prefetch = Mock(return_value=False)
        seed_catalogue(window.client, [dict(id=i, name=f"Game {i:02}", platform_id=1 + i % 2)
                                      for i in range(40)])
        window.detail_view.inspect = Mock(side_effect=lambda ident, selection: GameDetail(
            {"id": ident, "fs_name": "Game.rom"}, "/roms", InstallationResult(InstallationStatus.READY, "Ready")))

        def in_grid():
            focus = window.get_focus()
            return grid.grid.get_mapped() and focus is not None and focus.is_ancestor(grid.scroll)

        def move(key, target):
            press(key)
            self.wait_for(lambda: window.get_focus() == nav.rows[target] and nav.rows[target].get_mapped(),
                          f"{key} to {target}")

        for width in (1060, 420):
            with self.subTest(width=width):
                window.set_default_size(width, 640)
                self.wait_for(lambda width=width: window.get_width() == width and window.is_active(),
                              "window layout")
                assert nav.split.get_collapsed() == (width == 420)
                nav.open_games(1)
                self.wait_for(lambda: grid.rows and in_grid() and not grid.reflow_pending, "platform 1")
                position = grid.columns
                grid.select_and_scroll(position)
                if grid.columns > 1:
                    press("Right")
                    self.wait_for(lambda position=position: grid.selection.get_selected() == position + 1,
                                  "second column")
                    press("Left")
                self.wait_for(lambda position=position: grid.selection.get_selected() == position,
                              "first column")
                assert in_grid()
                query = games.browser.query
                move("Left", 1)
                move("Down", 2)
                move("Up", 1)
                move("Down", 2)
                assert nav.platform_list.get_selected_row() == nav.rows[1]
                assert games.browser.query is query and not window.tasks.replacing
                press("Right")
                self.wait_for(in_grid, "return to selected game")
                assert grid.selection.get_selected() == position
                move("Escape", 1)
                press("Return")
                self.wait_for(in_grid, "reactivated platform")
                assert grid.selection.get_selected() == position
                move("Left", 1)
                move("Down", 2)
                press("Return")
                self.wait_for(lambda: games.browser.query and games.browser.query.platform_id == 2 and in_grid(),
                              "activated platform 2")
                assert nav.platform_list.get_selected_row() == nav.rows[2]
                press("Return")
                self.wait_for(lambda: window.view == self.View.DETAIL, "details")
                press("Escape")
                self.wait_for(lambda: window.view == self.View.GAMES and in_grid(), "back from details")
                move("Escape", 2)

    def test_sidebar_limits_follow_visible_platforms(self):
        nav = self.nav
        nav.set_platforms([])
        minimum = nav.split.get_min_sidebar_width()
        maximum = nav.split.get_max_sidebar_width()
        nav.set_platforms([dict(id=1, title="DS"), dict(id=2, title="Platform with a particularly long name")])
        assert nav.split.get_min_sidebar_width() == minimum
        assert nav.split.get_max_sidebar_width() > maximum
        nav.set_platforms([])
        assert nav.split.get_min_sidebar_width() == minimum
        assert nav.split.get_max_sidebar_width() == maximum

    def double_click_divider(self):
        self.hover(self.nav.divider)
        self.send_input("click")
        self.send_input("click")

    def test_reset_sidebar_with_platform_name_wider_than_window(self):
        window, nav = self.window, self.nav
        window.platforms[0]["title"] = "Very long platform name " * 20
        nav.set_platforms(window.platforms)
        window.set_default_size(1200, 740)
        sidebar = nav.split.get_sidebar()
        label = nav.rows[1].get_child().get_first_child().get_next_sibling()
        self.wait_for(lambda: nav.split.get_width() == 1200 and label.get_layout().is_ellipsized(),
                      "truncated platform name")
        initial = sidebar.get_width()
        content_width = nav.content.get_width()
        self.hover(nav.divider)
        self.send_input("press")
        try:
            self.move_pointer(1100, 370)
            self.wait_for(lambda: sidebar.get_width() > 600, "sidebar wider than half the window")
        finally:
            self.send_input("release")
        self.double_click_divider()
        self.wait_for(lambda: sidebar.get_width() == initial and nav.content.get_width() == content_width,
                      "original sidebar and game pane widths")
        assert label.get_layout().is_ellipsized()
        assert nav.rows[1].get_tooltip_text() == window.platforms[0]["title"]

    def test_drag_short_sidebar_to_quarter_width(self):
        nav = self.nav
        sidebar = nav.split.get_sidebar()
        self.window.set_default_size(1440, 800)
        self.wait_for(lambda: nav.split.get_width() == 1440, "wide window")
        assert sidebar.get_width() < 360
        _, edge = nav.divider.compute_bounds(self.window)
        y = edge.get_y() + 100
        border = edge.get_x()
        assert [x for x in range(-6, 6) if nav.on_divider(border + x + 0.5, 100)] == list(range(-4, 4))
        self.move_pointer(border - 2, y)
        self.send_input("press")
        try:
            self.move_pointer(600, y)
            self.wait_for(lambda: abs(sidebar.get_width() - 360) <= 1, "quarter width")
        finally:
            self.send_input("release")
        nav.set_platforms([])
        self.window.set_default_size(1200, 800)
        self.wait_for(lambda: abs(sidebar.get_width() - 300) <= 1, "proportional sidebar")

        self.double_click_divider()
        self.wait_for(lambda: sidebar.get_width() == nav.split.get_max_sidebar_width() < 300, "compact sidebar")

    def test_drag_sidebar_with_large_text(self):
        from rommfolio.ui.gtk import Gtk

        window, nav = self.window, self.nav
        settings = window.get_settings()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        settings.set_property("gtk-xft-dpi", 120 * 1024)
        self.wait_for(lambda: not window.tasks.pending("platform-counts"), "initial platform counts")
        window.platforms[0].update(title="SNES", catalogue_count=1000)
        window.platforms_view.counts[1] = 1000
        window.platforms[1]["title"] = "Platform with a particularly long name"
        nav.set_platforms(window.platforms)
        window.set_default_size(1100, 700)
        self.wait_for(lambda: nav.split.get_width() == 1100, "large text layout")
        sidebar = nav.split.get_sidebar()
        _, bounds = nav.divider.compute_bounds(window)
        initial = sidebar.get_width()
        x = bounds.get_x() + 2
        y = bounds.get_y() + bounds.get_height() - 80
        self.move_pointer(x, y)
        self.wait_for(lambda: nav.divider.get_state_flags() & Gtk.StateFlags.PRELIGHT, "hover")
        nav.rows[self.View.GAMES].grab_focus()
        self.send_input("press")
        try:
            downloads = nav.transfer_count.get_prev_sibling()
            long = nav.rows[2].get_child().get_first_child().get_next_sibling()
            self.move_pointer(10, y)
            self.wait_for(lambda: sidebar.get_width() < initial and long.get_layout().is_ellipsized(), "narrow")
            assert not downloads.get_layout().is_ellipsized()
            assert nav.rows[1].count.get_label() == "1000 / 1000"
            assert not nav.rows[1].count.get_prev_sibling().get_layout().is_ellipsized()
            self.move_pointer(x + 500, y)
            self.wait_for(lambda: not long.get_layout().is_ellipsized(), "full platform title")
            assert abs(long.get_width() - long.measure(Gtk.Orientation.HORIZONTAL, -1).natural) <= 1
            self.move_pointer(x + 310 - initial, y)
            self.wait_for(lambda: abs(sidebar.get_width() - 310) <= 2, "chosen width")
        finally:
            self.send_input("release")
        self.wait_for(lambda: window.get_focus() == nav.rows[self.View.GAMES], "sidebar focus")
        _, edge = nav.divider.compute_bounds(window)
        self.move_pointer(edge.get_x() - 12, y)
        self.send_input("scroll")
        self.wait_for(lambda: nav.scroll.get_vadjustment().get_value() > 0, "scroll near divider")
        fraction = nav.split.get_sidebar_width_fraction()
        nav.sidebar_button.emit("clicked")
        assert not nav.divider.get_visible()
        nav.sidebar_button.emit("clicked")
        window.set_default_size(520, 600)
        self.wait_for(nav.split.get_collapsed, "compact sidebar")
        assert not nav.divider.get_visible()
        window.set_default_size(1100, 700)
        self.wait_for(nav.divider.get_mapped, "restored divider")
        assert nav.split.get_sidebar_width_fraction() == fraction
        nav.rows[self.View.GAMES].grab_focus()
        self.double_click_divider()
        self.wait_for(lambda: sidebar.get_width() == initial, "default sidebar width with long names")
        assert window.get_focus() == nav.rows[self.View.GAMES]

    def test_wide_sidebar_toggle_preserves_destination_and_keyboard_access(self):
        nav = self.nav
        nav.sidebar_button.emit("clicked")
        self.wait_for(lambda: not nav.pinned.get_mapped(), "hidden sidebar")
        assert nav.content.get_mapped()
        assert not nav.sidebar_button.get_active()
        assert nav.sidebar_button.get_tooltip_text() == "Show Sidebar"
        assert nav.title.get_title() == "All Games"
        nav.sidebar_button.emit("clicked")
        self.wait_for(nav.pinned.get_mapped, "restored sidebar")
        assert nav.pinned.get_selected_row() == nav.rows[self.View.GAMES]
        nav.sidebar_button.emit("clicked")
        self.window.library_grid.focus_selected()
        self.window.input.move("left")
        assert nav.sidebar_button.get_active()
        assert self.window.get_focus() == nav.rows[self.View.GAMES]

    def test_collapsed_sidebar_opens_downloads_and_returns_to_games(self):
        window, nav = self.window, self.nav
        window.set_default_size(420, 600)
        self.wait_for(lambda: nav.split.get_collapsed() and nav.sidebar_button.get_mapped(), "compact header")
        assert nav.split.get_show_content()
        assert not nav.sidebar_button.get_active()
        assert nav.sidebar_button.get_tooltip_text() == "Show Sidebar"
        nav.sidebar_button.emit("clicked")
        self.wait_for(lambda: nav.pinned.get_mapped() and not nav.content.get_mapped(), "sidebar")
        assert window.get_focus() == nav.rows[self.View.GAMES]
        assert nav.title.get_title() == "Library"
        assert nav.sidebar_button.get_active()
        assert nav.sidebar_button.get_tooltip_text() == "Hide Sidebar"
        window.input.move("down")
        window.input.move("down")
        assert window.view == self.View.GAMES
        assert nav.pinned.get_selected_row() == nav.rows[self.View.GAMES]
        assert window.get_focus() == nav.rows[self.View.DOWNLOADS]
        window.input.activate()
        self.wait_for(lambda: window.downloads_view.empty.get_mapped(), "Downloads")
        assert nav.split.get_show_content()
        assert not nav.sidebar_button.get_active()
        assert nav.sidebar_button.get_tooltip_text() == "Show Sidebar"
        assert nav.pinned.get_selected_row() == nav.rows[self.View.DOWNLOADS]
        nav.sidebar_button.emit("clicked")
        self.wait_for(lambda: nav.pinned.get_mapped() and not nav.content.get_mapped(), "sidebar again")
        nav.rows[self.View.GAMES].activate()
        self.wait_for(lambda: window.library_grid.grid.get_mapped(), "restored All Games")
        window.set_default_size(950, 600)
        self.wait_for(lambda: not nav.split.get_collapsed() and nav.pinned.get_mapped(), "wide sidebar")
        assert not nav.back_button.get_visible()
        assert nav.pinned.get_selected_row() == nav.rows[self.View.GAMES]
