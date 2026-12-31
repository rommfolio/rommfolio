import unittest
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import history_entries

from rommfolio.config import read_config, write_config

from ._fixtures import GtkWidgetFixture, GtkWindowFixture


class GtkSettingsControlTests(GtkWidgetFixture, unittest.TestCase):
    def setUp(self):
        from rommfolio.ui.settings import SettingsView

        self.panel = SettingsView(title=None, on_change=Mock(), on_mapping=Mock())

    def host_preferences(self, width=800):
        from rommfolio.ui.gtk import Adw
        window = Adw.Window(default_width=width, default_height=600)
        self.addCleanup(window.destroy)
        window.present()
        self.panel.dialog.present(window)
        self.wait_for(lambda: window.is_active() and self.panel.widget.get_width() > 0, "preferences layout")
        return window

    def test_platform_visibility_changes_only_on_activation(self):
        panel = self.panel
        panel.set_platforms([{"id": 11, "count": 1, "title": "NES"}, {"id": 4, "count": 1234, "title": "SNES"}], {4})
        assert panel.platform_toggles[4].get_child().get_text() == "SNES (1,234)"
        self.assertEqual(panel.visibility_choices(), ({11, 4}, {4}))
        panel.on_change.assert_not_called()
        toggle = panel.platform_toggles[11]
        panel.activate(toggle)
        panel.on_change.assert_called_once_with()
        self.assertEqual(panel.visibility_choices(), ({11, 4}, {11, 4}))

    def test_hide_and_restore_last_platform_preserves_order_edits_and_focus(self):
        panel = self.panel
        panel.set_platforms([{"id": 11, "count": 1, "title": "NES", "fs_slug": "nes"},
                             {"id": 4, "count": 1, "title": "SNES", "fs_slug": "snes"}], set())
        window = self.host_preferences()
        first, second = panel.platform_toggles.values()
        _, entry = panel.folder_fields[11]
        entry.grab_focus()
        entry.set_text("Unapplied")
        second.grab_focus()
        panel.activate(window.get_focus())
        header = window.get_focus()
        self.assertTrue(header.is_ancestor(panel.hidden_section))
        panel.move(header, "up")
        self.assertIs(window.get_focus(), first)
        panel.activate(first)
        self.assertIs(window.get_focus(), header)
        self.assertIsNone(panel.platform_list.get_first_child())
        panel.activate(header)
        self.wait_for(first.get_mapped, "expanded hidden platforms")
        self.assertEqual(list(panel.hidden_list), [first.get_parent(), second.get_parent()])
        panel.move(window.get_focus(), "down")
        self.assertIs(window.get_focus(), first)
        panel.move(first, "right")
        self.assertIs(panel.focused_folder_entry(window.get_focus()), entry)
        panel.move(window.get_focus(), "right")
        self.assertIs(window.get_focus(), entry.apply_button)
        panel.move(window.get_focus(), "down")
        panel.move(window.get_focus(), "left")
        panel.move(window.get_focus(), "left")
        self.assertIs(window.get_focus(), second)
        panel.activate(second)
        self.assertIs(window.get_focus(), second)
        panel.move(second, "down")
        self.assertIs(window.get_focus(), header)
        panel.move(header, "down")
        self.assertIs(window.get_focus(), first)
        panel.activate(first)
        self.assertIs(window.get_focus(), first)
        self.assertFalse(panel.hidden_section.get_visible())
        self.assertFalse(panel.hidden_section.get_expanded())
        self.assertEqual(list(panel.platform_list), [first.get_parent(), second.get_parent()])
        self.assertEqual(entry.get_text(), "Unapplied")
        panel.on_mapping.assert_not_called()

    def test_hidden_settings_row_still_applies_local_folder_override(self):
        panel = self.panel
        panel.set_platforms([{"id": 4, "count": 1, "title": "NES", "fs_slug": "nes"}], {4})
        panel.hidden_section.set_expanded(True)
        _, entry = panel.folder_fields[4]
        self.assertTrue(entry.is_ancestor(panel.hidden_list))
        window = self.host_preferences()
        self.wait_for(entry.get_mapped, "mapped folder row")
        entry.grab_focus()
        entry.set_text(" Nintendo-NES ")
        panel.move(window.get_focus(), "right")
        window.get_focus().emit("clicked")
        panel.on_mapping.assert_called_once_with(4, "nes", "Nintendo-NES")
        self.assertEqual(panel.visibility_choices(), ({4}, {4}))

    def test_settings_controller_can_reach_apply_when_folder_controls_wrap(self):
        panel = self.panel
        panel.set_platforms([{"id": 4, "count": 1, "title": "NES", "fs_slug": "nes"}], set())
        window = self.host_preferences(width=400)
        toggle = panel.platform_toggles[4]
        _, entry = panel.folder_fields[4]
        self.wait_for(lambda: panel.compact and entry.get_mapped(), "wrapped folder controls")
        toggle.grab_focus()
        panel.move(window.get_focus(), "down")
        self.assertIs(panel.focused_folder_entry(window.get_focus()), entry)
        entry.set_text("Edited")
        panel.move(window.get_focus(), "right")
        self.assertIs(window.get_focus(), entry.apply_button)
        panel.move(window.get_focus(), "up")
        self.assertIs(window.get_focus(), toggle)

        window.set_default_size(800, 480)
        self.wait_for(lambda: not panel.compact and window.get_focus() is toggle,
                      "toggle focus after folder controls move inline")
        panel.move(window.get_focus(), "right")
        self.assertIs(panel.focused_folder_entry(window.get_focus()), entry)


class GtkSettingsTests(GtkWindowFixture, unittest.TestCase):
    def test_preference_writes_are_ordered_and_callbacks_run_on_the_main_loop(self):
        window = self.window
        started, release = Event(), Event()
        self.addCleanup(release.set)
        writes, callbacks = [], []

        def record(value):
            callbacks.append((value, get_ident(), self.GLib.MainContext.default().is_owner()))

        def first():
            started.set()
            release.wait(5)
            writes.append(get_ident())
            window.tasks.post(record, "progress")
            raise ValueError("failed")

        def second():
            writes.append(get_ident())
            return "saved"

        settings = window.platform_settings
        settings.save_preference(first, "first", rollback=lambda: record("rollback"))
        assert started.wait(5)
        settings.save_preference(second, "second", saved=record)
        release.set()
        self.wait_for(lambda: len(callbacks) == 3, "preference callbacks")
        assert len(writes) == 2 and writes[0] == writes[1] != get_ident()
        assert callbacks == [(value, get_ident(), True) for value in ("progress", "rollback", "saved")]

    def test_setup_and_preferences_offer_the_same_settings_in_order(self):
        from rommfolio.ui.gtk import Adw

        setup, preferences = self.window.setup_view, self.window.settings_view
        # Account edits and maintenance actions aren't part of first-run setup.
        separate = {setup.continue_button, preferences.edit_server, preferences.change_token,
                    preferences.gamelist_action, preferences.pending_action,
                    *preferences.media_actions, *preferences.cache_buttons}

        def settings(panel):
            panel.set_library_folder("/Games", available=True)
            for controls in panel.control_rows():
                for control in controls:
                    if control not in separate:
                        row = control if isinstance(control, Adw.PreferencesRow) else control.get_ancestor(
                            Adw.PreferencesRow)
                        yield type(control), row.get_title()

        assert list(settings(setup)) == list(settings(preferences))

    def check_frontend_focus(self, panel):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        panel.frontend.button.grab_focus()
        window.input.move("up")
        assert window.get_focus() is panel.folder_button
        window.input.move("down")
        assert window.get_focus().is_ancestor(panel.frontend.button)
        window.emit("move-focus", Gtk.DirectionType.TAB_FORWARD)
        assert window.get_focus() is panel.es_de_button

    def test_setup_scroll_keeps_continue_visible_and_follows_group_order(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = []
        write_config(window.config_file, {"screenshot_cache_bytes": 0, "history_retention_days": 17})
        window.set_default_size(420, 480)
        window.platform_settings.open_initial()
        panel = window.setup_view
        scroll = panel.viewport.get_ancestor(Gtk.ScrolledWindow)
        self.wait_for(lambda: panel.compact and panel.frontend.button.is_sensitive()
                      and scroll.get_vscrollbar().get_mapped(), "narrow setup")
        assert panel.screenshot_cache.value == 0
        assert panel.retention_spin.get_value() == 17
        # The breakpoint bin unmaps the form during its first transition.
        self.wait_for(lambda: panel.es_de_button.get_mapped() and panel.es_de_button.get_width() > 0,
                      "mapped folder actions")
        assert not scroll.get_overlay_scrolling()
        assert scroll.get_parent().get_ancestor(Gtk.ScrolledWindow) is None
        self.check_frontend_focus(panel)
        adjustment = scroll.get_vadjustment()
        for compact in (True, False):
            if not compact:
                window.set_default_size(1200, 800)
                self.wait_for(lambda: not panel.compact and scroll.get_width() > 540, "wide setup")
            footer = panel.continue_button.compute_bounds(window)[1]
            viewport = scroll.compute_bounds(window)[1]
            assert viewport.get_y() + viewport.get_height() < footer.get_y()
            assert footer.get_y() + footer.get_height() <= window.get_height()
            for value in (adjustment.get_upper(), 0):
                adjustment.set_value(value)
                assert panel.continue_button.compute_bounds(window)[1].get_y() == footer.get_y()

    def test_preferences_resize_with_window(self):
        from rommfolio.ui.gtk import Gtk

        # Large text forces a breakpoint change as well as a dialog resize.
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        settings.set_property("gtk-xft-dpi", 120 * 1024)
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.set_default_size(800, 740)
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(lambda: panel.compact and 0 < panel.widget.get_width() < 640 and panel.frontend.button.is_sensitive()
                      and panel.server_url.get_mapped(),
                      "smaller preferences")
        panel.edit_server.grab_focus()
        assert window.get_focus().is_ancestor(panel.server_url)
        small = panel.server_url.get_width()
        window.set_default_size(1440, 800)
        self.wait_for(lambda: not panel.compact and panel.server_url.get_width() > small
                      and window.get_focus().is_ancestor(panel.server_url), "wide preferences with focus restored")

    def test_platform_rows_follow_reported_counts_not_catalogue_or_installations(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms_view.counts = {1: 1, 2: 1}
        write_config(window.config_file, {"hidden_platforms": [2]})
        platforms = [dict(id=1, title="NES", fs_slug="nes", catalogue_count=1),
                     dict(id=2, title="SNES", fs_slug="snes", catalogue_count=0)]
        for count in (2, 0, 1):
            window.hidden_platforms = set(read_config(window.config_file)["hidden_platforms"])
            window.platforms_view.publish([dict(p, count=count) for p in platforms])
            for panel in (window.setup_view, window.settings_view):
                panel.set_platforms(window.platforms_view.latest_platforms, window.hidden_platforms)
                panel.set_folder_overrides({"snes": "Nintendo-SNES"})
                if count:
                    self.assertEqual(panel.visibility_choices(), ({1, 2}, {2}))
                    self.assertEqual(panel.folder_fields[2][1].get_text(), "Nintendo-SNES")
                else:
                    self.assertEqual(panel.visibility_choices(), (set(), set()))
                    self.assertFalse(panel.folder_fields)
                    self.assertEqual(window.platform_settings.save_choices(*panel.visibility_choices()), "")
                    self.assertTrue(window.navigation.rows[2].is_sensitive())

    def test_preferences_keyboard_and_controller_follow_group_order(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        self.resize_window(420, 600)
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [{"id": 1, "count": 1, "title": "NES"}], set()
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(lambda: panel.compact and panel.frontend.button.is_sensitive() and panel.server_url.get_mapped(),
                      "narrow preferences")
        assert window.get_focus().is_ancestor(panel.server_url)
        window.emit("move-focus", Gtk.DirectionType.TAB_FORWARD)
        assert window.get_focus().is_ancestor(panel.api_token)
        window.input.move("down")
        assert window.get_focus() is panel.folder_button
        window.emit("move-focus", Gtk.DirectionType.TAB_BACKWARD)
        assert window.get_focus().is_ancestor(panel.api_token)
        window.emit("move-focus", Gtk.DirectionType.TAB_FORWARD)
        assert window.get_focus() is panel.folder_button
        self.check_frontend_focus(panel)
        panel.platform_toggles[1].grab_focus()
        window.input.move("down")
        assert window.get_focus() is panel.media_button

    def test_frontend_menu_locks_media_format_to_es_de(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [], set()
        panel = window.settings_view
        window.platform_settings.show()
        menu = panel.frontend
        self.wait_for(lambda: menu.button.get_mapped() and menu.button.is_sensitive(), "frontend chooser")
        assert menu.value == "es-de"
        menu.button.grab_focus()
        window.input.activate()
        self.wait_for(menu.popover.get_mapped, "frontend choices")
        window.input.move("up")
        assert window.get_focus() is menu.options["manual"]
        assert menu.options["es-de"].get_active()
        window.input.activate()
        self.wait_for(lambda: read_config(window.config_file).get("frontend") == "manual"
                      and not window.tasks.pending(("preference", "frontend"))
                      and not window.tasks.pending("settings"), "saved None")
        assert menu.options["manual"].get_active()
        assert not panel.frontend_group.get_description()
        assert not panel.frontend_row.get_subtitle()
        assert not any(row.get_visible() for row in (panel.es_de_row, panel.startup_updates,
                                                     panel.gamelist_action, panel.pending_action))
        assert not panel.format_row.get_visible()
        menu.button.grab_focus()
        window.input.move("down")
        assert window.get_focus() is panel.download_media
        menu.options["es-de"].emit("clicked")
        self.wait_for(lambda: read_config(window.config_file).get("frontend") == "es-de", "restored ES-DE")
        assert panel.frontend_group.get_description()
        assert panel.es_de_row.get_visible() and panel.startup_updates.get_visible()
        assert panel.gamelist_action.get_visible()

        assert panel.format_row.get_visible()
        assert not panel.download_media.get_visible()
        assert panel.media_row.get_title() == "ES-DE media directory"

    def test_manual_media_toggle_restores_folder(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [], set()
        folder = window.config_file.parent / "art"
        folder.mkdir()
        write_config(window.config_file, {"media_folder": str(folder), "frontend": "manual"})
        panel = window.settings_view
        window.platform_settings.show()
        toggle = panel.download_media
        self.wait_for(lambda: toggle.get_mapped() and toggle.is_sensitive(), "media toggle")
        assert not toggle.get_active()
        assert not panel.media_row.get_visible()
        toggle.grab_focus()
        window.input.activate()
        self.wait_for(lambda: read_config(window.config_file).get("media_download_format") == "all",
                      "all media")
        assert panel.media_row.get_title() == "Media directory"
        assert str(folder) in panel.media_row.get_subtitle()
        assert all(action.get_visible() for action in panel.media_actions)
        window.input.activate()
        self.wait_for(lambda: read_config(window.config_file).get("media_download_format") == "none",
                      "disabled downloads")
        window.platform_settings.load_settings()
        self.wait_for(lambda: not window.tasks.pending("settings"), "reloaded preferences")
        assert not toggle.get_active()
        assert not panel.media_row.get_visible()
        assert (panel.media_section,) not in panel.control_rows()
        assert read_config(window.config_file)["media_folder"] == str(folder)

    def test_media_types_without_server_inventory_and_controller_persistence(self):
        from rommfolio.romm.media import MEDIA_TYPES

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [], set()
        panel = window.settings_view
        window.platform_settings.show()
        section = panel.media_section
        self.wait_for(lambda: section.get_mapped() and section.is_sensitive(), "media types")
        self.assertEqual(set(panel.media_types), MEDIA_TYPES)
        self.assertTrue(all(row.get_active() for row in panel.media_types.values()))
        self.assertNotIn("media_download_types", read_config(window.config_file))
        section.grab_focus()
        window.input.activate()
        boxes = panel.media_types["box3d"]
        self.wait_for(boxes.get_mapped, "expanded media types")
        window.input.move("down")
        window.input.activate()
        self.assertFalse(boxes.get_active())
        window.input.move("down")
        window.input.activate()
        selected = MEDIA_TYPES - {"box3d", "box2d_back"}
        self.wait_for(lambda: read_config(window.config_file).get("media_download_types") == sorted(selected),
                      "saved media types")
        window.platform_settings.load_settings()
        self.wait_for(lambda: not window.tasks.pending("settings"), "reloaded media types")
        self.assertEqual({key for key, row in panel.media_types.items() if row.get_active()}, selected)
        window.input.move("up")
        window.input.move("up")
        window.input.activate()
        self.assertFalse(section.get_expanded())

    def test_button_prompts_follow_last_controller_and_saved_override(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms, window.hidden_platforms = [], set()
        window.platform_settings.show()
        panel = window.settings_view
        menu = panel.button_prompts
        self.wait_for(lambda: menu.button.get_mapped() and menu.button.is_sensitive(), "prompt chooser")
        assert menu.value == "automatic"

        def check(style):
            nav = self.window.navigation
            for stack in (nav.sidebar_content, nav.menu_content):
                assert stack.get_visible_child_name() == style

        controller = window.input.controller
        sony = Mock(**{"get_guid.return_value": "", "get_name.return_value": "DualSense Wireless Controller",
                       "get_mapping.return_value": None})
        unknown = Mock(**{"get_guid.return_value": "", "get_name.return_value": "Wireless Controller",
                          "get_mapping.return_value": None})
        controller.attach(None, sony)
        controller.attach(None, unknown)
        check("desktop")
        event = SimpleNamespace(get_button=lambda: (True, 314))
        controller.button(sony, event, True)
        check("playstation")
        controller.button(unknown, event, True)
        check("xbox")
        controller.button(sony, event, False)
        check("xbox")

        panel.verify_downloads.grab_focus()
        window.input.move("down")
        assert window.get_focus().is_ancestor(menu.button)
        window.input.activate()
        self.wait_for(menu.popover.get_mapped, "prompt choices")
        window.input.move("down")
        window.input.activate()
        self.wait_for(lambda: menu.value == "xbox", "Xbox override")
        controller.button(sony, event, True)
        check("xbox")
        menu.options["disabled"].emit("clicked")
        controller.button(unknown, event, True)
        check("desktop")
        menu.options["automatic"].emit("clicked")
        check("xbox")
        window.input.desktop_input()
        menu.options["playstation"].emit("clicked")
        check("desktop")
        self.wait_for(lambda: read_config(window.config_file).get("button_prompts") == "playstation",
                      "saved PlayStation override")
        window.settings_view.dialog.force_close()
        window.close()
        self.open_window(str(window.config_file.parent.parent))
        self.wait_for(lambda: self.window.view == self.View.CONNECT, "restored preferences")
        check("desktop")
        self.window.input.controller.on_input("xbox")
        check("playstation")
        self.send_input("F8")
        self.wait_for(lambda: self.window.navigation.menu_content.get_visible_child_name() == "desktop",
                      "keyboard hides override")
        check("desktop")

    def test_download_speed_converts_units_and_updates_active_client(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example", download_limit=0)
        window.platforms, window.hidden_platforms = [], set()
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(panel.speed_spin.is_sensitive, "download settings")
        assert panel.speed_unit.value == "MB/s" and panel.speed_spin.get_value() == 0
        panel.speed_spin.set_value(1.25)
        self.wait_for(lambda: window.client.download_limit == 1_250_000, "live limit")
        panel.speed_unit.options["KB/s"].emit("clicked")
        assert panel.speed_spin.get_value() == 1250
        panel.speed_spin.set_value(12.5)
        self.wait_for(lambda: window.client.download_limit == 12_500, "fractional KB/s")
        panel.set_download_speed(0, "MB/s")
        window.platform_settings.load_settings()
        self.wait_for(lambda: not window.tasks.pending("settings"), "restored preferences")
        assert panel.speed_unit.value == "KB/s" and panel.speed_spin.get_value() == 12.5
        panel.speed_unit.options["MB/s"].emit("clicked")
        assert panel.speed_spin.get_value() == 0.0125
        panel.speed_spin.set_value(0)
        self.wait_for(lambda: window.client.download_limit == 0, "unlimited downloads")

    def test_download_read_back_is_opt_in_and_persisted(self):
        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = []
        window.hidden_platforms = set()
        window.platform_settings.show()
        self.wait_for(lambda: not window.tasks.pending("settings"), "settings preferences")
        toggle = window.settings_view.verify_downloads
        self.assertFalse(toggle.get_active())
        window.settings_view.retention_spin.grab_focus()
        window.input.move("down")
        self.assertIs(window.get_focus(), toggle)
        window.input.activate()
        self.wait_for(lambda: read_config(window.config_file).get("verify_downloads") is True, "saved verification")
        window.settings_view.set_verify_downloads(False)
        window.platform_settings.load_settings()
        self.wait_for(lambda: not window.tasks.pending("settings"), "settings preferences")
        self.assertTrue(toggle.get_active())

    def test_history_retention_is_editable_without_cleaning_history_until_startup(self):
        from rommfolio.ui.gtk import Gdk

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = [{"id": 1, "count": 1, "title": "NES", "fs_slug": "nes"}]
        window.hidden_platforms = set()
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup history cleanup")
        with patch("rommfolio.library.history.time", return_value=1):
            event_id = window.inventory.history.start(
                {"id": 1, "name": "Game"}, window.platforms[0], 10)
            window.inventory.history.finish(event_id, "downloaded", "")
        window.platform_settings.show()
        self.wait_for(lambda: not window.tasks.pending("settings"), "settings preferences")
        spin = window.settings_view.retention_spin
        self.assertEqual(spin.get_value(), 7)

        self.wait_for(spin.get_mapped, "mapped retention field")
        spin.grab_focus()
        spin.set_text("0")
        self.assertEqual(spin.get_value(), 7)
        for key in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_e, Gdk.KEY_Return):
            self.assertFalse(window.input.key_pressed(None, key, 0, 0))
        self.send_input("Return")
        self.wait_for(lambda: read_config(window.config_file).get("history_retention_days") == 0, "retention")
        window.input.move("right")
        self.wait_for(lambda: read_config(window.config_file).get("history_retention_days") == 1, "retention")
        self.assertEqual([event.id for event in history_entries(window.inventory)], [event_id])

    def test_folder_edit_stays_visible_across_breakpoints_until_apply(self):
        from rommfolio.ui.gtk import Gdk, Gtk

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = [{"id": i, "count": 1, "title": f"Platform {i}", "fs_slug": f"p{i}"} for i in range(30)]
        window.hidden_platforms = set()
        panel = window.settings_view
        panel.on_mapping = Mock()
        window.platform_settings.show()
        self.wait_for(lambda: 20 in panel.folder_fields and panel.folder_fields[20][1].get_sensitive()
                      and not window.tasks.pending("folder-mappings"), "folder rows")
        _, entry = panel.folder_fields[20]
        row = panel.platform_toggles[20].get_parent()
        self.wait_for(lambda: entry.get_mapped() and entry.get_height() > 0, "mapped folder row")
        entry.grab_focus()
        panel.set_folder_overrides({"p20": "Restored"})
        entry.emit("activate")
        entry.set_text("Pending")
        self.send_input("Escape")
        self.wait_for(lambda: entry.get_text() == "Restored", "cancelled folder edit")
        window.input.activate()
        keyboard = window.controller_keyboard
        keyboard.draft.set_text("Edited")
        keyboard.accept()
        self.wait_for(lambda: window.controller_keyboard is None, "draft accepted")
        for key in (Gdk.KEY_Left, Gdk.KEY_e, Gdk.KEY_bracketright, Gdk.KEY_Return):
            self.assertFalse(window.input.key_pressed(None, key, 0, 0))

        def visible():
            ok, bounds = entry.compute_bounds(panel.viewport)
            return (ok and bounds.get_y() >= 0
                    and bounds.get_y() + bounds.get_height() <= panel.viewport.get_height())

        self.wait_for(visible, "focused entry")
        for width, height, orientation in ((420, 480, Gtk.Orientation.VERTICAL),
                                           (800, 740, Gtk.Orientation.HORIZONTAL)):
            window.set_default_size(width, height)
            self.wait_for(lambda orientation=orientation: row.get_orientation() == orientation
                          and entry.get_mapped() and visible()
                          and panel.focused_folder_entry(window.get_focus()) is entry, "resized folder row")
            self.assertEqual(entry.get_text(), "Edited")
        panel.on_mapping.assert_not_called()
        window.input.move("right")
        self.assertIs(window.get_focus(), entry.apply_button)
        window.input.activate()
        self.wait_for(lambda: panel.on_mapping.called, "explicit Apply")
        panel.on_mapping.assert_called_once_with(20, "p20", "Edited")
        entry.grab_focus()
        entry.set_text("Second")
        self.send_input("Return")
        self.wait_for(lambda: panel.on_mapping.call_count == 2, "Enter applies once")
        panel.on_mapping.assert_called_with(20, "p20", "Second")
