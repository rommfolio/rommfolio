import unittest
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import active_transfer, configure_window_library, history_entries

from rommfolio.library.inventory import LocalInstallation
from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.library.transfers import TransferOutcome
from rommfolio.romm.client import RommClient
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import MockWindowFixture


class DownloadManagerTests(MockWindowFixture, unittest.TestCase):
    def start_transfer(self, window):
        return active_transfer(window, window.detail_view.current.game, {"id": 1, "fs_slug": "snes"})

    def test_completion_decisions_ignore_success_like_error_messages(self):
        for status in InstallationStatus:
            with self.subTest(status=status):
                window = self.window()
                self.start_transfer(window)
                message = "No familiar prefix" if status is InstallationStatus.INSTALLED else "Installed: Download complete"
                result = InstallationResult(status, message)
                installed = LocalInstallation(1, 1, "/roms", "installed", "Game", None, None, [])
                window.download_manager.finish(TransferOutcome(result, installed))
                succeeded = status is InstallationStatus.INSTALLED
                window.status_bar.finish_download.assert_called_once_with(message, success=succeeded)
                self.assertIsNone(window.download_manager.active)
                detail = window.detail_view.show.call_args.args[0]
                self.assertEqual(detail.result, result)
                self.assertEqual(detail.retryable, not succeeded)
                self.assertIs(detail.local, installed)
                self.assertEqual(detail.folder, str(window.rom_root / "snes"))
                self.assertNotIn("_local", detail.game)

    def test_download_progress_ignores_canceled_and_previous_transfers(self):
        window = self.window()
        old_transfer = self.start_transfer(window)
        transfer = self.start_transfer(window)
        window.view = self.module.View.GAMES

        window.download_manager.update_progress(old_transfer, 10, 20)
        window.download_manager.update_progress(transfer, 15, 20)
        transfer.cancel()
        window.download_manager.update_progress(transfer, 20, 20)

        window.status_bar.update_download.assert_called_once_with("game.rom", 15, 20)

    def test_completion_does_not_navigate_away_from_browsing(self):
        window = self.window()
        window.view = self.module.View.GAMES
        self.start_transfer(window)
        window.download_manager.finish(TransferOutcome(InstallationResult(InstallationStatus.INSTALLED, "Done")))
        window.detail_view.show.assert_not_called()
        self.assertIs(window.view, self.module.View.GAMES)

    def test_completion_does_not_replace_another_game_detail(self):
        window = self.window()
        self.start_transfer(window)
        window.detail_view.current = self.ui.detail.GameDetail(
            {"id": 2, "fs_name": "other.rom"}, "/other",
            InstallationResult(InstallationStatus.READY, "Ready"))
        window.download_manager.finish(TransferOutcome(InstallationResult(InstallationStatus.INSTALLED, "Done")))
        window.detail_view.show.assert_not_called()
        self.assertNotIn("_local", window.detail_view.current.game)

    def test_close_waits_for_failed_preparation_even_after_pending_tasks_are_discarded(self):
        window = self.window()
        window.close = Mock()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def fail():
            started.set()
            release.wait(5)
            raise OSError("Cannot read selection")

        with patch.object(window.inventory, "selection", side_effect=fail):
            window.platforms[0]["fs_slug"] = "snes"
            window.download_manager.start(window.detail_view.current.game, window.platforms[0])
            self.assertTrue(started.wait(5))
            window.dialogs.quitting = True
            self.assertTrue(self.module.Library.close_requested(window, None))
            self.assertTrue(window.download_manager.active.canceling)
            window.close.assert_not_called()
            release.set()
            callbacks.get(timeout=5)()
        window.close.assert_called_once_with()
        self.assertIsNone(window.download_manager.active)
        self.assertEqual(history_entries(window.inventory), [])

    def test_close_cancels_transfer_and_waits_for_worker_completion(self):
        window = self.window()
        configure_window_library(window, window.settings_file.parent)
        window.input.controller = Mock()
        window.close = Mock()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        fetching, release = Event(), Event()
        self.addCleanup(release.set)

        def fetch(path):
            fetching.set()
            release.wait(5)
            return {"id": 1, "platform_id": 1}

        window.client = Mock(spec=RommClient, server="server", api=fetch)
        close_client = window.client.close
        platform = {"id": 1, "fs_slug": "snes"}
        window.platforms = [platform]
        window.download_manager.start(window.detail_view.current.game, platform)
        callbacks.get(timeout=5)()
        self.assertTrue(fetching.wait(5))
        transfer = window.download_manager.active
        window.download_manager.start(window.detail_view.current.game, platform)
        self.assertIs(window.download_manager.active, transfer)
        window.download_manager.start({"id": 2, "name": "Waiting"}, platform)
        assert len(window.download_manager.waiting) == 1

        window.dialogs.quitting = True
        self.assertTrue(self.module.Library.close_requested(window, None))
        self.assertTrue(transfer.canceling)
        assert not window.download_manager.waiting
        close_client.assert_not_called()
        window.status_bar.mark_canceling.assert_called_once_with("game.rom")
        window.detail_view.cancel_button.set_sensitive.assert_called_with(False)
        window.input.controller.close.assert_not_called()
        window.close.assert_not_called()

        event, = history_entries(window.inventory)
        self.assertEqual(event.state, "active")
        release.set()
        callbacks.get(timeout=5)()
        event, = history_entries(window.inventory)
        self.assertEqual((event.state, event.message), ("failed", "Download canceled."))
        window.close.assert_called_once_with()
        self.assertFalse(self.module.Library.close_requested(window, None))
        close_client.assert_called_once_with()
        window.input.controller.close.assert_called_once_with()

    def test_download_completion_refreshes_bound_game_tile(self):
        window = self.window()
        window.view = self.module.View.GAMES
        self.start_transfer(window)
        game = {"id": 1, "title": "Game"}
        window.library_grid.rows = [game]
        game_tile = Mock()
        window.library_grid.bound_tiles = {0: game_tile}
        installed = LocalInstallation(1, 1, "/roms", "installed", "Game", None, None, [])
        window.download_manager.finish(TransferOutcome(InstallationResult(InstallationStatus.INSTALLED, "Done"), installed))

        game_tile.update_label.assert_called_once_with(game)
        self.assertEqual(game["installation_state"], "installed")

    def test_download_completion_updates_unbound_matching_row_without_reloading(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                window = self.window()
                window.view = self.module.View.GAMES
                self.start_transfer(window)
                if stale:
                    window.client = SimpleNamespace(server="server")
                game = {"id": 1, "title": "Game"}
                other = {"id": 2, "title": "Other Game", "installation_state": "modified"}
                window.library_grid.rows = [game, other]
                window.show_rows = Mock()
                window.request = Mock()
                installed = LocalInstallation(1, 1, "/roms", "installed", "Game", None, None, [])

                window.download_manager.finish(TransferOutcome(InstallationResult(InstallationStatus.INSTALLED, "Done"), installed))

                self.assertEqual(game.get("installation_state"), "installed" if not stale else None)
                self.assertEqual(other["installation_state"], "modified")
                window.show_rows.assert_not_called()
                window.request.assert_not_called()

    def test_waiting_jobs_recheck_platform_library_and_session_before_starting(self):
        from _inventory_fixtures import set_library

        window = self.window()
        platform = {"id": 1, "title": "SNES", "fs_slug": "snes"}
        window.platforms = [platform]
        window.view = self.module.View.GAMES
        window.tasks.run = Mock()
        manager = window.download_manager
        self.start_transfer(window)
        selection = window.inventory.selection()
        client = window.client
        client.api = Mock()
        for ident in (2, 3, 4):
            manager.start({"id": ident, "name": str(ident)}, platform, selection)
        window.platforms = [dict(platform, fs_slug="other")]
        manager.finish(TransferOutcome(InstallationResult(InstallationStatus.ERROR, "Failed")))

        def rejected(ident):
            assert manager.active.request.rom_id == ident
            prepare, _ = window.tasks.run.call_args.args
            with self.assertRaises(ValueError) as error:
                prepare()
            manager.prepare_failed(str(error.exception))

        rejected(2)
        window.platforms = [platform]
        set_library(window.inventory, selection.root)
        rejected(3)
        window.client = SimpleNamespace(server="server")
        rejected(4)
        assert manager.active is None
        client.api.assert_not_called()
        assert [event.rom_id for event in history_entries(window.inventory)] == [1]
