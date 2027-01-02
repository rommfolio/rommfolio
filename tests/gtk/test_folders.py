import hashlib
import unittest
from threading import Event, current_thread, get_ident
from types import SimpleNamespace
from unittest.mock import patch

from _catalogue_fixtures import seed_catalogue
from _inventory_fixtures import configure_window_library

from rommfolio.config import read_config

from ._fixtures import GtkWindowFixture


class GtkFolderTests(GtkWindowFixture, unittest.TestCase):
    def test_setup_offers_saved_folder_but_only_selects_it_after_scanning(self):
        from pathlib import Path

        from rommfolio.config import update_config
        from rommfolio.ui import folders

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        root = window.config_file.parent / "Games"
        update_config(window.config_file, rom_folder=str(root), hidden_platforms=[])
        window.platform_settings.open_initial()
        panel = window.setup_view
        self.wait_for(lambda: panel.folder_path.get_text() == str(root) and not window.tasks.pending("settings"),
                      "unavailable saved folder")
        primary = panel.continue_button
        assert primary.get_sensitive() and primary.get_label() == "_Change Folder…"
        with patch.object(folders, "choose_base_folder") as picker:
            primary.emit("clicked")
            assert picker.call_args.args[1] == Path.home() / "ROMs"
            root.mkdir()
            window.platform_settings.load_settings()
            self.wait_for(lambda: primary.get_label() == "_Scan ROM Folder", "available saved folder")
            assert not panel.rescan_button.get_visible()
            assert window.inventory.selection().root is None
            with patch.object(folders, "select_library", side_effect=folders.LibrarySwitchCancelled):
                primary.emit("clicked")
                self.wait_for(lambda: primary.get_sensitive() and primary.get_label() == "_Scan ROM Folder",
                              "retry canceled scan")
            assert window.inventory.selection().root is None
            primary.emit("clicked")
            self.wait_for(lambda: primary.get_label() == "_Continue", "scanned saved folder")
            assert primary.get_sensitive() and panel.rescan_button.get_visible()
            picker.assert_called_once()
        assert window.inventory.selection().root == root

    def test_es_de_folder_and_refresh_without_media_folder(self):
        from rommfolio.config import write_config
        from rommfolio.ui import folders

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        root = window.config_file.parent / "roms"
        custom = root.with_name("ES-DE & metadata")
        root.mkdir()
        custom.mkdir()
        configure_window_library(window, root)
        write_config(window.config_file, {"media_folder": None})
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(lambda: panel.es_de_button.get_mapped() and panel.es_de_button.is_sensitive(),
                      "gamelist chooser")
        self.assertTrue(panel.es_de_row.get_visible())
        panel.set_frontend(False)
        self.assertFalse(panel.es_de_row.get_visible())
        self.assertNotIn((panel.gamelist_action,), panel.control_rows())
        panel.set_frontend(True)
        with patch.object(folders, "choose_base_folder") as picker:
            panel.es_de_button.emit("clicked")
            picker.call_args.args[2](custom)
        self.wait_for(lambda: panel.es_de_row.get_subtitle() == str(custom), "saved ES-DE path")
        self.assertEqual(read_config(window.config_file)["es_de_folder"], str(custom))
        panel.gamelist_action.emit("activated")
        self.wait_for(lambda: "Refreshed gamelists" in window.status_bar.get_message(), "gamelist refresh")
        self.assertIsNone(read_config(window.config_file)["media_folder"])

    def test_setup_startup_switch(self):
        self.check_startup_switch(self.window.setup_view)

    def test_startup_switch_installs_only_after_folder_selection(self):
        self.check_startup_switch(self.window.settings_view)

    def check_startup_switch(self, panel):
        from rommfolio.ui import folders

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        root = window.config_file.parent / "ES-DE"
        root.mkdir(exist_ok=True)
        script = root / "scripts/startup/50-rommfolio"
        if panel is window.setup_view:
            window.platform_settings.open_initial()
        else:
            window.platform_settings.show()
        switch = panel.startup_updates
        button = panel.es_de_button
        self.wait_for(lambda: button.get_mapped() and button.is_sensitive(), "ES-DE folder chooser")
        assert not switch.get_active() and not switch.is_sensitive()
        assert (button,) in panel.control_rows() and (switch,) not in panel.control_rows()
        with patch.object(folders, "choose_base_folder") as picker:
            button.emit("clicked")
            picker.call_args.args[2](root)
            self.wait_for(switch.is_sensitive, "saved ES-DE folder")
            assert panel.es_de_row.get_subtitle() == str(root)
            assert not script.exists() and not switch.get_active()
            assert (switch,) in panel.control_rows()
            panel.activate(switch)
            self.wait_for(lambda: script.exists() and switch.is_sensitive(), "script installation")
            assert switch.get_active() and read_config(window.config_file)["defer_gamelists"]
            assert not button.is_sensitive() and (button,) not in panel.control_rows()
            panel.activate(switch)
            self.wait_for(lambda: not script.exists() and switch.is_sensitive(), "script removal")
            picker.assert_called_once()
        config = read_config(window.config_file)
        assert not config.get("defer_gamelists") and config["es_de_folder"] == str(root)
        assert button.is_sensitive()
        panel.set_frontend(False)
        assert not panel.es_de_row.get_visible() and (button,) not in panel.control_rows()
        assert not switch.get_visible() and (switch,) not in panel.control_rows()

    def test_apply_pending_gamelist_offline(self):
        from rommfolio.config import write_config
        from rommfolio.library.pending_gamelists import pending_update
        from rommfolio.library.verification import Member

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        root = window.config_file.parent / "roms"
        file = root / "snes/example.txt"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"test")
        configure_window_library(window, root)
        config = {"media_folder": None, "defer_gamelists": True}
        write_config(window.config_file, config)
        with window.inventory.transaction() as db:
            member = Member("snes/example.txt", 4, "sha256", hashlib.sha256(b"test").hexdigest())
            ident = window.inventory.record_installation(
                db, dict(id=1, platform_id=2, name="Example"), [member], "snes", state="installed")
            update = pending_update(config, window.inventory.read_selection(db), "snes", "snes",
                                    1, 2, file.name, {"name": "Example"})
            window.inventory.set_gamelist_update(db, ident, update)
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(panel.pending_action.get_mapped, "pending gamelist action")
        self.assertIn((panel.pending_action,), panel.control_rows())
        panel.pending_action.emit("activated")
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: "Applied 1" in window.status_bar.get_message(), "offline gamelist update")
        self.assertEqual(window.inventory.pending_gamelists(), 0)

    def test_media_folder_chooser_persists_without_changing_library(self):
        from rommfolio.ui import folders

        window = self.window
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        roms = window.config_file.parent / "roms"
        media = roms.with_name("Media & artwork")
        roms.mkdir()
        media.mkdir()
        configure_window_library(window, roms)
        selection = window.inventory.selection()
        panel = window.settings_view
        window.platform_settings.show()
        self.wait_for(lambda: panel.media_row.get_sensitive(), "media preferences")
        with patch.object(folders, "choose_base_folder") as picker:
            panel.media_button.emit("clicked")
            picker.call_args.args[2](media)
        self.wait_for(lambda: str(media) in panel.media_row.get_subtitle(), "saved media folder")
        self.assertEqual(read_config(window.config_file)["media_folder"], str(media))
        window.platform_settings.load_settings()
        self.wait_for(lambda: not window.tasks.pending("settings"), "reloaded preferences")
        self.assertIn(str(media), panel.media_row.get_subtitle())
        self.wait_for(panel.media_button.get_mapped, "mapped folder controls")
        panel.media_button.grab_focus()
        window.input.move("down")
        self.assertTrue(window.get_focus().is_ancestor(panel.media_section))
        self.assertEqual(window.inventory.selection(), selection)

    def test_setup_and_settings_dispatch_gtk_events_while_selection_is_locked(self):
        from rommfolio.ui import platform_settings

        window = self.window
        window.client = SimpleNamespace(server="server")
        root = window.config_file.parent
        configure_window_library(window, root)
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        selection = window.inventory.selection
        ui_thread = get_ident()
        reads = []

        def read_selection():
            reads.append(get_ident())
            return selection()

        def config(file):
            reads.append(get_ident())
            return read_config(file)

        with patch.object(window.inventory, "selection", side_effect=read_selection), \
                patch.object(platform_settings, "read_config", side_effect=config):
            for setup in (True, False):
                reads.clear()
                with window.inventory.transaction() as db:
                    db.execute("BEGIN EXCLUSIVE")
                    if setup:
                        window.platforms_loaded([])
                    else:
                        window.platform_settings.show()
                    tick = Event()
                    self.GLib.idle_add(tick.set)
                    self.wait_for(lambda tick=tick: len(reads) >= 2 and tick.is_set(),
                                  "GTK dispatch during SQLite lock")
                    self.assertNotIn(ui_thread, reads)
                    self.assertTrue(window.tasks.pending("initial-settings" if setup else "settings"))
                panel = window.setup_view if setup else window.settings_view
                self.wait_for(lambda panel=panel: panel.folder_path.get_text() == str(root),
                              "folder after unlock")
                self.assertTrue(panel.folder_space.get_visible())
                self.assertNotIn(ui_thread, reads)

    def test_switch_while_capacity_is_delayed_clears_space_and_rejects_old_result(self):
        from rommfolio.library import filesystem
        from rommfolio.ui import folders

        window = self.window
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        old = window.config_file.parent / "old"
        new = old.with_name("new")
        old.mkdir()
        new.mkdir()
        configure_window_library(window, old)
        panel = window.settings_view
        window.platform_settings.show()
        self.wait_for(panel.folder_space.get_visible, "initial capacity")
        started, release = Event(), Event()
        self.addCleanup(release.set)
        threads = []
        old_workers = []

        def space(root):
            threads.append(get_ident())
            if root == old:
                old_workers.append(current_thread())
                started.set()
                release.wait(5)
                return 100
            return 200

        def display(root):
            threads.append(get_ident())
            return f"/host/{root.name}"

        with patch.object(filesystem, "library_free_space", side_effect=space), \
                patch.object(filesystem, "library_display_path", side_effect=display), \
                patch.object(folders, "choose_base_folder", side_effect=lambda w, r, choose, report: choose(new)):
            window.settings_view.dialog.close()
            self.wait_for(lambda: window.view != self.View.SETTINGS, "close Preferences")
            window.platform_settings.show()
            self.assertFalse(panel.folder_space.get_visible())
            self.wait_for(started.is_set, "slow capacity check")
            with window.inventory.transaction() as db:
                db.execute("BEGIN EXCLUSIVE")
                panel.folder_button.emit("clicked")
                self.focus_confirmation()
                window.input.activate()
                tick = Event()
                self.GLib.idle_add(tick.set)
                self.wait_for(tick.is_set, "responsive GTK during locked folder switch")
                self.assertEqual(window.view, self.View.LOADING)
            # Reloading Preferences starts another inspection after the initial switch.
            self.wait_for(lambda: not window.tasks.pending("settings")
                          and not window.tasks.pending("folder-info")
                          and panel.folder_path.get_text() == "/host/new", "new folder inspection")
            self.assertNotIn(get_ident(), threads)
            self.assertTrue(old_workers[0].is_alive())
            release.set()
            self.wait_for(lambda: not old_workers[0].is_alive(), "old capacity worker")
            self.assertEqual(panel.folder_path.get_text(), "/host/new")
            self.wait_for(lambda: not window.tasks.pending("folder-usage"), "new folder size")
            used = self.GLib.format_size(new.stat().st_blocks * 512)
            self.assertEqual(panel.folder_space.get_text(), f"{used} used · {self.GLib.format_size(200)} available")

    def test_changing_base_folder_updates_settings_and_switches_installed_games(self):
        from rommfolio.ui import folders

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        window.hidden_platforms = set()
        old_root = window.settings_file.parent / "ROMs"
        new_root = window.settings_file.parent / "Games"
        old_root.mkdir()
        new_root.mkdir()
        old_rom = old_root / "old.rom"
        old_rom.write_bytes(b"keep")
        configure_window_library(window, old_root, {})
        window.rom_root = old_root
        with window.inventory.transaction() as db:
            db.execute("INSERT INTO installs(id,rom_id,state,title) VALUES(1,1,'installed','Old game')")
        seed_catalogue(window.client, [{"id": 1, "name": "Old game"}])
        window.games_view.reset()
        window.navigation.open_games("installed-games")
        self.wait_for(lambda: [row["id"] for row in window.library_grid.rows] == [1], "old library's installed games")
        window.navigation.open_preferences()
        self.wait_for(lambda: window.settings_view.folder_path.get_text() == str(old_root), "current folder")

        def choose(_window, current, selected, _report):
            self.assertEqual(current, old_root)
            selected(new_root)

        with patch.object(folders, "choose_base_folder", side_effect=choose):
            window.settings_view.folder_button.emit("clicked")
            dialog = self.wait_for_dialog()
            self.assertIsNotNone(dialog)
            self.assertEqual(dialog.get_default_widget().get_child().get_text(), "Cancel")
            window.input.activate()
            self.assertIs(window.dialogs.active, window.settings_view.dialog)
            self.assertEqual(window.inventory.selection().root, old_root)
            window.settings_view.folder_button.emit("clicked")
            self.focus_confirmation()
            self.assertEqual(window.dialogs.active.get_focus().get_child().get_text(), "Scan Only")
            window.input.activate()
            self.wait_for(lambda: window.rom_root == new_root, "switched library")
        self.assertIs(window.view, self.View.SETTINGS)
        self.wait_for(lambda: window.settings_view.folder_path.get_text() == str(new_root), "new folder")
        assert read_config(window.config_file)["rom_folder"] == str(new_root)
        self.assertEqual(old_rom.read_bytes(), b"keep")
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES, "return to All Games")
        window.navigation.open_destination("installed-games")
        self.wait_for(lambda: window.games_view.browser.query is not None, "new library's installed games")
        self.assertEqual(window.library_grid.rows, [])
        self.assertEqual(window.inventory.entries(), [])
