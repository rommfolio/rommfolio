"""Shared library grid, selection, and viewport-driven artwork."""
from dataclasses import dataclass

from ..performance import log
from .game_list import GameList
from .game_rows import GameRows, Positions, batch_start
from .gtk import Adw, GLib, Gtk
from .images import artwork_loader
from .sorting import GridSize
from .tiles import Tile

MIN_COVER_WIDTH = 80
MIN_AUTO_WIDTH = 112
MAX_AUTO_WIDTH = 304
COLUMN_PADDING = 40
TILE_LABEL_SPACE = 48
ARTWORK_LOOKAHEAD = 160


@dataclass(frozen=True)
class BatchInfo:
    total: int | None = None
    excluded: int = 0
    group_start: int = 0
    matching: int | None = None

    @classmethod
    def from_batch(cls, batch):
        return cls(batch.total, batch.excluded, batch.group_start, batch.matching)


def apply_game_statuses(rows, statuses):
    for row in rows:
        state = statuses.get(row.get("id"))
        if state is None:
            row.pop("installation_state", None)
        else:
            row["installation_state"] = state


class LibraryGrid:
    def __init__(self, activate, browse_client, load_batch, post, sort_game_list):
        self.activate = activate
        self.browse_client = browse_client
        self.load_batch = load_batch
        self.sort_game_list = sort_game_list
        self.columns = 1
        self.size_step = 0
        self.resize_pending = False
        self.artwork_width = MIN_AUTO_WIDTH
        self.reflow_pending = False
        self.table_scroll_pending = False
        self.list_covers = True
        self.table: GameList | None = None
        self.artwork = artwork_loader(post, self.set_cover)
        self.fetch_covers = False
        self.repair_covers = False
        self.artwork_update_pending = False
        self.prefetch_pending = False
        self.batch_info = BatchInfo()
        self.rows = []
        self.bound_tiles: dict[int, Tile] = {}
        self.selection = Gtk.SingleSelection.new(Positions())
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup_tile)
        factory.connect("bind", self.bind_tile)
        factory.connect("unbind", self.unbind_tile)
        self.grid = Gtk.GridView(model=self.selection, factory=factory, tab_behavior=Gtk.ListTabBehavior.ITEM,
                                 min_columns=self.columns, max_columns=self.columns)
        self.grid.update_property([Gtk.AccessibleProperty.LABEL], ["Games"])
        self.grid.add_css_class("rommfolio-grid")
        self.grid.connect("activate", lambda _, pos: activate(pos))
        self.scroll = Gtk.ScrolledWindow(child=self.grid, vexpand=True, has_frame=True,
                                         margin_start=28, margin_end=28, margin_top=8, margin_bottom=8,
                                         overlay_scrolling=False, vscrollbar_policy=Gtk.PolicyType.ALWAYS,
                                         hscrollbar_policy=Gtk.PolicyType.EXTERNAL)
        click = Gtk.GestureClick(button=1, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self.press_game)
        click.connect("released", self.release_game)
        self.scroll.add_controller(click)
        self.scroll.get_hadjustment().connect("notify::page-size", self.queue_reflow)
        adjustment = self.scroll.get_vadjustment()
        adjustment.connect("notify::page-size", self.queue_reflow)
        adjustment.connect("value-changed", self.queue_artwork_update)
        adjustment.connect("changed", self.queue_artwork_update)
        adjustment.connect("value-changed", self.seek_changed)
        adjustment.connect("changed", self.queue_prefetch)
        self.scroll.connect("map", self.queue_reflow)
        self.scroll.connect("map", self.queue_artwork_update)
        self.scroll.connect("map", self.queue_prefetch)
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.heading = Gtk.Label(wrap=True, margin_bottom=12, visible=False)
        self.widget.append(self.heading)
        self.widget.append(self.scroll)
        self.empty = Adw.StatusPage(icon_name="system-search-symbolic", vexpand=True, visible=False,
                                    css_classes=["compact"])
        self.empty_buttons = []
        self.widget.append(self.empty)
        self.position_summary = Gtk.Label(wrap=True, natural_wrap_mode=Gtk.NaturalWrapMode.NONE,
                                          justify=Gtk.Justification.CENTER, margin_top=2,
                                          margin_bottom=4, visible=False)
        self.widget.append(self.position_summary)
        self.selection.connect("notify::selected", self.update_game_position)

    def set_batch_info(self, batch_info):
        self.batch_info = batch_info
        self.update_game_position()
        self.queue_prefetch()

    def seek_changed(self, adjustment):
        if isinstance(self.rows, GameRows) and not self.prefetch_pending:
            # Start the centre page before paint. Rows have fixed heights, but
            # only measured bounds after layout decide what stays resident.
            span = adjustment.get_upper()
            if span and self.scroll.get_mapped():
                middle = adjustment.get_value() + adjustment.get_page_size() / 2
                self.request_position(min(len(self.rows) - 1, int(len(self.rows) * middle / span)))
        self.queue_prefetch()

    def request_position(self, position):
        rows = self.rows
        if isinstance(rows, GameRows) and position not in rows.loaded:
            offset = batch_start(position)
            rows.viewport = [offset]
            self.load_batch(offset)
            self.queue_prefetch()

    def queue_prefetch(self, *_):
        if isinstance(self.rows, GameRows) and not self.prefetch_pending:
            self.prefetch_pending = True
            self.after_layout(self.prefetch)

    def prefetch(self):
        self.prefetch_pending = False
        rows = self.rows
        if not isinstance(rows, GameRows) or not self.scroll.get_mapped():
            return False
        height = self.scroll.get_height()
        header = height - self.scroll.get_vadjustment().get_page_size()
        visible = [i for i, top, bottom in self.tile_bounds(mapped_only=True)
                   if bottom > header and top < height]
        if not visible:
            return False
        rows.window(visible)
        self.evict_outside(rows.viewport)
        offset = rows.missing()
        if offset is not None:
            self.load_batch(offset)
        return False

    def evict_outside(self, offsets):
        keep = {*offsets, batch_start(self.selection.get_selected())}
        for index in list(self.rows.loaded):
            if batch_start(index) not in keep:
                del self.rows.loaded[index]
                self.rebind(index)

    def fill_batch(self, offset, games, *, detail=False):
        if detail:
            # Stepping through details can cross many pages while the grid is hidden.
            self.evict_outside([offset])
        elif offset not in self.rows.viewport:
            # The user sought elsewhere during this read. Don't bind obsolete data.
            self.queue_prefetch()
            return
        for index, row in enumerate(games, offset):
            if index not in self.rows.loaded:
                self.rows.loaded[index] = row
                self.rebind(index)
        if not detail:
            self.queue_artwork_update()
            self.queue_prefetch()

    def rebind(self, position):
        # Do not signal items-changed: the position, selection and focus are unchanged.
        if self.table is not None:
            self.table.rebind(position)
        elif (tile := self.bound_tiles.get(position)) is not None:
            tile.bind(self.row_at(position), self.artwork_width)

    def update_game_position(self, *_):
        position = self.selection.get_selected()
        total = self.batch_info.matching or self.batch_info.total
        summary = ""
        if total is not None and 0 <= position < len(self.rows):
            summary = f"Game {self.batch_info.group_start + position + 1} of {total}"
        if self.batch_info.excluded:
            summary = f"{summary or 'Game 0 of 0'} ({self.batch_info.excluded} filtered out)"
        self.position_summary.set_text(summary)
        self.position_summary.set_visible(bool(summary))

    def stop_momentum(self):
        # Stop deceleration toward the previous absolute offset before a jump.
        if self.scroll.get_kinetic_scrolling():
            self.scroll.set_kinetic_scrolling(False)
            self.scroll.set_kinetic_scrolling(True)

    def resize_grid(self, step):
        self.size_step = step
        self.resize_pending = True
        self.queue_reflow()

    def queue_reflow(self, *_):
        if not self.reflow_pending:
            self.reflow_pending = True
            # Gtk updates the viewport's page size during allocation; reflow after it returns.
            GLib.idle_add(self.reflow)

    def reflow(self):
        self.reflow_pending = False
        resizing = self.resize_pending
        self.resize_pending = False
        width = self.scroll.get_hadjustment().get_page_size()
        height = self.scroll.get_vadjustment().get_page_size()
        if not width or not height:
            return False

        if self.table is not None:
            self.table.resize_columns(width)

        # Artwork grows slower than the viewport, leaving room for more columns on wide displays.
        # In a short window, leave room to see the title beneath the cover.
        height_limit = (height - TILE_LABEL_SPACE) * 8 / 9
        automatic = max(MIN_AUTO_WIDTH, min(MAX_AUTO_WIDTH, 64 + width / 12))
        index = self.size_step - GridSize.MIN_STEP
        target = automatic * GridSize.PERCENTAGES[index] / 100
        # Leave at least 8 px between smaller settings even in a compact window.
        target = max(target, MIN_COVER_WIDTH + 8 * index)
        artwork_width = max(MIN_COVER_WIDTH, min(target, width - COLUMN_PADDING, height_limit))
        columns = max(1, int(width / (artwork_width + COLUMN_PADDING)))
        slot_width = int(artwork_width)
        if columns == self.columns and slot_width == self.artwork_width and not self.table_scroll_pending:
            return False

        if slot_width != self.artwork_width:
            self.artwork_width = slot_width
            for tile in self.bound_tiles.values():
                tile.resize(slot_width)

        if columns != self.columns:
            # Grow the maximum before the minimum; shrink them in the opposite order.
            self.grid.set_max_columns(max(columns, self.columns))
            self.grid.set_min_columns(columns)
            self.grid.set_max_columns(columns)
            self.columns = columns

        root = self.scroll.get_root()
        focus = root.get_focus() if root else None
        position = self.selection.get_selected()
        if position < len(self.rows) and (self.table_scroll_pending or (focus and focus.is_ancestor(self.scroll))):
            self.select_and_scroll(position)
        elif resizing and self.table is None and position < len(self.rows):
            # GridView still has the previous row heights until allocation.
            self.after_layout(self.reveal_selection)
        self.queue_artwork_update()
        return False

    def reveal_selection(self):
        position = self.selection.get_selected()
        if self.table is None and position < len(self.rows):
            self.grid.scroll_to(position, Gtk.ListScrollFlags.NONE, None)

    def set_list_covers(self, visible):
        if self.list_covers == visible:
            return
        self.list_covers = visible
        if self.table is not None:
            self.artwork.stop()
            self.table.set_covers(visible)
            self.queue_artwork_update()

    def set_rows(self, rows, *, heading="", game_list=False, empty=False):
        self.table_scroll_pending = False
        self.artwork.stop()
        was_table = self.table is not None
        if rows is None and was_table == game_list and self.selection.get_n_items():
            # A new destination is pending. Keep GTK's positions and cells, but
            # unmap them and drop the rows before the new heading is shown.
            self.scroll.set_visible(False)
            self.rows = []
            self.heading.set_visible(False)
            self.empty.set_visible(False)
            return
        if rows is None:
            rows = []
        if game_list and not was_table:
            self.grid.set_model(None)
            self.scroll.set_child(None)
        if was_table and not game_list:
            self.table.widget.set_model(None)
            self.table = None
            self.scroll.props.hscrollbar_policy = Gtk.PolicyType.EXTERNAL
        previous, self.rows = self.rows, rows
        if previous is not rows or not rows:
            self.update_positions()
        elif was_table == game_list:
            for index in self.table.names if game_list else self.bound_tiles:
                self.refresh_tile(index)
        if game_list and not was_table:
            self.table = GameList(self.activate, self.row_at, self.queue_artwork_update, self.sort_game_list,
                                  covers=self.list_covers)
            self.table.widget.set_model(self.selection)
            self.scroll.props.hscrollbar_policy = Gtk.PolicyType.AUTOMATIC
            self.scroll.set_child(self.table.widget)
            self.queue_reflow()
        elif was_table and not game_list:
            self.grid.set_model(self.selection)
            self.scroll.set_child(self.grid)
        self.set_heading(heading, empty=empty)

    def update_positions(self):
        # GTK binds the added tail, but surviving positions can now refer to
        # different games even when there was no change in result count.
        shared = self.selection.get_model().resize(len(self.rows))
        for index in self.table.names if self.table else self.bound_tiles:
            if index < shared:
                self.rebind(index)
        self.queue_artwork_update()

    def set_empty_actions(self, actions):
        self.empty_buttons.clear()
        if not actions:
            self.empty.set_child(None)
            return
        box = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        for label, action in actions:
            button = Gtk.Button(label=label, css_classes=["pill"])
            button.connect("clicked", lambda _, run=action: run())
            box.append(button)
            self.empty_buttons.append(button)
        self.empty.set_child(box)

    def set_heading(self, heading, *, empty=False):
        self.scroll.set_visible(not empty or bool(self.rows))
        self.empty.set_visible(empty)
        if empty:
            self.empty.set_title(heading)
        self.heading.set_text(heading)
        self.heading.set_visible(bool(heading) and not empty)

    def row_at(self, position):
        return self.rows[position] if self.rows else {"title": ""}

    def after_layout(self, callback):
        # GTK scrolls to the selected cell during layout, after the tick callback.
        def schedule(*_):
            GLib.idle_add(callback, priority=GLib.PRIORITY_HIGH_IDLE)
            return False

        self.scroll.add_tick_callback(schedule)

    def selected_at(self, x, y):
        widget = self.scroll.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget and widget != self.scroll:
            if widget.get_state_flags() & Gtk.StateFlags.SELECTED:
                return True
            widget = widget.get_parent()
        return False

    def press_game(self, click, _, x, y):
        # Let GTK select new games. Claim a repeat click before the view
        # can also interpret it as a double-click activation.
        if self.selected_at(x, y):
            click.set_state(Gtk.EventSequenceState.CLAIMED)
        else:
            click.set_state(Gtk.EventSequenceState.DENIED)

    def release_game(self, click, _, x, y):
        if self.selected_at(x, y):
            self.activate(self.selection.get_selected())

    def select_and_scroll(self, position):
        self.selection.set_selected(position)
        self.request_position(position)
        if self.table is not None:
            # Set keyboard focus immediately, but repeat the scroll after the
            # first allocation once ColumnView knows its page size.
            self.table_scroll_pending = self.scroll.get_vadjustment().get_page_size() == 0
            self.table.widget.scroll_to(position, None, Gtk.ListScrollFlags.FOCUS, None)
        else:
            # Set the GridView's focus target even while the sidebar owns focus.
            self.grid.scroll_to(position, Gtk.ListScrollFlags.FOCUS, None)

    def grab_focus(self):
        if self.table is not None:
            self.table.widget.grab_focus()
        else:
            self.grid.grab_focus()

    def focus_selected(self):
        position = self.selection.get_selected()
        if position < self.selection.get_n_items():
            self.select_and_scroll(position)
            self.grab_focus()
        elif self.empty.get_visible() and self.empty.get_child():
            self.empty_buttons[0].grab_focus()

    def move(self, direction):
        """Move within the grid, or return true when Up reaches the sidebar."""
        pos = self.selection.get_selected()
        buttons = self.empty_buttons if self.empty.get_visible() else []
        if any(button.has_focus() for button in buttons):
            if direction == "up" and self.rows:
                self.focus_selected()
            return direction == "up" and not self.rows
        if buttons and direction == "down" and (
                not self.rows
                or (self.table is not None and pos == len(self.rows) - 1)):
            buttons[0].grab_focus()
            return False
        count = self.selection.get_n_items()
        columns = 1 if self.table is not None else self.columns
        if direction == "up" and (not count or pos < columns):
            return True
        if direction == "left" and pos % columns == 0:
            return False
        if direction == "right" and pos % columns == columns - 1:
            return False
        dest = pos + {"up": -columns, "down": columns, "left": -1, "right": 1}[direction]
        if 0 <= dest < count:
            self.select_and_scroll(dest)
        elif direction == "down" and count and pos // columns < (count - 1) // columns:
            self.select_and_scroll(count - 1)
        return False

    def visible_positions(self):
        adjustment = self.scroll.get_vadjustment()
        # The list header is inside ColumnView; the horizontal scrollbar isn't.
        height = self.scroll.get_child().get_height()
        header = height - adjustment.get_page_size()
        visible, fully_visible = [], []
        for index, y, bottom in self.tile_bounds(mapped_only=True):
            if y >= header and bottom <= height:
                fully_visible.append(index)
            if y < height and bottom > header:
                visible.append(index)
        return visible, fully_visible or visible

    def enter_visible_row(self, direction):
        visible, _ = self.visible_positions()
        if not visible or self.selection.get_selected() in visible:
            return False
        self.select_and_scroll(visible[0] if direction == "down" else visible[-1])
        return True

    def page_step(self, step):
        """Focus the edge tile in view, then advance a screen on the next press."""
        if not self.rows:
            return False
        selected = self.selection.get_selected()
        visible, page = self.visible_positions()
        if not visible:
            return False
        edge = visible[0] if step < 0 else visible[-1]
        if selected == edge and edge in page and self.scroll.get_focus_child() is not None:
            columns = 1 if self.table is not None else self.columns
            span = (page[-1] // columns - page[0] // columns + 1) * columns
            target = min(len(self.rows) - 1, max(0, edge + step * span))
            if target == edge:
                return False
            edge = target
        self.select_and_scroll(edge)
        self.grab_focus()
        return True

    def setup_tile(self, _, item):
        item.tile = Tile()
        item.bound_position = None
        item.set_child(item.tile.widget)

    def bind_tile(self, _, item):
        position = item.get_position()
        item.bound_position = position
        self.bind_row(position, item.tile)

    def bind_row(self, position, tile):
        self.bound_tiles[position] = tile
        tile.bind(self.row_at(position), self.artwork_width)
        self.queue_artwork_update()

    def unbind_tile(self, _, item):
        # GTK may already have invalidated the list item's current position.
        position = item.bound_position
        if self.bound_tiles.get(position) is item.tile:
            del self.bound_tiles[position]
        item.bound_position = None
        item.tile.clear()

    def refresh_tile(self, position):
        if self.table is not None:
            self.table.refresh(position)
        elif (tile := self.bound_tiles.get(position)) is not None:
            tile.update_label(self.rows[position])

    def tile_bounds(self, *, mapped_only=False):
        cells = self.table.names if self.table is not None else self.bound_tiles
        for position, tile in sorted(cells.items()):
            # GTK can keep offscreen cells bound with their last allocation.
            if mapped_only and (not tile.widget.get_mapped() or tile.widget.get_height() <= 0):
                continue
            ok, bounds = tile.widget.compute_bounds(self.scroll)
            if ok and bounds.get_height() > 0:
                top = bounds.get_y()
                yield position, top, top + bounds.get_height()

    def set_cover_downloads(self, enabled, *, online=False):
        if enabled != self.fetch_covers or online != self.repair_covers:
            self.repair_covers = online
            self.artwork.stop()
            self.fetch_covers = enabled
            self.queue_artwork_update()

    def queue_artwork_update(self, *_):
        if not self.artwork_update_pending:
            self.artwork_update_pending = True
            self.scroll.add_tick_callback(self.artwork_frame_ready)

    def artwork_frame_ready(self, *_):
        # Tick callbacks run BEFORE layout. Inspect tile positions only after
        # the frame has completed, not while recycled tiles have old positions.
        GLib.idle_add(self.update_artwork, priority=GLib.PRIORITY_LOW)
        return False

    def update_artwork(self, *_):
        self.artwork_update_pending = False
        if not self.rows or (self.table is not None and not self.list_covers):
            return False
        client = self.browse_client()
        if client is None:
            return False
        height = self.scroll.get_height()
        margin = 0 if self.fetch_covers else ARTWORK_LOOKAHEAD
        indices, nearby = [], []
        for index, top, bottom in self.tile_bounds(mapped_only=self.fetch_covers):
            if bottom > 0 and top < height:
                indices.append(index)
            elif bottom > -margin and top < height + margin:
                nearby.append(index)
        indices.extend(nearby)
        cells = self.table.names if self.table is not None else self.bound_tiles
        for index in cells.keys() - set(indices):
            if index < len(self.rows) and self.rows[index].get("cover"):
                cells[index].set_cover(None)
        log.debug("artwork-viewport height=%d candidates=%d total=%d first=%s last=%s",
                  height, len(indices), len(self.rows),
                  indices[0] if indices else "none", indices[-1] if indices else "none")
        self.artwork.load(client, self.rows, indices, fetch_covers=self.fetch_covers, repair=self.repair_covers)
        return False

    def set_cover(self, rows, index, texture, cancel):
        if self.rows is rows and not cancel.is_set() and "id" in rows[index]:
            rows[index]["cover"] = texture
            # The row may be offscreen; a later bind picks up the cached texture.
            if self.table is not None:
                self.table.set_cover(index, texture)
            elif (tile := self.bound_tiles.get(index)) is not None:
                tile.set_cover(texture)
        return False
