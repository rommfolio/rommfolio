import hashlib
import unittest
from unittest.mock import Mock, patch

import pytest
from _inventory_fixtures import configure_window_library

from rommfolio.library.inventory import LocalInstallation
from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.library.verification import Member
from rommfolio.ui.inspection import inspect_game

from ._fakes import MockWindowFixture, run_inline


@pytest.mark.parametrize("history", [None, {"id": 1, "platform_id": 7}], ids=["live", "history"])
@pytest.mark.parametrize("response", [{"id": 2}, {}, {"id": True}], ids=["wrong-id", "missing-id", "boolean-id"])
def test_live_details_check_rom_id_before_merging_history_or_inspecting(selected_library, tmp_path, history, response):
    client = Mock()
    client.api.return_value = response
    platform_for = Mock()
    with pytest.raises(ValueError, match="changed"):
        inspect_game(selected_library, tmp_path / "settings.json", client, 1, selected_library.selection(),
                     offline=False, history=history, platform_for=platform_for, hidden=set())
    platform_for.assert_not_called()


def test_hidden_history_without_installation_uses_history_only(selected_library, tmp_path):
    client = Mock()
    history = {"id": 1, "name": "Local title", "fs_name": "game.rom", "platform_id": 7}
    detail = inspect_game(selected_library, tmp_path / "settings.json", client, 1, selected_library.selection(),
                          offline=False, history=history, platform_for=Mock(), hidden={7})
    assert detail.game == history
    assert detail.result.status is InstallationStatus.UNAVAILABLE
    client.api.assert_not_called()


class DetailTests(MockWindowFixture, unittest.TestCase):
    def test_normal_and_history_details_leave_unrecorded_rom_untouched(self):
        window = self.window()
        root = window.settings_file.parent / "roms"
        (root / "snes").mkdir(parents=True)
        rom = root / "snes/game.rom"
        rom.write_bytes(b"ROM")
        before = rom.stat()
        configure_window_library(window, root)
        window.platforms = [{"id": 7, "fs_slug": "snes"}]
        window.connection_view.unavailable = False
        window.client.api = Mock(return_value={
            "id": 1, "fs_name": "game.rom", "fs_path": "roms/snes", "has_simple_single_file": True,
            "files": [{"file_name": "game.rom", "file_path": "roms/snes", "file_size_bytes": 3,
                       "sha1_hash": hashlib.sha1(b"ROM").hexdigest()}],
        })
        window.games_view.listing.platform_pos = 0
        for history in (None, {"id": 1, "platform_id": 7}):
            with self.subTest(history=history), patch("rommfolio.library.verification.verify_open_member") as verify:
                detail = window.detail_view.inspect(1, window.inventory.selection(), history=history)
                verify.assert_not_called()
                self.assertIs(detail.result.status, InstallationStatus.READY)
                self.assertEqual(detail.folder, str(root / "snes"))
                self.assertEqual(window.inventory.entries(), [])
                self.assertFalse(window.inventory.has_pending_work())
                self.assertEqual(list(root.rglob("*")), [rom.parent, rom])
                self.assertEqual(rom.read_bytes(), b"ROM")
                self.assertEqual(rom.stat().st_ctime_ns, before.st_ctime_ns)

    def test_installed_detail_enables_actions_again_after_folder_switch(self):
        window = self.window()
        view = window.detail_view
        game = view.current.game
        view.invalidate_local_library()
        view.open_folder_button.set_sensitive.assert_called_with(False)
        local = LocalInstallation(1, game["id"], "/new", "installed",
                                  "Game", 1, None, [Member("nes/game.rom", 10, "sha256", "digest")])
        detail = self.ui.detail.GameDetail(game, "/new", InstallationResult(InstallationStatus.INSTALLED, ""), local)
        self.ui.detail.GameDetailView.show(view, detail)

        view.open_folder_button.set_sensitive.assert_called_with(True)
        view.remove_button.set_sensitive.assert_called_with(True)
        view.download_button.set_visible.assert_called_with(False)
        self.assertIs(view.current.local, local)

    def test_recovery_updates_open_detail_actions_without_stealing_focus(self):
        window = self.window()
        window.tasks.run = run_inline
        detail = window.detail_view
        selection = window.inventory.selection()
        with window.inventory.transaction() as db:
            ident = window.inventory.record_installation(
                db, {"id": 1, "fs_name": "game.rom", "platform_id": 1},
                [Member("nes/game.rom", 10, "sha256", "digest")], "nes", state="pending")
        detail.current = self.ui.detail.GameDetail.recorded(window.inventory.entries()[0], selection, True)
        with window.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='installed' WHERE id=?", (ident,))
        window.folder_settings.refresh_after_recovery()
        self.assertEqual(detail.current.local.state, "installed")
        detail.remove_button.set_sensitive.assert_called_once_with(True)
        detail.downloaded.set_visible.assert_called_once_with(True)
        detail.scroll.grab_focus.assert_not_called()
