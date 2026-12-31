import json
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rommfolio.config import read_config, save_platform_preferences
from rommfolio.romm.browsing import GameQuery
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import SettingsFixture, run_inline


class PlatformPreferenceTests(unittest.TestCase):
    def test_saving_platform_preferences_preserves_connection_and_unlisted_platforms(self):
        file = Path(self.enterContext(TemporaryDirectory())) / "config.json"
        connection = {"url": "https://romm.example", "token": "test"}
        file.write_text(json.dumps({
            "connection": connection,
            "hidden_platforms": [7],
        }))

        save_platform_preferences(file, {1, 2}, {2})

        self.assertEqual(json.loads(file.read_text()), {
            "connection": connection,
            "hidden_platforms": [2, 7],
        })


class SettingsTests(SettingsFixture, unittest.TestCase):
    def test_rapid_preference_edits_are_serial_and_only_latest_failure_rolls_back(self):
        window = self.settings_window()
        window.view = self.module.View.SETTINGS
        deliveries = Queue()
        window.tasks = BackgroundTasks(deliveries.put)
        settings = window.platform_settings
        writes = []

        def save(path, config):
            writes.append((get_ident(), config["verify_downloads"]))
            if config["verify_downloads"]:
                raise OSError("read only")

        with patch("rommfolio.config.write_config", save):
            for enabled in (True, False, True):
                settings.save_verify_downloads(enabled)
            for _ in range(3):
                deliveries.get(timeout=5)()

        self.assertEqual([value for _, value in writes], [True, False, True])
        self.assertNotIn(get_ident(), [thread for thread, _ in writes])
        window.settings_view.set_verify_downloads.assert_called_once_with(False)
        window.status_bar.set_message.assert_called_once_with(
            "Could not save download verification preference: read only")

    def test_queued_inspections_do_not_update_a_different_view_session_or_library(self):
        for changed in ("view", "client", "library"):
            with self.subTest(changed=changed):
                window = self.settings_window()
                window.view = self.module.View.SETTINGS
                deliveries = Queue()
                window.tasks = self.module.BackgroundTasks(deliveries.put)
                selection = window.inventory.selection()
                window.folder_settings.show_folder(selection)
                window.platform_settings.load_mappings(selection)
                window.platform_settings.load_settings()
                callbacks = [deliveries.get(timeout=5) for _ in range(3)]
                window.settings_view.set_library_folder.reset_mock()
                if changed == "view":
                    window.view = self.module.View.GAMES
                elif changed == "client":
                    window.client = SimpleNamespace(server="server")
                else:
                    window.tasks.invalidate_library()
                for deliver in callbacks:
                    deliver()
                window.settings_view.set_library_folder.assert_not_called()
                window.settings_view.set_folder_overrides.assert_not_called()

    def test_settings_saves_hidden_ids_and_keeps_grid_positions_linked_to_full_list(self):
        window = self.window()
        window.platforms = [
            {"id": 99, "title": "Empty", "count": 0},
            {"id": 12, "title": "NES", "count": 1},
            {"id": 34, "title": "SNES", "count": None},
        ]
        window.settings_view.platform_toggles = {12: Mock(), 34: Mock()}
        window.settings_view.platform_toggles[12].get_active.return_value = False
        window.settings_view.platform_toggles[34].get_active.return_value = True
        window.show_rows = Mock()

        save_platform_preferences(window.config_file, {99}, {99})
        window.hidden_platforms = {99}

        window.view = self.module.View.SETTINGS
        window.platform_settings.save_visibility()
        self.assertIs(window.view, self.module.View.SETTINGS)
        window.platforms_view.refresh()

        self.assertEqual(read_config(window.config_file)["hidden_platforms"],
                         [12, 99])
        window.navigation.set_platforms.assert_called_once_with([window.platforms[2]])
        self.assertEqual(len(window.platforms), 3)
        window.view = self.module.View.GAMES
        window.games_view.load = Mock()
        window.navigation.open_destination(34)
        window.games_view.load.assert_called_once_with()
        self.assertEqual(window.games_view.listing.platform_pos, 2)
        self.assertEqual(window.games_view.current_query(), GameQuery(34))

        window.settings_view.platform_toggles[34].get_active.return_value = False
        window.view = self.module.View.SETTINGS
        window.platform_settings.save_visibility()
        self.assertIs(window.view, self.module.View.SETTINGS)
        window.platforms_view.refresh()
        window.navigation.set_platforms.assert_called_with([])

    def test_showing_again_requests_sync_without_restoring_skipped_rows(self):
        from _catalogue_fixtures import seed_catalogue

        from rommfolio.romm.browsing import GameBrowser

        window = self.window()
        window.view = self.module.View.SETTINGS
        seed_catalogue(window.client, [{"id": 3, "name": "Game"}])
        connection = window.connection_view
        connection.show_cache = Mock()
        connection.start_sync = Mock()
        window.settings_view.visibility_choices = Mock(side_effect=[({1}, {1}), ({1}, set())])
        window.platform_settings.save_visibility()
        connection.start_sync.assert_not_called()
        window.platform_settings.save_visibility()
        connection.start_sync.assert_called_once()
        assert not GameBrowser(window.client).load(GameQuery(None)).items

    def test_settings_keeps_platforms_alphabetical_as_visibility_changes(self):
        window = self.settings_window()
        panel = window.settings_view
        window.connection_view.start_sync = Mock()
        window.config_file.write_text('{"hidden_platforms": [12, 56]}')
        window.show_rows = Mock()
        window.games_view.load = Mock()
        self.module.Library.platforms_loaded(window, [
            {"id": 56, "title": "Sega", "count": 5},
            {"id": 12, "title": "Renamed", "count": 2},
            {"id": 78, "title": "Z consoles", "count": 1},
            {"id": 34, "title": "new", "count": None},
            {"id": 99, "title": "Empty", "count": 0},
        ])

        window.platform_settings.show()
        platforms, hidden = panel.set_platforms.call_args.args
        self.assertEqual([platform["id"] for platform in platforms], [99, 34, 12, 56, 78])
        self.assertEqual(hidden, {12, 56})
        panel.set_platforms.reset_mock()
        panel.visibility_choices = Mock(return_value=({34, 12, 56, 78}, {56}))
        window.platform_settings.save_visibility()
        window.view = self.module.View.GAMES
        window.platform_settings.show()
        panel.set_platforms.assert_called_once_with(platforms, {56})

    def test_opening_settings_loads_folder_overrides(self):
        window = self.window()
        window.platforms = [{"id": 4, "title": "NES"}]
        window.hidden_platforms = set()
        window.settings_file.write_text('{"overrides": {"nes": "Nintendo-NES"}}')
        window.platform_settings.show()

        window.settings_view.set_folder_overrides.assert_called_once_with({"nes": "Nintendo-NES"}, {}, recheck=False)

    def test_saving_folder_in_settings_uses_locked_mapping_and_keeps_view(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        window.platforms = [{"id": 4, "fs_slug": "nes"}, {"id": 6, "fs_slug": "snes"}]
        selection = window.inventory.selection()
        window.request = run_inline
        window.settings_view.folder_fields[4] = ("nes", Mock())
        with patch.object(self.ui.folders, "change_mapping", return_value="Platform folder moved.") as move:
            window.folder_settings.save_folder(4, "nes", "Nintendo-NES")
            move.assert_called_once_with(window.inventory, window.settings_file,
                                         "nes", "Nintendo-NES", tuple(window.platforms), selection=selection, config_file=window.config_file,
                                         progress=window.status_bar.reporter.return_value)
            window.download_manager.active = Mock()
            window.folder_settings.save_folder(6, "snes", "Nintendo-SNES")
            self.assertEqual(move.call_count, 1)

        self.assertIs(window.view, self.module.View.SETTINGS)
        window.settings_view.set_folder_overrides.assert_called_once_with({}, {}, recheck=False)
