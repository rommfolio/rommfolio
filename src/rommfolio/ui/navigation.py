"""Own the library sidebar, detail navigation and routes back to previous views."""
from dataclasses import dataclass, field
from pathlib import Path

from ..romm.platform_order import GROUP_MODES
from .game_rows import GameRows
from .grid import BatchInfo
from .gtk import Adw, Gio, GLib, Gtk, Pango
from .images import artwork_loader
from .platforms import (
    ALL_GAMES_TITLE,
    INSTALLED_GAMES,
    INSTALLED_GAMES_TITLE,
    installed_only_platform,
)
from .problems import LibraryProblems
from .styles import icon_button
from .views import View

SIDEBAR_FRACTION = 0.25
PRIMARY_VIEWS = (View.GAMES, View.DOWNLOADS)


def header_content(desktop, xbox, playstation, label):
    # A homogeneous stack keeps the hit target fixed when the icon changes.
    stack = Gtk.Stack()
    stack.add_named(Gtk.Image(icon_name=desktop), "desktop")
    for style, filename in (("xbox", xbox), ("playstation", playstation)):
        path = Path(__file__).with_name(filename)
        icon = Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
        prompt = Gtk.Box(spacing=1)
        prompt.append(Gtk.Image(gicon=icon, pixel_size=28, css_classes=["controller-prompt"]))
        prompt.append(Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.END))
        stack.add_named(prompt, style)
    return stack


@dataclass
class GamesViewState:
    platform_pos: int | None
    heading: str
    rows: list[dict] | GameRows
    position: int
    batch_info: BatchInfo = field(default_factory=BatchInfo)
    installed_scope: bool = False
    scroll_value: float | None = None

    @classmethod
    def capture(cls, window):
        listing, grid = window.games_view.listing, window.library_grid
        return cls(listing.platform_pos, listing.heading, grid.rows, grid.selection.get_selected(),
                   grid.batch_info, listing.installed_scope, window.games_view.scroll_value())


class Navigation:
    def __init__(self, window):
        self.window = window
        self.detail_return = View.GAMES
        self.paused_games: GamesViewState | None = None
        self.last_library: str | int | None = None
        self.initial_game = None
        self.rows = {}
        self.platform_items = []
        self.narrow = False
        self.controller_style = None
        self.sidebar_hidden = False
        self.sidebar_resized = False

    def append_to(self, header, layout):
        self.pages = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, vexpand=True)
        self.pages.add_named(self.window.stack, View.GAMES.value)
        self.pages.add_named(self.window.downloads_view.widget, View.DOWNLOADS.value)
        self.history = Adw.NavigationView(vexpand=True)
        self.root = Adw.NavigationPage(title="Rommfolio", child=self.pages)
        self.history.add(self.root)
        self.detail_stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.detail_stack.add_named(self.window.detail_view.widget, "detail")
        self.detail_stack.add_named(self.window.removal_view.widget, "confirm-remove")
        self.details = Adw.NavigationPage(title="Game Details", child=self.detail_stack, can_pop=False)
        self.history.add(self.details)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.pinned = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.pinned.update_property([Gtk.AccessibleProperty.LABEL], ["Library"])
        sidebar.append(self.pinned)
        self.add_row(self.pinned, View.GAMES, ALL_GAMES_TITLE, "view-grid-symbolic")
        self.add_row(self.pinned, INSTALLED_GAMES, INSTALLED_GAMES_TITLE, "folder-symbolic")
        downloads = self.add_row(self.pinned, View.DOWNLOADS, "Downloads", "folder-download-symbolic")
        self.transfer_count = Gtk.Label(label="1", visible=False, css_classes=["numeric", "caption"])
        downloads.get_child().append(self.transfer_count)
        sidebar.append(Gtk.Separator())
        heading = Gtk.Box(margin_start=16, margin_end=8, margin_top=6)
        heading.append(Gtk.Label(label="Platforms", xalign=0, hexpand=True, css_classes=["heading"],
                                 ellipsize=Pango.EllipsizeMode.END))
        self.platform_sort = self.platform_sort_button()
        self.platform_sort.update_property([Gtk.AccessibleProperty.LABEL], ["Sort Platforms"])
        heading.append(self.platform_sort)
        sidebar.append(heading)
        self.icons = artwork_loader(self.window.tasks.post, self.set_icon, edge=64, workers=1)
        self.platform_list = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.platform_list.update_property([Gtk.AccessibleProperty.LABEL], ["Platforms"])
        self.platform_list.set_header_func(self.platform_header)
        self.scroll = Gtk.ScrolledWindow(child=self.platform_list, vexpand=True,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        sidebar.append(self.scroll)
        for box in (self.pinned, self.platform_list):
            box.connect("row-activated", lambda _, row: self.open_destination(row.destination))
        # Each page owns half the hit area so neither needs to draw outside its bounds.
        sidebar_overlay = Gtk.Overlay(child=sidebar)
        self.sidebar_divider = Gtk.Box(halign=Gtk.Align.END, width_request=4)
        self.sidebar_divider.set_cursor_from_name("col-resize")
        sidebar_overlay.add_overlay(self.sidebar_divider)
        overlay = Gtk.Overlay(child=layout)
        self.divider = Gtk.Box(halign=Gtk.Align.START, width_request=4)
        self.divider.set_cursor_from_name("col-resize")
        overlay.add_overlay(self.divider)
        self.content = Adw.NavigationPage(title="Rommfolio", child=overlay)
        self.split = Adw.NavigationSplitView(
            sidebar=Adw.NavigationPage(title="Library", child=sidebar_overlay),
            content=self.content, show_content=True, sidebar_width_unit=Adw.LengthUnit.PX)
        self.default_sidebar_fraction = self.split.get_sidebar_width_fraction()
        sidebar.connect("map", self.update_sidebar_limits)
        self.transfer_count.connect("notify::visible", self.update_sidebar_limits)
        self.transfer_count.connect("notify::label", self.update_sidebar_limits)
        # Track offsets on the stationary split, not the moving divider.
        drag = Gtk.GestureDrag(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        drag.connect("drag-begin", self.begin_resize)
        drag.connect("drag-update", self.resize_sidebar)
        drag.connect("drag-end", self.end_resize)
        self.resize_focus = None
        self.split.add_controller(drag)
        click = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("released", self.reset_sidebar_width)
        self.split.add_controller(click)
        click.group(drag)
        self.title = Adw.WindowTitle()
        header.set_title_widget(self.title)
        self.sidebar_content = header_content(
            "sidebar-show-symbolic", "xbox_button_color_y.svg", "playstation_button_color_triangle.svg", "Sidebar")
        self.sidebar_button = Gtk.ToggleButton(child=self.sidebar_content, css_classes=["image-button", "header-action"])
        self.sidebar_button.update_property([Gtk.AccessibleProperty.LABEL], ["Toggle Sidebar"])
        self.sidebar_button.connect("clicked", self.toggle_sidebar)
        self.split.connect("notify::show-content", self.sync_sidebar)
        header.pack_start(self.sidebar_button)
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700sp"))
        compact.connect("apply", lambda _: self.reflow(True))
        compact.connect("unapply", lambda _: self.reflow(False))
        self.window.add_breakpoint(compact)
        header.set_show_back_button(False)
        self.back_button = icon_button("go-previous-symbolic", "Back")
        self.back_button.connect("clicked", lambda _: self.back())
        header.pack_start(self.back_button)
        self.problems = LibraryProblems(self.window)
        menu = Gio.Menu()
        for label, name, callback in (
            ("_Preferences", "preferences", self.open_preferences),
            ("_Keyboard Shortcuts", "shortcuts", self.window.dialogs.show_shortcuts),
            ("_About Rommfolio", "about", self.window.dialogs.show_about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_, run=callback: run())
            self.window.add_action(action)
            menu.append(label, f"win.{name}")
        self.menu_content = header_content(
            "open-menu-symbolic", "xbox_button_menu.svg", "playstation5_button_options.svg", "Menu")
        self.menu = Gtk.MenuButton(child=self.menu_content, tooltip_text="Main Menu",
                                   menu_model=menu, primary=True, css_classes=["flat", "header-action"])
        self.menu.update_property([Gtk.AccessibleProperty.LABEL], ["Main Menu"])
        self.menu_origin = None
        self.menu.get_popover().connect("closed", self.menu_closed)
        header.pack_end(self.menu)
        self.problem_slot = Gtk.Box()
        self.problem_slot.append(self.problems.button)
        header.pack_end(self.problem_slot)

    def restore_prompts(self, config):
        self.set_prompts(config.get("button_prompts"))

    def set_prompts(self, value):
        for panel in (self.window.setup_view, self.window.settings_view):
            menu = panel.button_prompts
            menu.set_value(value if isinstance(value, str) and value in menu.choices else "automatic")
        self.update_prompts()

    def show_prompts(self, style):
        self.controller_style = style
        self.update_prompts()

    def update_prompts(self):
        choice = self.window.settings_view.button_prompts.value
        mode = self.controller_style if choice == "automatic" else choice
        if not self.controller_style or choice == "disabled":
            mode = "desktop"
        self.sidebar_content.set_visible_child_name(mode)
        self.menu_content.set_visible_child_name(mode)

    def open_menu(self):
        self.menu_origin = self.window.get_focus()
        self.menu.popup()

    def menu_closed(self, _popover):
        self.menu_origin = None

    def platform_sort_button(self):
        menu = Gio.Menu()
        for name, title, choices in (
            ("platform-group", "Group By", GROUP_MODES),
            ("platform-direction", "Order", {"asc": "Ascending", "desc": "Descending"}),
        ):
            section = Gio.Menu()
            action = Gio.SimpleAction.new_stateful(
                name, GLib.VariantType.new("s"), GLib.Variant("s", next(iter(choices))))
            action.connect("change-state", self.change_platform_order)
            self.window.add_action(action)
            for value, label in choices.items():
                section.append(label, f"win.{name}::{value}")
            menu.append_section(title, section)
        return Gtk.MenuButton(icon_name="view-sort-ascending-symbolic", tooltip_text="Sort Platforms",
                              menu_model=menu, css_classes=["flat"])

    def set_platform_order(self, group, descending):
        self.window.lookup_action("platform-group").set_state(GLib.Variant("s", group))
        self.window.lookup_action("platform-direction").set_state(GLib.Variant("s", "desc" if descending else "asc"))
        icon = "view-sort-descending-symbolic" if descending else "view-sort-ascending-symbolic"
        self.platform_sort.set_icon_name(icon)

    def change_platform_order(self, action, value):
        group, descending = self.window.platforms_view.order
        if action.get_name() == "platform-group":
            group = value.unpack()
        else:
            descending = value.unpack() == "desc"
        self.window.platforms_view.sort(group, descending)

    def active_menu(self):
        if self.window.view in (View.SETTINGS, View.SETUP):
            panel = self.window.setup_view if self.window.view == View.SETUP else self.window.settings_view
            for menu in (panel.frontend, panel.speed_unit, panel.screenshot_cache, panel.button_prompts):
                if menu and menu.button.get_active():
                    return menu.button
        return next((button for button in (self.menu, self.platform_sort) if button.get_active()), None)

    @staticmethod
    def platform_header(row, previous):
        if row.section and (previous is None or row.section != previous.section):
            row.set_header(Gtk.Label(label=row.section, xalign=0, margin_start=10, margin_top=6,
                                     ellipsize=Pango.EllipsizeMode.END, css_classes=["dim-label", "caption"]))
        else:
            row.set_header(None)

    def add_row(self, box, key, title, icon, section=None):
        child = Gtk.Box(spacing=10)
        child.append(Gtk.Image(icon_name=icon))
        child.append(Gtk.Label(label=title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        row = Gtk.ListBoxRow(child=child, tooltip_text=title)
        if key != View.DOWNLOADS:
            row.count = Gtk.Label(xalign=1, css_classes=["dim-label", "caption", "numeric"])
            child.append(row.count)
        row.destination = key
        row.section = section
        box.append(row)
        self.rows[key] = row
        return row

    def set_icon(self, platforms, index, texture, cancel):
        if texture is not None and not cancel.is_set():
            row = self.rows[platforms[index]["id"]]
            row.get_child().get_first_child().set_from_paintable(texture)

    def set_platforms(self, platforms):
        hidden = self.window.hidden_platforms
        items = [(p["id"], p["title"], p.get("section"), p.get("icon_slugs"),
                  p["id"] in hidden, installed_only_platform(p, hidden)) for p in platforms]
        if (items == self.platform_items and self.icons.client is self.window.client
                and self.icons.revision == getattr(self.window.client, "catalogue_revision", None)):
            self.update_platform_counts(platforms)
            return
        focus = self.window.get_focus()
        focused = next((key for key, row in self.rows.items() if row == focus), None)
        for key, *_ in self.platform_items:
            self.platform_list.remove(self.rows.pop(key))
        self.platform_items = items
        icons = [dict(p, available=not installed_only_platform(p, hidden)) for p in platforms]
        self.icons.load(self.window.client, icons, repair=self.window.connection_view.artwork_ready)
        for key, title, section, _, is_hidden, installed_only in items:
            row = self.add_row(self.platform_list, key, title, "applications-games-symbolic", section)
            child = row.get_child()
            if installed_only:
                title_label = row.count.get_prev_sibling()
                title_label.add_css_class("rommfolio-platform-hidden")
                reason = ("This platform is hidden in Preferences." if is_hidden else
                          "There are no games in the server catalogue for this platform.")
                description = f"Only installed games are shown. {reason}"
                row.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
                icon = Gtk.Image(icon_name="folder-symbolic", tooltip_text=description)
                child.insert_child_after(icon, title_label)
        self.update_platform_counts(platforms)
        self.select_row()
        if focused in self.rows:
            self.rows[focused].grab_focus()

    def update_platform_counts(self, platforms):
        counts = self.window.platforms_view.counts
        self.rows[INSTALLED_GAMES].count.set_label(f"{sum(counts.values()):,}")
        catalogue = 0
        for platform in platforms:
            key = platform["id"]
            installed = counts.get(key, 0)
            total = platform.get("catalogue_count", platform.get("count"))
            if key not in self.window.hidden_platforms and catalogue is not None:
                catalogue = catalogue + total if total is not None else None
            label = self.rows[key].count
            text = f"{installed} / {total if total is not None else '—'}"
            if label.get_label() == text:
                continue
            label.set_label(text)
            description = f"{installed} installed, {total} in catalogue" if total is not None else f"{installed} installed"
            label.set_tooltip_text(description)
            label.update_property([Gtk.AccessibleProperty.LABEL], [description])
        self.rows[View.GAMES].count.set_label(f"{catalogue:,}" if catalogue is not None else "—")
        self.update_sidebar_limits()

    def destination(self):
        if self.active_view() == View.DOWNLOADS:
            return View.DOWNLOADS
        listing = self.window.games_view.listing
        if listing.platform_pos is not None and self.window.platforms:
            return listing.platform_id
        return INSTALLED_GAMES if listing.installed_scope else View.GAMES

    def selected_row(self):
        return self.rows.get(self.destination(), self.rows[View.GAMES])

    def select_row(self):
        row = self.selected_row()
        for box in (self.pinned, self.platform_list):
            box.select_row(row if row.get_parent() == box else None)

    def update_sidebar_limits(self, *_):
        def natural(widget):
            return widget.measure(Gtk.Orientation.HORIZONTAL, -1).natural

        # Row measurements exclude the surrounding list padding.
        pinned = natural(self.pinned)
        padding = pinned - max(map(natural, self.pinned))
        # Reuse a pinned row's icon and margins even before platforms load.
        games = self.rows[View.GAMES]
        title = games.count.get_prev_sibling()
        platform = (natural(games) - natural(title) - natural(games.count) + padding
                    + title.create_pango_layout("SNES").get_pixel_size()[0]
                    + self.transfer_count.create_pango_layout("1000 / 1000").get_pixel_size()[0])
        sidebar = self.split.get_sidebar()
        minimum, preferred, *_ = sidebar.measure(Gtk.Orientation.HORIZONTAL, -1)
        minimum = max(minimum, pinned, platform)
        self.split.set_min_sidebar_width(minimum)
        self.sidebar_natural_width = max(minimum, preferred, natural(self.platform_list))
        self.apply_sidebar_limit()

    def apply_sidebar_limit(self):
        maximum = self.sidebar_natural_width
        if not self.sidebar_resized:
            # Leave extra space between platform names and counts when the quarter-width allows.
            maximum += 12
        elif self.split.get_sidebar_width_fraction() <= SIDEBAR_FRACTION:
            maximum = GLib.MAXINT
        self.split.set_max_sidebar_width(maximum)

    def on_divider(self, x, y):
        return self.split.pick(x, y, Gtk.PickFlags.DEFAULT) in (self.sidebar_divider, self.divider)

    def reset_sidebar_width(self, _, presses, x, y):
        if presses == 2 and self.on_divider(x, y):
            self.sidebar_resized = False
            self.split.set_sidebar_width_fraction(self.default_sidebar_fraction)
            self.update_sidebar_limits()

    def begin_resize(self, drag, x, y):
        if not self.on_divider(x, y):
            drag.set_state(Gtk.EventSequenceState.DENIED)
            return
        drag.set_state(Gtk.EventSequenceState.CLAIMED)
        self.update_sidebar_limits()
        self.resize_start = self.split.get_sidebar().get_width()
        self.resize_focus = self.window.get_focus()

    def end_resize(self, *_):
        # Content breakpoints can move focus to search during allocation.
        focus, self.resize_focus = self.resize_focus, None
        if focus is not None and focus.get_mapped() and self.window.get_focus() != focus:
            focus.grab_focus()

    def resize_sidebar(self, drag, dx, _dy):
        if self.split.get_collapsed():
            return
        split = self.split
        minimum = split.get_min_sidebar_width()
        # Even an unusually long title must leave room for the content and divider.
        content_min = self.content.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
        maximum = max(self.sidebar_natural_width, split.get_width() * SIDEBAR_FRACTION)
        maximum = min(maximum, split.get_width() - content_min - 1)
        if split.get_direction() == Gtk.TextDirection.RTL:
            dx = -dx
        width = max(minimum, min(maximum, self.resize_start + dx))
        split.set_sidebar_width_fraction(width / split.get_width())
        self.sidebar_resized = True
        self.apply_sidebar_limit()

    def sync_sidebar(self, *_):
        sidebar_only = self.split.get_collapsed() and not self.split.get_show_content()
        visible = not self.split.get_collapsed() or sidebar_only
        self.divider.set_visible(not self.split.get_collapsed())
        self.sidebar_divider.set_visible(not self.split.get_collapsed())
        self.sidebar_button.set_active(visible)
        self.sidebar_button.set_tooltip_text("Hide Sidebar" if visible else "Show Sidebar")
        page = self.split.get_sidebar() if sidebar_only else self.content
        self.title.set_title(page.get_title())
        self.back_button.set_visible(not sidebar_only and self.window.view in (View.DETAIL, View.CONFIRM_REMOVE))

    def toggle_sidebar(self, button):
        if button.get_active():
            self.focus_sidebar()
        else:
            self.split.set_show_content(True)
            if not self.narrow:
                self.sidebar_hidden = True
                self.reflow(False)

    def focus_sidebar(self, row=None):
        if self.narrow:
            self.split.set_show_content(False)
        elif self.sidebar_hidden:
            self.sidebar_hidden = False
            self.reflow(False)
        (row if row is not None else self.selected_row()).grab_focus()

    def reflow(self, narrow):
        self.narrow = narrow
        self.content.set_can_pop(narrow and self.window.view in PRIMARY_VIEWS)
        self.split.set_collapsed(narrow or self.sidebar_hidden or not self.menu.get_visible())
        self.sync_sidebar()
        self.problems.button.get_child().set_label("" if narrow else "Library Problems")

    def update(self):
        window = self.window
        active = self.active_view()
        library = active in PRIMARY_VIEWS
        self.menu.set_visible(library)
        self.problem_slot.set_visible(library)
        self.sidebar_button.set_visible(library and window.view != View.CONFIRM_REMOVE)
        self.pages.set_visible_child_name(View.DOWNLOADS.value if active == View.DOWNLOADS else View.GAMES.value)
        if library:
            self.select_row()
            destination = self.destination()
            self.last_library = destination.value if isinstance(destination, View) else destination
        title = "Rommfolio"
        if active == View.DOWNLOADS:
            title = "Downloads"
        elif active == View.GAMES:
            games = window.games_view
            title = games.listing.scope_title
            target = title if games.listing.platform_pos is None else f"{title} games"
            games.search_entry.set_placeholder_text(f"Search {target}")
            games.search_entry.update_property([Gtk.AccessibleProperty.LABEL], [f"Search {target}"])
        self.root.set_title(title)
        if window.view in (View.DETAIL, View.CONFIRM_REMOVE):
            removing = window.view == View.CONFIRM_REMOVE
            title = "Remove Local Files" if removing else window.detail_view.title.get_text()
            self.details.set_title(title)
            self.detail_stack.set_visible_child_name("confirm-remove" if removing else "detail")
            if self.history.get_visible_page() != self.details:
                self.history.push(self.details)
        elif self.history.get_visible_page() == self.details:
            self.history.pop()
        self.content.set_title(title)
        self.split.set_show_content(True)
        self.reflow(self.narrow)

    def active_view(self):
        if self.window.view in (View.DETAIL, View.CONFIRM_REMOVE):
            return self.detail_return
        return self.window.view

    def can_navigate(self):
        window = self.window
        return (window.view in (*PRIMARY_VIEWS, View.DETAIL) and window.controller_keyboard is None
                and window.dialogs.active is None)

    def open_preferences(self):
        if self.can_navigate():
            self.window.platform_settings.show()

    def open_destination(self, key, *, focus_content=True):
        window = self.window
        if not self.can_navigate():
            self.select_row()
            return
        self.split.set_show_content(True)
        if key == self.destination():
            if window.view == View.DETAIL:
                self.back()
            elif focus_content:
                window.input.focus_content(from_sidebar=True)
            return
        listing = window.games_view.listing
        if window.view == View.GAMES:
            window.games_view.remember_filters()
        if key == View.DOWNLOADS:
            # A first batch still in flight has nothing to restore.
            if self.active_view() == View.GAMES and (listing.browser.query or window.library_grid.rows):
                self.paused_games = GamesViewState.capture(window)
            window.downloads_view.show(focus_content=focus_content)
        elif self.active_view() == View.DOWNLOADS and self.paused_games and key == (listing.filter_scope or View.GAMES):
            self.resume_games(focus_content=focus_content)
        else:
            self.open_games(key)

    def restore_library(self):
        self.window.platforms_view.refresh()
        selected, self.initial_game = self.initial_game, None
        if self.last_library == View.DOWNLOADS.value:
            self.window.downloads_view.show()
            return
        key = View.GAMES if self.last_library == View.GAMES.value else self.last_library
        if key in self.rows:
            self.open_games(key, selected=selected)
        else:
            self.open_games()

    def open_games(self, key=View.GAMES, *, selected=None):
        window = self.window
        self.paused_games = None
        window.platforms = window.platforms_view.latest_platforms
        window.platforms_view.pending_platforms = None
        position = next((i for i, p in enumerate(window.platforms) if p["id"] == key), None)
        window.games_view.open_platform(position, installed_scope=key == INSTALLED_GAMES, selected=selected)

    def switch_view(self, step):
        window = self.window
        active = self.active_view()
        if not self.can_navigate() or self.active_menu() or window.input.open_sort_menu() is not None:
            return False
        window.set_focus_visible(True)
        if active == View.GAMES and step > 0:
            self.open_destination(View.DOWNLOADS, focus_content=self.split.get_collapsed())
        elif active == View.DOWNLOADS and step < 0:
            self.resume_games(focus_content=self.split.get_collapsed())
        return True

    def resume_games(self, *, focus_content=True, warning=""):
        window = self.window
        state = self.paused_games
        self.paused_games = None
        if state is not None:
            platform = window.platforms[state.platform_pos] if state.platform_pos is not None else None
            if (platform is None or state.installed_scope or window.platforms_view.counts.get(platform["id"])
                    or not installed_only_platform(platform, window.hidden_platforms)):
                listing = window.games_view.listing
                listing.set_scope(state.platform_pos, installed_scope=state.installed_scope, heading=state.heading)
                listing.refresh_badges(state=state, focus_content=focus_content, warning=warning)
                return
        window.platforms_view.refresh()
        window.platforms_view.refresh_counts()
        self.open_games()
        if warning:
            window.status_bar.set_message(warning)

    def back(self, *, from_controller=False):
        window = self.window
        if menu := self.active_menu():
            origin = self.menu_origin if menu == self.menu else None
            menu.popdown()
            if origin is not None and origin.get_mapped():
                origin.grab_focus()
            return
        if window.dialogs.blocking is not None and window.dialogs.dismiss():
            return
        if window.view == View.LOADING and window.folder_settings.cancel_folder_scan():
            return
        if window.controller_keyboard is not None:
            if from_controller and window.view == View.GAMES:
                window.controller_keyboard.accept()
            else:
                window.controller_keyboard.cancel()
            return
        if window.view == View.SETTINGS:
            window.settings_view.dialog.close()
            return
        if (sort_controls := window.input.open_sort_menu()) is not None:
            sort_controls.close_menu()
            return
        if window.games_view.filters_open():
            window.games_view.filters.back(window.get_focus())
            return
        if window.view in PRIMARY_VIEWS:
            if ((window.view == View.GAMES or self.split.get_collapsed())
                    and window.get_focus() not in self.rows.values()):
                self.focus_sidebar()
                return
            window.dialogs.confirm_quit()
            return
        window.library_grid.artwork.stop()
        if window.view == View.CONFIRM_REMOVE:
            window.view = View.DETAIL
            window.update_chrome()
            window.detail_view.remove_button.grab_focus()
            return
        if window.view == View.DETAIL and self.detail_return == View.DOWNLOADS:
            window.downloads_view.close_details()
            return
        if window.view == View.DETAIL:
            if window.tasks.loading_more:
                window.tasks.cancel_request()
            games = window.games_view
            if games.listing.installed_scope:
                games.listing.refresh_badges(state=GamesViewState.capture(window))
                return
            value = games.scroll_value()
            window.view = View.GAMES
            window.status_bar.set_message("")
            window.update_chrome()
            window.library_grid.focus_selected()
            window.library_grid.queue_artwork_update()
            games.restore_scroll(window.library_grid.rows, value)
            games.listing.refresh_badges()
        elif window.view == View.SETUP:
            window.connection_view.show()
