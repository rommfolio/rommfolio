import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import ANY, Mock, patch

from _inventory_fixtures import set_library, stage_with_save

from rommfolio.library.destinations import write_overrides
from rommfolio.library.operations import FolderSelectionResult, ScanSummary
from rommfolio.library.results import LibrarySwitchCancelled
from rommfolio.romm.browsing import GameQuery
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import SettingsFixture, run_inline


class FolderTests(SettingsFixture, unittest.TestCase):
    def test_queued_recovery_refreshes_only_the_current_library_and_visible_view(self):
        for view in (self.module.View.GAMES, self.module.View.DOWNLOADS):
            for stale in (False, True):
                with self.subTest(view=view, stale=stale):
                    window = self.window()
                    window.view = self.module.View.SETTINGS
                    callbacks = Queue()
                    window.tasks = BackgroundTasks(callbacks.put)
                    window.games_view.listing.refresh_badges = Mock()
                    selection = window.folder_settings.selection
                    with patch.object(self.ui.folders, "refresh", return_value=None) as refresh:
                        window.folder_settings.retry_recovery()
                        window.folder_settings.retry_recovery()
                        deliver = callbacks.get(timeout=5)
                        refresh.assert_called_once_with(window.inventory, window.settings_file, selection=selection,
                                                        config_file=window.config_file)
                    window.view = view
                    if stale:
                        window.tasks.invalidate_library()
                    window.status_bar.set_message.reset_mock()
                    deliver()
                    self.assertEqual(window.status_bar.set_message.called, not stale)
                    self.assertEqual(window.games_view.listing.refresh_badges.called,
                                     not stale and view == self.module.View.GAMES)
                    self.assertEqual(window.downloads_view.changed.called,
                                     not stale and view == self.module.View.DOWNLOADS)
                    self.assertEqual(window.platforms_view.refresh_counts.called,
                                     not stale)

    def test_picker_retries_a_failed_selection_read(self):
        window = self.settings_window()
        window.view = self.module.View.SETUP
        window.folder_settings.selection = None
        with patch.object(self.ui.folders, "choose_base_folder") as choose:
            window.folder_settings.choose_folder()
        choose.assert_called_once_with(window, ANY, ANY, ANY)
        self.assertEqual(window.folder_settings.selection, window.inventory.selection())

    def test_picker_distinguishes_initial_selection_rescan_and_switch_errors(self):
        for case, prefix in (("initial", "set"), ("same", "rescan"), ("different", "switch")):
            with self.subTest(case=case):
                window = self.window()
                window.view = self.module.View.SETUP if case == "initial" else self.module.View.SETTINGS
                if case == "initial":
                    window.folder_settings.selection = set_library(window.inventory, None)
                    window.rom_root = None
                root = Path("/roms/snes/..") if case == "same" else Path("/games")
                window.request = lambda fetch, apply, *, on_error: on_error("scan failed")
                window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())

                with patch.object(self.ui.folders, "choose_base_folder",
                                  side_effect=lambda parent, current, selected, report, root=root: selected(root)):
                    window.folder_settings.choose_folder()

                window.status_bar.set_message.assert_called_once_with(f"Could not {prefix} ROM library: scan failed")
                self.assertEqual(window.dialogs.confirm.call_count, int(case != "initial"))

    def test_library_switch_reports_automatic_recovery(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        root = window.settings_file.parent / "old-roms"
        root.mkdir()
        window.folder_settings.selection = set_library(window.inventory, root)
        save = stage_with_save(window.inventory)
        new_root = root.with_name("new-roms")
        new_root.mkdir()
        window.request = run_inline
        window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())
        window.folder_settings.choose_folder(suggested=new_root)
        self.assertEqual(window.inventory.selection().root, new_root)
        self.assertIn(save.parent.name, window.status_bar.set_message.call_args.args[0])
        self.assertEqual(save.read_bytes(), b"save")

    def test_switch_waits_for_confirmation_before_starting_the_scan(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        selection = window.inventory.selection()
        new_root = Path("/games")
        window.request = Mock()
        window.dialogs.confirm = Mock()

        with patch.object(self.ui.folders, "choose_base_folder",
                          side_effect=lambda parent, current, selected, report: selected(new_root)):
            window.folder_settings.choose_folder()

        window.request.assert_not_called()
        self.assertEqual(window.inventory.selection(), selection)
        title, message, accept = window.dialogs.confirm.call_args.args
        self.assertEqual(title, "Change ROM Library Folder?")
        self.assertIn("Saves", message)
        self.assertEqual(window.dialogs.confirm.call_args.kwargs["confirm_label"], "_Scan Only")
        _, move = window.dialogs.confirm.call_args.kwargs["alternative"]
        transfer = window.download_manager.active = Mock()
        accept()
        move()
        window.request.assert_not_called()
        window.status_bar.set_message.assert_called_with("Wait for the download to finish before changing folders.")
        self.assertIs(window.download_manager.active, transfer)
        window.download_manager.active = None
        accept()
        window.request.assert_called_once()

    def test_back_cancels_a_folder_scan_without_applying_a_new_selection(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        window.request = Mock()
        window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())
        selection = window.inventory.selection()
        new_root = Path("/games")
        with patch.object(self.ui.folders, "choose_base_folder",
                          side_effect=lambda parent, current, selected, report: selected(new_root)):
            window.folder_settings.choose_folder()
        fetch, apply = window.request.call_args.args
        window.view = self.module.View.LOADING
        window.navigation.back(from_controller=True)

        def scan(inventory, settings_file, client, platforms, root, *, selection, cancel, progress, config_file, on_warning):
            self.assertTrue(cancel.is_set())
            raise LibrarySwitchCancelled()

        with patch.object(self.ui.folders, "select_library", side_effect=scan):
            result = fetch()
            window.view = self.module.View.SETTINGS  # request() restores the view before delivery.
            apply(result)

        self.assertFalse(window.folder_settings.cancel_folder_scan())
        self.assertEqual(window.inventory.selection(), selection)
        self.assertEqual(window.rom_root, selection.root)
        window.status_bar.set_message.assert_called_with("ROM library change canceled.")

    def test_close_cancels_scan_and_waits_for_completion(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        window.close = Mock()
        window.request = Mock()
        window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())
        window.folder_settings.rescan()
        fetch, apply = window.request.call_args.args
        window.view = self.module.View.LOADING
        window.dialogs.quitting = True
        self.assertTrue(self.module.Library.close_requested(window, window))
        window.close.assert_not_called()
        with patch.object(self.ui.folders, "rescan_library", side_effect=LibrarySwitchCancelled()) as scan:
            result = fetch()
            window.view = self.module.View.SETTINGS  # request() restores the view before delivery.
            apply(result)
        self.assertTrue(scan.call_args.kwargs["cancel"].is_set())
        window.close.assert_called_once_with()
        self.assertFalse(window.folder_settings.cancel_folder_scan())

    def test_scan_results_are_discarded_after_selection_changes(self):
        for switching in (False, True):
            with self.subTest(switching=switching):
                window = self.window()
                window.view = self.module.View.SETTINGS
                window.request = Mock()
                window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())
                window.library_folder_changed = Mock()
                result = ScanSummary(verified=1)
                if switching:
                    root = Path("/games")
                    with patch.object(self.ui.folders, "choose_base_folder",
                                      side_effect=lambda parent, current, selected, report, root=root: selected(root)):
                        window.folder_settings.choose_folder()
                    result = FolderSelectionResult(set_library(window.inventory, root), result)
                else:
                    window.folder_settings.rescan()
                fetch, _ = window.request.call_args.args
                set_library(window.inventory, Path("/other"))
                operation = "select_library" if switching else "rescan_library"
                with patch.object(self.ui.folders, operation, return_value=result), \
                        self.assertRaisesRegex(ValueError, "selected ROM library changed") as stale:
                    fetch()
                window.request.call_args.kwargs["on_error"](str(stale.exception))
                window.library_folder_changed.assert_not_called()
                window.settings_view.set_library_folder.assert_not_called()
                window.settings_view.update_available_space.assert_not_called()
                self.assertIn("library changed", window.status_bar.set_message.call_args.args[0])
                self.assertFalse(window.folder_settings.cancel_folder_scan())

    def test_rescan_reports_verification_outcomes_and_respects_an_active_download(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        window.request = run_inline
        summary = ScanSummary(verified=2, incomplete=1, conflicting=3, skipped=4, missing=5,
                              unmapped=(("Nintendo-SFC", "SNES"),))
        selection = window.inventory.selection()

        window.dialogs.confirm = Mock()
        with patch.object(self.ui.folders, "rescan_library", return_value=summary) as scan:
            window.folder_settings.rescan()
            scan.assert_not_called()
            _, warning, start = window.dialogs.confirm.call_args.args
            self.assertIn("long time", warning)
            start()
            self.assertEqual(scan.call_args.kwargs["selection"], selection)
            window.status_bar.set_message.assert_called_with(
                "ROM library scanned: 2 verified · 1 incomplete · 3 conflicting · 4 skipped · 5 missing"
                " · Unmapped: Nintendo-SFC (SNES)")
            window.settings_view.set_library_folder.assert_called_with(str(selection.root), available=False, free=None)
            window.download_manager.active = Mock()
            window.folder_settings.rescan()

        self.assertEqual(scan.call_count, 1)
        window.status_bar.set_message.assert_called_with("Wait for the download to finish before rescanning.")

    def test_switch_discards_local_snapshots_but_keeps_server_cache_work(self):
        window = self.window()
        window.view = self.module.View.SETTINGS
        next_root = window.settings_file.parent / "new-roms"
        next_root.mkdir()
        local_counts, filter_choices = Mock(), Mock()
        dispatched = Queue()
        window.tasks = self.module.BackgroundTasks(dispatched.put)
        window.request = run_inline
        window.dialogs.confirm = Mock(side_effect=lambda title, message, accept, **labels: accept())
        window.library_grid.set_rows = Mock(side_effect=lambda rows: setattr(window.library_grid, "rows", rows))
        window.library_grid.rows = [{"title": "Old copy", "installation_state": "installed", "download_count": 3}]
        window.library_grid.batch_info = self.module.BatchInfo(total=10)
        window.navigation.paused_games = Mock()
        window.removal_view.pending = Mock()
        window.games_view.browser.query = GameQuery(1, installed_ids=frozenset({7}))
        window.games_view.listing.shared_filters = {"genres": "Adventure"}
        platforms = window.platforms

        def choose(_window, _current, selected, _report):
            selected(next_root)

        def scan(inventory, settings_file, client, platforms, root, *, selection, cancel, progress, config_file, on_warning):
            write_overrides(settings_file, {"nes": "Recovered NES folder"})
            result = set_library(inventory, root)
            return FolderSelectionResult(result, ScanSummary())

        with patch.object(self.ui.folders, "choose_base_folder", side_effect=choose), \
                patch.object(self.ui.folders, "select_library", side_effect=scan):
            window.tasks.run(lambda: {"old": 3}, local_counts, key="platform-counts", library_bound=True)
            window.tasks.run(lambda: ["Adventure"], filter_choices, key="server-filter-choices")
            pending = [dispatched.get(timeout=5) for _ in range(2)]
            window.folder_settings.choose_folder()
            for deliver in pending:
                deliver()
            while any(window.tasks.pending(key) for key in ("settings", "folder-info", "folder-mappings")):
                dispatched.get(timeout=5)()

        self.assertEqual(window.rom_root, next_root)
        local_counts.assert_not_called()
        filter_choices.assert_called_once_with(["Adventure"])
        self.assertEqual(window.library_grid.rows, [])
        self.assertIsNone(window.library_grid.batch_info.total)
        self.assertIsNone(window.navigation.paused_games)
        self.assertIsNone(window.detail_view.current)
        window.detail_view.remove_button.set_sensitive.assert_called_with(False)
        self.assertIsNone(window.removal_view.pending)
        self.assertIsNone(window.games_view.browser.query)
        self.assertEqual(window.games_view.listing.shared_filters, {"genres": "Adventure"})
        self.assertIs(window.platforms, platforms)
        window.settings_view.set_library_folder.assert_called_with(str(next_root), available=True, free=ANY)
        window.settings_view.set_folder_overrides.assert_called_with({"nes": "Recovered NES folder"}, {}, recheck=False)

    def test_available_space_is_measured_for_the_current_folder_and_cleared_if_unavailable(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        old_root = directory / "old"
        new_root = directory / "new"
        old_root.mkdir()
        new_root.mkdir()
        panel = self.module.SettingsView.__new__(self.module.SettingsView)
        panel.folder_space = Mock()

        with patch("rommfolio.library.filesystem.available_bytes", side_effect=[500, 200]), patch.object(
                self.ui.settings.GLib, "format_size", side_effect=lambda size: f"{size} B"):
            panel.update_available_space(self.ui.folders.inspect_library_folder(old_root)[2])
            panel.folder_space.set_text.assert_called_with("500 B available")
            panel.update_available_space(self.ui.folders.inspect_library_folder(new_root)[2])
            panel.folder_space.set_text.assert_called_with("200 B available")
            panel.folder_space.set_visible.assert_called_with(True)

        new_root.rmdir()
        panel.update_available_space(self.ui.folders.inspect_library_folder(new_root)[2])
        panel.folder_space.set_text.assert_called_with("")
        panel.folder_space.set_visible.assert_called_with(False)
