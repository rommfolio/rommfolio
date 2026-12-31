"""Game details, recorded installation state and removal confirmation."""
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import PurePosixPath

from ..config import read_config
from ..library.destinations import require_selection
from ..library.download_queue import MediaBatch
from ..library.filesystem import library_free_space
from ..library.local_library import (
    RemovalPreview,
    installation_folder,
    preview_removal,
    remove,
    remove_media,
)
from ..library.media_formats import es_de
from ..library.preflight import format_size
from ..library.results import InstallationStatus
from ..library.verification import matches_rom
from ..romm.catalogue import catalogue_availability
from ..romm.filters import STATUS_CHOICES
from .game_list import FORMATS, catalogue_notice
from .gtk import Adw, Gio, GLib, Gtk, Pango
from .images import artwork_loader
from .inspection import STATUS, GameDetail, inspect_game, inspect_local, recorded_paths
from .screenshots import ScreenshotStrip
from .views import View


def launch_folder(window, entry, selection):
    # Keep the lock and directory descriptor on the worker until GTK finishes.
    done = Future()

    def opened(launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as exc:
            if not (exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    or exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.CANCELLED)
                    or exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                done.set_exception(OSError(exc.message))
                return
        done.set_result(None)

    def launch(folder):
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder)))
            launcher.launch(window, None, opened)
        except Exception as exc:
            done.set_exception(exc)

    with installation_folder(window.inventory, entry, selection=selection) as folder:
        window.tasks.post(launch, folder)
        window.tasks.wait_for_ui(done)


def release_date(value):
    if type(value) is int and value:
        try:
            day = datetime.fromtimestamp(value / 1000, UTC).date()
        except (OverflowError, OSError, ValueError):
            pass
        else:
            return f"{day:%B} {day.day}, {day.year}"
    return "—"


def metadata_names(values):
    # Older RomM versions can return provider objects instead of plain names.
    names = [value.get("name") if isinstance(value, dict) else value for value in values or ()]
    return ", ".join(dict.fromkeys(name for name in names if isinstance(name, str) and name)) or "—"


def detail_files(detail):
    if detail.local:
        return [(member.path, member.size) for member in detail.local.members]
    game = detail.game
    files = game.get("files") or []
    root = PurePosixPath(game.get("fs_path") or "", game["fs_name"])
    rows = []
    for file in files:
        name = file.get("file_name") or "Unnamed file"
        folder = PurePosixPath(file.get("file_path") or "")
        if folder.is_relative_to(root):
            name = str(folder.relative_to(root) / name)
        rows.append((name, file.get("file_size_bytes")))
    return rows


class GameDetailView:
    def __init__(self, window):
        self.window = window
        self.cover_loader = None
        self.current: GameDetail | None = None
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          margin_start=24, margin_end=24, margin_top=12, margin_bottom=12)
        self.scroll = Gtk.ScrolledWindow(child=content, vexpand=True, focusable=True,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.widget = Adw.BreakpointBin(child=self.scroll, width_request=320, height_request=120)
        self.title = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                               accessible_role=Gtk.AccessibleRole.HEADING, justify=Gtk.Justification.CENTER)
        self.title.add_css_class("title-1")
        self.notice = catalogue_notice()
        self.notice.set_max_width_chars(60)
        self.notice.set_halign(Gtk.Align.CENTER)
        content.append(self.notice)
        content.append(self.title)
        overview = Gtk.Box(spacing=10)
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        compact.add_setter(overview, "orientation", Gtk.Orientation.VERTICAL)
        self.widget.add_breakpoint(compact)
        content.append(overview)
        self.cover = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        slot = Gtk.Box(width_request=64, height_request=176)
        self.artwork = Gtk.Overlay(child=slot, visible=False)
        self.artwork.add_overlay(Gtk.AspectFrame(ratio=1, obey_child=False, child=self.cover))
        cover_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True,
                               valign=Gtk.Align.CENTER)
        cover_column.append(self.artwork)
        overview.append(cover_column)
        table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                        halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        key_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.fields = {}
        for name in ("Release date", "Developer", "Publisher", "Language", "Rating",
                     "Genre", "Players", "HLTB", "Status", "Size"):
            row = Gtk.Box(spacing=12)
            key = Gtk.Label(label=name, xalign=0)
            key.add_css_class("heading")
            key_column.add_widget(key)
            value = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              width_chars=6, max_width_chars=42)
            row.append(key)
            row.append(value)
            table.append(row)
            self.fields[name] = value
        overview.append(table)
        self.screenshots = ScreenshotStrip(window)
        content.append(self.screenshots.widget)
        self.description = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True,
                                     halign=Gtk.Align.CENTER, xalign=0, max_width_chars=76, margin_top=8)
        content.append(self.description)
        self.files = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                             visible=False)
        files_heading = Gtk.Label(label="Files", xalign=0)
        files_heading.add_css_class("heading")
        self.files.append(files_heading)
        self.file_list = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                   max_width_chars=76)
        self.files.append(self.file_list)
        content.append(Adw.Clamp(child=self.files, maximum_size=680))
        self.downloaded = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, visible=False)
        tick = Gtk.Label(label="✓", accessible_role=Gtk.AccessibleRole.PRESENTATION)
        tick.add_css_class("rommfolio-downloaded-badge")
        self.downloaded.append(tick)
        downloaded_label = Gtk.Label(label=STATUS["installed"])
        downloaded_label.add_css_class("heading")
        self.downloaded.append(downloaded_label)
        self.status = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                halign=Gtk.Align.CENTER, max_width_chars=76, visible=False)
        content.append(self.status)

        action_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=32, hexpand=True,
                                 halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        action_column.append(self.downloaded)
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.download_button = Gtk.Button(use_underline=True, label="_Download…")
        self.download_button.add_css_class("suggested-action")
        self.download_button.connect("clicked", lambda *_: self.confirm_download())
        download_row = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner(visible=False)
        download_row.append(self.spinner)
        self.download_button.set_hexpand(True)
        download_row.append(self.download_button)
        self.cancel_button = Gtk.Button(label="_Cancel", use_underline=True, visible=False)
        self.cancel_button.connect("clicked", lambda *_: window.download_manager.cancel_game(self.current.game["id"]))
        download_row.append(self.cancel_button)
        actions.append(download_row)
        self.open_folder_button = Gtk.Button(use_underline=True, label="_Open Folder", visible=False)
        self.open_folder_button.connect("clicked", lambda *_: self.open_folder())
        actions.append(self.open_folder_button)
        self.remove_button = Gtk.Button(use_underline=True, label="Re_move Local Files…")
        self.remove_button.connect("clicked", lambda *_: window.removal_view.show())
        actions.append(self.remove_button)
        self.remove_media_button = Gtk.Button(use_underline=True, label="Remove Medi_a…", visible=False)
        self.remove_media_button.connect("clicked", lambda *_: self.confirm_remove_media())
        actions.append(self.remove_media_button)
        self.buttons = (self.download_button, self.cancel_button,
                        self.open_folder_button, self.remove_button, self.remove_media_button)
        action_column.append(actions)
        overview.append(action_column)

    def action_buttons(self):
        return [button for button in self.buttons
                if button.get_visible() and button.get_sensitive()]

    def invalidate_local_library(self):
        self.current = None
        for button in self.buttons:
            button.set_sensitive(False)
            button.set_visible(False)

    def activate(self):
        window = self.window
        focus = window.get_focus()
        if focus in self.screenshots.controls():
            focus.emit("clicked")
            return
        buttons = self.action_buttons()
        if buttons:
            (focus if focus in buttons else buttons[0]).emit("clicked")

    def open_folder(self):
        window = self.window
        if window.view != View.DETAIL or not self.open_folder_button.get_visible():
            return
        entry = self.current.local
        selection = self.current.selection

        window.tasks.run(lambda: launch_folder(window, entry, selection), lambda _: None,
                         on_error=lambda error: window.status_bar.set_message(f"Unable to open folder: {error}"),
                         library_bound=True,
                         accepts=lambda: window.view == View.DETAIL and self.current is not None
                         and self.current.local is entry)

    def confirm_remove_media(self):
        window, detail = self.window, self.current
        title = detail.game.get("name") or detail.game["fs_name"]

        def start():
            if window.view != View.DETAIL or self.current is not detail or window.download_manager.active:
                return

            def work():
                return remove_media(window.inventory, detail.game["id"], selection=detail.selection,
                                    config_file=window.config_file)

            def finished(message):
                self.render_installation(detail)
                window.status_bar.set_message(message)

            window.request(work, finished, changes_inventory=True, loading="Removing media…")

        window.dialogs.confirm("Remove Media?",
                               f"Remove unchanged managed media for {title}? Installed games, their entries, "
                               "saves and edited files will stay.",
                               start, confirm_label="_Remove", destructive=True)

    def confirm_download(self):
        window = self.window
        if window.view != View.DETAIL or not self.download_button.get_sensitive():
            return
        detail = self.current
        downloads = window.download_manager
        if downloads.is_downloading(detail.game):
            window.downloads_view.reveal(detail.game["id"])
            return
        title = detail.game.get("name") or detail.game["fs_name"]

        def start():
            if window.view == View.DETAIL and self.current is detail and not downloads.is_downloading(detail.game):
                downloads.activate()

        question = f"Download {title} to your ROM library?"
        size = detail.game.get("fs_size_bytes")
        if size is None:
            sizes = [file.get("file_size_bytes") for file in detail.game.get("files") or ()]
            if sizes and all(type(value) is int and value >= 0 for value in sizes):
                size = sum(sizes)

        def message(config=None, free=None):
            body = question
            if config is not None and es_de(config):
                body += "\nClose ES-DE first for immediate updates."
            body += f"\n\nGame size: {format_size(size)}"
            return body + f"\nAvailable space: {format_size(free)}"

        dialog = window.dialogs.confirm("Download Game?", message(), start, confirm_label="_Download")
        if dialog is None or detail.selection is None:
            return

        def read_space():
            config = free = None
            with suppress(OSError, ValueError):
                config = read_config(window.config_file)
            with suppress(OSError, ValueError):
                free = library_free_space(require_selection(window.inventory, detail.selection))
            return message(config, free)

        window.tasks.run(read_space, dialog.set_body,
                         on_error=lambda _: None, key="download-space", library_bound=True,
                         accepts=lambda: window.dialogs.active is dialog)

    def open(self, rom_id):
        window = self.window
        window.request(lambda: self.inspect(rom_id, window.inventory.selection()), self.show_inspection,
                       loading="Loading game details…")

    def show_inspection(self, detail):
        self.show(detail)
        self.load_metadata(detail)

    def load_metadata(self, detail):
        if (detail.available is not True or self.window.connection_view.unavailable
                or detail.game.get("platform_id") in self.window.hidden_platforms):
            return
        # Live enrichment must never block local management or replace recorded files.
        window = self.window
        client = window.client

        rom_id = detail.game["id"]

        def loaded(metadata):
            if not matches_rom(metadata, rom_id):
                return
            self.current = replace(detail, game=detail.game | metadata)
            self.render_metadata(self.current)

        window.tasks.run(lambda: client.api(f"roms/{rom_id}"), loaded,
                         on_error=lambda _: None, key="game-metadata", library_bound=True,
                         accepts=lambda: window.view == View.DETAIL and self.current is detail
                         and window.client is client)

    def refresh_availability(self):
        window = self.window
        current = self.current
        if current is None or current.local is None:
            return
        client = window.client

        def loaded(available):
            if available == self.current.available:
                return
            self.current = GameDetail.recorded(current.local, current.selection, available)
            self.notice.set_visible(available is False)
            self.render_metadata(self.current)
            if window.view == View.DETAIL:
                self.load_metadata(self.current)

        def availability():
            return catalogue_availability(client, current.local.rom_id, current.local.platform_id)

        window.tasks.run(availability, loaded,
                         key="detail-availability", library_bound=True,
                         accepts=lambda: window.view in (View.DETAIL, View.CONFIRM_REMOVE)
                         and window.client is client and self.current is not None
                         and self.current.local is current.local)

    def refresh_installation(self):
        """Reconcile an open detail after recovery without navigating or fetching metadata."""
        window, current = self.window, self.current
        if current is None or current.local is None:
            return
        client = window.client
        platform = self.platform_for(current.game)

        def fetch():
            return inspect_local(window.inventory, window.settings_file,
                                 current.game, current.selection, platform)

        def loaded(updated):
            if updated.result.status is InstallationStatus.ERROR:
                window.connection_view.warn(updated.result.message)
            elif updated.local != current.local:
                self.current = replace(updated, available=current.available)
                self.render_installation(self.current)
                window.games_view.update_badge(current.game["id"], updated.local, updated.result.status)

        window.tasks.run(fetch, loaded, key="detail-installation", library_bound=True,
                         accepts=lambda: window.view == View.DETAIL and window.client is client
                         and self.current is current, on_error=window.connection_view.warn)

    def show(self, detail: GameDetail):
        window = self.window
        game = detail.game
        local = detail.local
        window.library_grid.artwork.stop()
        self.current = detail
        window.view = View.DETAIL
        window.status_bar.set_message("")
        if window.navigation.detail_return == View.GAMES:
            position = window.games_view.update_badge(game["id"], local, detail.result.status)
            if position is not None:
                window.library_grid.selection.set_selected(position)
        self.render_installation(detail)
        window.update_chrome()
        self.scroll.grab_focus()
        self.description.select_region(0, 0)
        self.scroll.get_vadjustment().set_value(0)

    def inspect(self, rom_id, selection, *, history=None):
        window = self.window
        return inspect_game(window.inventory, window.settings_file, window.client, rom_id, selection,
                            offline=window.connection_view.unavailable, history=history,
                            platform_for=self.platform_for, hidden=window.hidden_platforms)

    def platform_for(self, game, *, from_history=False):
        window = self.window
        position = window.games_view.listing.platform_pos
        if not from_history and window.navigation.detail_return == View.GAMES and position is not None:
            platform_id = window.platforms[position]["id"]
        else:
            platform_id = game.get("platform_id")
        if platform_id is not None:
            return next((p for p in window.platforms_view.latest_platforms if p["id"] == platform_id), None)
        return None

    def render_installation(self, detail):
        downloads = self.window.download_manager
        job = downloads.find(self.window.client, detail.game["id"])
        active = job is not None
        can_remove = (downloads.active is None and detail.local is not None
                      and detail.local.state not in ("unavailable", "pending", "removing"))
        offline = self.window.connection_view.unavailable
        available = (not offline and not isinstance(downloads.active, MediaBatch) and detail.available is not False
                     and detail.result.status is not InstallationStatus.UNAVAILABLE
                     and detail.game.get("platform_id") not in self.window.hidden_platforms)
        can_download = active or (available and (detail.result.status is InstallationStatus.READY or detail.retryable))
        self.notice.set_visible(detail.available is False)
        self.render_metadata(detail)
        local_copy = detail.local is not None or detail.result.status is InstallationStatus.INSTALLED
        installed = (detail.local.state == "installed" if detail.local else
                     detail.result.status is InstallationStatus.INSTALLED)
        self.downloaded.set_visible(installed)
        ready = detail.result.status is InstallationStatus.READY
        self.status.set_text("Downloads require a connection." if ready and offline else detail.result.message)
        self.status.set_visible(not active and not installed and (not ready or bool(offline)))
        can_open_folder = bool(installed and detail.local and detail.local.members)
        self.open_folder_button.set_visible(can_open_folder)
        self.open_folder_button.set_sensitive(can_open_folder)
        self.remove_media_button.set_sensitive(downloads.active is None)
        self.remove_media_button.set_visible(False)
        if local_copy and downloads.active is None and detail.selection is not None:
            window = self.window
            window.tasks.run(lambda: window.inventory.has_media(detail.game["id"]),
                             self.remove_media_button.set_visible, key="detail-media", library_bound=True,
                             accepts=lambda: window.view == View.DETAIL and self.current is detail
                             and downloads.active is None, on_error=window.connection_view.warn)
        self.remove_button.set_visible(local_copy)
        self.remove_button.set_sensitive(can_remove)
        self.download_button.set_visible(active or not local_copy)
        self.spinner.set_visible(active)
        self.spinner.set_spinning(active)
        self.cancel_button.set_visible(active)
        self.cancel_button.set_sensitive(active and not job.canceling)
        label = "_Retry…" if detail.retryable else "_Download…"
        if active:
            label = "Downloading…" if job is downloads.active else "Queued"
        self.download_button.set_label(label)
        self.download_button.set_sensitive(can_download)
        if active:
            self.download_button.remove_css_class("suggested-action")
        else:
            self.download_button.add_css_class("suggested-action")

    def render_metadata(self, detail):
        game = detail.game
        metadata = game.get("metadatum") or {}
        hltb = game.get("hltb_metadata") or {}
        title = detail.local.title if detail.local else game.get("name") or game["fs_name"]
        regions = FORMATS["regions"](game.get("regions"))
        self.title.set_text(title if regions == "—" else f"{title} [{regions}]")
        description = game.get("summary") or ""
        self.description.set_text(description)
        self.description.set_visible(bool(description))

        self.cover.set_paintable(None)
        self.artwork.set_visible(False)
        if self.cover_loader is None:
            def show_cover(rows, index, texture, cancel):
                if not cancel.is_set() and self.current is rows[index]["detail"]:
                    self.cover.set_paintable(texture)
                    self.artwork.set_visible(texture is not None)

            self.cover_loader = artwork_loader(self.window.tasks.post, show_cover, edge=1280, workers=1)
            self.widget.connect("unmap", lambda *_: self.cover_loader.stop())
        row = {"id": game["id"], "path": game.get("path_cover_small"), "detail": detail,
               "available": detail.available}
        self.cover_loader.load(self.window.client, [row],
                               fetch_covers=detail.available and self.window.library_grid.fetch_covers,
                               repair=detail.available and self.window.connection_view.artwork_ready)
        self.screenshots.set_images(self.window.client, game.get("id"), game.get("merged_screenshots"), title)

        user = game.get("rom_user") or {}
        statuses = [label for key, label in STATUS_CHOICES.items()
                    if key == user.get("status") or (key in ("backlogged", "now_playing") and user.get(key))]
        rating = FORMATS["average_rating"](metadata.get("average_rating"))
        rows = {
            "Release date": release_date(metadata.get("first_release_date")),
            "Developer": metadata_names(metadata.get("developers") or game.get("developers")),
            "Publisher": metadata_names(metadata.get("publishers") or game.get("publishers")),
            "Language": metadata_names(game.get("languages")),
            "Rating": f"{rating}/100" if rating != "—" else rating,
            "Genre": metadata_names(metadata.get("genres")),
            "Players": metadata.get("player_count") or "—",
            "HLTB": FORMATS["hltb_main_story"](hltb.get("main_story")),
            "Status": ", ".join(statuses) or "—",
            "Size": format_size(sum(member.size for member in detail.local.members)
                                if detail.local else game.get("fs_size_bytes")),
        }
        for name, value in rows.items():
            self.fields[name].set_text(value)
        files = detail_files(detail)
        self.files.set_visible(bool(files))
        self.file_list.set_text("\n".join(f"{name} — {format_size(size)}" for name, size in files))

    def show_download_canceling(self):
        self.cancel_button.set_sensitive(False)


class RemovalPage:
    """Keep the decision buttons reachable while reviewing a long manifest."""

    def __init__(self, confirm_label):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                       margin_start=16, margin_end=16, margin_top=16, margin_bottom=16)
        self.widget = Adw.Clamp(child=page, maximum_size=680)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.scroll = Gtk.ScrolledWindow(child=content, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        page.append(self.scroll)

        def paragraph(style=None):
            label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            if style:
                label.add_css_class(style)
            content.append(label)
            return label

        self.title = paragraph("title-2")
        self.explanation = paragraph()
        self.folders = paragraph()
        self.heading = paragraph("heading")
        self.preview = paragraph()
        buttons = Adw.WrapBox(child_spacing=8, line_spacing=8, align=1.0)
        self.cancel_button = Gtk.Button(use_underline=True, label="_Cancel")
        self.confirm_button = Gtk.Button(use_underline=True, label="_" + confirm_label)
        self.confirm_button.add_css_class("destructive-action")
        buttons.append(self.cancel_button)
        buttons.append(self.confirm_button)
        page.append(buttons)

    def render(self, preview):
        entry = preview.entry
        self.title.set_text(f"Remove Local Files for {entry.title}?")
        files = "ROM and media files" if preview.media else "ROM files"
        self.explanation.set_text(
            f"Only local {files} matching their recorded fingerprints will be deleted. "
            "Modified files, saves, unrelated files and the server ROM will not change. "
            "Close ES-DE first. With ES-DE selected, matching gamelist entries including play history will be removed.")
        rom_root = preview.display_root or PurePosixPath(entry.root)
        folders = "Empty game and platform folders may be removed."
        if preview.empty_platform is not None:
            platform = rom_root / preview.empty_platform.relative_to(entry.root)
            folders = ("Empty game folders may be removed. The platform folder will also be removed "
                       f"if it is empty afterward:\n{platform}")
        self.folders.set_text(folders)
        self.heading.set_text(f"Recorded Files ({len(entry.members) + len(preview.media)})")
        paths = recorded_paths(entry, rom_root)
        if preview.media:
            paths += "\n\nManaged media (unchanged files only):\n"
            paths += "\n".join(str((preview.display_media_root or root) / member.path)
                               for root, member in preview.media)
        self.preview.set_text(paths)
        self.scroll.get_vadjustment().set_value(0)

    def move(self, direction):
        if direction in ("left", "right"):
            (self.confirm_button if direction == "right" else self.cancel_button).grab_focus()
        else:
            adjustment = self.scroll.get_vadjustment()
            step = adjustment.get_step_increment()
            adjustment.set_value(adjustment.get_value() + (step if direction == "down" else -step))


class RemovalView(RemovalPage):
    def __init__(self, window):
        super().__init__("Remove Local Files")
        self.window = window
        self.pending: RemovalPreview | None = None
        self.cancel_button.connect("clicked", lambda *_: window.navigation.back())
        self.confirm_button.connect("clicked", lambda *_: self.perform())
        # Crossing a split-view breakpoint remaps the page and can advance
        # focus to the destructive action during allocation.
        self.cancel_button.connect("map", lambda button: button.add_tick_callback(self.focus_cancel))

    def focus_cancel(self, button, _):
        button.grab_focus()
        return False

    def show(self):
        window = self.window
        if window.view != View.DETAIL or not window.detail_view.remove_button.get_sensitive():
            return
        entry = window.detail_view.current.local
        selection = window.detail_view.current.selection
        message = window.status_bar.get_message()

        def show_preview(preview):
            self.pending = preview
            self.render(preview)
            window.view = View.CONFIRM_REMOVE
            window.status_bar.set_message(message)
            window.update_chrome()
            self.cancel_button.grab_focus()
            window.input.clear_held()

        def inspect_preview():
            return preview_removal(window.inventory, entry, selection=selection,
                                   settings_file=window.settings_file, platforms=window.platforms)

        window.request(inspect_preview, show_preview, loading="Checking local files…")

    def perform(self):
        window = self.window
        if window.view != View.CONFIRM_REMOVE:
            return
        preview = self.pending
        if preview is None:
            return

        detail = window.detail_view
        previous = detail.current

        progress = window.status_bar.reporter(window.tasks)

        def remove_copy():
            message = remove(window.inventory, preview, settings_file=window.settings_file, config_file=window.config_file,
                             platforms=window.platforms, progress=progress)
            # Re-read the inventory even after a partial removal. Never wait for RomM.
            updated = inspect_local(window.inventory, window.settings_file, previous.game,
                                    preview.selection, detail.platform_for(previous.game))
            return message, replace(updated, available=previous.available)

        def finished(result):
            message, updated = result
            detail.show(updated)
            window.status_bar.set_message(message)

        window.request(remove_copy, finished, changes_inventory=True, loading="Removing local files…")
