"""Live progress in the download details dialog."""
from ..library.transfers import MEDIA_NAMES
from .gtk import Adw, GLib, Gtk, Pango


class DownloadProgress:
    def __init__(self):
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.widget = Adw.Clamp(child=self.box, maximum_size=520)
        self.label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.box.append(self.label)
        self.bar = Gtk.ProgressBar()
        self.box.append(self.bar)
        self.pulse_id = None
        self.widget.connect("unmap", lambda *_: self.stop_pulse())
        self.widget.connect("map", lambda *_: self.show_fraction(self.fraction))
        self.fraction = None
        self.items = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.box.append(self.items)
        self.rows = {}

    def start(self):
        if parent := self.widget.get_parent():
            parent.remove(self.widget)
        self.items.remove_all()
        self.rows.clear()
        self.add("game")
        self.set_state("game", "preparing")

    @staticmethod
    def name(key):
        return "Game" if key == "game" else MEDIA_NAMES.get(key, key)

    def add(self, key):
        row = Gtk.Box(spacing=12, margin_start=14, margin_end=14, margin_top=8, margin_bottom=8)
        row.append(Gtk.Label(label=self.name(key), xalign=0, wrap=True, hexpand=True))
        state = Gtk.Label(label="Waiting", wrap=True, css_classes=["dim-label"])
        row.append(state)
        self.items.append(Gtk.ListBoxRow(child=row, activatable=False, selectable=False, focusable=False))
        self.rows[key] = state

    def plan(self, kinds):
        self.set_state("game", "complete")
        for kind in kinds:
            self.add(kind)

    def set_state(self, key, state):
        text = {"preparing": "Preparing", "checking": "Checking", "complete": "✓ Complete",
                "failed": "Failed"}[state]
        self.rows[key].set_text(text)
        if state in ("preparing", "checking"):
            self.describe(f"{text} {self.name(key).lower()}…")
            self.show_fraction(None)
        elif state == "failed":
            self.rows[key].add_css_class("error")

    def update(self, key, received, total, verifying):
        action = "Verifying" if verifying else "Downloading"
        self.rows[key].set_text(action)
        amount = GLib.format_size(received)
        if total:
            amount += f" of {GLib.format_size(total)}"
        self.describe(f"{action} {self.name(key).lower()} · {amount}")
        self.show_fraction(min(received / total, 1) if total else None)

    def canceling(self):
        self.describe("Canceling…")
        self.show_fraction(None)

    def describe(self, text):
        self.label.set_text(text)
        self.bar.update_property([Gtk.AccessibleProperty.LABEL], [text])

    def show_fraction(self, fraction):
        self.fraction = fraction
        if fraction is not None:
            self.stop_pulse()
            self.bar.set_fraction(fraction)
        elif self.widget.get_mapped() and self.pulse_id is None:
            self.bar.pulse()
            self.pulse_id = GLib.timeout_add(100, self.pulse)

    def pulse(self):
        self.bar.pulse()
        return True

    def stop_pulse(self):
        if self.pulse_id is not None:
            GLib.source_remove(self.pulse_id)
            self.pulse_id = None
