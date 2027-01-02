"""Real GTK controls and application windows on the test display."""
import os
import unittest
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from _catalogue_fixtures import seed_catalogue

from rommfolio.romm.catalogue import open_catalogue
from rommfolio.romm.client import RommClient


def label_texts(widget):
    from rommfolio.ui.gtk import Gtk

    if isinstance(widget, Gtk.Label):
        yield widget.get_text()
    child = widget.get_first_child()
    while child is not None:
        yield from label_texts(child)
        child = child.get_next_sibling()


def init_gtk():
    wayland = "ROMMFOLIO_TEST_INPUT" in os.environ
    try:
        import gi

        from rommfolio.ui.gtk import Adw, Gdk, GLib
    except (ImportError, ValueError) as exc:
        if wayland:
            raise
        raise unittest.SkipTest(f"GTK bindings unavailable: {exc}") from exc
    display = Gdk.Display.get_default()
    if display is None:
        if wayland:
            raise RuntimeError("Could not open the requested GTK test display")
        raise unittest.SkipTest("GTK integration checks require a display")
    if wayland:
        gi.require_version("GdkWayland", "4.0")
        from gi.repository import GdkWayland
        if not isinstance(display, GdkWayland.WaylandDisplay):
            raise RuntimeError(f"Expected a Wayland display, got {display!r}")

    Adw.init()
    return GLib


@pytest.fixture(scope="class")
def gtk_display():
    init_gtk()


@pytest.mark.gtk
class GtkWidgetFixture:
    @classmethod
    def setUpClass(cls):
        cls.GLib = init_gtk()
        if "ROMMFOLIO_TEST_INPUT" in os.environ:
            from _mutter import Session
            cls.input_session = Session()
            cls.addClassCleanup(cls.input_session.close)
            cls.input_session.start()

    def wait_for(self, ready, description):
        context = self.GLib.MainContext.default()
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if ready():
                return
            # Recheck the deadline even when a source is continuously ready.
            if not context.iteration(False):
                sleep(0.005)
        self.fail(f"Timed out waiting for {description}")

    def host(self, widget, *, width=640, height=480):
        from rommfolio.ui.gtk import Gtk

        window = Gtk.Window(child=widget, default_width=width, default_height=height)
        self.addCleanup(window.destroy)
        window.present()
        self.wait_for(lambda: widget.get_mapped() and widget.get_width() > 0, "widget layout")
        return window


class GtkWindowFixture(GtkWidgetFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import gi

        from rommfolio.ui.gtk import Adw, Gio

        try:
            gi.require_version("Manette", "0.2")
        except ValueError as exc:
            if "ROMMFOLIO_TEST_INPUT" in os.environ:
                raise
            raise unittest.SkipTest(f"Controller bindings unavailable: {exc}") from exc

        from rommfolio.ui.views import View
        from rommfolio.ui.window import Library

        cls.View, cls.Library = View, Library
        cls.app = Adw.Application(application_id=f"io.github.rommfolio.Tests.{cls.__name__}",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        self.open_window(self.enterContext(TemporaryDirectory()))
        self.wait_for(lambda: self.window.view == self.View.CONNECT
                      and self.window.stack.get_width() > 0, "sign-in window to open")

    def open_window(self, directory):
        def get_test_dir():
            return directory

        with patch.multiple(self.GLib, get_user_data_dir=get_test_dir, get_user_state_dir=get_test_dir,
                            get_user_config_dir=get_test_dir, get_user_cache_dir=get_test_dir):
            self.window = self.Library(self.app)
        self.addCleanup(self.window.close)
        self.window.present()
        if "ROMMFOLIO_TEST_INPUT" in os.environ:
            self.wait_for(self.window.is_active, "keyboard focus on the new window")
            self.input_session.prepare_window(self.window, self.wait_for)

    def resize_window(self, width, height):
        window = self.window
        window.set_default_size(width, height)
        self.wait_for(lambda: (window.get_width(), window.get_height()) == (width, height),
                      f"window allocation at {width}×{height}")

    def wait_for_layout(self, widget, description):
        """Wait for matching bounds across frames, not just the first allocation."""
        clock = self.window.get_frame_clock()
        frame = bounds = None

        def settled():
            nonlocal frame, bounds
            if not widget.get_mapped() or not widget.get_width():
                bounds = None
                return False
            if frame == clock.get_frame_counter():
                return False
            frame = clock.get_frame_counter()
            previous = bounds
            _, bounds = widget.compute_bounds(self.window)
            if previous is not None and bounds.equal(previous):
                return True
            widget.queue_draw()
            return False

        self.wait_for(settled, description)

    def send_input(self, command):
        if "ROMMFOLIO_TEST_INPUT" not in os.environ:
            self.skipTest("Real Wayland input requires tests/run_wayland.py")
        self.wait_for(self.window.is_active, "keyboard focus on the test window")
        self.input_session.send(self.window, command)

    def hover(self, widget):
        translated, bounds = widget.compute_bounds(self.window)
        self.assertTrue(translated)
        x = bounds.get_x() + bounds.get_width() / 2
        y = bounds.get_y() + bounds.get_height() / 2
        self.move_pointer(x, y)

    def move_pointer(self, x, y):
        dx, dy = self.window.get_surface_transform()
        self.send_input(f"move {round(x + dx)} {round(y + dy)}")

    def wait_for_dialog(self):
        dialog = self.window.dialogs.active
        self.assertIsNotNone(dialog)
        self.wait_for(lambda: dialog.get_focus() is not None
                      and dialog.get_root().get_focus() == dialog.get_focus(), "dialog focus")
        return dialog

    def focus_confirmation(self):
        dialog = self.wait_for_dialog()
        self.window.input.move("right")
        if dialog.get_focus() == dialog.get_default_widget():
            # Libadwaita stacks longer responses above Cancel.
            self.window.input.move("up")
        self.assertEqual(dialog.get_focus().get_label(), dialog.get_response_label("confirm"))

    @staticmethod
    def download_action_status(dialog):
        scroll, _ = dialog.get_child()
        _, status, *_ = scroll.get_child().get_child()
        return status

    def open_game_details_action(self):
        actions = self.wait_for_dialog().get_child().get_last_child()
        next(button for button in actions if button.get_child().get_text() == "Game Details").emit("clicked")

    def wait_for_history(self):
        self.wait_for(lambda: not self.window.tasks.pending("download-history"), "download history")

    def new_client(self):
        client = RommClient("https://romm.example", "test")
        self.addCleanup(client.close)
        return client

    def seed_games(self, games):
        self.window.client = SimpleNamespace(server="romm.example")
        seed_catalogue(self.window.client, games)
        self.window.platforms = [{"id": 1, "title": "NES"}]

    def delay_pages(self, *events):
        pending = iter(events)

        def read(client, **kwargs):
            event = next(pending, None)
            if event and not event.wait(5):
                raise TimeoutError("Test did not release the catalogue read")
            return open_catalogue(client, **kwargs)

        return self.enterContext(patch("rommfolio.romm.browsing.open_catalogue", side_effect=read))
