"""Controller text entry for GTK fields."""
from .gtk import Gtk

KEY_ROWS = ("1234567890", "qwertyuiop", "asdfghjkl/", "zxcvbnm-_.")


class ControllerKeyboard:
    def __init__(self, entry, closed, *, live=False):
        self.entry = entry
        self.original = entry.get_text()
        self.cancelled = False
        self.popover = Gtk.Popover(position=Gtk.PositionType.TOP)
        self.popover.set_parent(entry)
        self.popover.connect("closed", self.closed, closed)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.draft = Gtk.Entry(text=self.original, hexpand=True, width_chars=18)
        self.draft.set_input_purpose(entry.get_input_purpose())
        self.draft.update_property([Gtk.AccessibleProperty.LABEL], ["Controller keyboard input"])
        if live:
            self.draft.connect("notify::text", lambda draft, _: entry.set_text(draft.get_text()))
        body.append(self.draft)

        keys = Gtk.Grid(column_homogeneous=True, column_spacing=3, row_spacing=4)
        body.append(keys)
        self.letter_keys = {}
        self.rows = []
        self.column = 0
        for row, characters in enumerate(KEY_ROWS):
            buttons = []
            self.rows.append(buttons)
            for column, character in enumerate(characters):
                button = Gtk.Button(label=character)
                button.add_css_class("rommfolio-keyboard-key")
                button.connect("clicked", lambda _, key=character: self.type_key(key))
                keys.attach(button, column, row, 1, 1)
                buttons.append(button)
                if character.isalpha():
                    self.letter_keys[character] = button

        action_row = len(KEY_ROWS)
        self.shift = Gtk.ToggleButton(label="Shift")
        self.shift.connect("toggled", self.update_key_labels)
        keys.attach(self.shift, 0, action_row, 2, 1)

        space = Gtk.Button(label="Space")
        space.connect("clicked", lambda *_: self.type_key(" "))
        keys.attach(space, 2, action_row, 5, 1)

        backspace = Gtk.Button(label="Backspace", tooltip_text="Backspace (X)")
        backspace.connect("clicked", lambda *_: self.backspace())
        keys.attach(backspace, 7, action_row, 3, 1)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        clear = Gtk.Button(label="Clear")
        clear.connect("clicked", lambda *_: self.draft.set_text(""))
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.cancel())
        done = Gtk.Button(label="Done")
        done.add_css_class("suggested-action")
        done.connect("clicked", lambda *_: self.accept())
        actions.append(clear)
        actions.append(cancel)
        actions.append(done)
        body.append(actions)
        self.popover.set_child(body)
        # Keep the source column when moving vertically through wide keys.
        self.rows.append([self.shift] * 2 + [space] * 5 + [backspace] * 3)
        self.rows.append([clear] * 2 + [cancel] * 5 + [done] * 3)

    def open(self):
        self.popover.popup()
        self.letter_keys["q"].grab_focus()
        # GTK may have selected the prefilled path when opening the popover.
        self.draft.set_position(-1)

    def cancel(self):
        self.cancelled = True
        self.popover.popdown()

    def accept(self):
        self.popover.popdown()

    def closed(self, popover, callback):
        # Clicking outside dismisses the popover directly, just like Done.
        text = self.original if self.cancelled else self.draft.get_text()
        popover.unparent()
        self.entry.grab_focus()
        if self.entry.get_text() != text:
            self.entry.set_text(text)
        callback()

    def move(self, direction):
        focus = self.popover.get_root().get_focus()
        for index, row in enumerate(self.rows):
            if focus not in row:
                continue
            if row[self.column] != focus:
                self.column = row.index(focus)
            step = -1 if direction in ("left", "up") else 1
            if direction in ("left", "right"):
                while row[self.column] == focus:
                    self.column = (self.column + step) % len(row)
            else:
                row = self.rows[(index + step) % len(self.rows)]
            row[self.column].grab_focus()
            return
        # Mouse or physical keyboard focus may be in the preview.
        self.letter_keys["q"].grab_focus()

    def update_key_labels(self, shift):
        for character, button in self.letter_keys.items():
            button.set_label(character.upper() if shift.get_active() else character)

    def type_key(self, character):
        self.edit(character.upper() if self.shift.get_active() else character)

    def backspace(self):
        self.edit("")

    def edit(self, character):
        text = self.draft.get_text()
        position = self.draft.get_position()
        start, end = self.draft.get_selection_bounds() or (position, position)
        if not character and start == end:
            start = max(0, start - 1)
        self.draft.set_text(text[:start] + character + text[end:])
        self.draft.set_position(start + len(character))
