"""Translate Manette device events into window actions, without UI decisions."""
from time import monotonic

import gi

gi.require_version("Manette", "0.2")
from gi.repository import GLib, Manette

# Linux input-event codes emitted by libmanette.
EV_ABS = 3
RX_RY = (3, 4)
Z_RZ = (2, 5)
DPAD = {544: "up", 545: "down", 546: "left", 547: "right"}
DPAD_HAT_AXES = {16: ("left", "right"), 17: ("up", "down")}  # ABS_HAT0X, ABS_HAT0Y
BUMPERS = {310: -1, 311: 1}  # BTN_TL (LB), BTN_TR (RB)
TRIGGERS = {312: -1, 313: 1}  # BTN_TL2 (LT), BTN_TR2 (RT)


def is_playstation(device, mapping):
    # Manette's SDL GUID stores the little-endian vendor ID after the bus.
    if (device.get_guid() or "")[8:16].lower() == "4c050000":  # Sony 0x054c
        return True
    # SDL mappings start with GUID,name,... even for generically named devices.
    mapped_name = (mapping or "").partition(",")[2].partition(",")[0]
    names = f"{device.get_name()} {mapped_name}".casefold().replace(" ", "")
    return any(marker in names for marker in (
        "playstation", "dualsense", "dualshock", "ps3controller", "ps4controller", "ps5controller"))


class Controller:
    def __init__(self, *, is_active, move, scroll, activate, back, menu, press_x, toggle_sidebar,
                 switch_tab, turn_page, reset_focus, on_input):
        self.on_input = on_input
        self.is_active = is_active
        self.move = move
        self.scroll = scroll
        self.sticks = {}
        self.activate = activate
        self.back = back
        self.menu = menu
        self.press_x = press_x
        self.toggle_sidebar = toggle_sidebar
        self.switch_tab = switch_tab
        self.turn_page = turn_page
        self.reset_focus = reset_focus
        self.devices = {}
        self.mapped_devices = set()
        self.z_sticks = set()
        self.trigger_axes = {}
        self.playstation_devices = set()
        self.held = {}
        self.held_triggers = set()
        self.timer = 0
        self.monitor = Manette.Monitor.new()
        self.monitor_handlers = [
            self.monitor.connect("device-connected", self.attach),
            self.monitor.connect("device-disconnected", self.detach),
        ]
        devices = self.monitor.iterate()
        while True:
            found, device = devices.next()
            if not found:
                break
            self.attach(self.monitor, device)

    def attach(self, _, device):
        if device not in self.devices:
            mapping = device.get_mapping()
            if is_playstation(device, mapping):
                self.playstation_devices.add(device)
            if mapping:
                self.mapped_devices.add(device)
            # Bluetooth Xbox pads can expose Z/RZ for the stick and GAS/BRAKE
            # for triggers. On conventional pads Z/RZ are the triggers instead.
            axis_signal = "absolute-axis-event"
            if (not mapping and all(device.has_input(EV_ABS, code) for code in Z_RZ)
                    and not any(device.has_input(EV_ABS, code) for code in RX_RY)):
                self.z_sticks.add(device)
            elif (mapping and (device.get_guid() or "").lower().startswith("050000005e04")
                  and "rightx:a2," in mapping and "righty:a3," in mapping):
                # Manette 0.2.9 indexes these SDL bindings by Linux code, not
                # ordinal: RZ (5) would become a trigger instead of axis 3.
                self.z_sticks.add(device)
                axis_signal = "event"
            # Raw Xbox triggers are axes, not Manette button events.
            if device in self.z_sticks:
                self.trigger_axes[device] = {10: 312, 9: 313}  # ABS_BRAKE, ABS_GAS
            elif not mapping and all(device.has_input(EV_ABS, code) for code in RX_RY + Z_RZ):
                self.trigger_axes[device] = {2: 312, 5: 313}
            self.devices[device] = [
                device.connect("button-press-event", self.button, True),
                device.connect("button-release-event", self.button, False),
                device.connect(axis_signal, self.axis),
                device.connect("hat-axis-event", self.hat_axis),
            ]

    def detach(self, _, device):
        self.reset_focus()
        self.trigger_axes.pop(device, None)
        if self.sticks.pop(device, None):
            self.update_scroll()
        self.z_sticks.discard(device)
        self.mapped_devices.discard(device)
        self.playstation_devices.discard(device)
        for code in TRIGGERS:
            self.held_triggers.discard((device, code))
        for handler in self.devices.pop(device, []):
            device.disconnect(handler)
        for source in list(self.held):
            if source[0] == device:
                self.held.pop(source)
        if not self.held:
            self.stop_repeat()

    def report_input(self, device):
        self.on_input("playstation" if device in self.playstation_devices else "xbox")

    def button(self, device, event, pressed):
        ok, code = event.get_button()
        if not ok:
            return
        if code in DPAD:
            self.hold((device, code), DPAD[code] if pressed else None)
            return
        if code in TRIGGERS:
            if (device in self.z_sticks and device in self.mapped_devices
                    and event.get_hardware_type() == EV_ABS and event.get_hardware_code() == Z_RZ[1]):
                return
            self.trigger(device, code, pressed)
            return
        if pressed and self.is_active():
            self.report_input(device)
            if code == 304:
                self.activate()
            elif code == 305:
                self.back()
            elif code in (307, 308):
                # Manette maps Y to BTN_NORTH (307); raw Xbox events use BTN_Y (308).
                top = 307 if device in self.mapped_devices else 308
                if code == top:
                    self.toggle_sidebar()
                else:
                    self.press_x()
            elif code == 315:  # BTN_START
                self.menu()
            elif code in BUMPERS:
                self.switch_tab(BUMPERS[code])

    def trigger(self, device, code, pressed):
        # A mapped or raw analog trigger can report several presses per pull.
        source = (device, code)
        if not pressed:
            self.held_triggers.discard(source)
        elif source not in self.held_triggers:
            self.held_triggers.add(source)
            if self.is_active():
                self.report_input(device)
                self.turn_page(TRIGGERS[code])

    def axis(self, device, event):
        ok, axis, value = event.get_absolute()
        if not ok:
            return
        right = Z_RZ if device in self.z_sticks else RX_RY
        if axis in (0, 1):
            negative, positive = (("left", "right"), ("up", "down"))[axis]
            direction = None
            if abs(value) >= 0.55:
                direction = positive if value > 0 else negative
            self.hold((device, axis), direction)
        elif axis in right and self.is_active():
            speed = max(0, (abs(value) - 0.2) / 0.8)
            if not speed and device not in self.sticks:
                return
            # Keep a little response just outside the dead zone, then ramp up.
            speed *= 0.5 + 0.5 * speed
            stick = self.sticks.pop(device, [0, 0])
            stick[right.index(axis)] = speed if value > 0 else -speed
            if any(stick):
                self.sticks[device] = stick
                if speed:
                    self.report_input(device)
            self.update_scroll()
        elif device in self.trigger_axes and axis in self.trigger_axes[device]:
            # Manette normalizes travel to -1..1. Release below the midpoint
            # so a noisy trigger held near half travel cannot repeat.
            if -0.4 <= value <= 0:
                return
            self.trigger(device, self.trigger_axes[device][axis], value > 0)

    def update_scroll(self):
        self.scroll(*next(reversed(self.sticks.values()), (0, 0)))

    def stop_scroll(self):
        if self.sticks:
            self.sticks.clear()
            self.update_scroll()

    def hat_axis(self, device, event):
        ok, axis, value = event.get_hat()
        if ok and axis in DPAD_HAT_AXES:
            negative, positive = DPAD_HAT_AXES[axis]
            direction = None
            if value:
                direction = positive if value > 0 else negative
            self.hold((device, axis), direction)

    def hold(self, source, direction):
        if not direction or not self.is_active():
            self.held.pop(source, None)
            if not self.held:
                self.stop_repeat()
            return
        if self.held.get(source) == direction:
            return
        self.held.pop(source, None)
        already_held = any(device == source[0] and held_direction == direction
                           for (device, _), held_direction in self.held.items())
        self.held[source] = direction
        # Some gamepads report both a button and a hat event for the same press.
        if not already_held:
            self.report_input(source[0])
            self.move(direction)
            self.next_move = monotonic() + 0.35
        if not self.timer:
            self.timer = GLib.timeout_add(40, self.repeat)

    def repeat(self):
        if not self.held:
            self.timer = 0
            return False
        if monotonic() >= self.next_move:
            self.move(next(reversed(self.held.values())))
            self.next_move = monotonic() + 0.12
        return True

    def stop_repeat(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def clear_held(self):
        self.stop_scroll()
        self.held.clear()
        self.stop_repeat()
        self.reset_focus()

    def close(self):
        for handler in self.monitor_handlers:
            self.monitor.disconnect(handler)
        self.monitor_handlers.clear()
        self.stop_scroll()
        for device in list(self.devices):
            self.detach(self.monitor, device)
        self.held.clear()
        self.stop_repeat()
