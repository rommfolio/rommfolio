import unittest
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from rommfolio.ui.platforms import Platforms
from rommfolio.ui.tasks import BackgroundTasks

from ._fakes import MockWindowFixture


class PlatformsTests(MockWindowFixture, unittest.TestCase):
    def test_publication_keeps_open_game_platform_until_switch_by_id(self):
        window = self.window()
        window.view = self.module.View.GAMES
        window.platforms = [{"id": 5, "title": "SNES"}]
        window.games_view.listing.platform_pos = 0
        window.games_view.load = Mock()
        window.show_rows = Mock()
        updated = [{"id": 2, "title": "NES"}, *window.platforms]
        window.platforms_view.publish(updated)
        self.assertEqual(window.games_view.listing.platform_id, 5)
        window.navigation.set_platforms.assert_called_with(updated)
        window.navigation.open_destination(2)
        self.assertEqual(window.games_view.listing.platform_id, 2)


def test_platform_count_refresh_ignores_older_counts_for_the_same_rows():
    callbacks = Queue()
    window = SimpleNamespace(
        tasks=BackgroundTasks(callbacks.put), inventory=Mock(), client=object(),
        platforms=[{"id": 1, "title": "SNES"}], hidden_platforms=set(), navigation=Mock(),
    )
    screen = Platforms(window)
    window.inventory.platform_download_counts.side_effect = [{1: 1}, {1: 2}]
    screen.refresh_counts()
    complete_old = callbacks.get(timeout=5)
    screen.refresh_counts()
    callbacks.get(timeout=5)()
    complete_old()

    assert screen.counts[1] == 2
