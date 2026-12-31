"""Coordinate Rommfolio's views, navigation, session and background operations."""
import json
import logging
from pathlib import Path

from ..config import write_config
from ..library.inventory import IncompatibleInventory, Inventory
from ..romm.client import RommClient
from .connection import ConnectionView
from .controller_keyboard import ControllerKeyboard
from .detail import GameDetailView, RemovalView
from .dialogs import WindowDialogs
from .download_manager import DownloadManager
from .downloads import DownloadsView
from .folders import FolderSettings
from .games import GamesView
from .grid import BatchInfo, LibraryGrid
from .gtk import Adw, Gdk, Gio, GLib, Gtk, Pango
from .input import WindowInput
from .navigation import Navigation
from .platform_settings import PlatformSettings
from .platforms import INSTALLED_GAMES, Platforms
from .settings import SETTINGS_MAX_WIDTH, SETTINGS_MIN_WIDTH, SettingsView
from .startup import restore_session
from .status import StatusBar
from .tasks import BackgroundTasks
from .views import View


class Library(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Rommfolio",
                         default_width=1060, default_height=740, width_request=420, height_request=480)
        self.state_file = Path(GLib.get_user_state_dir()) / "rommfolio/window.json"
        self.client = None
        self.platforms = []
        self.hidden_platforms = set()
        self.download_manager = DownloadManager(self)
        self.view = None
        self.tasks = BackgroundTasks(GLib.idle_add)
        self.navigation = Navigation(self)
        self.controller_keyboard: ControllerKeyboard | None = None
        self.dialogs = WindowDialogs(self)

        config_dir = Path(GLib.get_user_config_dir()) / "rommfolio"
        self.settings_file = config_dir / "platform-folders.json"
        self.rom_root = None
        self.config_file = config_dir / "config.json"
        self.games_view = GamesView(self)
        self.platforms_view = Platforms(self)

        self.library_grid = LibraryGrid(self.open_row, self.browse_client, self.games_view.listing.load_batch, self.tasks.post,
                                        self.games_view.list_sort_changed)
        self.games_view.watch_game_position(self.library_grid)
        grid_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.library_grid.widget.set_hexpand(True)
        grid_content.append(self.library_grid.widget)
        grid_content.append(self.games_view.letter_rail.widget)
        self.connection_view = ConnectionView(self)
        self.platform_settings = PlatformSettings(self)
        self.folder_settings = FolderSettings(self)
        shared_settings = dict(
            choose_folder=self.folder_settings.choose_folder,
            on_frontend=self.platform_settings.save_frontend,
            on_media_format=self.platform_settings.save_media_format,
            on_media_types=self.platform_settings.save_media_types,
            on_media=self.folder_settings.choose_media,
            on_es_de_folder=self.platform_settings.choose_es_de_folder,
            on_startup_updates=self.platform_settings.startup_updates,
            on_mapping=self.folder_settings.save_folder,
            on_screenshot_limit=self.platform_settings.save_screenshot_limit,
            on_download_speed=self.platform_settings.save_download_speed,
            on_verify_downloads=self.platform_settings.save_verify_downloads,
            on_history_retention=self.platform_settings.save_history_retention,
            on_button_prompts=self.platform_settings.save_button_prompts,
            on_rescan=self.folder_settings.rescan,
            on_recover=self.folder_settings.retry_recovery,
        )
        self.setup_view = SettingsView("Setup", on_continue=self.folder_settings.finish_setup, **shared_settings)
        self.settings_view = SettingsView(
            None, **shared_settings,
            on_apply_pending=self.platform_settings.apply_pending,
            on_refresh_gamelists=lambda: self.download_manager.start_media(True, gamelists=True),
            on_download_media=self.download_manager.start_media,
            on_change=self.platform_settings.save_visibility,
            on_download_all_covers=self.platform_settings.save_download_all_covers,
            connection=self.connection_view,
        )
        self.detail_view = GameDetailView(self)
        self.removal_view = RemovalView(self)

        self.stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        starting = Adw.StatusPage()
        self.stack.add_named(starting, "starting")
        self.stack.add_named(self.connection_view.sync_panel, "sync")
        games = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        games.append(self.games_view.controls)
        games.append(grid_content)
        split = self.games_view.filters.split
        split.set_content(games)
        pane = Adw.BreakpointBin(child=split, width_request=320, height_request=200, vexpand=True)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 740sp"))
        narrow.add_setter(split, "collapsed", True)
        pane.add_breakpoint(narrow)
        self.stack.add_named(pane, "grid")
        for name, component in (
            ("connect", self.connection_view), ("setup", self.setup_view),
        ):
            self.stack.add_named(component.widget, name)
        # Adw's dialog host installs a close-request handler during construction.
        # It would dismiss the visible dialog before we can ask about active work.
        from gi.repository import GObject
        signal = GObject.signal_lookup("close-request", Gtk.Window)
        host_handler = GObject.signal_handler_find(self, GObject.SignalMatchType.ID, signal, 0, None, None, None)
        if host_handler:
            self.handler_block(host_handler)
        self.connect("close-request", self.close_requested)
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        toolbar = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        header = Adw.HeaderBar()
        decorations = self.get_settings().get_property("gtk-decoration-layout")
        if decorations and "icon" in decorations:
            # Keep the desktop's window controls, but omit the application icon.
            header.set_decoration_layout(":".join(
                ",".join(item for item in side.split(",") if item != "icon")
                for side in decorations.split(":")))
        toolbar.add_top_bar(header)
        self.downloads_view = DownloadsView(self)
        self.navigation.append_to(header, layout)
        self._restore_window_state()
        toolbar.set_content(self.navigation.split)
        self.status_bar = StatusBar(self.download_manager.request_cancel,
                                    self.navigation.open_preferences,
                                    self.navigation.problems.refresh, self.settings_view)
        # The download manager permits one active transfer, including preparation.
        self.status_bar.transfer.bind_property("visible", self.navigation.transfer_count, "visible")
        self.status_bar.cancel_scan.connect("clicked", lambda _: self.folder_settings.cancel_folder_scan())
        self.status_bar.changes.connect("button-clicked", lambda _: self.connection_view.review_changes())
        self.connect("realize", lambda window: window.get_surface().connect("layout", self.resize_pages))
        self.settings_view.dialog.connect("closed", self.platform_settings.closed)
        self.settings_view.dialog.connect("close-attempt", lambda _: self.folder_settings.cancel_folder_scan())
        layout.prepend(self.status_bar.widget)
        layout.append(self.navigation.history)
        self.status_bar.overlay.set_child(toolbar)
        self.set_content(self.status_bar.overlay)
        self.stack.set_visible_child_name("starting")

        self.input = WindowInput(self)
        self.stack.connect("notify::visible-child-name", self.update_chrome)
        self.update_chrome()
        self._open_inventory(starting)

    def resize_pages(self, _surface, width, height):
        # Leave room for Connect and the token hint in short windows.
        compact = height < Adw.LengthUnit.to_px(Adw.LengthUnit.SP, 560, self.get_settings())
        self.connection_view.widget.set_icon_name(None if compact else "network-server-symbolic")
        content_width = max(SETTINGS_MIN_WIDTH, min(SETTINGS_MAX_WIDTH, round(width * 0.6)))
        self.setup_view.widget.set_maximum_size(content_width)
        self.settings_view.dialog.set_content_width(content_width)

    def _restore_window_state(self):
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(state, dict):
            return
        destination = state.get("destination")
        nav = self.navigation
        if type(destination) is int or destination in (INSTALLED_GAMES, View.GAMES.value, View.DOWNLOADS.value):
            nav.last_library = destination
            selected = state.get("selected_game")
            if type(selected) is int and 0 < selected < 2**63:
                nav.initial_game = selected
        nav.sidebar_hidden = state.get("sidebar_hidden") is True
        fraction = state.get("sidebar_fraction")
        if type(fraction) in (int, float) and 0 < fraction < 1:
            nav.split.set_sidebar_width_fraction(fraction)
            nav.sidebar_resized = True
        controls = self.games_view.sort_controls
        sort = state.get("sort")
        if isinstance(sort, str) and sort in controls.mode_menu.options:
            controls.set_preferences(sort, state.get("descending") is True)
        width, height = state.get("width"), state.get("height")
        if all(type(n) is int and 0 < n <= GLib.MAXINT for n in (width, height)):
            self.set_default_size(width, height)
        if state.get("maximized") is True:
            self.maximize()

    def _save_window_state(self):
        # GTK retains the pre-snap default size. Use the allocated content size
        # for tiled windows, but keep the normal size when maximized or fullscreen.
        width, height = self.get_default_size()
        surface = self.get_surface()
        if (surface and surface.get_state() & Gdk.ToplevelState.TILED
                and not self.is_maximized() and not self.is_fullscreen()):
            width, height = self.get_width(), self.get_height()
        nav = self.navigation
        sort, descending = self.games_view.sort_controls.preferences
        state = {"width": width, "height": height, "maximized": self.is_maximized(),
                 "sidebar_hidden": nav.sidebar_hidden, "sort": sort, "descending": descending}
        if nav.sidebar_resized:
            state["sidebar_fraction"] = nav.split.get_sidebar_width_fraction()
        if nav.last_library is not None:
            state["destination"] = nav.last_library
            grid = self.library_grid
            position = grid.selection.get_selected()
            if (nav.last_library != View.DOWNLOADS.value and position < len(grid.rows)
                    and (selected := grid.rows[position].get("id")) is not None):
                state["selected_game"] = selected
        try:
            write_config(self.state_file, state)
        except OSError as exc:
            logging.getLogger(__name__).warning("Could not save window state: %s", exc)

    def _open_inventory(self, panel):
        path = Path(GLib.get_user_data_dir()) / "rommfolio/inventory.sqlite3"
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        message = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True, max_width_chars=72)
        open_folder = Gtk.Button(use_underline=True, label="_Open Inventory Folder",
                                 halign=Gtk.Align.CENTER, css_classes=["pill"])
        folder_error = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=72,
                                 visible=False, css_classes=["error"])
        retry = Gtk.Button(use_underline=True, label="_Retry", halign=Gtk.Align.CENTER, css_classes=["pill"])
        details.append(message)
        details.append(open_folder)
        details.append(folder_error)
        details.append(retry)
        panel.set_child(details)

        def folder_opened(launcher, result):
            open_folder.set_sensitive(True)
            try:
                launcher.open_containing_folder_finish(result)
            except GLib.Error as exc:
                folder_error.set_text(f"Could not open the inventory folder: {exc.message}")
                folder_error.set_visible(True)
                folder_error.announce(folder_error.get_text(), Gtk.AccessibleAnnouncementPriority.MEDIUM)

        def reveal_inventory(button):
            folder_error.set_visible(False)
            button.set_sensitive(False)
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))
            launcher.open_containing_folder(self, None, folder_opened)

        def show_error(text, *, temporary):
            panel.set_icon_name("dialog-error-symbolic")
            panel.set_title("Could Not Open Local Inventory")
            message.set_text(text)
            open_folder.set_visible(not temporary)
            retry.set_visible(temporary)
            details.set_visible(True)
            (retry if temporary else open_folder).grab_focus()
            message.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)

        def open_inventory():
            try:
                return Inventory(path)
            except IncompatibleInventory as exc:
                # BackgroundTasks converts exceptions to strings; keep reset guidance
                # distinct from a temporary failure opening the database.
                return str(exc)

        def opened(result):
            if isinstance(result, str):
                show_error(result, temporary=False)
            else:
                self.inventory = result
                self.view = View.CONNECT
                self.input.attach()
                self.navigation.problems.refresh()
                restore_session(self)

        def start(*_):
            if self.tasks.pending("open-inventory") or self.view is not None:
                return

            def failed(error):
                show_error(f"{path}: {error}", temporary=True)

            details.set_visible(False)
            panel.set_title("Opening Local Inventory…")
            panel.set_paintable(Adw.SpinnerPaintable.new(panel))
            self.tasks.run(open_inventory, opened, on_error=failed, key="open-inventory")

        open_folder.connect("clicked", reveal_inventory)
        retry.connect("clicked", start)
        start()

    def replace_client(self, client):
        if isinstance(self.client, RommClient) and self.client is not client:
            self.client.close()
        self.client = client

    def browse_client(self):
        if self.view == View.GAMES:
            return self.client
        return None

    def update_chrome(self, *_):
        self.games_view.update_chrome()
        self.navigation.update()
        self.status_bar.set_settings_available(self.view in (View.GAMES, View.DOWNLOADS, View.DETAIL))

    def show_rows(self, heading, rows, position=0, *, focus_content=True,
                  batch_info=None, preserve_focus=False):
        if batch_info is None:
            batch_info = BatchInfo()
        same_game_page = self.view == View.GAMES and self.stack.get_visible_child_name() == "grid"
        self.view = View.GAMES
        if not same_game_page:
            self.status_bar.set_message("")
        if not focus_content and not preserve_focus:
            self.navigation.selected_row().grab_focus()
        # Selection changes during replacement must not display the old result count.
        self.library_grid.batch_info = BatchInfo()
        game_list = self.games_view.list_view
        self.library_grid.set_rows(rows, heading=heading, game_list=game_list,
                                   empty=bool(heading) and batch_info.total == 0)
        grid = self.library_grid
        listing = self.games_view.listing
        query = listing.browser.query
        actions = []
        if grid.empty.get_visible() and query:
            if query.search:
                actions.append(("Clear Search", self.games_view.clear_search))
            if query.filters:
                actions.append(("Reset Filters", self.games_view.reset_filters))
            elif not query.search and listing.installed_scope:
                actions.append(("Rescan ROM Folder…", self.folder_settings.rescan))
        grid.set_empty_actions(actions)
        if game_list:
            self.games_view.update_list_sort()
        self.library_grid.set_batch_info(batch_info)
        if same_game_page:
            self.games_view.update_results_controls()
        else:
            self.stack.set_visible_child_name("grid")
            self.update_chrome()
        if rows:
            position = min(position, len(rows) - 1)
            self.library_grid.select_and_scroll(position)
        if focus_content and not preserve_focus:
            if rows:
                self.library_grid.grab_focus()
            else:
                self.input.focus_content(from_sidebar=True)
        self.library_grid.queue_artwork_update()

    def request(self, fetch, apply, *, on_error=None, blocking=True, accepts=None, extend=False,
                changes_inventory=False, loading=None, executor=None):
        """Run work in the background, optionally showing the loading state."""
        previous = self.view
        message = self.status_bar.get_message()
        blocking = blocking and not extend
        if blocking:
            self.library_grid.artwork.stop()
            self.view = View.LOADING
            if previous == View.SETTINGS:
                self.settings_view.dialog.set_can_close(False)
                self.settings_view.widget.set_sensitive(False)
            if previous == View.GAMES:
                self.games_view.controls.set_sensitive(False)
            scanning = self.folder_settings.scanning
            moving = self.folder_settings.moving
            if scanning:
                loading = "Moving managed ROMs…" if moving else "Scanning ROM library…"
            self.status_bar.begin_work(loading, moving=moving,
                                       preferences=previous == View.SETTINGS and (changes_inventory or scanning),
                                       scanning=scanning)

        def is_current():
            return (not extend or self.view == previous) and (accepts is None or accepts())

        def restore_view():
            # A failed move or removal can still have committed journal or state changes.
            if changes_inventory:
                self.navigation.problems.refresh()
                self.platforms_view.refresh_counts()
            if blocking:
                self.status_bar.end_work()
                self.view = previous
                if previous == View.SETTINGS:
                    self.settings_view.dialog.set_can_close(True)
                    self.settings_view.widget.set_sensitive(True)
                if previous == View.GAMES:
                    self.games_view.controls.set_sensitive(True)

        def loaded(result):
            restore_view()
            apply(result)

        def failed(error):
            restore_view()
            if on_error is not None:
                on_error(error)
            else:
                self.status_bar.set_message(f"{error} · {message}" if message else error)
                if previous == View.GAMES:
                    self.library_grid.queue_artwork_update()

        self.tasks.request(fetch, loaded, on_error=failed, accepts=is_current, extend=extend, executor=executor)

    def platforms_loaded(self, platforms, *, ready=None):
        self.platforms = platforms
        self.platforms_view.pending_platforms = None
        self.platforms_view.counts.clear()
        self.games_view.reset()
        self.navigation.paused_games = None
        self.platform_settings.open_initial(ready=ready)

    def library_folder_changed(self, root):
        """Drop views of the previous inventory; rebuild them from the new one on entry."""
        self.platform_settings.previous = None
        self.rom_root = root
        self.platforms_view.counts.clear()
        self.tasks.invalidate_library()
        self.connection_view.set_changes([])
        self.navigation.problems.update([])
        self.navigation.problems.refresh()
        self.navigation.paused_games = None
        self.navigation.detail_return = View.GAMES
        self.games_view.invalidate_local_library()
        self.detail_view.invalidate_local_library()
        self.removal_view.pending = None
        self.library_grid.batch_info = BatchInfo()
        self.library_grid.set_rows([])

    def open_row(self, pos):
        if pos >= len(self.library_grid.rows):
            return
        row = self.library_grid.rows[pos]
        if self.view == View.GAMES and not self.tasks.replacing and "id" in row:
            self.games_view.open_row(pos, row)

    def turn_page(self, step):
        if (self.view != View.GAMES or self.controller_keyboard is not None
                or self.navigation.active_menu() or self.dialogs.active is not None
                or self.games_view.filters.focused() or self.input.open_sort_menu() is not None):
            return False
        if self.library_grid.page_step(step):
            return True
        return self.games_view.step_letter(step)

    def close_requested(self, _):
        if not self.dialogs.quitting and (self.dialogs.quit_dialog or self.dialogs.quit_warning()):
            self.dialogs.confirm_quit()
            return True
        self.dialogs.quitting = True
        if self.dialogs.modal_window:
            self.dialogs.modal_window.close()
        for dialog in reversed(list(self.get_dialogs())):
            dialog.force_close()
        self.folder_settings.usage_cancel.set()
        self.connection_view.cancel_sync()
        if self.folder_settings.cancel_folder_scan(close_on_finish=True):
            return True
        if self.controller_keyboard is not None:
            self.controller_keyboard.cancel()
        self.library_grid.artwork.close()
        if self.detail_view.cover_loader:
            self.detail_view.cover_loader.close()
        self.navigation.icons.close()
        if self.download_manager.cancel_on_close():
            self.tasks.cancel_pending()
            return True
        self.tasks.close()
        self.replace_client(None)
        self.platform_settings.preferences.shutdown(wait=False)
        self.downloads_view.close()
        if self.view is not None:
            self.input.close()
        self._save_window_state()
        return False
