"""Route keyboard and controller input to the active view."""
from ..controller import Controller
from .controller_keyboard import ControllerKeyboard
from .gtk import Adw, Gdk, Gio, GLib, GObject, Gtk
from .platforms import INSTALLED_GAMES
from .settings import SettingsView
from .views import View

SHORTCUTS = {
    "<Control>q": "quit", "<Control>w": "close", "<Alt>Left": "back",
    "<Control>comma": "preferences", "<Control>question": "shortcuts", "F10": "menu",
    "<Control>f": "search", "F9": "filters",
    "<Control>Home": "first-game", "<Control>End": "last-game",
    "Page_Up": "previous-page", "Page_Down": "next-page",
    "<Control>Page_Up": "previous-view", "<Control>Page_Down": "next-view",
}
GLOBAL_COMMANDS = {"quit", "close", "back"}
NAVIGATION_COMMANDS = {"first-game", "last-game", "previous-page", "next-page", "previous-view", "next-view"}

SCROLL_PAGES_PER_SECOND = 1.5

KEYS = {Gdk.KEY_Up: "up", Gdk.KEY_Down: "down",
        Gdk.KEY_Left: "left", Gdk.KEY_Right: "right"}


def aligned_with_search(origin, search, window):
    ok, bounds = origin.compute_bounds(window)
    visible, target = search.compute_bounds(window)
    center = bounds.get_y() + bounds.get_height() / 2
    return ok and visible and target.get_y() <= center <= target.get_y() + target.get_height()


def nearest_column(origin, controls, window):
    def center(widget):
        _, bounds = widget.compute_bounds(window)
        return bounds.get_x() + bounds.get_width() / 2

    x = center(origin)
    return min(controls, key=lambda control: abs(center(control) - x))


def dialog_scrollers(widget):
    # Alert responses and download actions sit outside their scrollable text.
    if isinstance(widget, Gtk.ScrolledWindow):
        yield widget
    for child in widget:
        if child.get_mapped():
            yield from dialog_scrollers(child)


def scroll_axis(adjustment, pages):
    if not pages or adjustment.get_upper() - adjustment.get_lower() <= adjustment.get_page_size():
        return False
    adjustment.set_value(adjustment.get_value() + pages * adjustment.get_page_size())
    return True


class WindowInput:
    def __init__(self, window):
        self.window = window
        self.scroll_tick = 0
        self.scrolled_focus = None
        self.sidebar_origin = None

    def attach(self):
        window = self.window
        navigation = window.navigation
        games = window.games_view
        for name, callback, scope in (
            ("quit", window.close, None),
            ("close", self.close_current, None),
            ("back", navigation.back, None),
            ("menu", navigation.open_menu, navigation.menu),
            ("toggle-sidebar", self.toggle_sidebar, navigation.sidebar_button),
            ("search", self.focus_search, games.controls),
            ("filters", lambda: games.filters.button.emit("clicked"), games.controls),
            ("first-game", lambda: games.jump_to_edge(last=False), games.controls),
            ("last-game", lambda: games.jump_to_edge(last=True), games.controls),
            ("previous-page", lambda: window.turn_page(-1), games.controls),
            ("next-page", lambda: window.turn_page(1), games.controls),
            ("previous-view", lambda: navigation.switch_view(-1), navigation.menu),
            ("next-view", lambda: navigation.switch_view(1), navigation.menu),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_, run=callback: run())
            if scope is not None:
                scope.bind_property("visible", action, "enabled", GObject.BindingFlags.SYNC_CREATE)
            window.add_action(action)

        grid_focus = Gtk.EventControllerFocus()
        grid_focus.connect("leave", self.leave_results)
        window.library_grid.scroll.add_controller(grid_focus)
        self.attach_keys(window)
        self.attach_keys(window.settings_view.dialog)
        self.controller = Controller(
            on_input=navigation.show_prompts,
            is_active=lambda: (window.dialogs.modal_window or window).is_active(),
            move=lambda direction: self.move(direction, from_controller=True),
            scroll=self.set_scroll_speed,
            activate=self.activate,
            back=lambda: navigation.back(from_controller=True),
            menu=self.toggle_menu,
            press_x=self.press_x,
            toggle_sidebar=lambda: self.shortcut("toggle-sidebar"),
            switch_tab=lambda step: window.activate_action("win.previous-view" if step < 0 else "win.next-view"),
            turn_page=lambda step: window.activate_action("win.previous-page" if step < 0 else "win.next-page"),
            reset_focus=self.reset_focus,
        )
        window.connect("notify::is-active", lambda *_: self.clear_held())

    def close_current(self):
        if not self.window.dialogs.dismiss():
            self.window.close()

    def toggle_menu(self):
        navigation = self.window.navigation
        if navigation.menu.get_active():
            navigation.back(from_controller=True)
        else:
            self.shortcut("menu")

    def toggle_sidebar(self):
        navigation = self.window.navigation
        from_sidebar = navigation.split.get_sidebar().get_focus_child() is not None
        navigation.sidebar_button.emit("clicked")
        if from_sidebar and not navigation.sidebar_button.get_active():
            self.focus_content(from_sidebar=True)

    def focus_search(self):
        search = self.window.games_view.search_entry
        search.grab_focus()
        search.select_region(0, -1)

    def attach_keys(self, widget):
        # Capture before widget defaults, but let editable and popover keys
        # propagate. Separate modal windows also route to the library's actions.
        shortcuts = Gtk.ShortcutController()
        shortcuts.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        for trigger, name in SHORTCUTS.items():
            if widget is not self.window and name not in GLOBAL_COMMANDS:
                continue
            action = Gtk.CallbackAction.new(lambda *_, command=name: self.shortcut(command))
            shortcuts.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(trigger), action))
        widget.add_controller(shortcuts)

        keys = Gtk.EventControllerKey(name="rommfolio-keys")
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.desktop_input)
        keys.connect("key-pressed", self.key_pressed)
        widget.add_controller(keys)

        click = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self.desktop_input)
        widget.add_controller(click)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES,
                                           propagation_phase=Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", self.desktop_input)
        widget.add_controller(scroll)

    def leave_results(self, *_):
        self.sidebar_origin = None

    def desktop_input(self, *_):
        self.sidebar_origin = None
        self.window.navigation.show_prompts(None)
        return False

    def shortcut(self, name):
        window = self.window
        action = window.lookup_action(name)
        if not action.get_enabled():
            return False
        if name not in GLOBAL_COMMANDS:
            navigation = window.navigation
            if (window.dialogs.active is not None or window.controller_keyboard is not None
                    or navigation.active_menu() or self.open_sort_menu() is not None):
                return False
            if name == "filters":
                button = window.games_view.filters.button
                if not button.is_sensitive():
                    return False
            elif name != "menu" and window.games_view.filters.focused():
                return False
            if name in ("menu", "preferences", "shortcuts") and not navigation.menu.get_visible():
                return False
            if name in NAVIGATION_COMMANDS and isinstance(window.get_focus(), Gtk.Editable):
                return False
        action.activate(None)
        return True

    def close(self):
        self.controller.close()

    def focused_destination(self):
        window = self.window
        navigation = window.navigation
        focus = window.get_focus()
        return next((view for view, button in navigation.rows.items() if focus == button), None)

    def active_sort_controls(self):
        window = self.window
        if window.view == View.GAMES:
            return window.games_view.sort_controls

    def open_sort_menu(self):
        controls = self.active_sort_controls()
        if controls is not None and controls.menu_is_open():
            return controls

    def sort_row_buttons(self):
        controls = self.active_sort_controls()
        if controls is None:
            return ()
        return controls.buttons

    def focused_sort_button(self):
        window = self.window
        focus = window.get_focus()
        if focus is not None:
            return next((button for button in self.sort_row_buttons()
                         if focus == button or focus.is_ancestor(button) is True), None)

    def search_controls(self):
        window = self.window
        if window.view == View.GAMES:
            games = window.games_view
            if not games.filters.button.get_visible():
                return (games.search_entry,)
            return games.search_entry, games.filters.button
        return ()

    def active_search_entry(self):
        controls = self.search_controls()
        return controls[0] if controls else None

    def focused_search_control(self):
        return SettingsView.focused_control(self.window.get_focus(), self.search_controls())

    def focused_letter_button(self):
        window = self.window
        games = window.games_view
        if window.view == View.GAMES and games.letter_rail.selected is not None:
            focus = window.get_focus()
            if focus in games.letter_rail.buttons.values():
                return focus

    def focus_content(self, *, from_sidebar=False):
        window = self.window
        if window.view == View.DOWNLOADS:
            window.downloads_view.return_to_row()
        elif window.view == View.DETAIL:
            window.detail_view.scroll.grab_focus()
        elif window.view == View.GAMES:
            grid = window.library_grid
            if from_sidebar and grid.rows:
                grid.focus_selected()
            elif from_sidebar and grid.empty.get_visible() and grid.empty.get_child():
                grid.empty_buttons[0].grab_focus()
            else:
                window.games_view.search_entry.grab_focus()

    def scroll_regions(self, focus, dialog):
        widget = focus
        found = False
        while widget and widget != dialog:
            if isinstance(widget, Gtk.Popover):
                return
            if isinstance(widget, Gtk.ScrolledWindow):
                found = True
                yield widget
            widget = widget.get_parent()
        if found:
            return
        window = self.window
        if dialog:
            yield from dialog_scrollers(dialog)
        elif window.view == View.CONFIRM_REMOVE:
            yield window.removal_view.scroll
        elif focus and focus.is_ancestor(window.navigation.split.get_sidebar()):
            yield window.navigation.scroll
        elif window.view == View.DOWNLOADS:
            yield window.downloads_view.scroll

    def set_scroll_speed(self, x, y):
        self.scroll_speed = x, y
        if x or y:
            if not self.scroll_tick:
                self.last_scroll_time = GLib.get_monotonic_time()
                self.scroll_tick = self.window.add_tick_callback(self.scroll_frame)
        elif self.scroll_tick:
            self.window.remove_tick_callback(self.scroll_tick)
            self.scroll_tick = 0

    def scroll_frame(self, _widget, clock):
        now = clock.get_frame_time()
        # Limit catch-up after a stall.
        seconds = min(0.05, max(0, now - self.last_scroll_time) / 1_000_000)
        self.last_scroll_time = now
        x, y = self.scroll_speed
        pages = SCROLL_PAGES_PER_SECOND * seconds
        self.scroll(x * pages, y * pages)
        return True

    def scroll(self, dx, dy):
        window = self.window
        dialog = window.dialogs.active
        focus = (dialog or window).get_focus()
        for region in self.scroll_regions(focus, dialog):
            # A nested horizontal strip can share vertical input with its page.
            if scroll_axis(region.get_hadjustment(), dx):
                self.scrolled_focus = focus
                dx = 0
            if scroll_axis(region.get_vadjustment(), dy):
                self.scrolled_focus = focus
                dy = 0
            if not dx and not dy:
                break

    def resume_after_scroll(self, direction, from_controller):
        window = self.window
        focus, self.scrolled_focus = self.scrolled_focus, None
        if focus != (window.dialogs.active or window).get_focus():
            return False
        grid = window.library_grid
        if focus.is_ancestor(grid.scroll):
            if grid.table is not None:
                grid.scroll.get_hadjustment().set_value(0)
            if from_controller and direction in ("up", "down") and grid.enter_visible_row(direction):
                window.set_focus_visible(True)
                return True
            grid.focus_selected()
            return False
        viewport = focus.get_ancestor(Gtk.Viewport)
        while viewport:
            viewport.scroll_to(focus, None)
            viewport = viewport.get_parent().get_ancestor(Gtk.Viewport)
        return False

    def move(self, direction, *, from_controller=False):
        if self.scrolled_focus is not None and self.resume_after_scroll(direction, from_controller):
            return
        window = self.window
        games = window.games_view
        navigation = window.navigation
        if (dialog := window.dialogs.blocking) is not None:
            if dialog is window.dialogs.modal_window and direction in ("left", "right"):
                window.dialogs.move_screenshot(1 if direction == "right" else -1)
                return
            gtk_direction = getattr(Gtk.DirectionType, direction.upper())
            dialog.get_root().set_focus_visible(True)
            if dialog is navigation.problems.dialog and navigation.problems.confirmation is not None:
                navigation.problems.confirmation.move(direction)
                return
            focus = dialog.get_focus()
            if isinstance(focus, Gtk.ListBoxRow) and direction == "right":
                focus.activate()
                return
            if isinstance(focus, Gtk.ListBoxRow) and direction in ("up", "down"):
                rows = focus.get_parent()
                index = focus.get_index() + (1 if direction == "down" else -1)
                if index >= 0 and (target := rows.get_row_at_index(index)) is not None:
                    rows.select_row(target)
                    target.grab_focus()
                    return
            dialog.child_focus(gtk_direction)
            target = dialog.get_focus()
            if target and target.get_ancestor(Gtk.Scrollbar) and focus:
                focus.grab_focus()
            return
        window.set_focus_visible(True)
        if menu := navigation.active_menu():
            menu.get_popover().child_focus(getattr(Gtk.DirectionType, direction.upper()))
            return
        if navigation.menu.get_focus_child() is not None:
            if direction == "left":
                target = navigation.problems.button
                if not target.get_visible():
                    target = navigation.back_button if navigation.back_button.get_visible() else navigation.sidebar_button
                if not from_controller or target != navigation.sidebar_button:
                    target.grab_focus()
            elif direction == "down" and not window.status_bar.focus_step(direction):
                self.focus_content()
            return
        if window.view == View.LOADING:
            if window.stack.get_visible_child_name() == "sync":
                window.connection_view.sync_panel.child_focus(getattr(Gtk.DirectionType, direction.upper()))
            return
        if window.controller_keyboard is not None:
            window.controller_keyboard.move(direction)
            return
        if games.filters.focused():
            games.filters.move(window.get_focus(), direction)
            return
        if (menu_controls := self.open_sort_menu()) is not None:
            menu_controls.move_menu(window.get_focus(), direction)
            return
        sort_controls = self.active_sort_controls()
        warning = navigation.problems.button
        if window.status_bar.widget.get_focus_child() is not None:
            if direction in ("up", "down") and not window.status_bar.focus_step(direction):
                if direction == "up":
                    if not from_controller:
                        navigation.menu.grab_focus()
                    elif warning.get_visible():
                        warning.grab_focus()
                else:
                    self.focus_content()
            return
        if window.get_focus() in (navigation.sidebar_button, navigation.back_button, warning):
            if direction == "right":
                if not from_controller:
                    navigation.menu.grab_focus()
                elif warning.get_visible():
                    warning.grab_focus()
            elif direction == "left":
                navigation.focus_sidebar()
            elif direction == "down" and not window.status_bar.focus_step(direction):
                self.focus_content()
            return
        sort = navigation.platform_sort
        sidebar_focus = sort if sort.get_focus_child() is not None else window.get_focus()
        if sidebar_focus == sort or sidebar_focus in navigation.rows.values():
            rows = list(navigation.rows.values())
            rows.insert(rows.index(navigation.rows[View.DOWNLOADS]) + 1, sort)
            index = rows.index(sidebar_focus)
            if direction == "right":
                navigation.split.set_show_content(True)
                if from_controller and sort_controls is not None:
                    # These links must work even when only one pane is allocated.
                    if sidebar_focus == navigation.rows[View.GAMES]:
                        games.search_entry.grab_focus()
                    elif sidebar_focus == navigation.rows[INSTALLED_GAMES]:
                        layout = sort_controls.layout.widget
                        layout.grab_focus()
                        layout.child_focus(Gtk.DirectionType.LEFT)
                    else:
                        self.focus_content(from_sidebar=True)
                        if window.library_grid.scroll.get_focus_child() is not None:
                            self.sidebar_origin = sidebar_focus
                elif sort_controls is not None and aligned_with_search(sidebar_focus, games.search_entry, window):
                    games.search_entry.grab_focus()
                else:
                    self.focus_content(from_sidebar=True)
            elif direction == "up" and index == 0:
                if warning.get_visible() or not from_controller:
                    navigation.split.set_show_content(True)
                    (warning if warning.get_visible() else navigation.menu).grab_focus()
            elif direction in ("up", "down"):
                index += 1 if direction == "down" else -1
                if index < len(rows):
                    rows[index].grab_focus()
            return
        if (focus := self.focused_search_control()) is not None:
            if direction == "up":
                if not from_controller:
                    navigation.focus_sidebar()
                elif not window.status_bar.focus_step("up") and warning.get_visible():
                    warning.grab_focus()
            elif from_controller and direction == "left" and focus == games.search_entry:
                navigation.focus_sidebar(navigation.rows[View.GAMES])
            elif direction == "down":
                if from_controller and focus == games.filters.button and games.letter_rail.focus_first():
                    return
                sort_controls.buttons[0].grab_focus()
            else:
                controls = self.search_controls()
                position = controls.index(focus) + (-1 if direction == "left" else 1)
                if 0 <= position < len(controls):
                    controls[position].grab_focus()
            return
        if (letter_button := self.focused_letter_button()) is not None:
            if direction == "left":
                window.library_grid.focus_selected()
            elif direction in ("up", "down"):
                moved = games.letter_rail.move(letter_button, -1 if direction == "up" else 1)
                if not moved and direction == "up":
                    if from_controller and games.filters.button.get_mapped() and games.filters.button.is_sensitive():
                        games.filters.button.grab_focus()
                    else:
                        nearest_column(letter_button, sort_controls.buttons, window).grab_focus()
            return
        sort_control = self.focused_sort_button()
        if sort_control is not None:
            if direction == "up":
                self.active_search_entry().grab_focus()
            elif direction == "down":
                rail = games.letter_rail
                if sort_control == sort_controls.buttons[-1] and rail.selected is not None and rail.focus():
                    return
                window.library_grid.focus_selected()
            elif direction in ("left", "right"):
                if sort_control == sort_controls.size.scale:
                    sort_controls.size.move(sort_control, direction)
                    return
                step = getattr(Gtk.DirectionType, direction.upper())
                if isinstance(sort_control, Adw.ToggleGroup) and sort_control.child_focus(step):
                    return
                buttons = self.sort_row_buttons()
                position = buttons.index(sort_control) + (-1 if direction == "left" else 1)
                if 0 <= position < len(buttons):
                    buttons[position].grab_focus()
                elif from_controller and position < 0:
                    navigation.focus_sidebar(navigation.rows[INSTALLED_GAMES])
            return
        if window.view in (View.SETUP, View.SETTINGS):
            panel = window.setup_view if window.view == View.SETUP else window.settings_view
            panel.move(window.get_focus(), direction)
            return
        if window.view == View.CONFIRM_REMOVE:
            window.removal_view.move(direction)
            return
        if window.view == View.DETAIL:
            detail = window.detail_view
            screenshots = detail.screenshots.controls()
            buttons = detail.action_buttons()
            focus = window.get_focus()
            if direction in ("left", "right"):
                step = 1 if direction == "right" else -1
                if focus in screenshots:
                    target = screenshots.index(focus) + step
                    if 0 <= target < len(screenshots):
                        screenshots[target].grab_focus()
                        return
                elif direction == "right" and buttons and focus not in buttons:
                    buttons[0].grab_focus()
                    return
                elif direction == "left" and focus in buttons:
                    detail.scroll.grab_focus()
                    return
                if navigation.detail_return == View.GAMES:
                    games.step_detail(step)
                return
            if focus in screenshots:
                if direction == "up" and buttons:
                    buttons[0].grab_focus()
                    return
                detail.scroll.grab_focus()
            if focus in buttons:
                target = buttons.index(focus) + (1 if direction == "down" else -1)
                if 0 <= target < len(buttons):
                    buttons[target].grab_focus()
                    return
                if direction == "down":
                    if screenshots:
                        screenshots[0].grab_focus()
                    else:
                        detail.scroll.grab_focus()
                    return
                detail.scroll.grab_focus()
            adjustment = detail.scroll.get_vadjustment()
            if direction == "up" and adjustment.get_value() <= adjustment.get_lower():
                navigation.back_button.grab_focus()
                return
            targets = buttons or screenshots
            if (direction == "down" and focus not in screenshots and targets and
                    adjustment.get_value() >= adjustment.get_upper() - adjustment.get_page_size() - 0.5):
                targets[0].grab_focus()
                return
            step = adjustment.get_step_increment()
            adjustment.set_value(adjustment.get_value() + (step if direction == "down" else -step))
            return
        if window.view == View.DOWNLOADS:
            window.downloads_view.move(direction)
            return
        if window.view != View.GAMES:
            return
        if window.get_focus() in window.library_grid.empty_buttons and direction in ("left", "right"):
            window.library_grid.empty.get_child().child_focus(getattr(Gtk.DirectionType, direction.upper()))
            return
        if direction == "left" and (window.library_grid.table is not None
                                    or window.library_grid.selection.get_selected() % window.library_grid.columns == 0):
            origin = self.sidebar_origin if from_controller else None
            navigation.focus_sidebar(origin if origin and origin.get_root() == window else None)
            return
        if direction == "right" and games.letter_rail.selected is not None:
            position = window.library_grid.selection.get_selected()
            if (window.library_grid.table is not None or
                    position % window.library_grid.columns == window.library_grid.columns - 1 or
                    position == len(window.library_grid.rows) - 1) and games.letter_rail.focus():
                return
        if window.library_grid.move(direction):
            sort_controls.layout.widget.grab_focus()

    def key_pressed(self, _, key, _code, modifiers):
        window = self.window
        games = window.games_view
        navigation = window.navigation
        mods = modifiers & Gtk.accelerator_get_default_mod_mask() if modifiers else 0
        if window.dialogs.modal_window is not None and window.dialogs.active is window.dialogs.modal_window:
            if key == Gdk.KEY_Escape:
                return window.dialogs.dismiss()
            if key in (Gdk.KEY_Left, Gdk.KEY_Right) and not mods:
                self.move(KEYS[key])
                return True
        if window.dialogs.blocking is not None:
            return False  # Let the dialog handle Escape, navigation and activation.
        if navigation.active_menu() or self.open_sort_menu() is not None:
            return False  # GTK owns the popover, including Escape.
        if window.view == View.GAMES and window.controller_keyboard is None:
            if key == Gdk.KEY_Escape and games.filters_open():
                navigation.back()
                return True
            if games.filters.focused():
                focus = window.get_focus()
                if key in KEYS and not mods and not isinstance(focus, Gtk.Editable):
                    games.filters.move(focus, KEYS[key])
                    return True
                if focus.get_ancestor(Gtk.Popover) is not None:
                    return False
                if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and focus.get_ancestor(Gtk.DropDown):
                    focus.activate()
                    return True
                return False
        if key == Gdk.KEY_Escape:
            if window.controller_keyboard is None and window.view in (View.SETUP, View.SETTINGS):
                panel = window.setup_view if window.view == View.SETUP else window.settings_view
                if panel.cancel_folder_edit(window.get_focus()):
                    return True
            search = self.active_search_entry()
            if (search is not None and window.controller_keyboard is None
                    and self.focused_search_control() == search and search.get_text()):
                return False  # Let the search entry clear its text first.
            navigation.back()
            return True
        if window.controller_keyboard is not None:
            return False

        focus = window.get_focus()
        # Spin rows use vertical arrows for stepping; other fields keep row navigation.
        if isinstance(focus, Gtk.Editable) and (
                key not in (Gdk.KEY_Up, Gdk.KEY_Down) or modifiers or focus.get_ancestor(Adw.SpinRow)):
            return False
        if key in KEYS and not mods and window.view not in (View.CONNECT, View.LOADING):
            self.move(KEYS[key])
            return True
        # Only the detail scroll area needs an implicit primary action.
        if (key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and window.view == View.DETAIL
                and focus == window.detail_view.scroll):
            window.detail_view.activate()
            return True
        return False

    def activate(self):
        window = self.window
        games = window.games_view
        navigation = window.navigation
        if (dialog := window.dialogs.blocking) is not None:
            focus = dialog.get_focus()
            if isinstance(focus, Gtk.Button) and focus.is_sensitive():
                focus.emit("clicked")
            elif isinstance(focus, Gtk.ListBoxRow):
                focus.activate()
            return
        if navigation.active_menu():
            if (focus := window.get_focus()) is not None:
                focus.activate()
            return
        for menu in (navigation.menu, navigation.platform_sort):
            if menu.get_focus_child() is not None:
                menu.popup()
                return
        window.set_focus_visible(True)
        if window.view == View.CONFIRM_REMOVE:
            if window.get_focus() == window.removal_view.confirm_button:
                window.removal_view.perform()
            else:
                navigation.back()
            return
        if window.controller_keyboard is not None or games.filters.focused():
            focus = window.get_focus()
            if window.controller_keyboard is not None:
                if isinstance(focus, Gtk.Button):
                    # Gtk.Button.activate() waits for the press animation before clicking.
                    focus.emit("clicked")
                else:
                    window.controller_keyboard.letter_keys["q"].grab_focus()
            elif focus is not None:
                entry = focus.get_ancestor(Gtk.Entry)
                if entry is games.filters.players or entry in games.filters.hours.values():
                    self.open_controller_keyboard(entry, live=True)
                else:
                    focus.activate()
            return
        if (sort_controls := self.open_sort_menu()) is not None:
            sort_controls.activate(window.get_focus())
            return
        destination = self.focused_destination()
        search_control = self.focused_search_control()
        if window.view == View.LOADING and window.get_focus() == window.status_bar.cancel_scan:
            window.folder_settings.cancel_folder_scan()
            return
        if window.view == View.LOADING and window.get_focus() == window.connection_view.stop_button:
            window.connection_view.stop_refresh()
            return
        if window.view == View.LOADING and window.get_focus() == window.connection_view.browse:
            window.connection_view.continue_browsing()
            return
        if window.status_bar.widget.get_focus_child() is not None:
            focus = window.get_focus()
            if isinstance(focus, Gtk.Button) and focus.is_sensitive():
                focus.emit("clicked")
        elif window.get_focus() in window.library_grid.empty_buttons:
            window.get_focus().emit("clicked")
        elif window.get_focus() == navigation.sidebar_button:
            navigation.sidebar_button.emit("clicked")
        elif window.get_focus() == navigation.back_button:
            navigation.back()
        elif window.get_focus() == navigation.problems.button:
            navigation.problems.button.emit("clicked")
        elif destination is not None:
            navigation.open_destination(destination)
        elif search_control is not None and search_control == self.active_search_entry():
            self.open_controller_keyboard(search_control, live=True)
        elif search_control == games.filters.button:
            games.filters.button.emit("clicked")
        elif (sort_control := self.focused_sort_button()) is not None:
            self.active_sort_controls().activate(sort_control)
        elif (letter_button := self.focused_letter_button()) is not None:
            letter_button.activate()
        elif window.view in (View.SETUP, View.SETTINGS):
            panel = window.setup_view if window.view == View.SETUP else window.settings_view
            focus = window.get_focus()
            entry = panel.focused_folder_entry(focus)
            if entry is not None:
                self.open_controller_keyboard(entry)
            else:
                panel.activate(focus)
        elif window.view == View.DETAIL:
            window.detail_view.activate()
        elif window.view == View.DOWNLOADS:
            window.downloads_view.activate()
        elif window.view == View.GAMES:
            window.open_row(window.library_grid.selection.get_selected())

    def open_controller_keyboard(self, entry, *, live=False):
        window = self.window
        self.clear_held()
        window.controller_keyboard = ControllerKeyboard(entry, self.controller_keyboard_closed, live=live)
        window.controller_keyboard.open()

    def press_x(self):
        window = self.window
        if window.controller_keyboard is not None:
            window.controller_keyboard.backspace()

    def controller_keyboard_closed(self):
        window = self.window
        window.controller_keyboard = None
        self.clear_held()

    def reset_focus(self):
        window = self.window
        if window.view == View.CONFIRM_REMOVE:
            window.removal_view.cancel_button.grab_focus()

    def clear_held(self):
        self.scrolled_focus = None
        self.sidebar_origin = None
        self.controller.clear_held()
