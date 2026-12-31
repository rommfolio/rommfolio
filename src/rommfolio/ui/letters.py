"""Letter navigation for the alphabetically sorted game list."""
from ..romm.letters import LETTERS
from .gtk import Gtk
from .styles import name_control


class LetterRail:
    def __init__(self, select):
        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.viewport = Gtk.Viewport(child=items, scroll_to_focus=True)
        rail = Gtk.ScrolledWindow(child=self.viewport, hscrollbar_policy=Gtk.PolicyType.NEVER)
        # Keep the measured rail width when a non-title sort hides the letters in List View.
        self.widget = Gtk.Stack(margin_end=24, visible=False)
        self.widget.add_named(rail, "letters")
        self.widget.add_named(Gtk.Box(), "blank")
        self.buttons = {}
        self.selected = None
        self.highlighted = set()
        for letter in LETTERS:
            button = Gtk.Button(label=letter, has_frame=False)
            button.add_css_class("rommfolio-letter-button")
            if letter in ("#", "*"):
                button.set_tooltip_text("Titles Starting With a Number" if letter == "#" else "Other Titles")
                name_control(button, button.get_tooltip_text())
            button.connect("clicked", lambda control, key=letter: select(key, focus_control=control))
            self.buttons[letter] = button
            items.append(button)

    def update(self, ranges, selected):
        self.buttons["*"].set_visible("*" in ranges)
        for letter, button in self.buttons.items():
            button.set_sensitive(letter in ranges)
        self.highlight(selected)

    def highlight(self, selected, highlighted=None):
        if highlighted is None:
            highlighted = {selected} if selected is not None else set()
        for letter in self.highlighted ^ highlighted:
            button = self.buttons[letter]
            button.set_has_frame(letter in highlighted)
            if letter in highlighted:
                button.add_css_class("suggested-action")
            else:
                button.remove_css_class("suggested-action")
        self.highlighted = highlighted
        if selected != self.selected and selected is not None:
            self.viewport.scroll_to(self.buttons[selected], None)
        self.selected = selected

    def focus_first(self):
        return any(button.get_mapped() and button.is_sensitive() and button.grab_focus()
                   for button in self.buttons.values())

    def focus(self):
        button = self.buttons.get(self.selected)
        return button is not None and button.get_mapped() and button.grab_focus()

    def move(self, focus, step):
        buttons = [button for button in self.buttons.values() if button.get_sensitive()]
        position = buttons.index(focus) + step
        if 0 <= position < len(buttons):
            return buttons[position].grab_focus()
        return False
