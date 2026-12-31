"""Game listing state, background page requests and inventory reconciliation."""
from copy import copy

from ..romm.browsing import GROUPED_TITLE, GameBrowser, GameQuery, GameRefresh
from ..romm.letters import browsing_revision
from .game_list import game_row
from .game_rows import loaded_rows
from .grid import BatchInfo, apply_game_statuses
from .platforms import (
    ALL_GAMES_TITLE,
    INSTALLED_GAMES,
    INSTALLED_GAMES_TITLE,
    installed_only_platform,
)
from .views import View


class GameListing:
    def __init__(self, window):
        self.window = window
        self.reset()

    def reset(self):
        self.reset_browser()
        self.shared_filters = {}
        self.set_scope(None, installed_scope=False)

    def reset_browser(self):
        self.browser = GameBrowser(self.window.client)
        self.badges_pending = False

    def set_scope(self, platform_pos, *, installed_scope, heading=""):
        self.platform_pos = platform_pos
        self.installed_scope = installed_scope
        if platform_pos is not None and self.window.platforms:
            self.installed_scope = installed_only_platform(
                self.window.platforms[platform_pos], self.window.hidden_platforms)
        self.heading = heading

    def invalidate_local_library(self):
        self.badges_pending = False
        self.browser.invalidate_local_library()
        self.installed_scope = False
        self.heading = ""

    @property
    def platform_id(self):
        return None if self.platform_pos is None else self.window.platforms[self.platform_pos]["id"]

    @property
    def filter_scope(self):
        return INSTALLED_GAMES if self.platform_pos is None and self.installed_scope else self.platform_id

    @property
    def inactive_filter_keys(self):
        keys = set()
        if self.platform_pos is not None:
            keys.add("platform_id")
        if self.installed_scope:
            keys.add("installed_only")
        return keys

    @property
    def applied_filters(self):
        filters = self.shared_filters.copy()
        for key in self.inactive_filter_keys:
            filters.pop(key, None)
        return filters

    def store_filters(self, filters):
        # Leave hidden or locked controls unchanged when editing other filters.
        saved = dict(filters)
        for key in self.inactive_filter_keys:
            if key in self.shared_filters:
                saved[key] = self.shared_filters[key]
        self.shared_filters = saved

    @property
    def scope_title(self):
        if self.platform_pos is None and self.installed_scope:
            return INSTALLED_GAMES_TITLE
        return (ALL_GAMES_TITLE if self.platform_pos is None
                else self.window.platforms[self.platform_pos]["title"])

    def query(self, preferences, search, installed_only, filters):
        platform_id = self.platform_id
        mode, descending = preferences
        selected = self.applied_filters if filters is None else dict(filters)
        selected.pop("installed_only", None)
        if not self.installed_scope and installed_only:
            selected["installed_only"] = "yes"
        previous = self.browser.query
        keep_letter = mode == GROUPED_TITLE and previous is not None and selected == previous.filters
        return GameQuery(platform_id, mode, descending, search, selected,
                         self.browser.letter if keep_letter else None, installed_scope=self.installed_scope)

    def page(self, *, filters, snapshot, offset, limit, anchor):
        inventory = self.window.inventory
        query = snapshot or self.window.games_view.current_query(filters=filters)

        def load_query(browser):
            selected = snapshot or query.with_inventory(inventory)
            return browser.load(selected, offset=offset, limit=limit, anchor=anchor)

        return load_query

    def batch_heading(self, batch):
        query = self.browser.query
        platform = self.window.platforms[self.platform_pos] if self.platform_pos is not None else None
        if batch.items:
            return ""
        if query.search and not batch.offset:
            if query.filters:
                return "No games match this search and these filters"
            return "No games match this search"
        if query.filters and not batch.offset:
            return "No games match these filters"
        if self.installed_scope and not batch.offset:
            return "No Installed Games"
        if batch.offset or (platform is not None and platform.get("count")):
            return "RomM returned no visible games"
        return "No Games Visible to This Token"

    def request_batch(self, operation, apply, **request_options):
        window = self.window
        # Workers browse on a snapshot. Only publish an accepted query.
        extending = request_options.get("extend", False)
        browser = self.browser if extending else copy(self.browser)
        inventory = window.inventory

        def fetch():
            batch = operation(browser)
            if batch is None:
                return None
            statuses = browser.query.statuses(inventory, [game["id"] for game in batch.items])
            return batch, statuses

        def loaded(result):
            if result is None:
                return
            if not extending and browser.revision != browsing_revision(window.client):
                # Publication raced the initial snapshot. Retry the accepted query
                # without briefly installing the old count, titles or letter index.
                self.request_batch(operation, apply, **request_options)
                return
            batch, statuses = result
            rows = [game_row(game) for game in batch.items]
            if browser.query.platform_id is None:
                titles = {platform["id"]: platform["title"] for platform in window.platforms_view.latest_platforms}
                for row, game in zip(rows, batch.items, strict=True):
                    ident = game.get("platform_id")
                    row["platform_name"] = (titles.get(ident) or game.get("platform_display_name")
                                            or (f"Platform {ident}" if ident is not None else None))
            apply_game_statuses(rows, statuses)
            if not extending:
                self.browser = browser
                self.heading = self.batch_heading(batch)
                if browser.query.filters != self.applied_filters:
                    self.store_filters(browser.query.filters)
            apply(batch, rows)
            if self.badges_pending and window.view == View.GAMES:
                self.refresh_badges()

        window.request(fetch, loaded, **request_options)

    def replace(self, operation, loaded, on_error, *, live_search):
        window = self.window
        previous = self.browser

        def accepts():
            # An edit can supersede a response before the debounce timer fires.
            return (window.view == View.GAMES and self.browser is previous
                    and (live_search is None or window.games_view.search_text == live_search))

        if window.view == View.GAMES:
            self.request_batch(operation, loaded, blocking=False, accepts=accepts, on_error=on_error)
        else:
            self.request_batch(operation, loaded, on_error=on_error)

    def load_batch(self, offset, on_loaded=None):
        window = self.window
        grid = window.library_grid
        browser, rows = self.browser, grid.rows
        if window.tasks.replacing or window.tasks.loading_more or browser.query is None:
            return
        if on_loaded is None and (window.view != View.GAMES or window.games_view.search_text != browser.search):
            return

        def accepts():
            return self.browser is browser and grid.rows is rows and (
                on_loaded is not None or window.games_view.search_text == browser.search)

        def failed(error):
            if window.view == View.GAMES and browser.revision != browsing_revision(window.client):
                self.refresh()
            else:
                window.status_bar.set_message(error)

        def loaded(batch, games):
            if browser.revision != browsing_revision(window.client):
                failed("The catalogue changed. Reload the game list.")
                return
            grid.fill_batch(batch.offset, games, detail=on_loaded is not None)
            if on_loaded is not None:
                on_loaded()

        self.request_batch(lambda reader: reader.read_at(offset), loaded,
                           extend=True, accepts=accepts, on_error=failed)

    def refresh(self, *, focus_control=None):
        self.window.games_view.load(focus_control=focus_control, restore_position=True)

    def refresh_badges(self, *, state=None, focus_content=True, warning="", published=False):
        """Reconcile a visible or paused page with one inventory snapshot."""
        window = self.window
        view = window.games_view
        grid = window.library_grid
        browser = self.browser
        client, inventory = window.client, window.inventory
        if self.platform_pos is not None:
            platform = next((p for p in window.platforms_view.latest_platforms if p["id"] == self.platform_id), None)
            if platform is None:
                window.navigation.resume_games()
                return
            self.installed_scope = installed_only_platform(platform, window.hidden_platforms)
        # Recovery or a completed download can race a replacement or a batch read.
        # Recheck the accepted page rather than canceling a newer user request.
        self.badges_pending = state is None
        if state is None and browser.query is None and (not published or window.tasks.replacing):
            return  # The initial batch will pick up the pending refresh.
        rows = state.rows if state else grid.rows
        query = browser.query
        if query is not None and (query.installed_scope != self.installed_scope
                                  or query.filters != self.applied_filters):
            view.sync_installation()
            query = view.current_query()
        elif query is None and (self.installed_scope or published):
            query = view.current_query()
        ids = [row["id"] for _, row in loaded_rows(rows) if "id" in row]

        def fetch():
            if query is None:
                return None, inventory.statuses(ids)
            current = query.with_inventory(inventory)
            return current, current.statuses(inventory, ids)

        def loaded(result):
            self.badges_pending = False
            current, statuses = result
            if (self.installed_scope and self.platform_pos is not None
                    and not any(game.platform_id == self.platform_id for game in current.installations)):
                window.navigation.open_games(INSTALLED_GAMES)
                return
            action = browser.refresh_action(current)
            reload = action is not GameRefresh.BADGES
            batch_info = state.batch_info if state else grid.batch_info
            visible = rows
            if action in (GameRefresh.INVENTORY, GameRefresh.REPLACE) and current.installed_ids is not None:
                # Never bring removed games or obsolete paging cursors back on a failed reload.
                visible = [row for _, row in sorted(loaded_rows(rows)) if row["id"] in current.installed_ids]
                self.reset_browser()
                view.clear_letters()
                self.heading = ""
            apply_game_statuses((row for _, row in loaded_rows(visible)), statuses)
            if state or visible is not rows:
                view.redisplay(visible, BatchInfo() if reload else batch_info,
                               state=state, focus_content=focus_content)
            elif not reload:
                view.refresh_tiles(rows)
            if reload:
                view.load(snapshot=current, restore_position=True)
            if warning:
                window.status_bar.set_message(warning)

        def failed(error):
            self.badges_pending = False
            if state and self.installed_scope:
                self.reset_browser()
                view.clear_letters()
                self.heading = error
                window.show_rows(error, [], focus_content=focus_content)
            else:
                if state:
                    view.redisplay(rows, state.batch_info, state=state, focus_content=focus_content)
                window.status_bar.set_message(" · ".join(filter(None, (warning, error))))

        if state:
            window.request(fetch, loaded, on_error=failed)
        else:
            window.tasks.run(fetch, loaded, on_error=failed, key="game-badges", library_bound=True,
                             accepts=lambda: window.view == View.GAMES and window.client is client
                             and not window.tasks.replacing and not window.tasks.loading_more
                             and self.browser is browser and grid.rows is rows)
