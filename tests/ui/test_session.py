import unittest
from queue import Queue
from threading import Event
from types import MethodType
from unittest.mock import ANY, Mock, patch

from _inventory_fixtures import configure_window_library, history_entries

from rommfolio.config import read_config, save_connection, save_history_retention
from rommfolio.library import transfers
from rommfolio.library.inventory import Inventory
from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import ConnectionFixture


class SessionTests(ConnectionFixture, unittest.TestCase):
    def test_switching_library_rejects_queued_file_notice_but_allows_sync(self):
        window = self.window()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        window.client = Mock(catalogue_revision=1)
        window.dialogs.server_changes = Mock()
        window.connection_view.continue_browsing = Mock()
        window.platforms_view.publish = Mock()

        def sync(client, *, published, changed, **kwargs):
            published([])
            changed([Mock(title="Previous folder")])
            return Mock(warnings=())

        with patch.object(self.ui.connection, "sync_catalogue", side_effect=sync):
            window.connection_view.start_sync()
            deliveries = [callbacks.get(timeout=5) for _ in range(3)]
        window.tasks.invalidate_library()
        for deliver in deliveries:
            deliver()
        self.assertFalse(window.connection_view.changes)
        window.platforms_view.publish.assert_called_once_with([])
        window.connection_view.continue_browsing.assert_called_once()

    def test_sync_updates_banner_without_opening_dialog_until_review(self):
        window = self.window()
        window.client = Mock(catalogue_revision=1)
        window.platforms_view.publish = Mock()
        window.connection_view.continue_browsing = Mock()
        window.dialogs.server_changes = Mock()
        window.get_visible_dialog.return_value = Mock()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)

        def sync(client, *, published, changed, manual, **kwargs):
            published([])
            changed([Mock(title="New change" if manual else "Old change")])
            return Mock(warnings=())

        with patch.object(self.ui.connection, "sync_catalogue", side_effect=sync):
            for manual in (False, True):
                window.connection_view.start_sync(manual=manual)
                for _ in range(3):
                    callbacks.get(timeout=5)()
        window.get_visible_dialog.return_value = None
        window.dialogs.server_changes.assert_not_called()
        window.status_bar.set_changes.assert_called_with(1)
        window.connection_view.review_changes()
        window.dialogs.server_changes.assert_called_once()
        self.assertEqual(window.dialogs.server_changes.call_args.args[0], ["New change"])

    def test_leaving_session_rejects_queued_progress_publication_and_failure(self):
        window = self.window()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        window.client = Mock(catalogue_revision=None)
        window.stack.get_visible_child_name.return_value = "sync"
        window.platforms_view.publish = Mock()
        screen = window.connection_view

        def sync(client, *, progress, published, **kwargs):
            progress(12, 24)
            published([])
            raise ValueError("previous session")

        with patch.object(self.ui.connection, "sync_catalogue", side_effect=sync):
            screen.start_sync()
            deliveries = [callbacks.get(timeout=5) for _ in range(3)]
        cancel = screen.cancel
        screen.show("Sign in")
        for deliver in deliveries:
            deliver()
        self.assertTrue(cancel.is_set())
        window.platforms_view.publish.assert_not_called()
        screen.sync_panel.set_title.assert_called_once_with("Syncing Games…")
        window.status_bar.set_message.assert_called_once_with("Sign in")

    def test_close_signals_readers_but_drains_pending_preference_writes(self):
        window = self.window()
        window.input.close = Mock()
        window.dialogs.quitting = True
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        sync = window.connection_view.cancel = Event()
        usage = window.folder_settings.usage_cancel
        started, release = Event(), Event()
        settings = window.platform_settings

        def save():
            started.set()
            if not release.wait(5):
                raise TimeoutError("Window close blocked on a preference write")
            save_history_retention(window.config_file, 1)

        try:
            settings.save_preference(save, "download history retention")
            assert started.wait(5)
            settings.save_history_retention(14)
            assert not self.module.Library.close_requested(window, None)
            assert sync.is_set() and usage.is_set()
        finally:
            release.set()
            settings.preferences.shutdown()
        assert read_config(window.config_file)["history_retention_days"] == 14
        assert callbacks.empty()

    def test_close_discards_queued_session_and_recovery_results(self):
        window = self.connection_window("")
        window.client = None
        window.request = MethodType(self.module.Library.request, window)
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        window.folder_settings.refresh_after_recovery = Mock()
        window.input.close = Mock()
        save_connection(window.config_file, "https://romm.example", "saved")
        with patch.object(self.ui.startup, "cached_platforms", return_value=[]), \
                patch.object(self.ui.startup, "refresh", return_value="Recovery warning"):
            self.ui.startup.restore_session(window)
            callbacks.get(timeout=5)()  # Configuration starts both workers.
            pending = [callbacks.get(timeout=5) for _ in range(2)]

        self.assertFalse(self.module.Library.close_requested(window, None))
        for deliver in pending:
            deliver()
        self.assertIsNone(window.client)
        window.platforms_loaded.assert_not_called()
        window.folder_settings.refresh_after_recovery.assert_not_called()

    def test_delayed_startup_recovery_spares_a_new_download(self):
        window = self.connection_window("")
        platform = {"id": 1, "title": "SNES", "fs_slug": "snes"}
        old = window.inventory.history.start({"id": 2, "name": "Old"}, platform, 8)
        window.inventory = Inventory(window.inventory.file)
        configure_window_library(window, window.settings_file.parent)
        save_connection(window.config_file, "https://romm.example", "saved")

        window.tasks.run = Mock()
        with patch.object(self.ui.startup, "cached_platforms", return_value=[platform]):
            self.ui.startup.restore_session(window)
        window.platforms_loaded.assert_called_once_with([platform], ready=ANY)
        recover, recovered = window.tasks.run.call_args.args

        window.view = self.module.View.DOWNLOADS
        window.platforms = [platform]
        window.download_manager.start(window.detail_view.current.game, platform)
        prepare, prepared = window.tasks.run.call_args.args
        prepared(prepare())
        current = window.download_manager.active.history_id
        window.downloads_view.changed.reset_mock()
        with patch.object(self.ui.startup, "refresh", return_value=None):
            recovered(recover())
        window.downloads_view.changed.assert_called_once_with()
        active, interrupted = history_entries(window.inventory)
        self.assertEqual((interrupted.id, interrupted.state, interrupted.message),
                         (old, "failed", "Download interrupted."))
        self.assertEqual((active.id, active.state), (current, "active"))

        fetch, finish = window.tasks.run.call_args.args
        with patch.object(window.client, "api", return_value={"id": 1, "platform_id": 1}), \
                patch.object(transfers, "download",
                      return_value=InstallationResult(InstallationStatus.INSTALLED, "Done")):
            finish(fetch())
        latest, previous = history_entries(window.inventory)
        self.assertEqual((latest.id, latest.state), (current, "downloaded"))
        self.assertEqual(previous, interrupted)

    def test_startup_uses_the_saved_download_history_retention(self):
        window = self.connection_window("")
        window.inventory = Mock()
        save_history_retention(window.config_file, 0)

        with patch.object(self.ui.startup, "refresh", return_value=None):
            self.ui.startup.restore_session(window)
        window.inventory.history.prepare.assert_called_once_with(0)
