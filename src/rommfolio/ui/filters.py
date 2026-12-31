"""Live filter pane shared by the game browser."""
from pathlib import Path

from ..romm.filters import (
    CHOICE_FIELDS,
    LENGTH_BOUNDS,
    SECONDS_PER_HOUR,
    STATUS_CHOICES,
    length_filter_params,
)
from .gtk import Adw, Gdk, Gio, GLib, Gtk, Pango
from .sorting import BinaryChoice
from .styles import icon_button, name_control, set_field_error


class GameFilterPanel:
    def __init__(self, opened, apply, reset):
        self.apply = apply
        self.updating = False
        self.choices = {}
        self.timer = None
        path = Path(__file__).with_name("filter-symbolic.svg")
        icon = Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
        content = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        content.append(Gtk.Image(gicon=icon))
        self.count = Gtk.Label(css_classes=["numeric"])
        content.append(self.count)
        self.button = Gtk.ToggleButton(child=content, css_classes=["image-button"])
        self.dots = {}
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                              margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        header = Gtk.Box(spacing=8)
        self.reset_button = Gtk.Button(label="Reset Filters", hexpand=True)
        self.reset_button.connect("clicked", lambda _: reset())
        self.close_button = icon_button("window-close-symbolic", "Close Filters",
                                       css_classes=["flat", "circular"])
        self.close_button.connect("clicked", lambda _: self.close())
        header.append(self.reset_button)
        header.append(self.close_button)
        self.widget.append(header)
        self.installation = BinaryChoice(("All Games", "Installed"), self.changed)
        self.widget.append(self.installation.widget)
        fields = Gtk.Grid(column_spacing=10, row_spacing=8)
        self.widget.append(fields)
        viewport = Gtk.Viewport(child=self.widget, scroll_to_focus=True)
        sidebar = Gtk.ScrolledWindow(child=viewport, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.split = Adw.OverlaySplitView(sidebar=sidebar, sidebar_position=Gtk.PackType.END,
                                          min_sidebar_width=310, max_sidebar_width=360,
                                          show_sidebar=False, pin_sidebar=True, enable_show_gesture=False)
        self.split.connect("notify::show-sidebar", self.visibility_changed, opened)
        self.button.connect("toggled", self.toggle)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _, item: item.set_child(
            Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=22)))
        factory.connect("bind", self.bind_choice_label)
        expression = Gtk.PropertyExpression.new(Gtk.StringObject, None, "string")
        self.dropdowns = {}
        self.values = {}
        fields_by_key = {"platform_id": "Pl_atform", **CHOICE_FIELDS, "statuses": "Status"}
        for index, (key, title) in enumerate(fields_by_key.items()):
            dropdown = Gtk.DropDown(enable_search=True, hexpand=True, factory=factory, expression=expression)
            # Searchable dropdowns route keys through their own native popover.
            popup = next(child for child in dropdown if isinstance(child, Gtk.Popover))
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self.dropdown_key)
            popup.add_controller(keys)
            self.dropdowns[key] = dropdown
            title = title if key == "platform_id" else "_" + title
            label = self.add_field(fields, key, title, dropdown, index)
            if key == "platform_id":
                self.platform_label = label
            self.set_options(key, STATUS_CHOICES if key == "statuses" else {}, None)
            dropdown.connect("notify::selected", self.changed)

        self.players = Gtk.Entry(placeholder_text="Any", input_purpose=Gtk.InputPurpose.DIGITS,
                                 width_chars=4, tooltip_text="Number of people playing together")
        self.players.connect("changed", self.edit_number)
        self.add_field(fields, "players", "Pla_yers", self.players, len(self.dropdowns))

        self.hours = {}
        for key, title in LENGTH_BOUNDS.items():
            entry = Gtk.Entry(placeholder_text=title, input_purpose=Gtk.InputPurpose.DIGITS,
                              width_chars=4, hexpand=True, xalign=0.5)
            bound = "Minimum" if key == "hltb_main_story_min" else "Maximum"
            description = f"{bound} main story length in hours"
            entry.set_tooltip_text(description)
            self.hours[key] = entry
            entry.connect("changed", self.edit_number)
        lower, upper = self.hours.values()
        duration = Gtk.Box(spacing=6)
        duration.append(lower)
        duration.append(Gtk.Label(label="–"))
        duration.append(upper)
        duration.append(Gtk.Label(label="ho_urs", use_underline=True, mnemonic_widget=upper))
        self.add_field(fields, "hltb", "_HLTB", duration, len(self.dropdowns) + 1,
                       mnemonic=lower, tooltip="HowLongToBeat main story length")
        # Keep the access keys, but don't let “HLTB” and “hours” override the bounds' names.
        for entry in self.hours.values():
            name_control(entry, entry.get_tooltip_text())
        self.set_active_filters({})

        self.choices_message = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                         max_width_chars=34, visible=False)
        self.validation_message = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, visible=False)
        self.validation_message.add_css_class("error")
        self.widget.append(self.choices_message)
        self.widget.append(self.validation_message)

    def toggle(self, button):
        # OverlaySplitView needs its first allocation before starting the animation.
        if button.get_active() and self.split.get_mapped() and not self.split.get_width():
            self.split.add_tick_callback(self.show_when_allocated)
        else:
            self.split.set_show_sidebar(button.get_active())

    def show_when_allocated(self, split, _):
        if not split.get_width():
            return True
        split.set_show_sidebar(self.button.get_active())
        return False

    def dropdown_key(self, controller, key, _, modifiers):
        if key in (Gdk.KEY_Escape, Gdk.KEY_F9) or (key == Gdk.KEY_Left and modifiers & Gdk.ModifierType.ALT_MASK):
            controller.get_widget().popdown()
            if key == Gdk.KEY_F9:
                self.close()
            return True
        return False

    def visibility_changed(self, split, _, opened):
        visible = split.get_show_sidebar()
        self.button.set_visible(not visible)
        self.button.set_active(visible)
        if visible:
            opened()
            self.reset_button.grab_focus()
        else:
            self.button.grab_focus()

    def close(self):
        self.button.set_active(False)

    def focused(self):
        return self.widget.get_focus_child() is not None

    @staticmethod
    def bind_choice_label(_, item):
        label = item.get_child()
        text = item.get_item().get_string()
        label.set_text(text)
        label.set_tooltip_text(text)

    def add_field(self, grid, key, title, control, row, *, mnemonic=None, tooltip=None):
        heading = Gtk.Box(spacing=6)
        dot = Gtk.Box(css_classes=["filter-dot"], valign=Gtk.Align.CENTER,
                      accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.dots[key] = dot
        heading.append(dot)
        heading.append(Gtk.Label(label=title, use_underline=True, mnemonic_widget=mnemonic or control,
                                 tooltip_text=tooltip))
        grid.attach(heading, 0, row, 1, 1)
        grid.attach(control, 1, row, 1, 1)
        return heading

    def set_cross_platform(self, enabled):
        self.platform_label.set_visible(enabled)
        self.dropdowns["platform_id"].set_visible(enabled)

    def set_options(self, key, labels, selected):
        labels = dict(labels)
        if key == "statuses" and selected == "hidden":
            selected = None
        # Keep an applied or in-progress selection even if a new scan removed the value.
        if selected is not None and selected not in labels:
            labels[selected] = f"Platform {selected}" if key == "platform_id" else selected
        values = [None, *labels]
        self.values[key] = values
        dropdown = self.dropdowns[key]
        dropdown.set_model(Gtk.StringList.new(["Any", *labels.values()]))
        dropdown.set_selected(values.index(selected))
        dropdown.set_sensitive(bool(labels))

    def selections(self):
        selected = {}
        for key, dropdown in self.dropdowns.items():
            index = dropdown.get_selected()
            if 0 < index < len(self.values[key]):
                selected[key] = self.values[key][index]
        return selected

    def set_choices(self, choices, selected=None):
        self.choices = choices
        if selected is None:
            selected = self.selections()
        self.updating = True
        self.set_options("platform_id", choices.get("platform_id", {}), selected.get("platform_id"))
        for key in CHOICE_FIELDS:
            self.set_options(key, {value: value for value in choices.get(key, ())}, selected.get(key))
        self.updating = False

    def clear(self):
        self.reset({}, self.choices)

    def reset(self, filters, choices):
        self.cancel_timer()
        self.set_choices(choices, filters)
        self.updating = True
        self.set_options("statuses", STATUS_CHOICES, filters.get("statuses"))
        self.players.set_text(str(filters.get("players", "")))
        for key, entry in self.hours.items():
            entry.set_text(str(filters[key] // SECONDS_PER_HOUR) if key in filters else "")
        self.updating = False
        self.set_message("")
        self.show_validation("")

    def show_validation(self, text, invalid=()):
        if text and text != self.validation_message.get_text():
            self.widget.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.validation_message.set_text(text)
        self.validation_message.set_visible(bool(text))
        for entry in (self.players, *self.hours.values()):
            set_field_error(entry, text if entry in invalid else "")

    def set_message(self, text):
        if text and text != self.choices_message.get_text():
            self.widget.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.choices_message.set_text(text)
        self.choices_message.set_visible(bool(text))

    def cancel_timer(self):
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None

    def edit_number(self, *_):
        if not self.updating:
            self.cancel_timer()
            self.timer = GLib.timeout_add(250, self.commit_numbers)

    def commit_numbers(self):
        self.timer = None
        self.changed()
        return False

    def changed(self, *_):
        if self.updating:
            return
        self.cancel_timer()
        if (filters := self.read_filters()) is not None:
            self.apply(filters)

    def read_filters(self):
        filters = self.selections()
        players = self.players.get_text().strip()
        if players:
            if not players.isdecimal() or len(players) > 19 or not 0 < int(players) < 2**63:
                self.show_validation("Enter a positive whole number of players or leave it blank.", (self.players,))
                return
            filters["players"] = int(players)
        try:
            bounds = length_filter_params(*(entry.get_text() for entry in self.hours.values()))
        except ValueError as error:
            self.show_validation(str(error), self.hours.values())
            return
        self.show_validation("")
        return filters | bounds

    def set_active_filters(self, filters):
        active = filters.keys() - LENGTH_BOUNDS.keys()
        if filters.keys() & LENGTH_BOUNDS.keys():
            active.add("hltb")
        for key, dot in self.dots.items():
            dot.set_opacity(1 if key in active else 0)
        count = len(active)
        label = f"Filters: {count} active" if count else "Filters"
        self.button.set_tooltip_text(f"{label} (F9)")
        self.button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self.count.set_text(str(count))
        self.count.set_visible(bool(count))
        if count:
            self.button.add_css_class("accent")
        else:
            self.button.remove_css_class("accent")

    def move(self, focus, direction):
        directions = {"up": Gtk.DirectionType.UP, "down": Gtk.DirectionType.DOWN,
                      "left": Gtk.DirectionType.LEFT, "right": Gtk.DirectionType.RIGHT}
        popup = focus.get_ancestor(Gtk.Popover) if focus is not None else None
        if popup is None:
            self.widget.child_focus(directions[direction])
        elif direction in ("up", "down"):
            self.move_dropdown(popup, focus, -1 if direction == "up" else 1)

    @staticmethod
    def move_dropdown(popup, focus, step):
        # A searchable dropdown initially focuses its search field, not its list.
        items = focus.get_ancestor(Gtk.ListView)
        if items is None:
            popup.child_focus(Gtk.DirectionType.TAB_FORWARD)
            focus = popup.get_root().get_focus()
            items = focus.get_ancestor(Gtk.ListView) if focus is not None else None
        if items is None:
            return
        selection = items.get_model()
        count = selection.get_n_items()
        if count:
            selected = selection.get_selected()
            target = min(max(0, selected + step), count - 1) if selected < count else 0
            items.scroll_to(target, Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT, None)

    def back(self, focus):
        popup = focus.get_ancestor(Gtk.Popover) if focus is not None else None
        if popup is not None:
            popup.popdown()
        else:
            self.close()
