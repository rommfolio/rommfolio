"""A transfer history, separate from the library of installed games."""
from dataclasses import replace
from datetime import datetime

from ..library.preflight import format_size
from ..library.results import InstallationResult, InstallationStatus
from ..romm.catalogue import current_cover_paths
from .detail import GameDetail
from .download_progress import DownloadProgress
from .gtk import Adw, GLib, Gtk, Pango
from .images import artwork_loader
from .styles import icon_button
from .views import View

HISTORY_BATCH = 50
ARTWORK_BUFFER = 160


class DownloadRow(Adw.ActionRow):
    def __init__(self, event, platform, columns, action_column):
        super().__init__(use_markup=False, title_lines=2, activatable=True, tooltip_text=event.title)
        self.set_title(event.title)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        cover = Gtk.Overlay(child=Gtk.Box(width_request=36, height_request=46), valign=Gtk.Align.CENTER)
        cover.add_overlay(self.picture)
        self.add_prefix(cover)

        added = datetime.fromtimestamp(event.added).strftime("%b %d, %H:%M")
        self.platform = self.label(platform, 14)
        self.added = self.label(added, 13)
        self.size = self.label("", 9)
        self.status = Gtk.Label(xalign=0.5, width_chars=16, max_width_chars=18, wrap=True,
                                justify=Gtk.Justification.CENTER)
        self.fields = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        for group, label in zip(columns, (self.platform, self.size, self.added, self.status), strict=True):
            group.add_widget(label)
            self.fields.append(label)
        self.add_suffix(self.fields)

        # Reserve the same space on active rows so progress stays aligned.
        self.placeholder = Gtk.Box()
        action_column.add_widget(self.placeholder)
        self.add_suffix(self.placeholder)
        self.dismiss_button = icon_button("window-close-symbolic", "Remove from History",
                                          css_classes=["flat", "circular"], valign=Gtk.Align.CENTER)
        action_column.add_widget(self.dismiss_button)
        self.add_suffix(self.dismiss_button)

    @staticmethod
    def label(text, width):
        return Gtk.Label(label=text, xalign=0.5, width_chars=width, max_width_chars=width,
                         ellipsize=Pango.EllipsizeMode.END, tooltip_text=text or None)

    def reflow(self, compact):
        self.platform.set_visible(not compact)
        self.added.set_visible(not compact)
        self.set_subtitle(f"{self.platform.get_text()}\n{self.added.get_text()}" if compact else "")
        self.fields.set_orientation(Gtk.Orientation.VERTICAL if compact else Gtk.Orientation.HORIZONTAL)
        self.fields.set_spacing(2 if compact else 10)

    def set_cover(self, texture):
        self.picture.set_paintable(texture)


class DownloadsView:
    def __init__(self, window):
        self.window = window
        self.client = None
        self.more = False
        self.focus_on_load = False
        self.entries = []
        self.covers = []
        self.painted_cells = set()
        self.progress_cells = {}
        self.panel = DownloadProgress()
        self.reveal_rom = None
        self.return_action_id = None
        self.refresh_actions_popup = None
        self.artwork = artwork_loader(window.tasks.post, self.set_cover)
        self.columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(4)]
        self.widget = Gtk.Stack()
        self.empty = Adw.StatusPage(title="No Recent Downloads", icon_name="folder-download-symbolic")
        self.widget.add_child(self.empty)
        self.history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12, margin_end=12)
        self.history.append(Gtk.Label(label="Recent Downloads", xalign=0, margin_top=12,
                                      wrap=True, css_classes=["title-2"]))
        header = Gtk.Box(spacing=10, margin_start=14, margin_end=10)
        header.append(Gtk.Label(label="Title", xalign=0, hexpand=True, css_classes=["heading"]))
        self.headings = []
        for group, name in zip(self.columns, ("Platform", "Size", "Added", "Progress"), strict=True):
            label = Gtk.Label(label=name, xalign=0.5, css_classes=["heading"])
            self.headings.append(label)
            group.add_widget(label)
            header.append(label)
        self.action_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.action_spacer = Gtk.Box()
        self.action_column.add_widget(self.action_spacer)
        header.append(self.action_spacer)
        self.history.append(header)
        self.layout = Adw.BreakpointBin(child=self.history, width_request=320, height_request=200)
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        compact.add_setter(header, "visible", False)
        self.layout.add_breakpoint(compact)
        self.layout.connect("notify::current-breakpoint", self.reflow)

        self.list = Gtk.ListBox(activate_on_single_click=True)
        self.list.update_property([Gtk.AccessibleProperty.LABEL], ["Downloads"])
        self.list.add_css_class("boxed-list")
        self.list.add_css_class("rommfolio-downloads")
        self.list.connect("row-activated", self.open_row)
        self.viewport = Gtk.Viewport(child=self.list, scroll_to_focus=True)
        self.scroll = Gtk.ScrolledWindow(child=self.viewport, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.history.append(self.scroll)
        self.scroll.get_hadjustment().connect("notify::page-size", lambda *_: GLib.idle_add(self.resize_columns))
        self.scroll.connect("map", self.update_artwork)
        self.scroll.connect("unmap", self.update_artwork)
        adjustment = self.scroll.get_vadjustment()
        adjustment.connect("changed", self.scrolled)
        adjustment.connect("value-changed", self.scrolled)
        self.clear_history_button = Gtk.Button(use_underline=True, label="Clear _History…", sensitive=False,
                                               halign=Gtk.Align.END, margin_bottom=16)
        self.clear_history_button.connect("clicked", lambda _: self.confirm_clear_history())
        self.history.append(self.clear_history_button)
        self.widget.add_child(self.layout)

    def resize_columns(self):
        # Size groups share the heading widths with every row; Title takes the rest.
        width = self.scroll.get_hadjustment().get_page_size()
        scale = Adw.LengthUnit.to_px(Adw.LengthUnit.SP, 1, self.widget.get_settings())
        title = min(width * 0.5, 600 * scale)
        header = self.action_spacer.get_parent()
        gaps = header.get_spacing() * (len(self.headings) + 1)
        available = (width - title - header.get_margin_start() - header.get_margin_end()
                     - gaps - self.action_spacer.get_width())
        minimums = [round(size * scale) for size in (136, 90, 122, 116)]
        extra = max(0, int(available) - sum(minimums)) // len(minimums)
        for label, minimum in zip(self.headings, minimums, strict=True):
            label.set_size_request(minimum + extra, -1)

    def reflow(self, layout, _):
        adjustment = self.scroll.get_vadjustment()
        top = adjustment.get_value()
        anchor = self.list.get_row_at_y(int(top))
        focus = self.window.get_focus()
        if anchor is not None:
            offset = top - anchor.compute_bounds(self.list)[1].get_y()
            selected = self.list.get_selected_row()

            def focus_visible():
                if not isinstance(focus, DownloadRow) or focus.get_parent() != self.list:
                    return False
                y = focus.compute_bounds(self.list)[1].get_y()
                return adjustment.get_value() <= y < adjustment.get_value() + adjustment.get_page_size()

            # The split view can briefly allocate a narrower column before
            # collapse, scrolling the focused selection above the viewport.
            was_visible = focus_visible() or (focus is not None and focus == selected)

            def restore():
                if anchor.get_parent() == self.list:
                    # GTK may have scrolled the focused row into view during allocation.
                    keep_visible = was_visible or focus_visible()
                    adjustment.set_value(anchor.compute_bounds(self.list)[1].get_y() + offset)
                    if keep_visible and focus == self.window.get_focus():
                        bounds = focus.compute_bounds(self.list)[1]
                        adjustment.clamp_page(bounds.get_y(), bounds.get_y() + bounds.get_height())
                return False

            def after_resize(*_):
                # BreakpointBin can move focus; row heights settle after this frame's allocation.
                if focus is not None and focus.is_ancestor(layout) and layout.get_focus_child() is not None:
                    focus.grab_focus()
                    # Simultaneous header reflow can advance selection independently of focus.
                    if focus == selected:
                        self.list.select_row(selected)
                GLib.idle_add(restore)
                return False

            layout.add_tick_callback(after_resize)
        compact = layout.get_current_breakpoint() is not None
        for row in self.list:
            row.reflow(compact)

    def reveal(self, rom_id):
        self.reveal_rom = rom_id
        self.return_action_id = None
        self.window.navigation.open_destination(View.DOWNLOADS)

    def show(self, *, focus_content=True):
        window = self.window
        window.library_grid.artwork.stop()
        window.view = View.DOWNLOADS
        window.update_chrome()
        if not window.navigation.split.get_collapsed():
            window.navigation.rows[View.DOWNLOADS].grab_focus()
        self.changed()
        self.focus_on_load = focus_content and not self.entries
        if focus_content:
            self.focus_first()

    @property
    def selection(self):
        row = self.list.get_selected_row()
        return self.entries[row.get_index()] if row is not None and 0 <= row.get_index() < len(self.entries) else None

    def changed(self):
        window = self.window
        if window.view != View.DOWNLOADS:
            return
        client = window.client
        if client is not self.client:
            self.client = client
            self.more = False
            self.apply_entries([])
        self.load_history()

    def load_history(self, *, extend=False):
        window = self.window
        client = self.client
        tail = next((e.history_key for e in reversed(self.entries) if e.id > 0), None)

        online = window.library_grid.fetch_covers or window.library_grid.repair_covers

        def fetch():
            entries, more = window.inventory.history.batch(
                HISTORY_BATCH, before=tail if extend else None, through=None if extend else tail)
            if online:
                # Never fetch a stale history URL or a hidden game's cover.
                paths = current_cover_paths(client, {event.rom_id for event in entries})
                entries = [replace(event, cover_path=paths.get(event.rom_id)) for event in entries]
            return entries, more

        def loaded(result):
            entries, self.more = result
            if extend:
                # An active row can cross the cursor if it finishes during paging.
                if any(event.id in self.progress_cells for event in entries):
                    self.changed()
                    return
                platforms = {item["id"]: item["title"] for item in window.platforms_view.latest_platforms}
                for event in entries:
                    row, cover = self.create_row(event, platforms)
                    self.list.append(row)
                    self.covers.append(cover)
                self.entries.extend(entries)
            else:
                self.apply_entries(window.download_manager.with_queue(client, entries))
            if self.reveal_rom is not None:
                self.focus_on_load = False
                for index, event in enumerate(self.entries):
                    if event.rom_id == self.reveal_rom:
                        self.list.select_row(self.list.get_row_at_index(index))
                        self.restore_history_focus()
                        break
                self.reveal_rom = None
            if self.focus_on_load and window.get_focus() == self.empty_focus_target():
                self.focus_first()
            self.focus_on_load = False
            if self.entries:
                self.viewport.add_tick_callback(self.artwork_after_layout)

        window.tasks.run(fetch, loaded, key="download-history",
                         accepts=lambda: (window.view == View.DOWNLOADS and window.client is not None
                                          and window.client is client),
                         on_error=lambda error: window.status_bar.set_message(f"Could not read downloads: {error}"))

    def create_row(self, event, platform_names):
        platform = event.platform or platform_names.get(event.platform_id, "—")
        row = DownloadRow(event, platform, self.columns, self.action_column)
        row.dismiss_button.connect("clicked", lambda _, client=self.client: self.confirm_remove(client, event))
        row.reflow(self.layout.get_current_breakpoint() is not None)
        self.progress_cells[event.id] = (row.size, row.status)
        self.update_row(row, event)
        return row, {"id": event.rom_id, "title": event.title, "path": event.cover_path, "event_id": event.id}

    def update_row(self, row, event):
        size, status = self.progress_cells[event.id]
        size.set_text(format_size(event.size))
        size.set_tooltip_text(size.get_text())
        status.set_text(event.status_label)
        status.set_tooltip_text(event.message or None)
        running = event.state in ("active", "queued")
        row.placeholder.set_visible(running)
        row.dismiss_button.set_visible(not running)
        if not running:
            row.add_css_class(f"rommfolio-transfer-{event.state}")

    def apply_entries(self, entries):
        window = self.window
        if entries == self.entries:
            if self.refresh_actions_popup is not None:
                self.refresh_actions_popup()
            return
        previous = self.selection
        focused = window.get_focus()
        focus_was_in_list = focused is not None and focused.is_ancestor(self.list)
        old_position = self.list.get_selected_row().get_index() if previous is not None else 0
        old = {event.id: (event, self.list.get_row_at_index(i), self.covers[i])
               for i, event in enumerate(self.entries)}
        positions = {event.id: i for i, event in enumerate(entries)}
        for ident, (prior, row, _) in old.items():
            if ident not in positions:
                self.list.remove(row)
                del self.progress_cells[ident]
            elif prior != entries[positions[ident]] and row.get_index() != positions[ident]:
                # Only finished transfers can move relative to surviving rows.
                self.list.remove(row)
        platform_names = {item["id"]: item["title"] for item in window.platforms_view.latest_platforms}
        covers = []
        for i, event in enumerate(entries):
            if event.id in old:
                prior, row, cover = old[event.id]
                if prior != event:
                    self.update_row(row, event)
                    cover = dict(cover, path=event.cover_path)
                if row.get_parent() is None:
                    self.list.insert(row, i)
            else:
                row, cover = self.create_row(event, platform_names)
                self.list.insert(row, i)
            covers.append(cover)
        self.entries = entries
        if covers != self.covers:
            self.covers = covers
        self.widget.set_visible_child(self.layout if entries else self.empty)
        self.clear_history_button.set_sensitive(bool(entries))
        if entries:
            position = positions.get(previous.id) if previous else 0
            if position is None:
                position = next((i for i, event in enumerate(entries) if event.rom_id == previous.rom_id),
                                min(old_position, len(entries) - 1))
            row = self.list.get_row_at_index(position)
            if self.list.get_selected_row() != row:
                self.list.select_row(row)
            if focus_was_in_list and window.get_focus() != row:
                row.grab_focus()
        elif focus_was_in_list or focused == self.clear_history_button:
            self.focus_first()
        active = window.download_manager.active
        # History can finish before the transfer completion callback reaches GTK.
        position = positions.get(active.history_id) if active is not None else None
        if position is not None and entries[position].state == "active" and active.history_id > 0:
            self.progress(active)
        elif self.refresh_actions_popup is not None:
            self.refresh_actions_popup()

    def return_to_row(self):
        if (row := self.list.get_selected_row()) is not None:
            row.grab_focus()
        elif self.window.view == View.DOWNLOADS:
            self.focus_first()

    def open_row(self, listbox, row):
        listbox.select_row(row)
        self.open_entry(self.entries[row.get_index()])

    def open_entry(self, event):
        window = self.window
        if window.view != View.DOWNLOADS or window.dialogs.active is not None:
            return
        self.open_actions(event)

    def open_actions(self, event, *, focus_details=False):
        def current_event():
            return next((item for item in self.entries if item.id == event.id or
                         (event.id < 0 and item.rom_id == event.rom_id)), None)

        def closed():
            self.refresh_actions_popup = None
            if self.window.view == View.DOWNLOADS:
                self.restore_history_focus()

        self.refresh_actions_popup = self.window.dialogs.download_actions(
            event.title, current_event, lambda: self.progress_cells[current_event().id][1].get_text(), closed,
            focus_details=focus_details)

    def open_details(self, event, *, from_actions=False):
        window = self.window
        if window.view != View.DOWNLOADS:
            return
        window.navigation.detail_return = View.DOWNLOADS
        self.return_action_id = event.id if from_actions else None
        game = {"id": event.rom_id, "name": event.title, "fs_name": event.title,
                "platform_id": event.platform_id, "path_cover_small": event.cover_path,
                "fs_size_bytes": event.size}
        detail = window.detail_view
        loading = GameDetail(game, "", InstallationResult(InstallationStatus.ERROR, "Loading game details…"))
        detail.show(loading)

        def load():
            return detail.inspect(event.rom_id, window.inventory.selection(), history=game)

        def loaded(result):
            # A running transfer can finish while the metadata request is in flight.
            if detail.current is loading:
                detail.show_inspection(result)
            else:
                detail.show(replace(detail.current, game=result.game))

        def failed(error):
            if detail.current is loading:
                detail.show(GameDetail(game, "", InstallationResult(
                    InstallationStatus.ERROR, f"Could not load game details: {error}")))

        window.tasks.run(load, loaded, on_error=failed, key="download-details", library_bound=True,
                         accepts=lambda: window.view == View.DETAIL and window.navigation.detail_return == View.DOWNLOADS)

    def close_details(self):
        window = self.window
        window.view = View.DOWNLOADS
        window.status_bar.set_message("")
        window.update_chrome()
        window.input.clear_held()
        self.changed()
        event = next((item for item in self.entries if item.id == self.return_action_id), None)
        self.return_action_id = None
        if event is not None:
            self.open_actions(event, focus_details=True)
        else:
            self.restore_history_focus()

    def restore_history_focus(self):
        self.return_to_row()
        self.viewport.add_tick_callback(self.restore_row_visibility)

    def restore_row_visibility(self, *_):
        def reveal():
            row = self.list.get_selected_row()
            if self.window.view == View.DOWNLOADS and row is not None:
                self.viewport.scroll_to(row, None)
            return False

        # Refreshed rows may not have an allocation until the next frame.
        GLib.idle_add(reveal, priority=GLib.PRIORITY_LOW)
        return False

    def scrolled(self, adjustment):
        self.update_artwork()
        if (self.more and self.scroll.get_mapped() and self.window.view == View.DOWNLOADS
                and adjustment.get_value() + adjustment.get_page_size() >= adjustment.get_upper() - 200
                and not self.window.tasks.pending("download-history")):
            self.load_history(extend=True)

    def artwork_after_layout(self, *_):
        # A short history can gain rows without changing the scroll adjustment.
        GLib.idle_add(self.update_artwork)
        return False

    def artwork_range(self):
        if not self.scroll.get_mapped() or not self.covers:
            return range(0)
        adjustment = self.scroll.get_vadjustment()
        top = int(adjustment.get_value())
        bottom = top + int(adjustment.get_page_size())
        buffer = 0 if self.window.library_grid.fetch_covers else ARTWORK_BUFFER
        first = self.list.get_row_at_y(max(0, top - buffer))
        if first is None:  # Rows have not been allocated yet.
            return range(0)
        last = self.list.get_row_at_y(bottom - 1 + buffer)
        return range(first.get_index(), last.get_index() + 1 if last else len(self.covers))

    def update_artwork(self, *_):
        indices = self.artwork_range()
        # Cells survive transfer reordering, but their indices can change.
        visible = {self.list.get_row_at_index(index) for index in indices}
        for cell in self.painted_cells - visible:
            cell.set_cover(None)
        self.painted_cells.intersection_update(visible)
        self.artwork.load(self.window.client, self.covers, indices, fetch_covers=self.window.library_grid.fetch_covers,
                          repair=self.window.library_grid.repair_covers)
        return False

    def set_cover(self, rows, index, texture, canceled):
        if rows is self.covers and not canceled.is_set():
            rows[index]["cover"] = texture
            cell = self.list.get_row_at_index(index)
            cell.set_cover(texture)
            self.painted_cells.add(cell)

    def progress(self, transfer):
        if self.window.view != View.DOWNLOADS or transfer.history_id not in self.progress_cells:
            return
        # History can commit before the transfer worker returns to GTK.
        if not any(event.id == transfer.history_id and event.state == "active" for event in self.entries):
            return
        size, status = self.progress_cells[transfer.history_id]
        if transfer.total is not None:
            size.set_text(format_size(transfer.total))
        if transfer.canceling:
            status.set_text("Canceling…")
        elif getattr(transfer, "downloading_media", False):
            status.set_text("Media…")
        elif transfer.verifying is not None:
            status.set_text(f"Verifying {transfer.verifying:.0%}")
        elif transfer.total:
            status.set_text(f"{min(100, 100 * transfer.received // transfer.total)}%")
        if self.refresh_actions_popup is not None:
            self.refresh_actions_popup()

    def can_cancel(self, event):
        job = self.window.download_manager.find(self.window.client, event.rom_id)
        return (event.state in ("active", "queued") and job is not None
                and job.history_id == event.id and not job.canceling)

    def cancel(self, event):
        if self.can_cancel(event):
            self.window.download_manager.cancel_game(event.rom_id)

    def retry(self, event):
        if event.state == "failed" and self.client is self.window.client and event in self.entries:
            self.window.download_manager.retry(event)

    def edit_history(self, client, event_id=None):
        window = self.window
        clearing = event_id is None

        def current_session():
            return self.client is client and window.client is not None and window.client is client

        if not current_session():
            return

        def write():
            if not current_session():
                return
            if clearing:
                window.inventory.history.clear()
            else:
                window.inventory.history.dismiss(event_id)

        def written(_):
            if clearing:
                self.more = False
                self.apply_entries(window.download_manager.with_queue(client, []))
                if window.view == View.DOWNLOADS:
                    self.focus_first()
            else:
                self.apply_entries([event for event in self.entries if event.id != event_id])
            # Replace any page read before the commit, including an in-flight extension.
            self.changed()

        action = "clear download history" if clearing else "dismiss transfer"
        # Each edit needs its own completion, but closing the window discards them all.
        window.tasks.run(write, written, executor=window.download_manager.history_writes,
                         key=object(), accepts=current_session,
                         on_error=lambda error: window.status_bar.set_message(f"Could not {action}: {error}"))

    def dismiss(self, event):
        if event.state == "failed":
            self.edit_history(self.client, event.id)

    def confirm_remove(self, client, event):
        self.window.dialogs.confirm(
            "Remove from Download History?",
            f"Only the history entry for “{event.title}” will be removed. Installed files won’t change.",
            lambda: self.edit_history(client, event.id), confirm_label="_Remove", destructive=True,
        )

    def confirm_clear_history(self):
        window = self.window
        if window.view != View.DOWNLOADS or not self.entries:
            return
        client = self.client

        window.dialogs.confirm(
            "Clear Download History?",
            "Installed games won’t be removed. Running and queued downloads will continue.",
            lambda: self.edit_history(client), confirm_label="Clear _History", destructive=True,
        )

    def empty_focus_target(self):
        nav = self.window.navigation
        return nav.sidebar_button if nav.split.get_collapsed() else nav.rows[View.DOWNLOADS]

    def focus_first(self):
        if (row := self.list.get_row_at_index(0)) is not None:
            self.list.select_row(row)
            row.grab_focus()
        else:
            self.empty_focus_target().grab_focus()

    def move(self, direction):
        row = self.list.get_selected_row()
        if self.window.get_focus() == self.clear_history_button:
            if direction == "up":
                self.return_to_row()
        elif row is None or (row.get_index() == 0 and direction == "up"):
            self.window.navigation.focus_sidebar()
        elif direction == "right" and row.dismiss_button.get_visible():
            row.dismiss_button.grab_focus()
        elif direction == "left" and self.window.get_focus() == row.dismiss_button:
            row.grab_focus()
        elif direction in ("up", "down"):
            position = row.get_index() + (-1 if direction == "up" else 1)
            if (target := self.list.get_row_at_index(position)) is not None:
                self.list.select_row(target)
                target.grab_focus()
            elif direction == "down" and self.more:
                if not self.window.tasks.pending("download-history"):
                    self.load_history(extend=True)
            elif direction == "down" and self.clear_history_button.get_sensitive():
                self.clear_history_button.grab_focus()

    def activate(self):
        focus = self.window.get_focus()
        if focus == self.clear_history_button:
            self.confirm_clear_history()
        elif isinstance(focus, Gtk.Button) and focus.is_ancestor(self.list):
            focus.emit("clicked")
        elif (event := self.selection) is not None:
            self.open_entry(event)

    def close(self):
        self.artwork.close()
