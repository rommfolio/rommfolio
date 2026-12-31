"""Exercise worker completion ordering without a GTK main loop."""
import unittest
from concurrent.futures import Future
from queue import Queue
from threading import Event, get_ident
from types import MethodType
from unittest.mock import Mock, call

from _catalogue_fixtures import seed_catalogue

from rommfolio.romm.browsing import GameQuery
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import MockWindowFixture


class TaskLoop:
    def __init__(self):
        self.callbacks = Queue()
        self.tasks = BackgroundTasks(self.callbacks.put)

    def next_completion(self):
        return self.callbacks.get(timeout=5)

    def complete(self):
        return self.next_completion()()


class BackgroundTaskTests(unittest.TestCase):
    def test_worker_result_is_applied_on_the_dispatching_thread(self):
        loop = TaskLoop()
        delivered = []
        loop.tasks.run(get_ident, lambda worker: delivered.append((worker, get_ident())))

        complete = loop.next_completion()
        self.assertEqual(delivered, [])
        self.assertFalse(complete())
        [(worker, receiver)] = delivered
        self.assertNotEqual(worker, get_ident())
        self.assertEqual(receiver, get_ident())

    def test_close_releases_worker_and_drops_queued_and_late_callbacks(self):
        loop = TaskLoop()
        launch, finished = Mock(), Mock()
        released = Event()

        def worker():
            done = Future()
            loop.tasks.post(launch, done)
            loop.tasks.wait_for_ui(done)
            loop.tasks.post(finished)
            released.set()

        loop.tasks.run(worker, None)
        queued = loop.next_completion()
        loop.tasks.close()
        queued()
        assert released.wait(5)
        launch.assert_not_called()
        assert loop.callbacks.empty()

    def test_canceling_scoped_results_does_not_drop_transfer_completion(self):
        loop = TaskLoop()
        browsing = Mock()
        transfer = Mock()
        loop.tasks.run(lambda: "games", browsing, key="browse")
        complete_browsing = loop.next_completion()
        loop.tasks.run(lambda: "done", transfer)
        loop.tasks.cancel_pending()

        complete_browsing()
        loop.complete()

        browsing.assert_not_called()
        transfer.assert_called_once_with("done")


class WindowRequestTests(MockWindowFixture, unittest.TestCase):
    def setUp(self):
        self.loop = TaskLoop()
        self.library = self.module.Library
        self.view = self.module.View

    def games_window(self):
        window = self.window()
        window.view = self.view.GAMES
        window.tasks = self.loop.tasks
        window.library_grid.fill_batch = Mock()
        window.show_rows = Mock()
        window.request = MethodType(self.library.request, window)
        return window

    def seed_games(self, window):
        seed_catalogue(window.client, [dict(id=1, name="Alpha"), dict(id=2, name="Zelda")])
        batch = window.games_view.browser.load(GameQuery(1), limit=1)
        window.games_view.listing.heading = ""
        window.library_grid.rows = [{"id": 1, "title": "Alpha"}]
        window.library_grid.batch_info = self.module.BatchInfo(total=batch.total)

    def test_live_search_discards_a_result_when_the_entry_was_edited(self):
        window = self.games_window()
        seed_catalogue(window.client, [dict(id=1, name="AB")])
        window.games_view.search_entry.get_text.return_value = "a"
        window.games_view.search()

        window.games_view.search_entry.get_text.return_value = "ab"
        self.loop.complete()

        window.show_rows.assert_not_called()
        self.assertIsNone(window.games_view.browser.query)
        window.games_view.search()
        self.loop.complete()

        window.show_rows.assert_called_once()
        self.assertEqual(window.games_view.browser.search, "ab")
        window.games_view.controls.set_sensitive.assert_not_called()
        self.assertIs(window.view, self.view.GAMES)

    def test_newer_live_search_ignores_an_older_error_even_if_the_text_matches_again(self):
        window = self.games_window()
        seed_catalogue(window.client, [dict(id=2, name="AB")])
        snapshot, window.client.memory_catalogue = window.client.memory_catalogue, b"invalid"
        window.games_view.search_entry.get_text.return_value = "a"
        window.games_view.search()
        complete_old = self.loop.next_completion()
        window.client.memory_catalogue = snapshot

        window.games_view.search_entry.get_text.return_value = "ab"
        window.games_view.search()
        self.loop.complete()
        window.games_view.search_entry.get_text.return_value = "a"
        complete_old()

        window.show_rows.assert_called_once()
        self.assertEqual(window.games_view.browser.search, "ab")
        window.status_bar.set_message.assert_not_called()

    def test_reset_supersedes_an_in_flight_filter_even_if_the_page_is_unfiltered(self):
        window = self.games_window()
        self.seed_games(window)
        games = window.games_view
        games.apply_filters({"genres": "Missing"})
        stale = self.loop.next_completion()
        games.reset_filters()
        self.loop.complete()
        stale()
        window.show_rows.assert_called_once()
        assert len(window.show_rows.call_args.args[1]) == 2
        assert not games.browser.query.filters

    def test_sync_between_pages_reloads_instead_of_filling_stale_rows(self):
        window = self.games_window()
        self.seed_games(window)
        window.library_grid.selection.get_selected.return_value = 0
        seed_catalogue(window.client, [dict(id=3, name="Earlier"), dict(id=1, name="Updated")])
        window.games_view.listing.load_batch(1)
        self.loop.complete()
        self.loop.complete()
        window.library_grid.fill_batch.assert_not_called()
        self.assertEqual([row["id"] for row in window.show_rows.call_args.args[1]], [3, 1])
        self.assertEqual(window.show_rows.call_args.args[2], 1)

    def test_library_switch_discards_queued_badges_and_filtered_page(self):
        window = self.games_window()
        self.seed_games(window)
        games = window.games_view
        old_rows = window.library_grid.rows
        window.inventory.statuses = Mock(return_value={1: "installed"})
        games.listing.refresh_badges()
        badges = self.loop.next_completion()
        games.apply_filters({"genres": "Adventure"})
        page = self.loop.next_completion()

        window.library_grid.set_rows = Mock()
        window.library_folder_changed("/other")
        page()
        badges()

        window.show_rows.assert_not_called()
        self.assertEqual(games.listing.applied_filters, {})
        self.assertNotIn("installation_state", old_rows[0])

    def test_leaving_games_discards_a_pending_batch(self):
        window = self.games_window()
        self.seed_games(window)
        window.games_view.listing.load_batch(1)
        complete_batch = self.loop.next_completion()

        def show_settings():
            window.view = self.view.SETTINGS

        window.platform_settings.show = show_settings
        window.navigation.open_preferences()
        complete_batch()

        self.assertIs(window.view, self.view.SETTINGS)
        window.library_grid.fill_batch.assert_not_called()
        self.assertFalse(window.tasks.loading_more)

    def test_sort_supersedes_pending_batch_and_blocks_further_reads(self):
        window = self.games_window()
        self.seed_games(window)
        games = window.games_view
        games.listing.load_batch(1)
        self.assertTrue(window.tasks.loading_more)
        complete_batch = self.loop.next_completion()
        games.sort_controls.preferences = ("name", True)
        games.load()
        complete_sort = self.loop.next_completion()
        complete_batch()
        self.assertTrue(window.tasks.replacing)
        games.listing.load_batch(1)
        complete_sort()
        self.assertFalse(window.tasks.replacing)
        window.library_grid.fill_batch.assert_not_called()
        self.assertEqual([row["id"] for row in window.show_rows.call_args.args[1]], [2, 1])

    def test_blocking_failure_restores_controls_and_reports_the_error(self):
        window = self.games_window()
        window.library_grid.queue_artwork_update = Mock()
        window.status_bar.get_message.return_value = "Previous message"
        window.request(Mock(side_effect=ValueError("Unavailable")), window.show_rows)

        self.assertIs(window.view, self.view.LOADING)
        self.loop.complete()

        self.assertIs(window.view, self.view.GAMES)
        window.show_rows.assert_not_called()
        self.assertEqual(window.games_view.controls.set_sensitive.call_args_list, [call(False), call(True)])
        window.status_bar.set_message.assert_called_with("Unavailable · Previous message")
        window.library_grid.queue_artwork_update.assert_called_once_with()
