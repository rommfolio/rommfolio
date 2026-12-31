import hashlib
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from _inventory_fixtures import configure_window_library

from ._fixtures import GtkWindowFixture


class GtkMappingTests(GtkWindowFixture, unittest.TestCase):
    def test_setup_folder_reset_moves_managed_file_only_on_apply(self):
        self.check_folder_reset(self.window.setup_view)

    def test_hidden_preferences_folder_reset_moves_managed_file_only_on_apply(self):
        self.check_folder_reset(self.window.settings_view)

    def check_folder_reset(self, panel):
        from rommfolio.library.destinations import read_overrides
        from rommfolio.library.verification import Member
        from rommfolio.ui.gtk import Gtk

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery")
                      and not window.tasks.pending("library-problems"), "startup inventory checks")
        root = window.settings_file.parent / "roms"
        source = root / "Nintendo-SNES/game.rom"
        target = root / "snes/game.rom"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"test")
        overrides = {"snes": "Nintendo-SNES"}
        configure_window_library(window, root, overrides)
        game = dict(id=42, platform_id=1, fs_name=source.name)
        member = Member("Nintendo-SNES/game.rom", 4, "sha1", hashlib.sha1(b"test").hexdigest())
        with window.inventory.transaction() as db:
            window.inventory.record_installation(db, game, [member], "Nintendo-SNES", state="installed")

        window.client = SimpleNamespace(server="server")
        window.platforms = [dict(id=1, title="Super Nintendo Entertainment System", fs_slug="snes", count=1)]
        window.set_default_size(800, 700)
        if panel is window.setup_view:
            window.platform_settings.open_initial()
        else:
            window.hidden_platforms = {1}
            window.platform_settings.show()
        self.wait_for(lambda: 1 in panel.folder_fields, "platform folder")
        if panel is window.settings_view:
            panel.hidden_section.set_expanded(True)
        toggle = panel.platform_toggles[1]
        _, entry = panel.folder_fields[1]
        row = toggle.get_parent()

        def laid_out(orientation):
            return entry.get_mapped() and entry.get_width() > 0 and row.get_orientation() == orientation

        self.wait_for(lambda: entry.get_sensitive() and laid_out(Gtk.Orientation.HORIZONTAL), "inline folder")
        toggle.grab_focus()
        self.send_input("Tab")
        self.wait_for(lambda: panel.focused_folder_entry(window.get_focus()) is entry, "Tab to folder")
        window.input.move("right")
        assert window.get_focus() is entry.reset_button
        window.input.activate()
        self.wait_for(lambda: entry.get_text() == "snes", "pending reset")
        toggle.grab_focus()
        assert entry.apply_button.get_visible()
        assert read_overrides(window.settings_file) == overrides
        assert source.read_bytes() == b"test" and not target.exists()

        window.set_default_size(400, 600)
        self.wait_for(lambda: laid_out(Gtk.Orientation.VERTICAL) and window.get_focus() is toggle,
                      "toggle focus after stacking")
        window.input.move("down")
        assert panel.focused_folder_entry(window.get_focus()) is entry
        self.send_input("Escape")
        self.wait_for(lambda: entry.get_text() == "Nintendo-SNES", "cancelled reset")
        assert read_overrides(window.settings_file) == overrides
        assert source.read_bytes() == b"test" and not target.exists()

        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        window.set_default_size(600, 700)
        self.wait_for(lambda: laid_out(Gtk.Orientation.HORIZONTAL), "inline at normal text size")
        settings.set_property("gtk-xft-dpi", 192 * 1024)
        self.wait_for(lambda: laid_out(Gtk.Orientation.VERTICAL), "stacked at double text size")
        entry.reset_button.emit("clicked")
        window.input.move("right")
        assert window.get_focus() is entry.apply_button
        window.input.activate()
        self.wait_for(lambda: window.dialogs.blocking is not None, "move confirmation")
        self.assertTrue(source.exists() and not target.exists())
        window.dialogs.blocking.emit("response", "confirm")
        self.wait_for(lambda: not entry.apply_button.get_visible() and not window.tasks.pending("platform-counts")
                      and not window.tasks.pending("library-problems"), "default applied and inventory refreshed")
        assert target.read_bytes() == b"test" and not source.exists()
        assert read_overrides(window.settings_file) == {}
        assert entry.get_text() == "snes"

    def test_mapping_error_restores_preferences_after_progress(self):
        window = self.window
        window.client = SimpleNamespace(server="server")
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes", "count": 1}]
        window.hidden_platforms = set()
        configure_window_library(window, window.settings_file.parent)
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(lambda: panel.folder_fields[1][1].get_sensitive(), "folder mappings")
        release = Event()
        self.addCleanup(release.set)
        bar = window.status_bar

        def move(*args, progress, **kwargs):
            progress("Checking ROM file 2 of 4…", 0.25)
            release.wait(5)
            raise OSError("Move failed")

        announce = self.enterContext(patch.object(panel.dialog, "announce"))
        with patch("rommfolio.ui.folders.change_mapping", side_effect=move):
            window.folder_settings.save_folder(1, "nes", "Nintendo")
            self.wait_for(lambda: bar.fraction.get_mapped() and bar.fraction.get_fraction() == 0.25,
                          "move progress in Preferences")
            self.assertFalse(bar.cancel_scan.get_visible())
            release.set()
            self.wait_for(lambda: window.view == self.View.SETTINGS and panel.widget.get_mapped(),
                          "restored Preferences")
        self.assertFalse(bar.busy.get_visible())
        self.assertTrue(panel.widget.is_sensitive())
        self.assertEqual(bar.get_message(), "Move failed")
        assert [call.args[0] for call in announce.call_args_list] == ["Checking platform folder…", "Move failed"]

    def test_setup_folder_override_survives_manual_frontend_and_visibility(self):
        from rommfolio.library.destinations import read_overrides

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.settings_file.parent / "roms"
        root.mkdir()
        configure_window_library(window, root)
        window.client = SimpleNamespace(server="server")
        window.platforms = [dict(id=1, count=2, title="Mega Drive", fs_slug="md", icon_slugs=("genesis", "md"))]
        panel = window.setup_view
        window.platform_settings.open_initial()
        self.wait_for(lambda: 1 in panel.folder_fields and panel.folder_fields[1][1].get_sensitive(),
                      "setup folder field")
        entry = panel.folder_fields[1][1]
        assert entry.get_text() == "md"
        assert not entry.reset_button.get_visible()
        entry.set_text("megadrive")
        entry.emit("activate")
        self.wait_for(lambda: entry.saved == "megadrive", "applied regional choice")
        assert entry.reset_button.get_visible()
        panel.platform_toggles[1].set_active(False)
        panel.frontend.options["manual"].emit("clicked")
        self.wait_for(lambda: not panel.es_de_row.get_visible(), "manual frontend")
        assert entry.get_text() == "megadrive"
        panel.frontend.options["es-de"].emit("clicked")
        self.wait_for(panel.es_de_row.get_visible, "restored ES-DE frontend")
        assert read_overrides(window.settings_file) == {"md": "megadrive"}
        assert entry.get_text() == "megadrive"
        assert not list(root.iterdir())
