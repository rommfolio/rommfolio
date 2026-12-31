import hashlib
import sqlite3
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _inventory_fixtures import active_transfer, configure_window_library, history_entries

from rommfolio.library.operations import change_mapping
from rommfolio.library.results import InstallationResult, InstallationStatus

from ._fixtures import GtkWindowFixture


class GtkDownloadManagerTests(GtkWindowFixture, unittest.TestCase):
    @staticmethod
    def popup_buttons(dialog):
        actions = dialog.get_child().get_last_child()
        return {button.get_child().get_text(): button for button in actions if button.get_visible()}

    def test_preferences_media_uses_active_download_and_cancel_without_history(self):
        from rommfolio.config import write_config

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.config_file.parent / "roms"
        media = root.with_name("art")
        root.mkdir()
        media.mkdir()
        configure_window_library(window, root)
        write_config(window.config_file, {"media_folder": str(media)})
        window.client = SimpleNamespace(server="server")
        window.platforms, window.hidden_platforms = [], set()
        window.platform_settings.show()
        action = window.settings_view.media_actions[1]
        self.wait_for(lambda: action.get_sensitive() and action.get_mapped(), "media refresh")
        started = Event()

        def batch(session, settings, platforms, progress, *, refresh):
            if refresh:
                started.set()
            session.cancel.wait(5)
            return "Canceled"

        with patch("rommfolio.ui.download_manager.MediaSession.batch", batch):
            action.emit("activated")
            self.wait_for(started.is_set, "refresh worker")
            self.assertIsNotNone(window.download_manager.active)
            window.status_bar.cancel_button.emit("clicked")
            self.wait_for(lambda: not window.download_manager.active, "cancel media")
        self.assertFalse(history_entries(window.inventory))
        self.assertEqual(window.status_bar.get_message(), "Canceled")

    def test_locked_history_start_allows_cancel_and_blocks_other_downloads_and_folder_changes(self):
        window = self.window
        configure_window_library(window, window.settings_file.parent)
        window.client = SimpleNamespace(server="server", api=Mock())
        window.view = self.View.SETTINGS
        manager = window.download_manager
        game = {"id": 1, "name": "Game"}
        platform = {"id": 1, "fs_slug": "nes"}
        window.platforms = [platform]
        started = Event()
        start = window.inventory.history.start

        def write(*args):
            started.set()
            return start(*args)

        with patch.object(window.inventory.history, "start", side_effect=write) as create:
            with window.inventory.transaction(immediate=True):
                manager.start(game, platform)
                self.wait_for(started.is_set, "worker blocked by the writer lock")
                pending = manager.active
                self.assertEqual(window.status_bar.transfer_message.get_text(), "Preparing Game…")
                manager.start(game, platform)
                self.assertIs(manager.active, pending)
                window.folder_settings.choose_folder()
                self.assertIn("Wait for the download", window.status_bar.get_message())
                self.GLib.idle_add(lambda: window.status_bar.cancel_button.emit("clicked"))
                self.wait_for(lambda: manager.cancel_prompt is not None, "cancel confirmation")
                self.focus_confirmation()
                window.input.activate()
                self.wait_for(lambda: pending.canceling, "cancel on the GTK loop")
                self.assertIs(manager.active, pending)
            self.wait_for(lambda: manager.active is None, "canceled preparation")
            self.wait_for(lambda: not window.tasks.pending("platform-counts")
                          and not window.tasks.pending("library-problems"), "inventory refresh")
            create.assert_called_once()
        event, = history_entries(window.inventory)
        self.assertEqual((event.state, event.message), ("failed", "Download canceled."))
        window.client.api.assert_not_called()

    def test_committed_download_without_details_stays_installed_until_reopened(self):
        window = self.window
        configure_window_library(window, window.settings_file.parent)
        game = {"id": 1, "platform_id": 1, "fs_name": "game.rom", "fs_path": "roms/nes",
                "has_simple_single_file": True,
                "files": [{"file_name": "game.rom", "file_path": "roms/nes", "file_size_bytes": 3}]}
        window.client = SimpleNamespace(server="server", api=lambda _: game,
                                        stream_rom=lambda game, output, *_: output.write(b"rom"))
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        window.show_rows("", [{"id": 1, "title": "Game"}])
        detail = window.detail_view
        detail.show(detail.inspect(1, window.inventory.selection()))
        manager = window.download_manager
        with patch.object(window.inventory, "entries", side_effect=sqlite3.OperationalError("read failed")):
            manager.activate()
            self.wait_for(lambda: manager.active is None, "committed download")
        self.assertIn("refresh", window.status_bar.get_message().lower())
        self.assertTrue(detail.downloaded.get_visible())
        self.assertFalse(detail.download_button.get_visible())
        self.assertFalse(detail.download_button.get_sensitive())
        self.assertFalse(detail.remove_button.get_sensitive())
        self.assertFalse(detail.open_folder_button.get_sensitive())
        self.assertEqual(window.library_grid.rows[0]["installation_state"], "installed")

        detail.open(1)
        self.wait_for(lambda: detail.current.local is not None, "refreshed local details")
        self.assertTrue(detail.open_folder_button.get_sensitive())
        self.assertTrue(detail.remove_button.get_sensitive())
        self.assertFalse(detail.download_button.get_visible())
        self.assertEqual(window.library_grid.rows[0]["installation_state"], "installed")

    def test_failed_preparation_restores_retry_and_can_start_again(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        configure_window_library(window, window.settings_file.parent)
        window.client = SimpleNamespace(server="server", api=Mock(side_effect=OSError("Offline")))
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        game = {"id": 1, "platform_id": 1, "fs_name": "game.rom"}
        window.detail_view.show(GameDetail(game, "nes", InstallationResult(InstallationStatus.ERROR, "Offline"),
                                           retryable=True))
        manager = window.download_manager
        with patch.object(window.inventory.history, "start", side_effect=OSError("History unavailable")):
            manager.activate()
            self.wait_for(lambda: manager.active is None, "preparation failure")
        self.assertFalse(window.status_bar.transfer.get_visible())
        self.assertIn("History unavailable", window.status_bar.get_message())
        self.assertTrue(window.detail_view.download_button.get_sensitive())
        self.assertEqual(history_entries(window.inventory), [])
        manager.activate()
        self.wait_for(lambda: manager.active is None, "retry")
        self.wait_for(lambda: not window.tasks.pending("library-problems"), "post-retry inventory reads")
        window.client.api.assert_called_once_with("roms/1")
        self.assertEqual(window.detail_view.download_button.get_child().get_text(), "Retry…")
        self.assertTrue(window.detail_view.download_button.get_sensitive())

    def test_download_history_opens_actions_for_failed_active_and_removed_entries(self):
        window = self.window
        root = window.settings_file.parent / "roms"
        root.mkdir()
        configure_window_library(window, root, {})
        window.rom_root = root
        content = b"test ROM"
        game = {"id": 4, "name": "Game", "fs_name": "game.rom", "fs_path": "roms/nes", "platform_id": 1,
                "has_simple_single_file": True,
                "files": [{"file_name": "game.rom", "file_path": "roms/nes",
                           "file_size_bytes": len(content), "sha1_hash": hashlib.sha1(content).hexdigest()}]}
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        stream_started, release = Event(), Event()
        self.addCleanup(release.set)

        def stream(_game, output, _cancel, progress):
            output.write(content[:4])
            progress(4, len(content))
            stream_started.set()
            if not release.wait(5):
                raise OSError("Test did not release the transfer")
            output.write(content[4:])
            progress(len(content), len(content))

        window.platforms = [platform]
        window.client = SimpleNamespace(server="romm.example", api=Mock(return_value=game), stream_rom=stream)
        event_id = window.inventory.history.start(game, platform, len(content))
        window.inventory.history.finish(event_id, "failed", "Network error")
        downloads = window.downloads_view
        downloads.show()
        self.wait_for_history()
        history = downloads.list
        self.assertEqual(downloads.progress_cells[event_id][1].get_text(), "Failed")
        history.emit("row-activated", history.get_selected_row())
        buttons = self.popup_buttons(window.dialogs.active)
        self.assertEqual(set(buttons), {"Game Details", "Retry", "Dismiss", "Close"})
        self.assertTrue(buttons["Retry"].get_sensitive())
        buttons["Retry"].emit("clicked")
        self.assertIsNone(window.dialogs.active)
        self.wait_for(stream_started.is_set, "retried transfer")
        self.wait_for_history()
        active = window.download_manager.active
        self.wait_for(lambda: downloads.progress_cells[active.history_id][1].get_text() == "50%",
                      "live history progress")
        window.input.activate()
        popup = self.wait_for_dialog()
        self.assertEqual(set(self.popup_buttons(popup)), {"Game Details", "Cancel Download", "Close"})
        status = self.download_action_status(popup)
        self.assertEqual(status.get_text(), "50%")
        details_button = self.popup_buttons(popup)["Game Details"]
        details_button.emit("clicked")
        assert window.view == self.View.DETAIL
        assert window.dialogs.active is None
        window.detail_view.cancel_button.emit("clicked")
        prompt = self.wait_for_dialog()
        self.assertEqual(prompt.get_heading(), "Cancel Download?")
        self.assertFalse(active.canceling)

        release.set()
        self.wait_for(lambda: window.download_manager.active is None, "retried transfer completed")
        self.assertIsNone(window.dialogs.active)
        window.navigation.back()
        popup = self.wait_for_dialog()
        self.wait_for_history()
        status = self.download_action_status(popup)
        self.assertIs(popup.get_focus(), self.popup_buttons(popup)["Game Details"])
        self.assertEqual(set(self.popup_buttons(popup)), {"Game Details", "Close"})
        self.assertEqual(status.get_text().splitlines()[0], "ROM Downloaded")
        window.navigation.back(from_controller=True)
        self.assertIsNone(window.dialogs.active)
        self.assertIs(window.get_focus(), history.get_selected_row())
        self.assertEqual(downloads.selection.state, "downloaded")
        self.assertEqual(downloads.progress_cells[active.history_id][1].get_text(), "ROM Downloaded")
        self.assertEqual((root / "nes/game.rom").read_bytes(), content)
        self.assertEqual(len(history_entries(window.inventory)), 1)

        another = window.inventory.history.start(dict(game, id=5), platform, 8)
        window.inventory.history.finish(another, "failed", "Network error")
        downloads.changed()
        self.wait_for_history()
        history.emit("row-activated", history.get_row_at_index(0))
        self.wait_for_dialog()
        window.input.move("left")
        self.assertEqual(window.dialogs.active.get_focus().get_child().get_text(), "Dismiss")
        window.input.activate()
        self.wait_for(lambda: len(downloads.entries) == 1, "dismissal")
        self.wait_for_history()
        self.assertEqual([event.id for event in downloads.entries], [active.history_id])

        removed = window.inventory.history.start(dict(game, id=6), platform, 8)
        window.inventory.history.finish(removed, "removed", "")
        downloads.changed()
        self.wait_for_history()
        self.assertEqual(downloads.progress_cells[removed][1].get_text(), "Removed")
        history.emit("row-activated", history.get_row_at_index(0))
        self.assertEqual(set(self.popup_buttons(window.dialogs.active)), {"Game Details", "Close"})
        window.navigation.back()
        self.wait_for(lambda: window.dialogs.active is None, "closed removal actions")
        window.input.move("right")
        self.assertIs(window.get_focus(), history.get_row_at_index(0).dismiss_button)
        window.input.activate()
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: removed not in downloads.progress_cells, "dismiss removal")
        self.wait_for_history()
        self.assertEqual([event.id for event in downloads.entries], [active.history_id])

    def test_failed_transfer_restores_retry_actions_when_leaving_game_details(self):

        window = self.window
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        game = {"id": 3, "name": "Game", "fs_name": "Game.rom", "platform_id": 1}
        window.platforms = [platform]
        window.client = SimpleNamespace(server="romm.example", api=Mock(return_value=game))
        transfer = active_transfer(window, game, platform)
        self.addCleanup(setattr, window.download_manager, "active", None)
        downloads = window.downloads_view
        downloads.show()
        self.wait_for_history()
        downloads.activate()
        actions = window.dialogs.active
        self.popup_buttons(actions)["Game Details"].emit("clicked")
        assert window.view == self.View.DETAIL
        assert window.dialogs.active is None

        window.client.api.side_effect = OSError("Network error")
        window.download_manager.finish(transfer.run(Mock()))
        window.navigation.back(from_controller=True)
        actions = self.wait_for_dialog()
        self.wait_for_history()
        self.assertEqual(set(self.popup_buttons(actions)), {"Game Details", "Retry", "Dismiss", "Close"})
        status = self.download_action_status(actions)
        self.assertEqual(status.get_text(), "Failed\nNetwork error · Retry to start again.")
        window.navigation.back(from_controller=True)
        self.assertIsNone(window.dialogs.active)
        self.assertEqual(downloads.selection.id, transfer.history_id)

    def test_cancel_in_the_action_popup_targets_only_the_active_transfer(self):

        window = self.window
        window.client = SimpleNamespace(server="romm.example")
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = [platform]
        game = {"id": 3, "name": "Game"}
        other = window.inventory.history.start(dict(game, id=4), platform, 8)
        transfer = active_transfer(window, game, platform)
        self.addCleanup(setattr, window.download_manager, "active", None)
        downloads = window.downloads_view
        downloads.show()
        self.wait_for_history()
        history = downloads.list

        self.assertEqual(downloads.entries[1].id, other)
        history.emit("row-activated", history.get_row_at_index(1))
        self.assertFalse(self.popup_buttons(window.dialogs.active)["Cancel Download"].get_sensitive())
        window.navigation.back()
        self.assertFalse(transfer.canceling)

        history.emit("row-activated", history.get_row_at_index(0))
        self.popup_buttons(window.dialogs.active)["Cancel Download"].emit("clicked")
        self.assertFalse(transfer.canceling)
        self.focus_confirmation()
        window.input.activate()
        self.assertTrue(transfer.canceling)
        self.assertIsNone(window.dialogs.active)
        self.assertEqual(downloads.progress_cells[transfer.history_id][1].get_text(), "Canceling…")

    def test_detail_links_to_live_progress_and_background_cancellation_stays_available(self):
        from rommfolio.library import transfers
        from rommfolio.ui.detail import GameDetail

        window = self.window
        # Changing the fixture library mid-query would leave an unrelated warning in the bar.
        self.wait_for(lambda: not window.tasks.pending("startup-recovery")
                      and not window.tasks.pending("library-problems"), "initial problem query")
        root = window.settings_file.parent / "roms"
        root.mkdir(parents=True)
        configure_window_library(window, root, {})
        game = {"id": 1, "platform_id": 1, "name": "Game", "fs_name": "game.rom"}
        window.client = SimpleNamespace(server="romm.example", api=Mock(return_value=game))
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        window.show_rows("", [{"id": 1, "title": "Game"}])
        window.detail_view.show(GameDetail(game, str(root / "nes"),
                                      InstallationResult(InstallationStatus.READY, "Ready")))

        release = Event()
        self.addCleanup(release.set)

        verify = Event()
        self.addCleanup(verify.set)
        window.platform_settings.save_verify_downloads(True)

        def transfer(inventory, client, manifest, root, relative, cancel, progress, *,
                     settings_file, config_file, selection, resolve_destination, verify_on_disk, history_id, verification,
                     prepare_gamelist, get_layout, on_warning):
            on_warning("Unexpected files were left in place: old stage")
            self.assertEqual(history_id, window.download_manager.active.history_id)
            self.assertTrue(verify_on_disk)
            self.assertEqual(resolve_destination(), (root, relative))
            progress(20, 80)
            if not verify.wait(5):
                raise RuntimeError("Test did not start verification")
            verification(0, 40)
            verification(40, 40)
            if not release.wait(5):
                raise RuntimeError("Test did not release the transfer")
            message = "Download canceled." if cancel.is_set() else "Transfer was not canceled."
            return InstallationResult(InstallationStatus.ERROR, message)

        bar = window.status_bar
        self.assertFalse(bar.widget.get_visible())
        with patch.object(transfers, "download", side_effect=transfer) as download:
            window.detail_view.download_button.emit("clicked")
            prompt = self.wait_for_dialog()
            self.assertEqual(prompt.get_focus().get_child().get_text(), "Cancel")
            window.input.activate()
            self.assertIsNone(window.dialogs.active)
            download.assert_not_called()
            window.input.activate()
            self.focus_confirmation()
            self.assertEqual(window.dialogs.active.get_focus().get_child().get_text(), "Download")
            window.input.activate()
            self.wait_for(lambda: bar.progress.get_fraction() == 0.25, "download progress")
            active = window.download_manager.active
            panel = window.downloads_view.panel
            assert not panel.widget.get_mapped()
            assert window.detail_view.title.get_mapped()
            assert window.detail_view.spinner.get_spinning()
            self.assertEqual(list(panel.rows), ["game"])
            self.assertEqual(panel.bar.get_fraction(), 0.25)
            self.assertEqual(panel.rows["game"].get_text(), "Downloading")
            self.assertTrue(bar.transfer.get_mapped())
            self.assertEqual(window.detail_view.download_button.get_child().get_text(), "Downloading…")
            window.client.api.assert_called_once_with("roms/1")
            self.assertEqual(download.call_args.args[:5],
                             (window.inventory, window.client, game, root, "nes"))

            window.detail_view.cancel_button.emit("clicked")
            prompt = self.wait_for_dialog()
            self.assertEqual(prompt.get_focus().get_child().get_text(), "Keep Downloading")
            window.input.activate()
            self.assertIsNone(window.dialogs.active)
            self.assertIs(window.view, self.View.DETAIL)
            window.detail_view.download_button.emit("clicked")
            self.wait_for_history()
            assert window.downloads_view.selection.id == active.history_id
            window.downloads_view.activate()
            self.wait_for(panel.widget.get_mapped, "live progress in details")
            window.navigation.back()
            self.assertFalse(active.canceling)
            self.assertTrue(window.navigation.transfer_count.get_visible())
            window.navigation.menu.grab_focus()
            bar.set_connection("Offline")
            bar.set_message("Looking up games…")
            self.assertTrue(bar.transfer.get_mapped())
            self.assertEqual(bar.progress.get_fraction(), 0.25)
            verify.set()
            self.wait_for(lambda: bar.transfer_message.get_text().startswith("Verifying Game")
                          and bar.progress.get_fraction() == 1, "verification on Downloads")
            self.assertEqual(active.total, 80)
            self.assertEqual(window.downloads_view.progress_cells[active.history_id][1].get_text(), "Verifying 100%")
            window.input.move("down")
            self.assertTrue(window.get_focus().is_ancestor(bar.connection))
            window.input.move("down")
            self.assertIs(window.get_focus(), bar.cancel_button)
            window.input.activate()
            self.focus_confirmation()
            window.input.activate()
            self.assertTrue(active.canceling)
            self.assertFalse(bar.cancel_button.get_sensitive())
            self.assertEqual(bar.transfer_message.get_text(), "Canceling Game…")

            release.set()
            self.wait_for(lambda: window.download_manager.active is None, "canceled transfer")

        self.assertIs(window.view, self.View.DOWNLOADS)
        self.assertFalse(bar.transfer.get_visible())
        self.assertFalse(window.navigation.transfer_count.get_visible())
        self.assertEqual(bar.get_message(), "Download canceled. · Unexpected files were left in place: old stage")
        self.assertTrue(bar.widget.get_visible())
        bar.set_message("")
        self.assertTrue(bar.connection.get_mapped())
        bar.set_connection("")
        self.assertFalse(bar.widget.get_visible())

    def test_download_uses_the_folder_recovered_from_a_pending_move(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        root = window.settings_file.parent / "roms"
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        old_folder = root / "nes"
        old_folder.mkdir(parents=True)
        (old_folder / "save.sav").write_bytes(b"save")
        configure_window_library(window, root, {})
        with (
            patch("rommfolio.library.mappings.write_overrides", side_effect=OSError("interrupted")),
            self.assertRaisesRegex(OSError, "interrupted"),
        ):
            change_mapping(window.inventory, window.settings_file, "nes", "new-nes", ["nes"],
                           selection=window.inventory.selection())

        content = b"test ROM"
        game = {"id": 1, "platform_id": 1, "name": "Game", "fs_name": "game.rom", "fs_path": "roms/nes",
                "has_simple_single_file": True,
                "files": [{"file_name": "game.rom", "file_path": "roms/nes",
                           "file_size_bytes": len(content), "sha1_hash": hashlib.sha1(content).hexdigest()}]}
        window.client = SimpleNamespace(server="romm.example", api=lambda _: game,
                                        stream_rom=lambda game, output, *_: output.write(content))
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        window.show_rows("", [{"id": 1, "title": "Game"}])
        window.detail_view.show(GameDetail(game, str(old_folder),
                                           InstallationResult(InstallationStatus.READY, "Ready")))

        window.detail_view.download_button.emit("clicked")
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: window.download_manager.active is None, "transfer after move recovery")

        new_folder = root / "new-nes"
        entry, = window.inventory.entries()
        self.assertEqual(entry.members[0].path, "new-nes/game.rom")
        self.assertEqual((new_folder / "game.rom").read_bytes(), content)
        self.assertEqual((old_folder / "save.sav").read_bytes(), b"save")
        self.assertFalse((new_folder / "save.sav").exists())
        self.assertEqual(window.inventory.pending_moves(), [])
        self.assertEqual(window.detail_view.current.folder, str(new_folder))

    def test_cancel_during_media_confirms_and_waits_for_cleanup(self):
        from rommfolio.config import write_config
        from rommfolio.ui.detail import GameDetail

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.config_file.parent / "games"
        media = root.with_name("art")
        root.mkdir()
        media.mkdir()
        configure_window_library(window, root)
        write_config(window.config_file, {"media_folder": str(media), "verify_downloads": True})
        game = dict(id=1, platform_id=1, name="Game", fs_name="Game.rom", fs_path="roms/nes",
                    has_simple_single_file=True, path_cover_large="roms/1/1/image",
                    path_manual="roms/1/1/manual",
                    files=[dict(file_path="roms/nes", file_name="Game.rom", file_size_bytes=3)])
        release = Event()
        self.addCleanup(release.set)

        def stream(path, output, cancel, progress):
            progress(2, None)
            release.wait(5)
            output.write(b"partial")

        window.client = SimpleNamespace(server="server", api=lambda _: game,
                                        stream_rom=lambda game, output, *_: output.write(b"rom"),
                                        stream_media=Mock(side_effect=stream))
        window.platforms = [{"id": 1, "title": "NES", "fs_slug": "nes"}]
        window.show_rows("", [{"id": 1, "title": "Game"}])
        detail = window.detail_view
        detail.show(GameDetail(game, str(root / "nes"), InstallationResult(InstallationStatus.READY, "Ready")))
        window.download_manager.activate()
        panel = window.downloads_view.panel
        self.wait_for(lambda: panel.label.get_text().startswith("Downloading cover"), "media progress")
        assert panel.pulse_id is None
        assert panel.rows["game"].get_text() == "✓ Complete"
        assert detail.downloaded.get_visible()
        assert panel.rows["manuals"].get_text() == "Waiting"
        detail.cancel_button.emit("clicked")
        assert "game is installed" in self.wait_for_dialog().get_body()
        self.focus_confirmation()
        window.input.activate()
        assert panel.label.get_text() == "Canceling…"
        assert not detail.cancel_button.get_sensitive()
        release.set()
        self.wait_for(lambda: window.download_manager.active is None, "canceled media")
        assert panel.pulse_id is None
        assert not panel.widget.get_mapped()
        assert detail.downloaded.get_visible()
        window.client.stream_media.assert_called_once()
        assert (root / "nes/Game.rom").read_bytes() == b"rom"
        assert not list(media.rglob(".rommfolio-media-*"))
        assert "Preferences → Download Missing Media" in window.status_bar.get_message()
        window.downloads_view.show()
        self.wait_for_history()
        window.downloads_view.activate()
        status = self.download_action_status(self.wait_for_dialog()).get_text()
        assert "Game verification on disk: Complete" in status
        assert "Cover: Failed" in status and "Manual: Not downloaded" in status
        assert "Download Missing Media" in status
        window.navigation.back()
        self.wait_for(lambda: not window.tasks.pending("library-problems")
                      and not window.tasks.pending("platform-counts"), "inventory refresh")

    def test_queued_retries_survive_history_edits_and_run_in_order(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        self.wait_for(lambda: not window.tasks.pending("startup-recovery"), "startup recovery")
        root = window.settings_file.parent / "roms"
        root.mkdir()
        configure_window_library(window, root)
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = [platform]
        started, release = Event(), Event()
        self.addCleanup(release.set)
        calls = []

        def game(ident):
            name = f"game{ident}.rom"
            return dict(id=ident, name=name, platform_id=1, fs_name=name, fs_path="roms/nes",
                        has_simple_single_file=True,
                        files=[dict(file_path="roms/nes", file_name=name, file_size_bytes=3)])

        def fetch(path):
            ident = int(path.split("/")[-1])
            calls.append(ident)
            if ident == 1:
                started.set()
                assert release.wait(8)
            if ident == 2:
                raise OSError("Network error")
            return game(ident)

        window.client = SimpleNamespace(server="server", api=fetch,
                                        stream_rom=lambda game, output, *_: output.write(b"rom"))
        downloads = window.downloads_view
        manager = window.download_manager
        for ident in (2, 3):
            event = window.inventory.history.start(game(ident), platform, 3)
            window.inventory.history.finish(event, "failed", "Offline")
        downloads.show()
        manager.start(game(1), platform)
        self.wait_for(started.is_set, "first transfer")
        self.wait_for_history()
        third, second = downloads.entries[1:]
        downloads.retry(second)
        downloads.retry(third)
        downloads.retry(second)
        downloads.dismiss(second)
        self.wait_for(lambda: second not in downloads.entries, "dismiss old failure")
        self.wait_for_history()
        assert [(e.rom_id, e.state) for e in downloads.entries[:3]] == [
            (1, "active"), (2, "queued"), (3, "queued")]
        assert window.navigation.transfer_count.get_text() == "3"
        detail = window.detail_view
        window.navigation.detail_return = self.View.DOWNLOADS
        detail.show(GameDetail(game(3), str(root), InstallationResult(InstallationStatus.READY, "Ready")))
        assert detail.download_button.get_label() == "Queued"
        assert detail.spinner.get_spinning()
        detail.download_button.emit("clicked")
        self.wait_for_history()
        assert downloads.selection.rom_id == 3 and downloads.selection.state == "queued"
        assert window.get_focus() == downloads.list.get_selected_row()
        manager.start(game(4), platform)
        self.wait_for_history()
        downloads.cancel(next(e for e in downloads.entries if e.rom_id == 4))
        downloads.edit_history(window.client)
        # The SQLite commit precedes the GTK callback that drops the old failure.
        self.wait_for(lambda: third not in downloads.entries and not history_entries(window.inventory),
                      "clear history and refresh queued transfers")
        self.wait_for_history()
        assert [e.rom_id for e in downloads.entries] == [1, 2, 3]
        assert calls == [1]
        assert not manager.active.canceling
        release.set()
        self.wait_for(lambda: manager.active is None, "queue drained")
        self.wait_for_history()
        assert calls == [1, 2, 3]
        assert [(e.rom_id, e.state) for e in downloads.entries] == [(3, "downloaded"), (2, "failed")]
        assert "Network error" in downloads.entries[1].message
        assert window.inventory.statuses([1, 2, 3, 4]) == {1: "installed", 3: "installed"}
        assert not window.inventory.has_pending_work()
