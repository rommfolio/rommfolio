"""Controller input tests using a fake GI device monitor."""
import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[2] / "src" / "rommfolio"


def load_module(name, **services):
    gi = ModuleType("gi")
    gi.require_version = Mock()
    repository = ModuleType("gi.repository")
    repository.__dict__.update(services)
    gi.repository = repository
    spec = importlib.util.spec_from_file_location(name, SOURCE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"gi": gi, "gi.repository": repository}):
        spec.loader.exec_module(module)
    return module


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.device.get_guid.return_value = "030000004c050000e60c000000010000"
        self.device.get_mapping.return_value = "mapped"
        self.monitor = Mock()
        self.monitor.iterate.return_value.next.side_effect = [(True, self.device), (False, None)]
        self.glib = Mock()
        self.glib.timeout_add.return_value = 42
        self.module = load_module(
            "controller", GLib=self.glib,
            Manette=SimpleNamespace(Monitor=SimpleNamespace(new=lambda: self.monitor)))
        self.actions = {name: Mock() for name in
                        ("on_input", "is_active", "move", "scroll", "activate", "back", "menu", "press_x", "toggle_sidebar",
                         "switch_tab", "turn_page", "reset_focus")}
        self.actions["is_active"].return_value = True
        self.controller = self.module.Controller(**self.actions)
        self.addCleanup(self.controller.close)

    def button(self, code, pressed=True):
        self.controller.button(self.device, SimpleNamespace(get_button=lambda: (True, code)), pressed)

    def hat(self, axis, value):
        self.controller.hat_axis(self.device, SimpleNamespace(get_hat=lambda: (True, axis, value)))

    def test_actions_require_active_window_and_button_press(self):
        for code, action in ((304, "activate"), (305, "back"), (315, "menu"),
                             (308, "press_x"), (307, "toggle_sidebar")):
            with self.subTest(code=code):
                callback = self.actions[action]
                callback.reset_mock()
                self.button(code)
                callback.assert_called_once_with()
                self.button(code, False)
                callback.assert_called_once_with()
        self.actions["is_active"].return_value = False
        self.button(304)
        self.actions["activate"].assert_called_once_with()
        self.assertEqual(self.actions["on_input"].call_count, 5)

    def test_unmapped_xbox_uses_raw_x_and_y_codes(self):
        device = Mock()
        device.get_guid.return_value = ""
        device.get_name.return_value = "Unknown"
        device.get_mapping.return_value = None
        self.controller.attach(None, device)
        for code, action in ((307, "press_x"), (308, "toggle_sidebar")):
            event = SimpleNamespace(get_button=lambda code=code: (True, code))
            self.controller.button(device, event, True)
            self.actions[action].assert_called_once_with()

    def test_bluetooth_xbox_stick_uses_z_rz_without_paging(self):
        for mapping in (None, "guid,Xbox Series Controller,rightx:a2,righty:a3,lefttrigger:a5,"):
            device = Mock()
            device.get_guid.return_value = "050000005e040000130b000017050000"
            device.get_mapping.return_value = mapping
            device.has_input.side_effect = lambda kind, code: kind == 3 and code in (0, 1, 2, 5, 9, 10)
            self.controller.attach(None, device)
            signal = "event" if mapping else "absolute-axis-event"
            device.connect.assert_any_call(signal, self.controller.axis)
            for code in (2, 5):
                self.controller.axis(device, SimpleNamespace(get_absolute=lambda code=code: (True, code, 1)))
            self.actions["on_input"].assert_called_with("xbox")
            x, y = self.actions["scroll"].call_args.args
            assert x > 0 and y > 0
            if mapping:
                event = SimpleNamespace(get_button=lambda: (True, 312), get_hardware_type=lambda: 3,
                                        get_hardware_code=lambda: 5)
                self.controller.button(device, event, True)
                self.actions["turn_page"].assert_not_called()
            for axis, direction in ((10, -1), (9, 1)):
                for value in (-1, 0.2, 0.8, -0.1, 0.3, -1):
                    event = SimpleNamespace(get_absolute=lambda a=axis, v=value: (True, a, v))
                    self.controller.axis(device, event)
                self.actions["turn_page"].assert_called_once_with(direction)
                self.actions["turn_page"].reset_mock()
            self.controller.detach(None, device)

    def test_raw_xbox_triggers_are_not_sticks_when_rx_ry_exist(self):
        device = Mock()
        device.get_guid.return_value = ""
        device.get_mapping.return_value = None
        device.has_input.return_value = True
        self.controller.attach(None, device)
        for code in (2, 5):
            self.controller.axis(device, SimpleNamespace(get_absolute=lambda code=code: (True, code, -1)))
        self.actions["on_input"].assert_not_called()
        self.actions["scroll"].assert_not_called()
        self.controller.axis(device, SimpleNamespace(get_absolute=lambda: (True, 5, 1)))
        self.actions["turn_page"].assert_called_once_with(1)

    def test_bumpers_switch_tabs_on_press_only(self):
        for code in (310, 311):
            self.button(code)
            self.button(code, pressed=False)
        self.actions["is_active"].return_value = False
        self.button(310)

        self.assertEqual([call.args for call in self.actions["switch_tab"].call_args_list],
                         [(-1,), (1,)])
        self.actions["move"].assert_not_called()
        self.assertFalse(self.controller.held)

    def test_triggers_turn_one_page_per_pull(self):
        self.button(312)
        self.button(312)
        self.button(313)
        self.button(313)
        self.button(312, pressed=False)
        self.button(312)
        self.actions["is_active"].return_value = False
        self.button(313, pressed=False)
        self.button(313)
        self.assertEqual(self.actions["on_input"].call_count, 3)
        self.assertEqual([call.args for call in self.actions["turn_page"].call_args_list],
                         [(-1,), (1,), (-1,)])

    def test_repeat_timing_release_and_focus_loss(self):
        with patch.object(self.module, "monotonic", return_value=10) as now:
            self.button(545)
            self.actions["move"].assert_called_once_with("down")
            now.return_value = 10.34
            self.controller.repeat()
            self.assertEqual(self.actions["move"].call_count, 1)
            now.return_value = 10.36
            self.controller.repeat()
            self.assertEqual(self.actions["move"].call_count, 2)
            self.button(545, False)
            self.assertEqual(self.controller.timer, 0)
            self.button(544)
            self.controller.clear_held()
            self.assertFalse(self.controller.held)
            self.assertEqual(self.controller.timer, 0)
            self.actions["reset_focus"].assert_called_once_with()
        self.glib.source_remove.assert_called_with(42)

    def test_axis_dead_zone_and_disconnect_cleanup(self):
        def axis(value):
            self.controller.axis(self.device, SimpleNamespace(get_absolute=lambda: (True, 0, value)))
        self.button(304, pressed=False)
        self.hat(16, 0)
        axis(0.54)
        self.actions["on_input"].assert_not_called()
        self.actions["move"].assert_not_called()
        axis(-0.55)
        axis(-0.8)
        self.actions["on_input"].assert_called_once_with("playstation")
        self.actions["move"].assert_called_once_with("left")
        self.controller.detach(None, self.device)
        self.assertFalse(self.controller.held)
        self.assertFalse(self.controller.devices)
        self.assertEqual(self.device.disconnect.call_count, 4)
        self.assertEqual(self.controller.timer, 0)
        self.actions["reset_focus"].assert_called_once_with()

    def test_right_stick_scrolls_until_centered_or_disconnected(self):
        def axis(code, value):
            self.controller.axis(self.device, SimpleNamespace(get_absolute=lambda: (True, code, value)))

        axis(4, 0.15)
        self.actions["on_input"].assert_not_called()
        self.actions["scroll"].assert_not_called()
        axis(4, 1)
        axis(3, -0.6)
        x, y = self.actions["scroll"].call_args.args
        self.assertEqual(y, 1)
        self.assertAlmostEqual(x, -0.375)
        axis(3, 0.4)
        self.assertAlmostEqual(self.actions["scroll"].call_args.args[0], 0.15625)
        axis(3, 0)
        self.actions["scroll"].assert_called_with(0, y)
        axis(4, 0)
        self.actions["scroll"].assert_called_with(0, 0)
        axis(3, 1)
        self.controller.detach(None, self.device)
        self.actions["scroll"].assert_called_with(0, 0)
        self.actions["move"].assert_not_called()

    def test_dpad_hat_navigates_in_four_directions_and_releases_at_center(self):
        self.device.connect.assert_any_call("hat-axis-event", self.controller.hat_axis)
        with patch.object(self.module, "monotonic", return_value=10) as now:
            for axis in (16, 17):
                self.hat(axis, -1)
                self.hat(axis, -1)
                self.hat(axis, 1)
                self.hat(axis, 0)
            self.hat(18, 1)  # Other hats can be triggers, not directions.
            self.assertEqual([call.args[0] for call in self.actions["move"].call_args_list],
                             ["left", "right", "up", "down"])
            self.assertFalse(self.controller.held)
            self.assertEqual(self.controller.timer, 0)

            self.hat(17, 1)
            now.return_value = 10.36
            self.controller.repeat()
            self.hat(17, 0)
            self.assertEqual([call.args[0] for call in self.actions["move"].call_args_list[-2:]],
                             ["down", "down"])
            self.assertFalse(self.controller.held)

    def test_dpad_button_and_hat_reports_for_the_same_press_only_move_once(self):
        self.button(547)
        self.hat(16, 1)
        self.hat(16, 0)
        self.assertTrue(self.controller.held)
        self.button(547, False)
        self.assertFalse(self.controller.held)
        self.assertEqual(self.controller.timer, 0)
        self.actions["move"].assert_called_once_with("right")

    def test_close_disconnects_monitor_and_devices_and_is_repeatable(self):
        self.button(545)
        self.controller.close()
        self.controller.close()
        self.assertEqual(self.monitor.disconnect.call_count, 2)
        self.assertEqual(self.device.disconnect.call_count, 4)
        self.assertFalse(self.controller.held)
        self.assertEqual(self.controller.timer, 0)
