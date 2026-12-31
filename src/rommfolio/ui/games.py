"""Game grid browsing, search, filters, and letter selection."""

from ..config import save_games_layout, save_grid_size, save_list_covers
from ..library.results import InstallationStatus
from ..romm.browsing import GROUPED_TITLE, filter_choices
from ..romm.client import DEFAULT_BATCH_SIZE
from ..romm.letters import browsing_revision
from .filters import GameFilterPanel
from .game_listing import GameListing
from .game_rows import GameRows, batch_start, loaded_rows
from .grid import BatchInfo
from .gtk import Adw, GLib, Gtk
from .letters import LetterRail
from .sorting import GridSize, SortControls, browse_controls
from .views import View


class GameSortControls(SortControls):
    def __init__(self, changed, layout_changed):
        super().__init__({
            "name": "Title",
            GROUPED_TITLE: "Title (Group by Letter)",
            "platform_name": "Platform",
            "regions": "Region",
            "first_release_date": "Released",
            "average_rating": "Rating",
            "hltb_main_story": "HLTB",
            "fs_size_bytes": "Size",
            "created_at": "Added",
        }, "_Sort by:", changed, layout_changed)
        self.menu_button.set_can_shrink(True)

        self.toolbar = Adw.BreakpointBin(child=self.widget, width_request=320, height_request=34)
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 680sp"))
        compact.add_setter(self.mode_menu.label, "visible", False)
        self.toolbar.add_breakpoint(compact)
        self.toolbar.connect("notify::current-breakpoint", self.reflow)

    def set_cross_platform(self, enabled):
        if not enabled and self.mode == "platform_name":
            self.mode_menu.set_value("name")
        self.mode_menu.options["platform_name"].set_visible(enabled)

    def reflow(self, toolbar, _):
        # Keep the full description in the menu even when the button has less space.
        menu = self.mode_menu
        grouped = menu.options[GROUPED_TITLE].get_label()
        compact = toolbar.get_current_breakpoint() is not None
        menu.choices[GROUPED_TITLE] = "By Letter" if compact else grouped
        if self.mode == GROUPED_TITLE:
            self.menu_button.set_label(menu.choices[GROUPED_TITLE])
        focus = toolbar.get_root().get_focus()
        self.size.inline.set_visible(not compact)
        self.size.button.set_visible(compact)
        if focus and focus.is_ancestor(toolbar):
            toolbar.add_tick_callback(self.restore_focus, focus)

    def restore_focus(self, toolbar, clock, focus):
        # BreakpointBin may move focus to the first control during allocation.
        if focus.is_ancestor(self.size.widget):
            self.size.control.grab_focus()
        elif toolbar.get_focus_child() is not None:
            focus.grab_focus()
        return False

    @property
    def preferences(self):
        return self.mode, self.descending


class GamesView:
    def __init__(self, window):
        self.window = window
        self.listing = GameListing(window)
        self.reset_interaction()
        self.letter_sync_pending = False

        self.letter_rail = LetterRail(self.select_letter)
        self._choice_cache = None
        self.filters = GameFilterPanel(self.load_filter_choices, self.apply_filters, self.reset_filters)
        self.sort_controls = GameSortControls(self.sort_changed, self.layout_changed)
        self.size_handler = self.sort_controls.size.adjustment.connect("value-changed", self.size_changed)
        self.covers_handler = self.sort_controls.cover_toggle.connect("toggled", self.covers_changed)
        search_row = Gtk.Box(spacing=8)
        self.search_entry = Gtk.SearchEntry(hexpand=True, search_delay=300)
        self.search_entry.connect("search-changed", self.search)
        search_row.append(self.search_entry)
        search_row.append(self.filters.button)
        self.controls = browse_controls(search_row, self.sort_controls.toolbar)

    def watch_game_position(self, grid):
        grid.selection.connect("notify::selected", self.queue_letter_sync)
        grid.scroll.get_hadjustment().connect("notify::page-size", self.queue_letter_sync)
        adjustment = grid.scroll.get_vadjustment()
        adjustment.connect("value-changed", self.queue_letter_sync)
        adjustment.connect("changed", self.queue_letter_sync)

    @property
    def browser(self):
        return self.listing.browser

    def reset(self):
        self.reset_interaction()
        self.filters.close()
        self.filters.reset({}, {})
        self.listing.reset()
        self.sync_installation()

    def reset_interaction(self):
        self.pending_filters = None
        self.detail_scroll = None
        self.pending_scroll = None
        self.pending_jump = None

    def invalidate_local_library(self):
        self.reset_interaction()
        self.listing.invalidate_local_library()
        self.clear_letters()

    @property
    def list_view(self):
        return self.sort_controls.layout.value

    def restore_preferences(self, config):
        adjustment = self.sort_controls.size.adjustment
        step = config.get("grid_size", 0)
        with adjustment.handler_block(self.size_handler):
            valid = type(step) is int and GridSize.MIN_STEP <= step <= GridSize.MAX_STEP
            adjustment.set_value(step if valid else 0)
        self.window.library_grid.size_step = int(adjustment.get_value())
        covers = self.sort_controls.cover_toggle
        with covers.handler_block(self.covers_handler):
            covers.set_active(config.get("list_covers") is not False)
        self.window.library_grid.set_list_covers(covers.get_active())
        self.sort_controls.layout.set_value(config.get("games_layout") == "list")
        self.sort_controls.update_layout_controls()

    def covers_changed(self, control):
        window = self.window
        visible = control.get_active()
        window.library_grid.set_list_covers(visible)
        window.platform_settings.save_preference(
            lambda: save_list_covers(window.config_file, visible), "list cover art")

    def size_changed(self, adjustment):
        window = self.window
        step = int(adjustment.get_value())
        window.library_grid.resize_grid(step)
        window.platform_settings.save_preference(
            lambda: save_grid_size(window.config_file, step), "grid size")

    def layout_changed(self, control):
        window = self.window
        if window.view != View.GAMES:
            return
        self.sort_controls.update_layout_controls()
        grid = window.library_grid
        control.grab_focus()
        if self.browser.query is None or window.tasks.replacing:
            self.listing.refresh(focus_control=control)
        else:
            window.show_rows(self.listing.heading, grid.rows, grid.selection.get_selected(),
                             focus_content=False, preserve_focus=True, batch_info=grid.batch_info)
        list_view = self.list_view
        window.platform_settings.save_preference(
            lambda: save_games_layout(window.config_file, list_view), "game layout")

    def list_sort_changed(self, sort, descending):
        if self.window.view != View.GAMES or self.sort_controls.preferences == (sort, descending):
            return
        self.sort_controls.set_preferences(sort, descending)
        self.sort_changed(self.window.get_focus() or self.sort_controls.layout.widget)

    def update_list_sort(self):
        if self.list_view and (table := self.window.library_grid.table) is not None:
            sort, descending = self.browser.preferences
            table.columns["platform_name"].set_visible(self.listing.platform_pos is None)
            table.set_sort("name" if sort == GROUPED_TITLE else sort, descending)

    def update_chrome(self):
        window = self.window
        self.controls.set_visible(window.view == View.GAMES)
        self.update_results_controls()
        if window.view == View.GAMES:
            self.sync_installation()
            return
        if window.view not in (View.DETAIL, View.CONFIRM_REMOVE):
            self.filters.close()
        # Discard unapplied edits when leaving; paused game lists retain their applied search.
        self.search_entry.set_text(self.browser.search)

    def update_results_controls(self):
        window = self.window
        showing_games = window.view == View.GAMES
        sort, _ = self.sort_controls.preferences if self.browser.query is None else self.browser.preferences
        grid = window.library_grid
        show_rail = showing_games and bool(grid.rows) and sort in ("name", GROUPED_TITLE)
        reserve_rail = show_rail or (showing_games and self.list_view)
        self.letter_rail.widget.set_visible(reserve_rail)
        self.letter_rail.widget.set_visible_child_name("letters" if show_rail else "blank")
        grid.scroll.set_margin_end(16 if reserve_rail else 28)
        if showing_games:
            self.filters.set_active_filters(self.selected_filters)
            if sort in ("name", GROUPED_TITLE):
                self.queue_letter_sync()
            else:
                self.letter_rail.highlight(None)

    def browsing_plain_title(self):
        return self.window.view == View.GAMES and self.browser.preferences[0] == "name"

    def queue_letter_sync(self, *_):
        if not self.letter_sync_pending and self.browsing_plain_title():
            self.letter_sync_pending = True
            self.window.library_grid.scroll.add_tick_callback(self.letter_frame_ready)

    def letter_frame_ready(self, *_):
        # GTK virtualizes rows; read their bounds after the scroll has been laid out.
        GLib.idle_add(self.sync_visible_letters, self.window.library_grid.batch_info, priority=GLib.PRIORITY_LOW)
        return False

    def sync_visible_letters(self, batch):
        self.letter_sync_pending = False
        if self.pending_jump is not None and batch is not self.window.library_grid.batch_info:
            self.queue_letter_sync()
            return False
        jump, self.pending_jump = self.pending_jump, None
        if self.browsing_plain_title():
            grid = self.window.library_grid
            height = grid.scroll.get_height()
            # ColumnView's fixed header is inside the scroll widget but outside the page.
            adjustment = grid.scroll.get_vadjustment()
            page_top = height - adjustment.get_page_size()
            browser = self.browser
            selected = grid.selection.get_selected()
            letters = set()
            target = None
            for position, top, bottom in grid.tile_bounds(mapped_only=True):
                if top >= height or bottom <= page_top or not 0 <= position < len(grid.rows):
                    continue
                if jump == position == selected and top != page_top:
                    adjustment.set_value(adjustment.get_value() + top - page_top)
                    self.queue_letter_sync()
                    return False  # The new viewport will trigger another sync.
                letter = browser.letter_index.letter_at(position)
                if letter is not None:
                    letters.add(letter)
                    if target is None or position == selected:
                        target = letter
            self.letter_rail.highlight(target, letters)
        return False

    def filters_open(self):
        return self.window.view == View.GAMES and self.filters.button.get_active()

    @property
    def search_text(self):
        return self.search_entry.get_text().strip()

    def sort_changed(self, control):
        self.load(focus_control=control)

    def load_filter_choices(self):
        window = self.window
        if window.view != View.GAMES:
            return
        client = window.client
        platform_id = self.listing.platform_id
        self.filters.set_message("")

        revision = browsing_revision(client)
        query = self.browser.query
        if platform_id is None and query is None:
            return  # The initial batch will supply the inventory snapshot.
        games = (query.installations or query.local_games) if platform_id is None else ()
        scope = self.listing.filter_scope
        key = scope, revision, games
        if self._choice_cache is not None and self._choice_cache[0] == key:
            self.filters.set_choices(self._choice_cache[1])
            return

        def loaded(choices):
            if "platform_id" in choices:
                titles = {p["id"]: p["title"] for p in window.platforms_view.latest_platforms}
                labels = {ident: titles.get(ident, f"Platform {ident}") for ident in choices["platform_id"]}
                choices["platform_id"] = dict(sorted(labels.items(), key=lambda pair: (pair[1].casefold(), pair[0])))
            self._choice_cache = key, choices
            self.filters.set_choices(choices)

        def accepts():
            return (self.filters_open() and browsing_revision(client) == revision and window.client is client
                    and self.listing.filter_scope == scope)

        def failed(error):
            self.filters.set_message(f"Could not load filter choices: {error}")

        window.tasks.run(lambda: filter_choices(client, platform_id, query=query), loaded,
                         on_error=failed, accepts=accepts, key="filter-choices")

    @property
    def selected_filters(self):
        return self.pending_filters if self.pending_filters is not None else self.listing.applied_filters

    def apply_filters(self, filters):
        window = self.window
        if window.view != View.GAMES:
            return
        selected = self.current_query(filters=filters).filters
        if selected == self.selected_filters:
            return
        self.pending_filters = selected
        self.filters.set_active_filters(selected)
        self.load(filters=filters, live_search=self.search_text)

    def remember_filters(self):
        # A destination switch can beat the debounce or the first page response.
        if self.filters.timer is not None:
            self.filters.cancel_timer()
            if (filters := self.filters.read_filters()) is not None:
                self.pending_filters = self.current_query(filters=filters).filters
        if self.pending_filters is not None:
            self.listing.store_filters(self.pending_filters)
            self.pending_filters = None

    def reset_filters(self):
        # Reset also clears preferences the current query cannot change.
        self.listing.shared_filters = self.listing.applied_filters
        self.filters.clear()
        self.filters.installation.set_value(self.listing.installed_scope)
        if not self.filters_open():
            self.filters.button.grab_focus()
        self.apply_filters({})

    def clear_search(self):
        self.search_entry.grab_focus()
        self.search_entry.set_text("")

    def search(self, *_):
        if self.window.view == View.GAMES and (self.search_text != self.browser.search
                                               or self.pending_filters is not None):
            self.load(live_search=self.search_text)
        elif self.window.view == View.GAMES:
            self.window.library_grid.queue_prefetch()

    def sync_installation(self):
        cross_platform = self.listing.platform_pos is None
        self.sort_controls.set_cross_platform(cross_platform)
        self.filters.set_cross_platform(cross_platform)
        installation = self.filters.installation
        locked = self.listing.installed_scope
        installation.set_value(locked or bool(self.selected_filters.get("installed_only")))
        installation.widget.set_sensitive(not locked)
        reason = None
        if locked:
            reason = ("Installed shows only games installed in your ROM library."
                      if self.listing.platform_pos is None else
                      "This platform has no visible catalogue games. Only installed games are shown.")
        installation.widget.set_tooltip_text(reason)

    def current_query(self, *, filters=None):
        if filters is None and self.pending_filters is not None:
            filters = self.pending_filters
        return self.listing.query(self.sort_controls.preferences, self.search_text,
                                  self.filters.installation.value, filters)

    def open_platform(self, platform_pos, *, installed_scope=False, selected=None):
        window = self.window
        self.filters.close()
        self.pending_filters = None
        self.listing.reset_browser()
        self.search_entry.set_text("")
        self.listing.set_scope(platform_pos, installed_scope=installed_scope)
        self.sync_installation()
        self.filters.reset(self.listing.applied_filters, {})
        self.clear_letters()
        window.show_rows("", None, focus_content=False, preserve_focus=True)
        window.navigation.update()
        # GTK can move focus out of unmapped cells on the next allocation.
        # Establish a visible focus before tracking user input during the read.
        focus = window.get_focus()
        if focus is None or not focus.get_mapped():
            self.search_entry.grab_focus()
        if selected is None:
            self.load()
        else:
            operation = self.listing.page(filters=None, snapshot=None, offset=0, limit=DEFAULT_BATCH_SIZE,
                                          anchor=(selected, 0))
            self.replace_batch(operation, select=lambda rows: next(
                (i for i, row in loaded_rows(rows) if row["id"] == selected), 0))

    def load(self, *, filters=None, limit=DEFAULT_BATCH_SIZE, focus_control=None, live_search=None,
             snapshot=None, restore_position=False, offset=0):
        anchor = None
        if restore_position:
            grid = self.window.library_grid
            position = grid.selection.get_selected()
            if position < len(grid.rows) and "id" in grid.rows[position]:
                anchor = grid.rows[position]["id"], position % DEFAULT_BATCH_SIZE

        operation = self.listing.page(filters=filters, snapshot=snapshot,
                                      offset=offset, limit=limit, anchor=anchor)
        self.replace_batch(operation, focus_control=focus_control, live_search=live_search,
                           restore_position=restore_position)

    def replace_batch(self, operation, *, focus_control=None, live_search=None,
                      preserve_focus=False, select=None, restore_position=False):
        window = self.window
        in_games = window.view == View.GAMES
        previous_focus = window.get_focus() if in_games else None
        initial = self.browser.query is None

        def loaded(batch, rows):
            browser = self.browser
            query = browser.query
            if query.sort in ("name", GROUPED_TITLE):
                self.letter_rail.update(browser.letter_index.ranges, browser.letter)
            self.pending_jump = None
            self.pending_filters = None
            self.sync_installation()
            if initial and query.platform_id is None and self.filters_open():
                self.load_filter_choices()
            batch_info = BatchInfo.from_batch(batch)
            if batch.total > len(rows):
                rows = GameRows(batch.total, batch.offset, rows)
            keep_focus = in_games and (focus_control is not None or window.get_focus() != previous_focus)
            if restore_position:
                self.redisplay(rows, batch_info)
                return
            window.show_rows(self.listing.heading, rows, select(rows) if select else batch.offset,
                             preserve_focus=preserve_focus or live_search is not None or keep_focus,
                             focus_content=focus_control is None, batch_info=batch_info)
            if focus_control is not None and (not in_games or window.get_focus() == previous_focus):
                focus_control.grab_focus()

        def reload_failed(error):
            self.sort_controls.set_preferences(*self.browser.preferences)
            self.update_list_sort()
            if in_games:
                show_error(error)
            else:
                window.status_bar.set_message(error)
                window.library_grid.queue_artwork_update()
                focus_control.grab_focus()

        def show_error(error):
            grid = window.library_grid
            if self.pending_filters is not None:
                self.pending_filters = None
                self.filters.reset(self.listing.applied_filters, self.filters.choices)
                self.filters.set_active_filters(self.selected_filters)
            self.sync_installation()
            if self.browser.query is None or self.list_view != (grid.table is not None):
                window.show_rows(error, grid.rows, grid.selection.get_selected(),
                                 focus_content=False, preserve_focus=True, batch_info=grid.batch_info)
            else:
                grid.set_heading(error)
                grid.queue_prefetch()

        def search_failed(error):
            show_error(f"Could not filter games: {error}" if self.pending_filters is not None
                       else f"Search failed: {error}")

        if live_search is not None:
            on_error = search_failed
        elif focus_control is not None:
            on_error = reload_failed
        else:
            on_error = show_error if in_games else None
        self.listing.replace(operation, loaded, on_error, live_search=live_search)

    def select_letter(self, letter, *, last=False, focus_control=None):
        window = self.window
        if window.view != View.GAMES or window.tasks.replacing or not self.browser.letter_index.ranges:
            return
        window.library_grid.stop_momentum()
        sort = self.browser.preferences[0]
        if sort == "name":
            self.jump_title_letter(letter, focus_control)
        elif sort == GROUPED_TITLE and letter != self.browser.letter:
            search = self.search_text
            self.replace_batch(
                lambda browser: browser.load_letter(letter, search=search, last=last),
                focus_control=focus_control, preserve_focus=focus_control is not None,
                select=(lambda rows: max(0, len(rows) - 1)) if last else None)

    def jump_title_letter(self, letter, focus_control):
        window = self.window
        browser = self.browser
        if self.search_text != browser.search:
            return
        target = browser.jump_target(letter)
        if target is None:
            return
        grid = window.library_grid
        grid.select_and_scroll(target)
        self.pending_jump = target
        self.queue_letter_sync()
        if focus_control is not None:
            focus_control.grab_focus()

    def redisplay(self, rows, batch_info, *, state=None, focus_content=True):
        """Keep the user's position at delivery, even if they moved during the read."""
        window = self.window
        grid = window.library_grid
        previous = state.rows if state else grid.rows
        position = state.position if state else grid.selection.get_selected()
        if position >= len(previous):
            position = 0
        elif previous is not rows:
            selected = previous[position].get("id")
            position = next((i for i, row in loaded_rows(rows) if row["id"] == selected), position)
        value = state.scroll_value if state else self.scroll_value()
        if state:
            window.show_rows(self.listing.heading, rows, position,
                             focus_content=focus_content, batch_info=batch_info)
        else:
            focus = window.get_focus()
            in_grid = focus is not None and focus.is_ancestor(grid.scroll)
            window.show_rows(self.listing.heading, rows, position, preserve_focus=True, batch_info=batch_info)
            if in_grid and rows:
                grid.grab_focus()
        self.restore_scroll(rows, value)

    def scroll_value(self):
        if self.window.view == View.DETAIL and self.detail_scroll:
            rom_id, value = self.detail_scroll
            return value if self.window.detail_view.current.game["id"] == rom_id else None
        grid = self.window.library_grid
        # An inventory reload may replace the pruned rows before their first layout.
        if self.pending_scroll and self.pending_scroll[0] is grid.rows:
            return self.pending_scroll[1]
        return grid.scroll.get_vadjustment().get_value()

    def restore_scroll(self, rows, value):
        if value is None:
            return
        window = self.window
        grid = window.library_grid
        adjustment = grid.scroll.get_vadjustment()
        pending = self.pending_scroll = (rows, value)

        def restore_scroll():
            if self.pending_scroll is pending:
                self.pending_scroll = None
                if window.view == View.GAMES and grid.rows is rows:
                    adjustment.set_value(value)
            return False

        grid.after_layout(restore_scroll)

    def clear_letters(self):
        self.letter_rail.update({}, None)

    def refresh_tiles(self, rows):
        for position, _ in loaded_rows(rows):
            self.window.library_grid.refresh_tile(position)

    def update_badge(self, rom_id, local, status):
        grid = self.window.library_grid
        for position, row in loaded_rows(grid.rows):
            if row.get("id") == rom_id:
                if local is not None:
                    row["installation_state"] = local.state
                elif status is InstallationStatus.INSTALLED:
                    row["installation_state"] = status.value
                elif status is InstallationStatus.READY:
                    row["installation_state"] = None
                grid.refresh_tile(position)
                return position

    def open_row(self, pos, row):
        window = self.window
        # Hiding the grid can change its adjustment. Only restore it if
        # the user hasn't stepped to another game in the detail view.
        self.remember_filters()
        self.detail_scroll = row["id"], self.scroll_value()
        window.library_grid.selection.set_selected(pos)
        window.navigation.detail_return = View.GAMES
        window.detail_view.open(row["id"])

    def step_detail(self, step):
        window = self.window
        grid = window.library_grid
        current_id = window.detail_view.current.game["id"]
        position = next((index for index, row in loaded_rows(grid.rows) if row["id"] == current_id), None)
        if position is None:
            return
        target = position + step
        if not 0 <= target < len(grid.rows):
            return
        if "id" in grid.rows[target]:
            window.detail_view.open(grid.rows[target]["id"])
        elif not window.tasks.loading_more:
            def open_target():
                if window.detail_view.current.game["id"] == current_id:
                    window.detail_view.open(grid.rows[target]["id"])

            self.listing.load_batch(batch_start(target), open_target)

    def jump_to_edge(self, *, last):
        window = self.window
        grid = window.library_grid
        browser = self.browser
        if not grid.rows or window.tasks.replacing or self.search_text != browser.search:
            return False
        if browser.preferences[0] == GROUPED_TITLE and browser.letter_index.letters:
            letter = browser.letter_index.letters[-1 if last else 0]
            if letter != browser.letter:
                self.select_letter(letter, last=last)
                return True

        grid.stop_momentum()
        grid.select_and_scroll(len(grid.rows) - 1 if last else 0)
        grid.grab_focus()
        return True

    def step_letter(self, step):
        browser = self.browser
        if browser.preferences[0] == GROUPED_TITLE and browser.letter is not None:
            available = browser.letter_index.letters
            target = available.index(browser.letter) + step
            if 0 <= target < len(available):
                self.select_letter(available[target], last=step < 0)
                return True
        return False
