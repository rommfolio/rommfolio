import hashlib
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _catalogue_fixtures import seed_catalogue
from _inventory_fixtures import configure_window_library, history_entries, preflight

from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.romm.browsing import GameBrowser

from ._fixtures import GtkWindowFixture


class GtkInstalledGamesTests(GtkWindowFixture, unittest.TestCase):
    def test_empty_installed_games_rescans_and_reloads(self):
        from rommfolio.library.operations import ScanSummary

        window = self.window
        configure_window_library(window, window.settings_file.parent)
        window.folder_settings.selection = window.inventory.selection()
        window.client = SimpleNamespace(server="romm.example", token="test")
        window.platforms = [{"id": 1, "title": "NES"}]
        seed_catalogue(window.client, [{"id": 1, "name": "Alpha", "platform_id": 1}])
        window.games_view.reset()
        window.games_view.open_platform(None, installed_scope=True)
        grid = window.library_grid
        self.wait_for(grid.empty.get_mapped, "empty installed games")

        def scan(*args, selection, **kwargs):
            self.assertEqual(selection, window.inventory.selection())
            with window.inventory.transaction() as db:
                db.execute("INSERT INTO installs VALUES(1, 1, 'installed', 'Alpha', 1, NULL)")
            return ScanSummary(verified=1)

        with patch("rommfolio.ui.folders.rescan_library", side_effect=scan):
            grid.empty_buttons[0].emit("clicked")
            self.focus_confirmation()
            window.input.activate()
            self.wait_for(lambda: len(grid.rows) == 1, "imported game")
        self.assertEqual(grid.rows[0]["id"], 1)
        self.assertFalse(grid.empty.get_visible())

    def test_platform_controls_follow_destination_and_layout(self):
        from rommfolio.ui.gtk import Gtk

        window = self.window
        screen, grid = window.games_view, window.library_grid
        configure_window_library(window, Path("/active"))
        window.platforms = [{"id": 1, "title": "SNES"}, {"id": 2, "title": "NES"}]
        window.client = SimpleNamespace(server="romm.example", token="test")
        seed_catalogue(window.client, [dict(id=1, name="Alpha"), dict(id=2, name="Beta", platform_id=2),
                                       dict(id=3, name="Gamma")], platform_names={1: "SNES", 2: "NES"})
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs VALUES(?, ?, 'installed', 'Game', ?, NULL)",
                           [(1, 1, 1), (2, 2, 2)])
        screen.reset()
        screen.open_platform(None)
        self.wait_for(lambda: len(grid.rows) == 3, "all games")
        option = screen.sort_controls.mode_menu.options["platform_name"]
        option.emit("clicked")
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2, 1, 3], "grid platform order")
        panel = screen.filters
        dropdown = panel.dropdowns["platform_id"]
        panel.button.set_active(True)
        self.wait_for(lambda: panel.values["platform_id"] == [None, 2, 1], "platform choices")
        dropdown.set_selected(2)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [1, 3], "SNES only")
        panel.close()
        screen.sort_controls.layout.widget.set_active(1)
        self.wait_for(lambda: grid.table and 0 in grid.table.names, "platform column")
        table = grid.table
        assert table.text_cells["platform_name"][0].get_child().get_text() == "SNES"
        screen.open_platform(None, installed_scope=True)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [1], "installed SNES only")
        panel.reset_button.emit("clicked")
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2, 1], "installed order")
        table.widget.sort_by_column(table.columns["platform_name"], Gtk.SortType.DESCENDING)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [1, 2], "descending platform order")
        panel.button.set_active(True)
        self.wait_for(lambda: dropdown.get_sensitive(), "installed platform choices")
        dropdown.set_selected(1)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2], "installed NES only")
        screen.open_platform(0)
        self.wait_for(lambda: screen.browser.query and screen.browser.query.platform_id == 1, "single platform")
        assert not option.get_visible() and not dropdown.get_visible()
        assert not table.columns["platform_name"].get_visible()
        assert screen.browser.query.sort == "name"
        assert not screen.browser.query.filters and len(grid.rows) == 2
        screen.open_platform(None)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2], "remembered NES filter")
        assert not panel.installation.value

    def test_all_games_combines_catalog_filters_with_local_installs(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        configure_window_library(window, Path("/active"))
        window.platforms = [{"id": 1, "title": "NES"}, {"id": 2, "title": "SNES"}]
        window.hidden_platforms = {2}
        games = [
            {"id": 1, "name": "Alpha", "platform_id": 1},
            {"id": 2, "name": "Beta", "platform_id": 2},
            {"id": 3, "name": "Gamma", "platform_id": 2},
        ]

        window.client = SimpleNamespace(server="romm.example", token="test")
        seed_catalogue(window.client, [dict(game, metadatum={"genres": ["Adventure"]}) for game in games])
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs VALUES(?, ?, 'installed', 'Game', ?, NULL)",
                           [(1, 1, 1), (2, 2, 2)])
        screen.reset()
        window.navigation.resume_games()
        self.wait_for(lambda: len(grid.rows) == 3, "cross-platform game page")
        self.assertEqual(window.navigation.title.get_title(), "All Games")
        self.assertEqual([row["platform_name"] for row in grid.rows], ["NES", "SNES", "SNES"])

        screen.sort_controls.order.widget.set_active(1)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [3, 2, 1], "descending catalog sort")
        screen.filters.button.set_active(True)
        self.wait_for(lambda: screen.filters.values["genres"] == [None, "Adventure"], "catalog filter choices")
        screen.filters.dropdowns["genres"].set_selected(1)
        self.wait_for(lambda: screen.filters.button.get_tooltip_text() == "Filters: 1 active (F9)", "genre filter")
        screen.filters.installation.widget.set_active(1)
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [2, 1], "installed games in the active library")
        self.assertEqual(screen.filters.button.get_tooltip_text(), "Filters: 2 active (F9)")
        screen.filters.close()

        window.navigation.back()
        self.assertIs(window.view, self.View.GAMES)
        self.assertIs(window.get_focus(), window.navigation.rows[self.View.GAMES])
        window.navigation.rows[1].activate()
        self.wait_for(lambda: screen.browser.query is not None and screen.browser.query.platform_id == 1,
                      "filtered platform")
        self.assertEqual(screen.filters.button.get_tooltip_text(), "Filters: 2 active (F9)")
        screen.filters.button.set_active(True)
        screen.filters.hours["hltb_main_story_min"].set_text("3")
        window.navigation.open_destination(self.View.GAMES)
        self.wait_for(lambda: screen.browser.query and grid.empty.get_mapped(), "filtered All Games")
        assert not screen.filters_open()
        assert screen.filters.installation.value and screen.filters.selections() == {"genres": "Adventure"}
        window.navigation.open_destination(1)
        self.wait_for(lambda: screen.browser.query is not None, "restored platform")
        assert screen.browser.query.filters == {"hltb_main_story_min": 10800, "genres": "Adventure",
                                                "installed_only": "yes"}
        assert grid.empty.get_title() == "No games match these filters"
        grid.empty_buttons[0].emit("clicked")
        self.wait_for(lambda: len(grid.rows) == 1, "reset platform filters")
        window.navigation.open_destination(self.View.GAMES)
        self.wait_for(lambda: len(grid.rows) == 3, "reset shared filters")

    def test_platform_destinations_follow_reported_installations_and_catalogue(self):
        window = self.window
        configure_window_library(window, Path("/active"))
        window.client = SimpleNamespace(server="romm.example")
        seed_catalogue(window.client, [], platform=2)
        window.platforms = [dict(id=1, title="Hidden", count=5),
                            dict(id=2, title="Empty", count=8, catalogue_count=0),
                            dict(id=3, title="Missing", count=0)]
        window.hidden_platforms = {1}
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs VALUES (?, ?, ?, 'Game', ?, NULL)",
                           [(1, 21, "installed", 2), (2, 22, "installed", 4), (3, 23, "missing", 3)])
        screen = window.games_view
        screen.reset()
        grid = window.library_grid
        window.navigation.resume_games()
        self.wait_for(lambda: 2 in window.navigation.rows, "local-only platform")
        assert list(window.navigation.rows)[3:] == [2]
        row = window.navigation.rows[2]
        assert "server catalogue" in row.count.get_prev_sibling().get_tooltip_text()
        row.activate()
        self.wait_for(lambda: len(grid.rows) == 1, "installed platform games")
        assert grid.rows[0]["id"] == 21
        assert screen.listing.scope_title == "Empty"
        assert screen.browser.query.installed_scope
        installation = screen.filters.installation
        assert installation.value and not installation.widget.get_sensitive()
        assert installation.widget.get_tooltip_text()
        screen.search_entry.set_text("not found")
        self.wait_for(lambda: screen.browser.search == "not found", "restricted search")
        screen.apply_filters({"statuses": "finished"})
        self.wait_for(lambda: screen.browser.query.filters.get("statuses"), "restricted filter")
        screen.filters.reset_button.emit("clicked")
        self.wait_for(lambda: not screen.browser.query.filters, "reset restricted platform")
        assert screen.browser.search == "not found"
        screen.clear_search()
        self.wait_for(lambda: len(grid.rows) == 1, "clear restricted search")
        assert screen.browser.query.platform_id == 2
        assert not screen.browser.query.filters and not screen.browser.search
        assert installation.value and not installation.widget.get_sensitive()
        window.navigation.back()
        with window.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='missing' WHERE id=1")
        window.folder_settings.refresh_inventory()
        self.wait_for(lambda: 2 not in window.navigation.rows, "removed local-only platform")
        self.wait_for(lambda: screen.browser.query and screen.browser.query.platform_id is None
                      and screen.browser.query.installed_scope, "fallback to Installed")
        assert window.navigation.pinned.get_selected_row() == window.navigation.rows["installed-games"]
        window.navigation.rows[self.View.GAMES].activate()
        self.wait_for(lambda: screen.browser.query is not None, "All Games")
        assert installation.widget.get_sensitive() and not installation.value
        assert not installation.widget.get_tooltip_text()

    def test_installed_games_locks_the_installed_filter_and_drops_a_removed_game_before_returning(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        server = "romm.example"
        root = window.settings_file.parent / "roms"
        configure_window_library(window, root, {})
        window.rom_root = root
        window.platforms = [
            {"id": 1, "title": "NES", "fs_slug": "nes"},
            {"id": 2, "title": "SNES", "fs_slug": "snes"},
        ]
        window.hidden_platforms = set()
        games = {}
        payload = b"test ROM"
        for ident, slug in enumerate(("nes", "snes", "snes"), 1):
            name = f"Game {ident}.rom"
            game = games[ident] = {
                "id": ident, "name": f"Game {ident}", "platform_id": 1 if ident == 1 else 2,
                "fs_name": name, "fs_path": f"roms/{slug}", "has_simple_single_file": True,
                "files": [{"file_name": name, "file_path": f"roms/{slug}", "file_size_bytes": len(payload),
                           "sha1_hash": hashlib.sha1(payload).hexdigest()}],
            }
            if ident != 3:
                path = root / slug / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                self.assertIs(preflight(window.inventory, game, root, slug).status,
                              InstallationStatus.INSTALLED)

        allow_refresh = Event()
        self.addCleanup(allow_refresh.set)
        reads = self.delay_pages(None, allow_refresh)
        window.client = SimpleNamespace(
            server=server, token="test", api=lambda endpoint: games[int(endpoint.rsplit("/", 1)[1])])
        seed_catalogue(window.client, games.values())
        screen.reset()
        window.navigation.open_games("installed-games")
        self.wait_for(lambda: [row["id"] for row in grid.rows] == [1, 2], "installed games across platforms")
        self.assertEqual(window.navigation.title.get_title(), "Installed Games")
        self.assertNotIn("installed_only", screen.filters.dropdowns)
        installation = screen.filters.installation
        assert installation.widget.get_visible() and installation.value
        assert not installation.widget.get_sensitive()
        assert installation.widget.get_tooltip_text()
        assert installation.widget not in screen.sort_controls.buttons
        self.assertTrue(screen.filters.dropdowns["genres"].get_visible())
        self.assertEqual(screen.filters.button.get_tooltip_text(), "Filters (F9)")

        window.open_row(1)
        self.wait_for(lambda: window.view == self.View.DETAIL, "second installed game")
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES, "restored installed games")
        self.assertEqual(grid.selection.get_selected(), 1)

        window.open_row(0)
        self.wait_for(lambda: window.view == self.View.DETAIL, "installed game details")
        self.assertTrue(window.detail_view.remove_button.get_visible())
        window.detail_view.remove_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "removal confirmation")
        window.removal_view.confirm_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.DETAIL and window.detail_view.current.local is None,
                      "game removed locally")
        self.assertTrue(window.detail_view.download_button.get_sensitive())
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES and reads.call_count >= 2,
                      "locally checked list while catalogue read is pending")
        self.assertEqual([row["id"] for row in grid.rows], [2])
        allow_refresh.set()
        self.wait_for(lambda: screen.browser.query is not None
                      and screen.browser.query.installed_ids == frozenset({2}), "refreshed installed page")
        self.assertEqual([row["id"] for row in grid.rows], [2])

        window.navigation.back()
        self.assertIs(window.get_focus(), window.navigation.rows["installed-games"])

    def test_installed_game_absent_from_snapshot_remains_manageable_from_grid_list_and_history(self):
        from rommfolio.ui.gtk import GLib

        window = self.window
        root = window.settings_file.parent / "roms"
        configure_window_library(window, root)
        rom = root / "nes" / "solo.rom"
        rom.parent.mkdir(parents=True)
        rom.write_bytes(b"ROM")
        platform = {"id": 1, "title": "NES", "fs_slug": "nes"}
        window.platforms = []  # Access to the entire platform was lost.
        window.hidden_platforms = set()
        server = "romm.example"
        window.client = SimpleNamespace(server=server, api=Mock(side_effect=OSError("offline")))
        seed_catalogue(window.client, [], platform=2)
        game = {"id": 8, "name": "Local title", "platform_id": 1, "fs_name": rom.name,
                "fs_path": "roms/nes", "has_simple_single_file": True,
                "files": [{"file_name": rom.name, "file_path": "roms/nes", "file_size_bytes": 3,
                           "sha1_hash": hashlib.sha1(b"ROM").hexdigest()}]}
        preflight(window.inventory, game, root, "nes")
        with window.inventory.transaction() as db:
            db.execute("INSERT INTO installs(rom_id,state,title) VALUES(10,'missing','Game')")
        grid = window.library_grid
        window.games_view.reset()
        window.navigation.open_games("installed-games")
        self.wait_for(lambda: 0 in grid.bound_tiles and grid.bound_tiles[0].notice.get_mapped(), "grid warning")
        self.assertEqual([row["id"] for row in grid.rows], [8])
        self.assertEqual(grid.rows[0]["installation_state"], "installed")
        window.games_view.sort_controls.layout.widget.set_active(1)
        self.wait_for(lambda: 0 in grid.table.names and grid.table.names[0].notice.get_mapped(), "list warning")
        window.open_row(0)
        detail = window.detail_view
        self.wait_for(lambda: detail.notice.get_mapped(), "detail warning")
        self.assertTrue(detail.remove_button.get_sensitive())
        window.client.api.assert_not_called()

        window.platforms = [platform]
        seed_catalogue(window.client, [game])
        detail.refresh_availability()
        self.wait_for(lambda: not detail.notice.get_visible() and window.client.api.called, "returned game")
        self.assertTrue(detail.remove_button.get_sensitive())
        window.navigation.back()
        self.wait_for(lambda: grid.rows and grid.rows[0].get("available") is True, "updated installed row")
        notice = grid.table.names[0].notice
        assert notice is None or not notice.get_visible()

        seed_catalogue(window.client, [])
        window.client.api.reset_mock()
        event = window.inventory.history.start(dict(game, name="History title"), platform, 1000)
        window.inventory.history.finish(event, "downloaded", "")

        window.downloads_view.show()
        self.wait_for_history()
        window.downloads_view.open_entry(window.downloads_view.selection)
        self.open_game_details_action()
        self.wait_for(lambda: detail.notice.get_mapped(), "history warning")
        self.assertEqual(detail.title.get_text(), "Local title")
        self.assertEqual(detail.fields["Size"].get_text(), GLib.format_size(3))
        self.assertIn("nes/solo.rom", detail.file_list.get_text())
        self.assertTrue(detail.downloaded.get_visible())
        detail.remove_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "local removal preview")
        window.removal_view.confirm_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.DETAIL and detail.current.local is None, "removed")
        self.assertFalse(rom.exists())
        self.assertFalse(detail.download_button.get_sensitive())
        window.client.api.assert_not_called()
        window.navigation.back()

    def test_recovery_during_initial_installed_page_includes_local_only_game_without_history(self):
        window = self.window
        window.platforms = []
        configure_window_library(window, Path("/active"))
        window.client = SimpleNamespace(server="romm.example")
        seed_catalogue(window.client, [])
        screen = window.games_view
        screen.reset()
        release = Event()
        self.addCleanup(release.set)
        reads = self.delay_pages(release)
        screen.open_platform(None, installed_scope=True)
        self.wait_for(lambda: reads.called, "initial inventory snapshot")
        with window.inventory.transaction() as db:
            db.execute("INSERT INTO installs VALUES(1, 42, 'installed', 'Local game', 1, NULL)")
        screen.listing.refresh_badges()
        self.wait_for(lambda: not window.tasks.pending("game-badges"), "recovery during initial read")
        release.set()
        grid = window.library_grid
        self.wait_for(lambda: len(grid.rows) == 1, "recovered installation")
        self.assertEqual((grid.rows[0]["title"], grid.rows[0]["available"]), ("Local game", False))
        self.assertEqual(history_entries(window.inventory), [])

    def test_installed_filter_preserves_selection_focus_and_scroll_across_refreshes(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        screen = window.games_view
        grid = window.library_grid
        configure_window_library(window, Path("/active"))
        window.platforms = [{"id": 1, "title": "NES"}]
        window.client = SimpleNamespace(server="romm.example")
        games = [dict(id=i, name=f"Game {i:03}") for i in range(1, 81)]
        seed_catalogue(window.client, games)
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(rom_id,state,title) VALUES(?, 'installed', ?)",
                           [(i, f"Game {i}") for i in range(1, 82)])
        screen.reset()
        screen.sort_controls.layout.set_value(True)
        screen.listing.shared_filters = {"installed_only": "yes"}
        screen.listing.platform_pos = None
        screen.sync_installation()
        screen.load(limit=80)
        adjustment = grid.scroll.get_vadjustment()
        self.wait_for(lambda: len(grid.rows) == 80 and adjustment.get_upper() > 1400,
                      "laid out installed-only catalogue")
        # Let ColumnView finish its initial scroll-to-selection before simulating user scrolling.
        settled = Event()
        grid.after_layout(lambda: grid.after_layout(settled.set))
        self.wait_for(settled.is_set, "initial list layout")
        screen.search_entry.grab_focus()
        grid.selection.set_selected(5)
        adjustment.set_value(450)

        def check_position():
            self.wait_for(lambda: abs(adjustment.get_value() - 450) < 2, "restored scroll")
            self.assertEqual(grid.rows[grid.selection.get_selected()]["id"], 6)
            self.assertIs(window.input.focused_search_control(), screen.search_entry)
            self.assertTrue(screen.filters.installation.value)

        with window.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='modified' WHERE rom_id=1")
        screen.listing.refresh_badges()
        self.wait_for(lambda: grid.batch_info.total == 79, "removed modified game")
        check_position()

        seed_catalogue(window.client, [*games, dict(id=81, name="Added")])
        screen.listing.refresh_badges(published=True)
        self.wait_for(lambda: grid.rows[0].get("id") == 81, "published game")
        check_position()

        window.detail_view.inspect = Mock(return_value=GameDetail(
            {"id": 11, "fs_name": "Game 011.rom"}, "/active",
            InstallationResult(InstallationStatus.INSTALLED, "Installed")))
        window.open_row(10)
        self.wait_for(lambda: window.view == self.View.DETAIL, "installed game details")
        seed_catalogue(window.client, games)
        window.navigation.back()
        self.wait_for(lambda: len(grid.rows) == 79 and screen.pending_scroll is None,
                      "published catalogue on return")
        self.assertEqual(grid.rows[grid.selection.get_selected()]["id"], 11)
        self.assertTrue(window.get_focus().is_ancestor(grid.scroll))
        self.assertAlmostEqual(adjustment.get_value(), 450, delta=2)
        self.assertTrue(screen.filters.installation.value)

    def test_publication_during_filter_read_refreshes_the_accepted_query(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        window.platforms = [{"id": 1, "title": "NES"}]
        window.client = SimpleNamespace(server="romm.example")
        games = [dict(id=1, name="One", metadatum={"genres": ["Sport"]}), dict(id=2, name="Two")]
        seed_catalogue(window.client, games)
        screen.reset()
        screen.open_platform(None)
        self.wait_for(lambda: len(grid.rows) == 2, "unfiltered games")

        reading, release = Event(), Event()
        self.addCleanup(release.set)
        page = GameBrowser._page

        def delayed(browser, *args):
            reading.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release the old snapshot")
            return page(browser, *args)

        with patch.object(GameBrowser, "_page", delayed):
            screen.apply_filters({"genres": "Sport"})
            self.wait_for(reading.is_set, "filtered catalogue snapshot")
            seed_catalogue(window.client, [dict(games[0], name="Published"), games[1],
                                           dict(games[0], id=3, name="Three")])
            screen.search_entry.grab_focus()
            screen.listing.refresh_badges(published=True)
            release.set()
            self.wait_for(lambda: [row["title"] for row in grid.rows] == ["Published", "Three"],
                          "published filtered page")
        self.assertEqual(screen.listing.applied_filters, {"genres": "Sport"})
        self.assertIs(window.input.focused_search_control(), screen.search_entry)

    def test_installed_filter_uses_the_selected_library_and_can_be_reset(self):
        window = self.window
        screen = window.games_view
        grid = window.library_grid
        configure_window_library(window, Path("/active"))
        window.platforms = [{"id": 1, "title": "NES", "count": 4}]
        entries = [{"id": i, "name": f"Game {i:03d}"} for i in range(1, 5)]
        window.client = SimpleNamespace(server="romm.example")
        seed_catalogue(window.client, entries)
        with window.inventory.transaction() as db:
            db.executemany("INSERT INTO installs VALUES(?, ?, ?, 'Game', 1, NULL)",
                           [(1, 1, "installed"), (3, 3, "missing")])
        screen.reset()
        screen.load()
        self.wait_for(lambda: len(grid.rows) == 4, "unfiltered games")

        installation = screen.filters.installation
        self.wait_for(lambda: screen.filters.split.get_width() > 0, "games layout")
        screen.filters.button.set_active(True)
        self.wait_for(lambda: installation.widget.get_width() > 0, "installed toggle layout")
        assert installation.widget.get_sensitive()
        from rommfolio.ui.gtk import Gdk

        with patch.object(screen, "load") as load:
            installation.set_value(True)
            installation.set_value(False)
            installation.widget.grab_focus()
            window.input.key_pressed(None, Gdk.KEY_Right, 0, Gdk.ModifierType(0))
            self.assertFalse(installation.value)
            load.assert_not_called()
        assert window.get_focus().is_ancestor(installation.widget)
        model = grid.selection.get_model()
        with patch.object(screen, "load", wraps=screen.load) as load:
            window.input.activate()
            self.wait_for(lambda: [row["id"] for row in grid.rows] == [1], "active folder's installed games")
            load.assert_called_once()
        assert window.get_focus().is_ancestor(installation.widget)
        assert grid.selection.get_model() == model
        self.assertEqual(screen.filters.button.get_tooltip_text(), "Filters: 1 active (F9)")
        self.assertEqual(grid.position_summary.get_text(), "Game 1 of 1 (3 filtered out)")
        self.assertEqual(window.platforms[0]["count"], 4)

        screen.filters.reset_button.emit("clicked")
        self.wait_for(lambda: len(grid.rows) == 4, "cleared Installed filter")
        assert grid.selection.get_model() == model
        assert [row["id"] for row in grid.rows] == [1, 2, 3, 4]
        self.assertFalse(installation.value)
