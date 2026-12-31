import os
import sqlite3
import unittest
from threading import Event
from unittest.mock import Mock, patch

from _inventory_fixtures import configure_window_library, history_entries

from rommfolio.config import read_config, save_connection, save_platform_preferences
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.client import RommClient, RommHttpError

from ._fixtures import GtkWindowFixture


class GtkSyncTests(GtkWindowFixture, unittest.TestCase):
    def test_offline_refresh_cancel_reconnect_and_clear_preserve_local_library(self):
        from rommfolio.library.verification import Member
        from rommfolio.romm.catalogue import cached_platforms, sync_catalogue

        window = self.window
        window.set_default_size(420, 600)
        root = window.config_file.parent
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(root)))
        configure_window_library(window, root)
        client = RommClient("https://romm.example", "saved")
        save_platform_preferences(window.config_file, {1}, {1})
        api = {"platforms": [dict(id=1, name="Console", rom_count=1)]}
        client.api = Mock(side_effect=api.__getitem__)
        client.games = Mock(return_value={"items": [], "total": 0, "rom_id_index": []})
        stamp = sync_catalogue(client).last_success
        client.api.side_effect = OSError("unreachable")
        screen = window.connection_view
        screen.begin(client, cached_platforms(client), cached=True)
        self.wait_for(lambda: window.view == self.View.GAMES and screen.cancel is None, "failed warm sync")
        self.wait_for(lambda: window.status_bar.connection.get_mapped() and window.status_bar.connection.get_height() > 0,
                      "offline banner layout")
        self.assertEqual((window.get_width(), window.get_height()), (420, 600))
        self.assertIn("Offline", window.status_bar.connection.get_title())
        self.assertIn("Snapshot", window.status_bar.connection.get_title())
        bar = window.status_bar
        bar.set_message("")
        bar.notify("Platform folder mapping saved.")
        screen.failed(sqlite3.OperationalError("cache is read-only"))
        self.assertEqual(screen.unavailable, "Offline")
        self.assertTrue(bar.connection.get_visible())
        self.assertIn("Offline", bar.connection.get_title())
        window.navigation.sidebar_button.grab_focus()
        window.input.move("down")
        self.assertTrue(window.get_focus().is_ancestor(bar.connection))
        window.input.activate()
        self.assertEqual(window.view, self.View.SETTINGS)
        self.assertTrue(bar.connection.get_visible())
        panel = window.settings_view
        self.assertIn("Refresh failed", panel.cache_status.get_title())
        self.assertEqual(client.catalogue_revision, stamp)
        client.api.side_effect = RommHttpError(401, "Unauthorized")
        panel.refresh_cache.activate()
        self.wait_for(lambda: screen.unavailable == "Credentials rejected" and panel.server_group.get_sensitive(), "rejected credentials")
        self.assertIn("Credentials rejected", window.status_bar.connection.get_title())

        release = Event()
        self.addCleanup(release.set)

        def blocked(path):
            release.wait(5)
            return api[path]

        client.api.side_effect = blocked
        panel.refresh_cache.activate()
        self.assertFalse(panel.manage_cache.get_sensitive())
        panel.refresh_cache.activate()
        self.assertTrue(screen.cancel.is_set())
        self.assertFalse(panel.manage_cache.get_sensitive())
        release.set()
        self.wait_for(lambda: screen.cancel is None, "canceled manual sync")
        self.assertEqual(client.catalogue_revision, stamp)
        self.assertIn("canceled", panel.cache_status.get_title())

        api["platforms"].append(dict(id=2, name="New platform", rom_count=1))
        client.games.reset_mock()
        with patch.object(window.status_bar, "notify", wraps=window.status_bar.notify) as notify:
            panel.refresh_cache.activate()
            self.wait_for(lambda: "RomM Server: 2 platforms · 2 games" in panel.sync_summary.get_text(), "manual publication")
            notify.assert_any_call("Metadata refreshed.")
        assert not panel.cache_status.get_visible()
        self.assertTrue(client.games.call_args.kwargs["with_provider_metadata"])
        self.assertFalse(window.status_bar.connection.get_visible())
        self.assertEqual(client.games.call_args.args[0], [2])
        self.assertFalse(panel.platform_toggles[1].get_active())
        self.assertIn(2, panel.platform_toggles)

        rom = root / "console/game.rom"
        rom.parent.mkdir()
        rom.write_bytes(b"local")
        game = dict(id=42, fs_name=rom.name, name="Local", platform_id=1)
        with window.inventory.transaction() as db:
            members = [Member("console/game.rom", 5, "md5", "a" * 32)]
            window.inventory.record_installation(db, game, members, "console", state="installed")
            pending = window.inventory.record_installation(
                db, dict(id=44, fs_name="other.rom"),
                [Member("console/other.rom", 5, "md5", "b" * 32)], "console", state="pending")
            operation = window.inventory.record_operation(db, pending, "single-file")
        event = window.inventory.history.start(game, {"id": 1}, 5)
        window.inventory.history.finish(event, "downloaded", "")
        before = (window.inventory.entries(), history_entries(window.inventory),
                  read_config(window.config_file))
        panel.manage_cache.activate()
        self.focus_confirmation()
        window.input.activate()
        self.focus_confirmation()
        window.input.activate()
        self.wait_for(lambda: "Never" in panel.sync_summary.get_text(), "clearing server cache")
        assert not panel.cache_status.get_visible()
        self.assertEqual(before, (window.inventory.entries(), history_entries(window.inventory),
                                  read_config(window.config_file)))
        self.assertEqual(rom.read_bytes(), b"local")
        self.assertEqual(window.inventory.pending_single_files()[0][0], operation)
        self.assertIsNone(cached_platforms(client))
        client.api.reset_mock()
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES, "return to All Games")
        window.navigation.open_destination("installed-games")
        self.wait_for(lambda: window.library_grid.rows and window.library_grid.rows[0].get("id") == 42,
                      "local installation after clearing")
        window.open_row(0)
        self.wait_for(lambda: window.view == self.View.DETAIL, "local detail after clearing")
        self.assertIsNone(window.detail_view.current.available)
        self.assertTrue(window.detail_view.remove_button.get_sensitive())
        client.api.assert_not_called()

    def test_screenshot_preference_and_independent_cache_actions(self):
        from rommfolio.romm.catalogue import cached_platforms, sync_catalogue
        from rommfolio.romm.client import image_cache_path
        from rommfolio.ui.gtk import Gtk

        window = self.window
        configure_window_library(window, window.config_file.parent)
        client = RommClient("https://romm.example", "saved")
        client.api = Mock(return_value=[dict(id=1, name="Console", rom_count=0)])
        client.games = Mock(return_value={"items": [], "total": 0, "rom_id_index": []})
        sync_catalogue(client)
        window.client = client
        window.platforms = cached_platforms(client)
        shot = image_cache_path("screenshots", "/assets/shot")
        cover = cover_path(artwork_root(), 1)
        for file in (shot, cover):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"image")
        window.platform_settings.show()
        panel = window.settings_view
        menu = panel.screenshot_cache
        self.wait_for(lambda: menu.button.get_sensitive() and panel.cache_size.get_text() not in ("", "…"), "sizes")
        assert menu.value == 512_000_000
        panel.download_all_covers.grab_focus()
        window.input.move("down")
        window.input.activate()
        self.wait_for(lambda: window.navigation.active_menu() == menu.button, "controller cache menu")
        window.input.move("up")
        window.input.activate()
        self.wait_for(lambda: read_config(window.config_file).get("screenshot_cache_bytes") == 256_000_000,
                      "saved screenshot limit")
        assert panel.download_all_covers.get_active()
        for category, file in (("screenshots", shot), ("covers", cover)):
            panel.manage_cache.activate()
            dialog = self.wait_for_dialog()
            self.wait_for(lambda dialog=dialog: isinstance(dialog.get_extra_child().get_first_child(), Gtk.Grid),
                          "cache breakdown after size refresh")
            summary = dialog.get_extra_child().get_first_child()
            assert summary.get_child_at(0, 0).get_text().startswith("Covers")
            assert summary.get_child_at(0, 1).get_text() == "Screenshots"
            assert summary.get_child_at(1, 4).get_text() == panel.cache_size.get_text()
            for response in ("confirm", "screenshots", "covers"):
                window.input.move("up")
                assert dialog.get_focus().get_label() == dialog.get_response_label(response)
                if response == category:
                    break
            window.input.activate()
            self.wait_for(lambda file=file: not panel.cache_status.get_visible() and not file.exists(), category)
            assert cached_platforms(client) is not None
            if category == "screenshots":
                assert cover.is_file()
        shot.write_bytes(b"image")
        menu.options[0].emit("clicked")
        self.wait_for(lambda: not shot.exists() and read_config(window.config_file)["screenshot_cache_bytes"] == 0,
                      "Off clears existing files")

    def test_offline_start_keeps_hidden_installation_in_all_and_installed_with_local_details(self):
        from rommfolio.library.verification import Member
        from rommfolio.romm.catalogue import sync_catalogue
        from rommfolio.ui import startup

        window = self.window
        root = window.config_file.parent
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(root)))
        configure_window_library(window, root, {"snes": "Nintendo-SFC"})
        url = "https://romm.example"
        save_connection(window.config_file, url, "saved")
        save_platform_preferences(window.config_file, {1}, {1})
        client = RommClient(url, "saved")
        client.api = Mock(side_effect={"platforms": [dict(id=1, name="SNES", fs_slug="snes")]}.__getitem__)
        sync_catalogue(client, hidden_platforms={1})
        with window.inventory.transaction() as db:
            window.inventory.record_installation(
                db, dict(id=42, name="Local", platform_id=1),
                [Member("Nintendo-SFC/game.rom", 5, "md5", "a" * 32)], "Nintendo-SFC", state="installed")
        restart = RommClient(url, "saved")
        restart.api = Mock(side_effect=OSError("offline"))
        self.enterContext(patch.object(startup, "RommClient", return_value=restart))
        startup.restore_session(window)
        self.wait_for(lambda: window.view == self.View.GAMES and window.connection_view.unavailable,
                      "offline startup")
        restart.api.reset_mock()
        # Even when the connection is available, hidden details must stay local.
        window.connection_view.unavailable = ""
        self.wait_for(lambda: 1 in window.navigation.rows, "installed hidden platform")
        row = window.navigation.rows[1]
        assert row.get_tooltip_text() == "SNES"
        assert "hidden in Preferences" in row.count.get_prev_sibling().get_tooltip_text()
        for position, key in enumerate((self.View.GAMES, "installed-games", 1)):
            window.navigation.rows[key].activate()
            self.wait_for(lambda: window.view == self.View.GAMES and window.library_grid.rows, "local listing")
            assert [row["title"] for row in window.library_grid.rows] == ["Local"]
            toggle = window.games_view.filters.installation
            assert toggle.value == (position != 0)
            assert toggle.widget.get_sensitive() == (position == 0)
            window.open_row(0)
            self.wait_for(lambda: window.view == self.View.DETAIL, "local details")
            assert "Nintendo-SFC/game.rom" in window.detail_view.file_list.get_text()
            assert window.detail_view.current.available is None
            assert not window.tasks.pending("game-metadata")
            window.navigation.back()
            self.wait_for(lambda: window.view == self.View.GAMES, "back to games")
            window.navigation.back()
            self.wait_for(lambda: window.view == self.View.GAMES, "back to shortcuts")
        restart.api.assert_not_called()

    def test_setup_on_demand_covers_restart_offline_and_reenable(self):
        from pathlib import Path

        from rommfolio.ui import startup

        window = self.window
        root = window.config_file.parent
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(root)))
        configure_window_library(window, root)
        url = "https://romm.example"
        save_connection(window.config_file, url, "saved")
        client = RommClient(url, "saved")
        api = {"platforms": [dict(id=1, name="Console", fs_slug="snes", rom_count=80)]}
        client.api = Mock(side_effect=api.__getitem__)
        items = [dict(id=i, platform_id=1, fs_name=f"Game {i:02}.rom", path_cover_small=f"/assets/{i}.png")
                 for i in range(1, 81)]
        items[0].update(summary="Cached game", merged_screenshots=["/assets/missing.png"],
                        metadatum={"developers": ["Team"], "average_rating": 89})
        listing = dict(items=items, total=len(items), rom_id_index=[r["id"] for r in items])
        client.games = Mock(return_value=listing)
        image = (Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png").read_bytes()
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>'
        client.read_artwork = Mock(side_effect=lambda path, *_: (image if path.endswith(".png") else svg, None, None))
        screen = window.connection_view
        screen.begin(client, client.platforms())
        self.wait_for(lambda: window.view == self.View.SETUP, "setup")
        switch = window.setup_view.download_all_covers
        assert switch.get_active()
        switch.set_active(False)
        self.wait_for(window.setup_view.verify_downloads.is_sensitive, "setup download settings")
        window.setup_view.screenshot_cache.options[0].emit("clicked")
        window.setup_view.button_prompts.options["playstation"].emit("clicked")
        assert window.settings_view.button_prompts.value == "playstation"
        window.setup_view.retention_spin.set_value(12)
        window.setup_view.verify_downloads.set_active(True)
        self.wait_for(window.setup_view.continue_button.get_sensitive, "checked ROM folder")
        window.setup_view.continue_button.emit("clicked")
        grid = window.library_grid
        self.wait_for(lambda: window.view == self.View.GAMES and screen.cancel is None
                      and grid.rows and grid.rows[0].get("cover"), "initial on-demand cover")
        config = read_config(window.config_file)
        assert config["rom_folder"] == str(root)
        assert config["download_all_covers"] is False
        assert config["screenshot_cache_bytes"] == client.screenshot_limit == 0
        assert config["button_prompts"] == "playstation"
        assert config["history_retention_days"] == 12
        assert config["verify_downloads"] is True
        assert client.platform_icon("snes", "snes")
        assert not cover_path(artwork_root(), 80).exists()
        first = grid.rows[0]["cover"].save_to_png_bytes()
        restart = RommClient(url, "saved")
        restart.api = Mock(side_effect=OSError("unreachable"))
        restart.read_artwork = Mock()
        with patch.object(startup, "RommClient", return_value=restart):
            startup.restore_session(window)
            self.wait_for(lambda: window.client is restart and screen.unavailable
                          and grid.rows and grid.rows[0].get("cover"), "offline cached cover")
        assert first.equal(grid.rows[0]["cover"].save_to_png_bytes())
        restart.api.reset_mock()
        restart.screenshot = Mock()
        window.open_row(0)
        detail = window.detail_view
        self.wait_for(lambda: window.view == self.View.DETAIL and detail.artwork.get_visible()
                      and detail.screenshots.textures, "offline detail and cached cover")
        assert detail.description.get_text() == "Cached game"
        assert detail.fields["Developer"].get_text() == "Team"
        assert detail.screenshots.textures == {0: None}
        assert not detail.download_button.get_sensitive()
        assert not detail.files.get_visible()
        restart.api.assert_not_called()
        restart.screenshot.assert_not_called()
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES and not window.tasks.replacing, "offline games")
        last = len(grid.rows) - 1
        assert not cover_path(artwork_root(), items[-1]["id"]).exists()
        grid.select_and_scroll(last)
        self.wait_for(lambda: grid.rows[last].get("id") == items[-1]["id"]
                      and last in grid.artwork.tasks, "uncached offline row")
        restart.read_artwork.assert_not_called()
        restart.api = client.api
        restart.games = client.games
        restart.read_artwork = client.read_artwork
        restart.read_artwork.reset_mock()
        window.platform_settings.show()
        panel = window.settings_view
        self.wait_for(panel.download_all_covers.get_sensitive, "restored preference")
        assert not panel.download_all_covers.get_active()
        screen.toggle_refresh()
        self.wait_for(lambda: screen.cancel is None, "manual refresh without covers")
        assert [call.args[0] for call in restart.read_artwork.call_args_list] == ["/assets/platforms/snes.svg"]
        restart.api.reset_mock()
        restart.games.reset_mock()
        restart.read_artwork.reset_mock()
        artwork = artwork_root()
        cached = {row["path_cover_small"] for row in items if cover_path(artwork, row["id"]).exists()}
        started = Event()

        def wait_for_cancel(path, cancel, headers):
            started.set()
            assert cancel.wait(5)
            return b"canceled", None, None

        with patch.object(restart, "read_artwork", side_effect=wait_for_cancel):
            panel.refresh_covers.activate()
            self.wait_for(started.is_set, "cover refresh started")
            assert not panel.refresh_cache.get_sensitive()
            panel.refresh_covers.activate()
            self.wait_for(lambda: screen.cancel is None, "cover refresh canceled")
            assert "canceled" in panel.cache_status.get_title()
            assert cover_path(artwork, 1).read_bytes() == image
        panel.refresh_covers.activate()
        self.wait_for(lambda: screen.cancel is None, "refresh only cached covers")
        assert cached and {call.args[0] for call in restart.read_artwork.call_args_list} == cached
        restart.api.assert_not_called()
        restart.games.assert_not_called()
        panel.download_all_covers.set_active(True)
        self.wait_for(lambda: read_config(window.config_file)["download_all_covers"], "saved bulk preference")
        assert not cover_path(artwork_root(), 80).exists()
        screen.toggle_refresh()
        self.wait_for(lambda: screen.cancel is None, "bulk refresh")
        assert all(cover_path(artwork_root(), row["id"]).exists() for row in items)
        panel.dialog.close()
        self.wait_for(lambda: window.view == self.View.GAMES and not grid.fetch_covers
                      and not window.tasks.replacing and not any(window.tasks.pending(key) for key in
                          ("cache-info", "game-badges", "platform-counts", "library-problems")),
                      "refreshed library in bulk mode")

    def test_warm_start_browses_before_network_and_recovery_and_keeps_position(self):
        from rommfolio.romm.catalogue import sync_catalogue
        from rommfolio.ui import startup

        window = self.window
        root = window.config_file.parent
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(root)))
        configure_window_library(window, root)
        url = "https://romm.example"
        client = RommClient(url, "saved")
        save_connection(window.config_file, url, "saved")
        save_platform_preferences(window.config_file, {1}, set())
        platforms = [dict(id=i, name=f"Console {i:02}", rom_count=1) for i in range(1, 51)]
        client.api = lambda path: {"platforms": platforms}[path]

        def listing(*args, **kwargs):
            ids = sorted(platform["id"] for platform in platforms)
            items = [dict(id=i, platform_id=i, fs_name=f"{i}.rom") for i in ids]
            return {"items": items, "total": len(items), "rom_id_index": ids}

        client.games = Mock(side_effect=listing)
        sync_catalogue(client)

        restart = RommClient(url, "saved")
        network, recovery = Event(), Event()
        self.addCleanup(network.set)
        self.addCleanup(recovery.set)
        platforms.insert(0, dict(id=55, name="Console 00", rom_count=2))

        def api(path):
            network.wait(5)
            return client.api(path)

        restart.api = Mock(side_effect=api)
        restart.games = client.games
        self.enterContext(patch.object(startup, "RommClient", return_value=restart))

        def recover(*_, config_file):
            recovery.wait(5)
            return "Download still pending. Use Preferences → Retry Local Recovery."

        self.enterContext(patch.object(startup, "refresh", side_effect=recover))
        self.enterContext(patch.object(window.inventory, "platform_download_counts",
                                       side_effect=lambda: {55: int(recovery.is_set())}))
        startup.restore_session(window)
        grid = window.library_grid
        self.wait_for(lambda: window.view == self.View.GAMES and restart.api.called, "warm view")
        self.assertTrue(window.tasks.pending("startup-recovery"))
        self.wait_for(lambda: grid.batch_info.total == 50, "cached games")
        nav = window.navigation
        assert len(nav.platform_items) == 50
        adjustment = nav.scroll.get_vadjustment()
        self.wait_for(lambda: adjustment.get_upper() > 1300, "laid out platforms")
        adjustment.set_value(450)
        network.set()
        self.wait_for(lambda: not window.tasks.pending("startup-sync"), "warm publication")
        self.assertFalse(restart.games.call_args.kwargs["with_provider_metadata"])
        self.wait_for(lambda: len(nav.platform_items) == 51 and grid.batch_info.total == 51, "published games")
        recovery.set()
        self.wait_for(lambda: not window.tasks.pending("startup-recovery")
                      and not window.tasks.pending("platform-counts") and not window.tasks.pending("library-problems"),
                      "updated counts")
        self.assertIn("Retry Local Recovery", window.status_bar.get_message())
        self.assertEqual(window.platforms_view.counts[55], 1)
        self.assertIs(nav.pinned.get_selected_row(), nav.rows[self.View.GAMES])
        self.assertAlmostEqual(adjustment.get_value(), 450, delta=1)

    def test_first_sync_shows_progress_and_can_be_canceled_before_publication(self):
        from rommfolio.library.results import DownloadCancelled
        from rommfolio.ui.gtk import Adw

        window = self.window
        screen = window.connection_view
        configure_window_library(window, window.config_file.parent)
        save_platform_preferences(window.config_file, set(), set())
        client = RommClient("https://romm.example", "token")

        def sync(client, *, progress, cancel, **kwargs):
            progress(1234, 2468)
            cancel.wait(5)
            raise DownloadCancelled()

        with patch("rommfolio.ui.connection.sync_catalogue", side_effect=sync):
            screen.begin(client, [])
            page = screen.sync_panel
            self.wait_for(lambda: page.get_mapped() and page.get_title() == "Syncing Games: 1,234 of 2,468…",
                          "first sync progress")
            self.assertTrue(screen.sync_progress.get_mapped())
            self.assertEqual(screen.sync_progress.get_fraction(), 0.5)
            self.assertFalse(screen.browse.get_visible())
            self.assertEqual(window.get_focus(), screen.stop_button)
            window.input.activate()
            self.assertTrue(screen.cancel.is_set())
            self.assertEqual(page.get_title(), "Canceling Refresh…")
            self.assertIsInstance(page.get_paintable(), Adw.SpinnerPaintable)
            self.wait_for(lambda: window.view == self.View.GAMES and screen.cancel is None,
                          "browsing after cancellation")
            self.assertIn("canceled", screen.sync_status)
