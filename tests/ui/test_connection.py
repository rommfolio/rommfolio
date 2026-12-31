import unittest
from types import MethodType
from unittest.mock import ANY, Mock, patch

from _inventory_fixtures import configure_window_library

from rommfolio.config import read_config, save_connection, save_platform_preferences

from ._fakes import ConnectionFixture


class ConnectionTests(ConnectionFixture, unittest.TestCase):
    def bind_session_views(self, window):
        window.platforms_loaded = MethodType(self.module.Library.platforms_loaded, window)
        window.show_rows = Mock()
        window.games_view.load = Mock()
        window.inventory = Mock(wraps=window.inventory)

    def test_connect_saves_entered_token_only_after_success(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                window = self.connection_window(" new-token ")
                client = Mock(server="romm.example:443", token="new-token")

                def platforms(window=window, accepted=accepted):
                    self.assertFalse(window.config_file.exists())
                    if not accepted:
                        raise ValueError("Invalid token")
                    return []

                client.platforms.side_effect = platforms
                with patch.object(self.ui.connection, "RommClient", return_value=client) as make_client:
                    if accepted:
                        window.connection_view.connect()
                        self.assertEqual(read_config(window.config_file), {
                            "connection": {"url": "https://romm.example", "token": "new-token"},
                        })
                        self.assertEqual(window.config_file.stat().st_mode & 0o777, 0o600)
                        window.platforms_loaded.assert_called_once_with([], ready=ANY)
                    else:
                        with self.assertRaisesRegex(ValueError, "Invalid token"):
                            window.connection_view.connect()
                        self.assertFalse(window.config_file.exists())
                        window.platforms_loaded.assert_not_called()
                    make_client.assert_called_once_with("https://romm.example", "new-token")

    def test_connect_reuses_saved_token_or_prompts_when_missing(self):
        for saved in ("saved-token", ""):
            with self.subTest(saved=bool(saved)):
                window = self.connection_window("")
                client = Mock(server="romm.example:443", token=saved)
                client.platforms.return_value = []
                if saved:
                    save_connection(window.config_file, "https://romm.example", saved)
                with patch.object(self.ui.connection, "RommClient", return_value=client) as make_client:
                    if saved:
                        window.connection_view.connect()
                        make_client.assert_called_once_with("https://romm.example", saved)
                        client.platforms.assert_called_once_with()
                    else:
                        with self.assertRaisesRegex(ValueError, "No saved token"):
                            window.connection_view.connect()
                        client.platforms.assert_not_called()

    def test_invalid_token_is_not_sent_or_echoed(self):
        for token in ("secret\ncommand", "Bearer secret", "secret\x00", "secret…"):
            with self.subTest(token=token), patch("rommfolio.romm.client.RommClient.platforms") as fetch:
                window = self.connection_window(token)
                with self.assertRaisesRegex(ValueError, "API token") as error:
                    window.connection_view.connect()
                self.assertNotIn("secret", str(error.exception))
                fetch.assert_not_called()

    def test_connect_still_opens_library_when_config_cannot_be_saved(self):
        window = self.connection_window("token")
        client = Mock(server="romm.example:443", token="token")
        client.platforms.return_value = []
        with patch.object(self.ui.connection, "save_connection", side_effect=OSError), patch.object(
                self.ui.connection, "RommClient", return_value=client):
            window.connection_view.connect()

        window.platforms_loaded.assert_called_once_with([], ready=ANY)
        self.assertIn("could not save", window.status_bar.set_message.call_args.args[0])

    def test_startup_skips_setup_only_when_server_has_saved_platform_choices(self):
        for saved_hidden in (None, [], [99]):
            with self.subTest(saved_hidden=saved_hidden):
                window = self.connection_window("")
                self.bind_session_views(window)
                url = "https://romm.example:8443/library"
                client = Mock(server="romm.example:8443/library", token="saved-token")
                client.platforms.return_value = [{"id": 99, "title": "SNES", "count": 2}]
                configure_window_library(window, window.settings_file.parent, {})
                save_connection(window.config_file, url, "saved-token")
                if saved_hidden is not None:
                    save_platform_preferences(window.config_file, {99}, set(saved_hidden))

                with patch.object(self.ui.startup, "RommClient", return_value=client) as make_client, patch.object(
                        self.ui.startup, "refresh", return_value=None) as refresh:
                    self.ui.startup.restore_session(window)
                    make_client.assert_called_once_with(url, "saved-token")
                    refresh.assert_called_once_with(window.inventory, window.settings_file, config_file=window.config_file)
                    window.inventory.history.prepare.assert_called_once_with(7)

                window.connection_view.server.set_text.assert_called_once_with(url)
                client.platforms.assert_called_once_with()
                if saved_hidden is None:
                    self.assertIs(window.view, self.module.View.SETUP)
                    window.stack.set_visible_child_name.assert_called_once_with("setup")
                    window.show_rows.assert_not_called()
                else:
                    window.show_rows.assert_called_once()
                    self.assertIsNone(window.games_view.listing.platform_pos)
                    window.navigation.set_platforms.assert_called_with([] if saved_hidden else window.platforms)
                    window.stack.set_visible_child_name.assert_not_called()

    def test_configured_library_starts_offline_without_a_snapshot_after_clear(self):
        window = self.connection_window("")
        self.bind_session_views(window)
        client = Mock(server="romm.example:443", catalogue_revision=None)
        client.platforms.side_effect = OSError("unreachable")
        configure_window_library(window, window.config_file.parent)
        save_connection(window.config_file, "https://romm.example", "saved")
        save_platform_preferences(window.config_file, set(), set())

        with patch.object(self.ui.startup, "RommClient", return_value=client), patch.object(
                self.ui.startup, "refresh", return_value=None):
            self.ui.startup.restore_session(window)
        self.assertIs(window.client, client)
        self.assertIsNone(window.games_view.listing.platform_pos)
        window.games_view.load.assert_called_once_with()
        self.assertIn("Offline · No cached catalogue", window.status_bar.set_connection.call_args.args[0])
        window.connection_view.start_sync.assert_not_called()

    def test_restore_falls_back_to_sign_in_on_missing_token_or_connection_failure(self):
        for saved, error in (("", None), ("old-token", ValueError("HTTP 401")),
                             ("saved-token", OSError("Server unreachable"))):
            with self.subTest(error=error):
                window = self.connection_window("")
                self.bind_session_views(window)
                url = "https://romm.example"
                client = Mock(server="romm.example:443", token=saved)
                client.platforms.side_effect = error
                if saved:
                    save_connection(window.config_file, url, saved)

                def request(fetch, apply, *, on_error):
                    try:
                        result = fetch()
                    except (ValueError, OSError) as exc:
                        on_error(str(exc))
                    else:
                        apply(result)

                window.request = request
                with patch.object(self.ui.startup, "RommClient", return_value=client) as make_client, patch.object(
                        self.ui.startup, "refresh", return_value=None):
                    self.ui.startup.restore_session(window)
                    if not saved:
                        make_client.assert_not_called()
                self.assertIsNone(window.client)
                self.assertIs(window.view, self.module.View.CONNECT)
                window.stack.set_visible_child_name.assert_called_once_with("connect")
                window.show_rows.assert_not_called()
                window.status_bar.set_message.assert_called_once_with(str(error) if error else "")
                if not saved:
                    client.platforms.assert_not_called()
