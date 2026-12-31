import unittest
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from _catalogue_fixtures import seed_catalogue

from rommfolio.romm.browsing import GROUPED_TITLE, GameQuery
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import MockWindowFixture, run_inline


class GamesTests(MockWindowFixture, unittest.TestCase):
    def games_window(self):
        window = self.window()
        window.view = self.module.View.GAMES
        window.games_view.listing.set_scope(0, installed_scope=False)
        window.show_rows = Mock()
        window.request = run_inline
        return window

    def test_sorting_games_reloads_from_the_start_and_rolls_back_on_error(self):
        window = self.games_window()
        window.platforms = [{"id": 1, "title": "NES"}]
        window.games_view.sort_controls.preferences = ("hltb_main_story", True)
        window.games_view.sort_controls.set_preferences = Mock()
        window.games_view.browser.query = GameQuery(1, sort=GROUPED_TITLE)
        seed_catalogue(window.client, [dict(id=10, fs_name="Game")])
        snapshot, window.client.memory_catalogue = window.client.memory_catalogue, b"invalid"

        def request(fetch, apply, *, on_error, blocking, accepts):
            self.assertFalse(blocking)
            self.assertTrue(accepts())
            try:
                result = fetch()
            except ValueError as error:
                on_error(str(error))
            else:
                apply(result)

        window.request = request
        control = window.games_view.sort_controls.menu_button
        window.games_view.sort_changed(control)
        self.assertEqual(window.games_view.browser.query, GameQuery(1, sort=GROUPED_TITLE))
        window.show_rows.assert_not_called()
        window.games_view.sort_controls.set_preferences.assert_called_once_with(GROUPED_TITLE, False)
        window.library_grid.heading.set_text.assert_called_once_with("No complete server catalogue is available.")
        window.status_bar.set_message.assert_not_called()

        window.client.memory_catalogue = snapshot
        window.games_view.sort_changed(control)
        self.assertEqual(window.games_view.browser.preferences, ("hltb_main_story", True))
        self.assertEqual(window.show_rows.call_args.args[2], 0)
        self.assertNotIn("section", window.show_rows.call_args.args[1][0])
        control.grab_focus.assert_called_once_with()

    def test_applying_filters_keeps_sort_and_unfiltered_platform_count(self):
        window = self.games_window()
        window.platforms[0]["count"] = 99
        window.games_view.sort_controls.preferences = ("average_rating", True)
        seed_catalogue(window.client, [dict(id=10, name="Game", metadatum={"genres": ["Strategy"]},
                                            hltb_metadata={"main_story": 3600})])
        filters = {"genres": "Strategy", "hltb_main_story_max": 14400}

        window.games_view.apply_filters(filters)

        self.assertEqual(window.games_view.browser.preferences, ("average_rating", True))
        self.assertEqual(window.show_rows.call_args.args[1][0]["id"], 10)
        self.assertEqual(window.platforms[0]["count"], 99)
        self.assertEqual(window.games_view.listing.shared_filters, filters)
        self.assertEqual(window.show_rows.call_args.args[2], 0)
        window.games_view.filters.button.grab_focus.assert_not_called()

        seed_catalogue(window.client, [])
        window.games_view.load()
        self.assertEqual(window.show_rows.call_args.args[0], "No games match these filters")
        self.assertEqual(window.games_view.browser.query.filters, filters)

    def test_platform_search_updates_batch_info_and_keeps_focus(self):
        window = self.games_window()
        window.platforms[0]["count"] = 100
        window.games_view.listing.shared_filters = {"genres": "Strategy"}
        window.games_view.sort_controls.preferences = ("average_rating", True)
        seed_catalogue(window.client, [dict(id=i, name="Zelda", metadatum={"genres": ["Strategy"]})
                                       for i in range(80)])
        window.games_view.search_entry.get_text.return_value = " Zelda | Link "
        window.games_view.search()
        self.assertEqual(window.games_view.browser.query, GameQuery(
            1, sort="average_rating", descending=True, search="Zelda | Link", filters={"genres": "Strategy"}))
        self.assertEqual(window.show_rows.call_args.args[2], 0)
        self.assertEqual(window.show_rows.call_args.kwargs["batch_info"], self.module.BatchInfo(total=80))
        self.assertTrue(window.show_rows.call_args.kwargs["preserve_focus"])
        self.assertEqual(window.platforms[0]["count"], 100)

    def test_reset_filters_clears_shared_filters_and_keeps_sort(self):
        window = self.games_window()
        window.games_view.browser.query = GameQuery(1, search="Zelda")
        window.games_view.listing.shared_filters = {"genres": "Action", "platform_id": 2}
        window.games_view.sort_controls.preferences = ("average_rating", True)
        seed_catalogue(window.client, [])

        window.games_view.search_entry.get_text.return_value = "Zelda"
        window.games_view.reset_filters()

        window.games_view.search_entry.set_text.assert_not_called()
        self.assertEqual(window.games_view.browser.preferences, ("average_rating", True))
        self.assertEqual(window.games_view.browser.search, "Zelda")
        self.assertEqual(window.games_view.listing.shared_filters, {})
        window.games_view.filters.button.grab_focus.assert_called_once_with()

    def test_game_grid_selects_small_cover_not_large_or_original(self):
        window = self.games_window()
        window.platforms = [{"id": 99, "title": "SNES"}]
        seed_catalogue(window.client, [{
            "id": 1, "name": "Game", "fs_name": "game.rom",
            "path_cover_small": "/assets/small.png",
            "path_cover_large": "/assets/large.png", "url_cover": "https://provider/original.png"}], platform=99)
        window.inventory.statuses = Mock(return_value={1: "installed"})
        window.games_view.load()
        rows = window.show_rows.call_args.args[1]
        self.assertEqual([row["title"] for row in rows], ["Game"])
        self.assertEqual(rows[0]["path"], "/assets/small.png")
        self.assertEqual(rows[0]["installation_state"], "installed")
        window.inventory.statuses.assert_called_once_with([1])

    def test_filter_choices_reused_until_visibility_or_catalogue_changes(self):
        from rommfolio.romm.catalogue import hide_platforms

        window = self.games_window()
        window.tasks = SimpleNamespace(run=Mock(side_effect=run_inline))
        screen = window.games_view
        screen.filters.set_choices = Mock()
        seed_catalogue(window.client, [dict(id=1, metadatum={"genres": ["Strategy"]})])
        screen.load_filter_choices()
        screen.load_filter_choices()
        self.assertEqual(window.tasks.run.call_count, 1)
        self.assertEqual(screen.filters.set_choices.call_args.args[0]["genres"], ["Strategy"])
        hide_platforms(window.client, {1})
        screen.load_filter_choices()
        self.assertEqual(screen.filters.set_choices.call_args.args[0]["genres"], [])
        seed_catalogue(window.client, [dict(id=2, metadatum={"genres": ["Adventure"]})])
        screen.load_filter_choices()
        self.assertEqual(screen.filters.set_choices.call_args.args[0]["genres"], ["Adventure"])

    def test_filter_choices_discard_results_after_leaving_the_popup(self):
        window = self.games_window()
        callbacks = Queue()
        window.tasks = BackgroundTasks(callbacks.put)
        panel = window.games_view.filters
        panel.menu.get_mapped.return_value = True
        panel.reset, panel.set_choices = Mock(), Mock()
        seed_catalogue(window.client, [dict(id=1, metadatum={"genres": ["Strategy"]})])
        window.games_view.load_filter_choices()
        panel.menu.get_mapped.return_value = False
        callbacks.get(timeout=5)()
        panel.set_choices.assert_not_called()
