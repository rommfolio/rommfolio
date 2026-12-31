"""Browsing controls for games."""
from pathlib import Path

from .gtk import Adw, Gio, Gtk
from .styles import icon_button, name_control


def browse_controls(search, sorting):
    controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                       margin_top=8, margin_start=12, margin_end=12, visible=False)
    controls.append(search)
    controls.append(sorting)
    return controls


class ChoiceMenu:
    def __init__(self, choices, caption, changed):
        self.choices = choices
        self.value = next(iter(choices))
        self.popover = Gtk.Popover()
        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.options = {}
        for value, label in choices.items():
            choice = Gtk.ToggleButton(label=label, has_frame=False, active=value == self.value)
            if self.options:
                choice.set_group(self.options[self.value])
            choice.connect("clicked", lambda _, key=value: self.choose(key, changed))
            items.append(choice)
            self.options[value] = choice
        self.popover.set_child(items)
        self.popover.connect("map", lambda *_: self.options[self.value].grab_focus())
        self.button = Gtk.MenuButton(label=choices[self.value], popover=self.popover,
                                     always_show_arrow=True)
        if caption is None:
            self.widget = self.button
            return
        self.label = Gtk.Label(label=caption, use_underline=True, mnemonic_widget=self.button)
        self.set_caption(self.label.get_text().rstrip(":"))
        self.widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.widget.append(self.label)
        self.widget.append(self.button)

    def close(self):
        self.button.popdown()
        self.button.grab_focus()

    def set_caption(self, caption):
        def update(*_):
            name_control(self.button, f"{caption}: {self.options[self.value].get_label()}")

        self.button.connect("notify::label", update)
        update()

    def choose(self, value, changed):
        self.close()
        if value != self.value:
            self.set_value(value)
            changed(self.button)

    def set_value(self, value):
        if value != self.value:
            self.value = value
            self.options[value].set_active(True)
            self.button.set_label(self.choices[value])

    def activate(self, focus):
        if focus in self.options.values():
            focus.activate()

    def move(self, focus, direction):
        if direction not in ("up", "down"):
            return
        options = tuple(option for option in self.options.values() if option.get_visible())
        current = options.index(focus if focus in options else self.options[self.value])
        target = current + (-1 if direction == "up" else 1)
        if 0 <= target < len(options):
            options[target].grab_focus()


class GridSize:
    PERCENTAGES = (60, 68, 78, 88, 100, 114, 130, 148, 168)
    MIN_STEP = -PERCENTAGES.index(100)
    MAX_STEP = MIN_STEP + len(PERCENTAGES) - 1

    def __init__(self):
        self.adjustment = Gtk.Adjustment(lower=self.MIN_STEP, upper=self.MAX_STEP,
                                         step_increment=1, page_increment=1)
        self.widget = Gtk.Box()
        self.inline, self.scale = self.slider()
        popup, self.popup_scale = self.slider()
        self.popover = Gtk.Popover(child=popup)
        self.popover.connect("map", lambda *_: self.popup_scale.grab_focus())
        self.button = Gtk.MenuButton(icon_name="zoom-in-symbolic", tooltip_text="Grid Size",
                                     popover=self.popover, visible=False)
        self.button.update_property([Gtk.AccessibleProperty.LABEL], ["Grid Size"])
        self.widget.append(self.inline)
        self.widget.append(self.button)

    def slider(self):
        box = Gtk.Box(valign=Gtk.Align.CENTER)
        scale = Gtk.Scale(adjustment=self.adjustment, width_request=128, round_digits=0,
                          draw_value=False, tooltip_text="Grid Size")
        scale.add_mark(0, Gtk.PositionType.BOTTOM, None)

        def update_value(adjustment):
            percent = self.PERCENTAGES[int(adjustment.get_value()) - self.MIN_STEP]
            scale.update_property([Gtk.AccessibleProperty.VALUE_TEXT], [f"{percent}%"])

        self.adjustment.connect("value-changed", update_value)
        update_value(self.adjustment)
        scale.update_property([Gtk.AccessibleProperty.LABEL], ["Grid Size"])
        box.append(self.step_button(-1, "zoom-out-symbolic", "Decrease Grid Size"))
        box.append(scale)
        box.append(self.step_button(1, "zoom-in-symbolic", "Increase Grid Size"))
        return box, scale

    def step_button(self, step, icon, label):
        # The scale handles keyboard and controller input for the whole control.
        button = icon_button(icon, label, css_classes=["flat"], focusable=False)
        button.connect("clicked", lambda _: self.change_size(step))

        def update(adjustment):
            limit = self.MIN_STEP if step < 0 else self.MAX_STEP
            button.set_sensitive(adjustment.get_value() != limit)

        self.adjustment.connect("value-changed", update)
        update(self.adjustment)
        return button

    def change_size(self, step):
        self.adjustment.set_value(self.adjustment.get_value() + step)

    @property
    def control(self):
        return self.button if self.button.get_visible() else self.scale

    def move(self, focus, direction):
        if direction in ("left", "right"):
            self.change_size(1 if direction == "right" else -1)

    def close(self):
        self.button.popdown()
        self.button.grab_focus()

    def activate(self, focus):
        self.close()


class BinaryChoice:
    def __init__(self, labels, changed, *, icons=None):
        self.widget = Adw.ToggleGroup()
        for index, label in enumerate(labels):
            toggle = Adw.Toggle(icon_name=icons[index], tooltip=label) if icons else Adw.Toggle(label=label)
            self.widget.add(toggle)
        self.handler = self.widget.connect("notify::active", lambda group, _: changed(group))

    @property
    def value(self):
        return bool(self.widget.get_active())

    def set_value(self, value):
        with self.widget.handler_block(self.handler):
            self.widget.set_active(int(value))


class SortControls:
    def __init__(self, modes, caption, changed, layout_changed):
        self.widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.layout = BinaryChoice(("Grid View", "List View"), layout_changed,
                                    icons=("view-grid-symbolic", "view-list-symbolic"))
        self.mode_menu = ChoiceMenu(modes, caption, changed)
        self.menu_button = self.mode_menu.button
        self.order = BinaryChoice(("Ascending", "Descending"), changed,
                                   icons=("view-sort-ascending-symbolic", "view-sort-descending-symbolic"))
        self.sort_row = Gtk.Box(spacing=8)
        self.sort_row.append(self.layout.widget)
        self.sort_row.append(self.mode_menu.widget)
        self.sort_row.append(self.order.widget)
        path = Path(__file__).with_name("cover-symbolic.svg")
        icon = Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
        self.cover_toggle = Gtk.ToggleButton(child=Gtk.Image(gicon=icon), css_classes=["image-button"], active=True,
                                             tooltip_text="Show Cover Art", visible=False)
        self.cover_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["Show Cover Art"])
        self.sort_row.append(self.cover_toggle)
        self.size = GridSize()
        self.sort_row.append(self.size.widget)
        self.widget.append(self.sort_row)

    @property
    def mode(self):
        return self.mode_menu.value

    @property
    def descending(self):
        return self.order.value

    @property
    def buttons(self):
        if self.layout.value:
            return (self.layout.widget, self.cover_toggle)
        return (self.layout.widget, self.menu_button, self.order.widget, self.size.control)

    def update_layout_controls(self):
        grid_view = not self.layout.value
        self.cover_toggle.set_visible(not grid_view)
        self.size.widget.set_visible(grid_view)
        self.order.widget.set_visible(grid_view)
        self.mode_menu.widget.set_visible(grid_view)

    def set_preferences(self, mode, descending):
        self.mode_menu.set_value(mode)
        self.order.set_value(descending)

    def open_menu(self):
        if self.size.popover.get_mapped():
            return self.size
        return self.mode_menu if self.mode_menu.popover.get_mapped() else None

    def menu_is_open(self):
        return self.open_menu() is not None

    def close_menu(self):
        if (menu := self.open_menu()) is not None:
            menu.close()

    def move_menu(self, focus, direction):
        if (menu := self.open_menu()) is not None:
            menu.move(focus, direction)

    def activate(self, focus):
        if (menu := self.open_menu()) is not None:
            menu.activate(focus)
            return
        if focus == self.size.scale:
            return
        if focus in (self.menu_button, self.size.button):
            focus.popup()
        elif focus == self.cover_toggle:
            focus.activate()
        elif focus in self.buttons:
            focus.get_focus_child().activate()
