import os
import unittest
from threading import Event
from unittest.mock import Mock, patch

from _inventory_fixtures import configure_window_library

from rommfolio.config import read_config, save_connection, save_platform_preferences
from rommfolio.library.destinations import LibrarySelection, read_overrides
from rommfolio.romm.client import RommClient, RommHttpError

from ._fixtures import GtkWindowFixture


class GtkConnectionTests(GtkWindowFixture, unittest.TestCase):
    def test_preferences_clear_sync_summary_when_switching_servers(self):
        from rommfolio.romm.cache import CacheInfo

        window = self.window
        panel = window.settings_view
        window.client = RommClient("https://first.example", "saved")
        with patch("rommfolio.ui.connection.cache_info",
                   side_effect=[CacheInfo(success=100, platforms=3, server_games=42), CacheInfo()]) as read:
            window.connection_view.show_cache()
            self.wait_for(lambda: "42 games" in panel.sync_summary.get_text(), "first server")
            assert panel.sync_summary.get_selectable()
            assert panel.sync_summary.get_text().startswith("RomM Server: 3 platforms · 42 games\nLast successful sync: ")
            window.replace_client(RommClient("https://second.example", "new"))
            window.connection_view.show_cache()
            assert "42 games" not in panel.sync_summary.get_text()
            self.wait_for(lambda: "Never" in panel.sync_summary.get_text(), "unsynced server")
            assert panel.sync_summary.get_text() == "Last successful sync: Never"
            assert read.call_count == 2

    def test_first_setup_hides_nav_and_saves_empty_list_when_nothing_is_hidden(self):
        from rommfolio.ui import connection

        window = self.window
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(window.config_file.parent)))
        client = RommClient("https://romm.example", "token")
        client.api = Mock(side_effect=lambda path: {
            "platforms": [{"id": 99, "name": "SNES", "rom_count": 2, "fs_slug": "snes"}],
        }[path])
        client.games = Mock(return_value={"items": [], "total": 0, "rom_id_index": []})
        release = Event()
        self.addCleanup(release.set)

        def artwork(*args):
            release.wait(5)
            return b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>', None, None

        client.read_artwork = Mock(side_effect=artwork)
        self.assertEqual(window.connection_view.server.get_text(), "")
        self.assertTrue(window.get_focus().is_ancestor(window.connection_view.server))
        window.connection_view.server.set_text("https://romm.example")
        window.connection_view.server.emit("entry-activated")
        self.assertTrue(window.get_focus().is_ancestor(window.connection_view.token))
        window.connection_view.token.set_text("token")
        with patch.object(connection, "RommClient", return_value=client):
            window.connection_view.token.emit("entry-activated")
            self.wait_for(lambda: window.view == self.View.SETUP, "initial setup")

        self.assertFalse(window.navigation.menu.get_visible())
        self.assertFalse(window.navigation.switch_view(-1))
        self.assertEqual(window.connection_view.token.get_text(), "")
        self.assertNotIn("hidden_platforms", read_config(window.config_file))
        self.assertTrue(window.setup_view.platform_toggles[99].get_active())
        assert window.setup_view.platform_toggles[99].get_child().get_text() == "SNES (2)"
        client.games.assert_not_called()

        primary = window.setup_view.continue_button
        self.wait_for(lambda: primary.get_sensitive() and not window.tasks.pending("settings"), "folder chooser")
        assert primary.get_label() == "_Choose Folder…"
        self.assertEqual((window.inventory.selection(), read_overrides(window.settings_file)),
                         (LibrarySelection(None, 0), {}))
        root = window.settings_file.parent / "Games"
        root.mkdir()
        with patch("rommfolio.ui.folders.choose_base_folder", side_effect=lambda _window, _root, select, _: select(root)):
            primary.emit("clicked")
            assert not primary.get_sensitive()
            assert primary.get_label() == "Scanning…"
            self.wait_for(lambda: primary.get_label() == "_Continue", "selected ROM folder")
        self.assertEqual((window.inventory.selection().root, read_overrides(window.settings_file)), (root, {}))
        client.games.assert_not_called()
        panel = window.setup_view
        assert panel.scan_summary.get_visible()
        assert panel.scan_summary.get_text().startswith("ROM library scanned: 0 verified")
        assert not window.status_bar.get_message()
        with patch.object(window.folder_settings, "_confirm_rescan") as confirm:
            panel.rescan_button.activate()
            confirm.assert_called_once()
        slug, entry = panel.folder_fields[99]
        self.wait_for(entry.get_sensitive, "editable setup mapping")
        self.assertEqual((slug, entry.get_text()), ("snes", "snes"))
        entry.set_text("Nintendo-SNES")
        panel.platform_toggles[99].set_active(False)
        self.assertEqual(read_overrides(window.settings_file), {})
        entry.emit("activate")
        self.wait_for(lambda: window.view == self.View.SETUP and not entry.apply_button.get_visible(),
                      "applied hidden mapping")
        panel.platform_toggles[99].set_active(True)
        self.assertEqual(read_overrides(window.settings_file), {"snes": "Nintendo-SNES"})
        entry.reset_button.emit("clicked")
        self.assertEqual(entry.get_text(), "snes")
        self.assertTrue(entry.apply_button.get_visible())
        panel.platform_toggles[99].grab_focus()
        self.assertEqual(read_overrides(window.settings_file), {"snes": "Nintendo-SNES"})
        entry.grab_focus()
        self.send_input("Escape")
        self.wait_for(lambda: entry.get_text() == "Nintendo-SNES", "discarded reset")
        self.assertFalse(entry.apply_button.get_visible())
        entry.reset_button.emit("clicked")
        entry.apply_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.SETUP and not entry.apply_button.get_visible(),
                      "applied default folder")
        self.assertEqual(entry.get_text(), "snes")
        self.assertEqual(read_overrides(window.settings_file), {})
        window.setup_view.continue_button.emit("clicked")
        self.wait_for(lambda: window.get_focus() == window.connection_view.browse, "metadata publication")
        self.assertTrue(window.tasks.pending("startup-sync"))
        screen = window.connection_view
        self.assertIn("Artwork", screen.sync_panel.get_title())
        window.input.move("down")
        self.assertEqual(window.get_focus(), screen.stop_button)
        window.input.move("up")
        self.assertEqual(window.get_focus(), screen.browse)
        self.assertEqual([c.args[0] for c in client.api.call_args_list].count("platforms"), 2)
        self.assertTrue(client.games.call_args.kwargs["with_provider_metadata"])
        window.input.activate()
        self.wait_for(lambda: window.view == self.View.GAMES, "All Games after setup")

        release.set()
        self.wait_for(lambda: not window.tasks.pending("startup-sync"), "artwork completion")
        self.assertTrue(client.read_artwork.called)
        self.assertEqual(read_config(window.config_file)["hidden_platforms"], [])
        self.assertTrue(window.navigation.menu.get_visible())
        # The account's listing is empty despite RomM's nonzero platform total.
        assert not window.navigation.platform_items
        assert window.games_view.listing.platform_pos is None
        assert window.platforms[0]["id"] == 99

    def open_connection_editor(self):
        window = self.window
        window.set_default_size(420, 480)
        self.seed_games([])
        url = "https://romm.example"
        save_connection(window.config_file, url, "saved")
        window.connection_view.server.set_text(url)
        window.hidden_platforms = set()
        window.navigation.resume_games()
        window.navigation.open_preferences()
        panel = window.settings_view
        self.wait_for(lambda: panel.api_token.get_mapped() and panel.api_token.get_width(), "Preferences layout")
        assert panel.server_url.get_subtitle() == url
        assert panel.api_token.get_subtitle() == "Saved"
        return panel

    def edit(self, button):
        from rommfolio.ui.connection import CredentialDialog

        button.emit("clicked")
        dialog = self.window.dialogs.active
        assert isinstance(dialog, CredentialDialog)
        self.wait_for(lambda: dialog.token.get_mapped() and dialog.token.get_height() > 0, "credential dialog")
        assert not dialog.token.get_text() and not dialog.save.is_sensitive()
        return dialog

    def test_token_change_reuses_platform_before_sync_and_falls_back_after_access_loss(self):
        from rommfolio.romm.catalogue import cached_platforms, sync_catalogue

        window = self.window
        configure_window_library(window, window.config_file.parent)
        url = "https://romm.example"
        save_connection(window.config_file, url, "saved")
        save_platform_preferences(window.config_file, {7}, set())
        client = RommClient(url, "saved")
        platforms = [dict(id=7, name="Console", rom_count=1)]
        client.api = Mock(side_effect={"platforms": platforms}.__getitem__)
        client.games = Mock(return_value=dict(items=[dict(id=1, platform_id=7, fs_name="one")],
                                             total=1, rom_id_index=[1]))
        sync_catalogue(client)
        screen = window.connection_view
        screen.server.set_text(url)
        window.navigation.last_library = 7
        screen.begin(client, cached_platforms(client), cached=True)
        self.wait_for(lambda: window.view == self.View.GAMES and screen.cancel is None
                      and not window.tasks.replacing, "initial sync")
        assert window.navigation.destination() == 7
        window.navigation.open_preferences()
        self.wait_for(window.settings_view.change_token.get_mapped, "Preferences")
        editor = self.edit(window.settings_view.change_token)
        assert editor.server is None
        token = editor.token
        token.set_text("new")
        platforms[:] = [dict(id=9, name="Other", rom_count=1)]
        release = Event()
        self.addCleanup(release.set)

        def listing(*args, **kwargs):
            release.wait(5)
            return dict(items=[dict(id=2, platform_id=9, fs_name="two")], total=1, rom_id_index=[2])

        with patch.object(RommClient, "api", side_effect={"platforms": platforms}.__getitem__), \
                patch.object(RommClient, "games", side_effect=listing) as games:
            token.emit("entry-activated")
            self.wait_for(lambda: games.called and window.view == self.View.GAMES, "warm token sync")
            assert window.navigation.destination() == 7
            assert not games.call_args.kwargs["with_provider_metadata"]
            assert read_config(window.config_file)["connection"]["token"] == "new"
            release.set()
            self.wait_for(lambda: screen.cancel is None and window.navigation.destination() == self.View.GAMES
                          and [r["id"] for r in window.library_grid.rows] == [2], "new access")
            assert 7 not in window.navigation.rows and 9 in window.navigation.rows

    def test_invalid_and_discarded_credentials_keep_session(self):
        panel = self.open_connection_editor()
        window = self.window
        original = window.client
        editor = self.edit(panel.edit_server)
        token = editor.token
        editor.server.set_text("http://romm.example")
        token.set_text("bad")
        assert not editor.save.is_sensitive()
        assert "HTTPS" in editor.status.get_text()
        editor.server.set_text("https://romm.example")
        with patch.object(RommClient, "platforms", side_effect=RommHttpError(401, "Unauthorized")):
            editor.save.emit("clicked")
            self.wait_for(lambda: token.is_sensitive() and "rejected" in editor.status.get_text(),
                          "inline validation error")
        assert window.dialogs.active is editor
        assert window.get_focus().is_ancestor(token)
        assert window.client is original
        release = Event()
        self.addCleanup(release.set)
        with patch.object(RommClient, "platforms", side_effect=lambda: release.wait(5) and []):
            token.set_text("new")
            token.emit("entry-activated")
            assert not token.is_sensitive()
            window.navigation.back()
            self.wait_for(lambda: window.dialogs.active is panel.dialog and not token.get_text(), "discarded")
            self.edit(panel.change_token)
            release.set()
            self.wait_for(lambda: not window.tasks.pending("validate-connection"), "late validation")
        assert window.client is original
        assert window.view == self.View.SETTINGS
        assert read_config(window.config_file)["connection"]["token"] == "saved"

    def test_server_change_waits_for_confirmation_and_defaults_to_cancel(self):
        from rommfolio.ui.gtk import Adw

        panel = self.open_connection_editor()
        editor = self.edit(panel.edit_server)
        token = editor.token
        window = self.window
        original = window.client
        assert editor.server.get_text() == "https://romm.example"
        editor.server.set_text("https://new.example")
        assert not editor.save.is_sensitive()
        token.set_text("new")
        with patch.object(RommClient, "platforms", return_value=[]), \
                patch("rommfolio.ui.connection.change_server") as reset:
            token.emit("entry-activated")
            self.wait_for(lambda: isinstance(window.dialogs.active, Adw.AlertDialog), "Change Server")
            confirm = self.wait_for_dialog()
            self.assertEqual(confirm.get_focus().get_child().get_text(), "Cancel")
            window.input.activate()
            self.wait_for(lambda: window.dialogs.active is window.settings_view.dialog, "Preferences")
            reset.assert_not_called()
        self.assertIs(window.client, original)
        self.assertEqual(read_config(window.config_file)["connection"]["token"], "saved")
