"""Mutter's private input interfaces, only on the runner's isolated bus."""
import os

from gi.repository import Gio, GLib

REMOTE = "org.gnome.Mutter.RemoteDesktop"
CAST = "org.gnome.Mutter.ScreenCast"
BTN_LEFT = 0x110


class Session:
    def __init__(self):
        address = f"unix:path={os.environ['ROMMFOLIO_TEST_INPUT']}/bus"
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self.window = None

    def call(self, name, method, signature="()", *args, path=None, interface=None):
        result = self.bus.call_sync(
            name, path or "/" + name.replace(".", "/"), interface or name, method,
            GLib.Variant(signature, args), None, Gio.DBusCallFlags.NONE, 3000, None)
        return result.unpack()

    def remote(self, method, signature="()", *args):
        return self.call(REMOTE, method, signature, *args, path=self.path, interface=REMOTE + ".Session")

    def start(self):
        self.path, = self.call(REMOTE, "CreateSession")
        session_id, = self.call(REMOTE, "Get", "(ss)", REMOTE + ".Session", "SessionId",
                                path=self.path, interface="org.freedesktop.DBus.Properties")
        self.cast, = self.call(CAST, "CreateSession", "(a{sv})", {
            "remote-desktop-session-id": GLib.Variant("s", session_id)})
        self.remote("Start")
        # Mutter creates virtual devices lazily. Prime both before presenting a window.
        self.keys("Shift")
        self.remote("NotifyPointerMotionRelative", "(dd)", 1., 1.)

    def close(self):
        try:
            if hasattr(self, "path"):
                self.remote("Stop")
        finally:
            self.bus.close_sync(None)

    def prepare_window(self, window, wait_for):
        """Give GTK a valid Wayland input serial for controller-driven popup grabs."""
        from rommfolio.ui.gtk import Gdk, Gtk

        delivered = False

        def released(controller, keyval, keycode, state):
            nonlocal delivered
            delivered = keyval == Gdk.KEY_Shift_L

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-released", released)
        window.add_controller(keys)
        try:
            self.keys("Shift")
            wait_for(lambda: delivered, "keyboard delivery to the focused window")
        finally:
            window.remove_controller(keys)

    def keys(self, command):
        from rommfolio.ui.gtk import Gdk

        names = {"Ctrl": "Control_L", "Shift": "Shift_L", "Alt": "Alt_L",
                 "PageUp": "Page_Up", "PageDown": "Page_Down"}
        keys = [ord(key) if len(key) == 1 else Gdk.keyval_from_name(names.get(key, key))
                for key in command.split("+")]
        for key in keys:
            self.remote("NotifyKeyboardKeysym", "(ub)", key, True)
        for key in reversed(keys):
            self.remote("NotifyKeyboardKeysym", "(ub)", key, False)

    def send(self, window, command):
        match command.split():
            case ["move", x, y]:
                if self.window != window:
                    # Omitting window-id selects the focused window, not the monitor.
                    self.stream, = self.call(CAST, "RecordWindow", "(a{sv})", {}, path=self.cast,
                                             interface=CAST + ".Session")
                    self.window = window
                self.remote("NotifyPointerMotionAbsolute", "(sdd)", self.stream, float(x), float(y))
            case ["click" | "press" | "release"]:
                if command != "release":
                    self.remote("NotifyPointerButton", "(ib)", BTN_LEFT, True)
                if command != "press":
                    self.remote("NotifyPointerButton", "(ib)", BTN_LEFT, False)
            case ["scroll" | "scroll-up"]:
                self.remote("NotifyPointerAxisDiscrete", "(ui)", 0, 1 if command == "scroll" else -1)
            case ["finger", delta]:
                # The finish flag ends a smooth gesture and starts GTK's deceleration.
                self.remote("NotifyPointerAxis", "(ddu)", 0., float(delta), int(delta == "0"))
            case _:
                self.keys(command)
