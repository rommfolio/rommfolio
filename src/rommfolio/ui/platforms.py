"""Platform destinations in the library sidebar."""
import sqlite3

from ..config import platform_sort_preferences, save_platform_sort
from ..romm.platform_order import order_platforms
from .views import View

ALL_GAMES_TITLE = "All Games"
INSTALLED_GAMES = "installed-games"
INSTALLED_GAMES_TITLE = "Installed Games"


def installed_only_platform(platform, hidden):
    return platform["id"] in hidden or platform.get("catalogue_count", platform.get("count")) == 0


class Platforms:
    def __init__(self, window):
        self.window = window
        self.order = ("flat", False)
        self.counts = {}
        self.pending_platforms = None

    def restore_preferences(self, config):
        self.order = platform_sort_preferences(config)
        self.window.navigation.set_platform_order(*self.order)

    def sort(self, group, descending):
        order = group, descending
        if order == self.order:
            return
        window = self.window
        self.order = order
        window.navigation.set_platform_order(*order)
        self.refresh()
        window.platform_settings.save_preference(
            lambda: save_platform_sort(window.config_file, *order), "platform order")

    def publish(self, platforms):
        window = self.window
        # Active and paused game pages still index the original platform list.
        self.pending_platforms = platforms
        self.refresh()
        if window.view == View.SETTINGS:
            window.platform_settings.update_platforms()
        elif window.view == View.GAMES:
            window.library_grid.queue_artwork_update()

    @property
    def latest_platforms(self):
        return self.window.platforms if self.pending_platforms is None else self.pending_platforms

    def refresh(self):
        visible = [p for p in self.latest_platforms if self.counts.get(p["id"])
                   or not installed_only_platform(p, self.window.hidden_platforms)]
        self.window.navigation.set_platforms(order_platforms(visible, *self.order))

    def refresh_counts(self):
        window = self.window
        client = window.client

        def apply(counts):
            if counts is not None and counts != self.counts:
                self.counts = counts
                self.refresh()

        def fetch():
            try:
                return window.inventory.platform_download_counts()
            except (OSError, sqlite3.Error):
                return None

        window.tasks.run(fetch, apply, accepts=lambda: window.client is client,
                         key="platform-counts", library_bound=True)
