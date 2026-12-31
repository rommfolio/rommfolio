"""RomM sign-in and server cache controls."""
import sqlite3
from datetime import datetime
from errno import EDQUOT, ENOSPC
from threading import Event
from time import time

from ..config import download_speed, read_config, save_connection
from ..library.operations import change_server
from ..library.results import DownloadCancelled
from ..romm.cache import cache_info, clear_cache
from ..romm.catalogue import (
    acknowledge_changes,
    cached_changes,
    cached_platforms,
    refresh_covers,
    sync_catalogue,
)
from ..romm.client import RommClient, RommHttpError, server_address
from ..romm.storage import LOW_SPACE, screenshot_limit
from .gtk import Adw, GLib, Gtk, Pango
from .styles import set_field_error
from .views import View


def connection_problem(error):
    if isinstance(error, RommHttpError):
        if error.status in (401, 403):
            return "Credentials rejected"
        if error.status >= 500:
            return "Server unavailable"
    elif isinstance(error, OSError) and (error.filename or error.errno in (ENOSPC, EDQUOT)):
        return ""
    elif isinstance(error, OSError):
        return "Offline"
    return ""


def snapshot_age(stamp):
    if stamp is None:
        return "No cached catalogue"
    minutes = max(0, int((time() - stamp) / 60))
    if minutes < 1:
        return "Snapshot less than a minute old"
    if minutes < 60:
        return f"Snapshot {minutes} min old"
    if minutes < 1440:
        return f"Snapshot {minutes // 60} h old"
    return f"Snapshot {minutes // 1440} d old"


def credential_rows(credentials, submit):
    server = Adw.EntryRow(use_underline=True, title="RomM _server URL", input_purpose=Gtk.InputPurpose.URL)
    token = Adw.PasswordEntryRow(use_underline=True, title="Client API _token")
    server.connect("entry-activated", lambda *_: token.grab_focus())
    token.connect("entry-activated", lambda *_: submit())
    credentials.add(server)
    credentials.add(token)
    return server, token


def credential_form(submit):
    form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    credentials = Adw.PreferencesGroup()
    server, token = credential_rows(credentials, submit)
    form.append(credentials)
    form.append(Gtk.Label(label="Leave the token blank to reuse the saved token for this server.",
                          wrap=True, css_classes=["dim-label"], xalign=0))
    return form, server, token


class CredentialDialog(Adw.Dialog):
    def __init__(self, connection, edit_url):
        super().__init__(title="Edit Server URL" if edit_url else "Change API Token", content_width=420)
        self.connection = connection
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label="_Cancel", use_underline=True)
        cancel.connect("clicked", lambda _: self.close())
        header.pack_start(cancel)
        self.save = Gtk.Button(label="_Save", use_underline=True, sensitive=False, css_classes=["suggested-action"])
        self.save.connect("clicked", lambda _: self.submit())
        header.pack_end(self.save)
        layout = Adw.ToolbarView()
        layout.add_top_bar(header)
        self.set_child(layout)
        self.form = Adw.PreferencesGroup(margin_start=18, margin_end=18, margin_top=18, margin_bottom=18)
        layout.set_content(Gtk.ScrolledWindow(child=self.form, propagate_natural_height=True,
                                             hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.server = None
        if edit_url:
            self.server, self.token = credential_rows(self.form, self.submit)
            self.server.set_text(connection.server.get_text())
            self.server.connect("changed", self.changed)
        else:
            self.token = Adw.PasswordEntryRow(use_underline=True, title="New client API _token")
            self.token.connect("entry-activated", lambda _: self.submit())
            self.form.add(self.token)
        self.status = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, visible=False)
        self.form.add(self.status)
        self.token.connect("changed", self.changed)
        self.connect("closed", lambda _: self.token.set_text(""))
        self.set_focus(self.server or self.token)

    def address(self):
        return (self.server or self.connection.server).get_text().strip()

    def changed(self, *_):
        error = ""
        address = self.address()
        try:
            server_address(address)
        except ValueError as exc:
            error = str(exc)
        if self.server:
            set_field_error(self.server, error if address else "")
        self.status.set_text(error)
        self.status.set_visible(bool(error and address))
        self.save.set_sensitive(bool(self.token.get_text().strip()) and not error)

    def submit(self):
        window = self.connection.window
        if not self.save.is_sensitive() or window.dialogs.active is not self:
            return
        self.status.set_visible(True)
        if window.download_manager.active is not None:
            self.status.set_text("Finish or cancel the download before changing the connection.")
            self.announce(self.status.get_text(), Gtk.AccessibleAnnouncementPriority.MEDIUM)
            return
        address = self.address()
        token = self.token.get_text().strip()
        self.status.set_text("Connecting…")
        self.save.set_sensitive(False)
        self.form.set_sensitive(False)

        def finish(result=None, *, error=None):
            if window.dialogs.active is not self or window.view != View.SETTINGS:
                if result is not None:
                    result[1].close()
                return
            if error is not None:
                self.form.set_sensitive(True)
                self.save.set_sensitive(True)
                self.status.set_text(error)
                self.token.grab_focus()
                self.announce(error, Gtk.AccessibleAnnouncementPriority.MEDIUM)
            else:
                self.close()
                self.connection.validated(result)

        window.tasks.run(lambda: self.connection.validate(address, token), finish, key="validate-connection",
                         on_error=lambda error: finish(error=error))


class ConnectionView:
    def __init__(self, window):
        self.window = window
        form, self.server, self.token = credential_form(self.connect)
        button = Gtk.Button(use_underline=True, label="Co_nnect", halign=Gtk.Align.CENTER,
                            css_classes=["suggested-action", "pill"])
        button.connect("clicked", lambda *_: self.connect())
        form.append(button)
        self.widget = Adw.StatusPage(title="Connect to RomM",
                                     css_classes=["compact"],
                                     child=Adw.Clamp(maximum_size=400, child=form))

        self.cancel = None
        self.token_saved = True
        self.cache_dialog = None
        self.cache_details = ""
        self.covers_only = False
        self.changes = []
        self.unavailable = ""
        self.artwork_ready = False
        self.sync_status = ""
        self.fetched = None
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self.sync_panel = Adw.StatusPage(child=actions)
        self.sync_spinner = Adw.SpinnerPaintable.new(self.sync_panel)
        self.sync_progress = Gtk.ProgressBar(visible=False, width_request=200)
        self.sync_progress.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh progress"])
        actions.append(self.sync_progress)
        self.sync_fraction = None
        self.browse = Gtk.Button(use_underline=True, label="Continue _Browsing")
        self.browse.add_css_class("suggested-action")
        self.browse.add_css_class("pill")
        self.browse.connect("clicked", lambda *_: self.continue_browsing())
        actions.append(self.browse)
        self.stop_button = Gtk.Button(use_underline=True, label="_Cancel Refresh")
        self.stop_button.add_css_class("pill")
        self.stop_button.connect("clicked", lambda *_: self.stop_refresh())
        actions.append(self.stop_button)

    def show(self, message=""):
        self.cancel_sync()
        window = self.window
        window.status_bar.set_connection("")
        self.set_changes([])
        window.replace_client(None)
        window.view = View.CONNECT
        window.status_bar.set_message(message)
        window.stack.set_visible_child_name("connect")
        field = self.token if self.server.get_text().strip() else self.server
        field.grab_focus()

    def warn(self, message):
        bar = self.window.status_bar
        if message:
            bar.set_message(" · ".join(filter(None, (bar.get_message(), message))))

    def connect(self):
        window = self.window
        if window.view != View.CONNECT:
            return
        server = self.server.get_text().strip()
        token = self.token.get_text().strip()

        window.request(lambda: self.validate(server, token), self.validated)

    def validate(self, server, token):
        config = read_config(self.window.config_file)
        connection = config.get("connection")
        same_address = connection is not None and server_address(server) == server_address(connection["url"])
        credential = token
        if not credential:
            if not same_address:
                raise ValueError("No saved token for this server. Enter a client API token.")
            credential = connection["token"]
        client = RommClient(server, credential)
        client.download_limit, _ = download_speed(config)
        client.screenshot_limit = screenshot_limit(config)
        try:
            platforms = client.platforms()
        except RommHttpError as exc:
            client.close()
            if exc.status in (401, 403):
                raise ValueError("Credentials rejected. Check your RomM API token and permissions.") from exc
            raise
        # A selected library without a connection can be an interrupted URL reset.
        reset = not same_address and (connection is not None or self.window.inventory.selection().root is not None)
        return server, client, platforms, same_address, reset

    def validated(self, result):
        window = self.window
        server, client, platforms, same_address, reset = result
        recovery_warnings = []

        def apply():
            if not same_address:
                window.navigation.last_library = None
                window.navigation.initial_game = None
                window.navigation.paused_games = None
                window._save_window_state()
            if reset:
                # A failure after inventory replacement must never resume the previous session.
                if window.view == View.SETTINGS:
                    window.view = View.LOADING
                    window.settings_view.dialog.close()
                window.tasks.cancel_pending()
                self.server.set_text(server)
                self.show()
                cancel = window.folder_settings.begin_folder_scan()
                window.request(lambda: fetch(cancel), connected, executor=window.platform_settings.preferences,
                               on_error=lambda error: window.folder_settings.finish_folder_scan(
                                   " · ".join([error, *recovery_warnings])))
            else:
                window.request(fetch, connected, executor=window.platform_settings.preferences)

        def fetch(cancel=None):
            if reset:
                selection = change_server(window.inventory, window.settings_file, window.config_file,
                                          server, client, platforms, cancel=cancel, on_warning=recovery_warnings.append)
                return client, platforms, "", selection, None

            if same_address:
                # Keep a session-only snapshot too if the disk cache was unwritable.
                client.memory_catalogue = getattr(window.client, "memory_catalogue", None)
                snapshot = cached_platforms(client)
            else:
                # Without a saved URL, leftover IDs and covers cannot be trusted.
                clear_cache(client)
                snapshot = None
            warning = ""
            try:
                save_connection(window.config_file, server, client.token)
            except (OSError, ValueError):
                warning = "Connected, but could not save the RomM connection."
            return client, platforms, warning, None, snapshot

        def connected(result):
            client, platforms, warning, selection, snapshot = result
            if window.view == View.SETTINGS:
                window.view = View.LOADING
                window.settings_view.dialog.close()
            self.token_saved = not warning
            self.server.set_text(server)
            window.status_bar.set_connection("")
            if selection is not None:
                if window.folder_settings.finish_folder_scan(""):
                    return
                window.library_folder_changed(selection.root)
            message = " · ".join(filter(None, (warning, *recovery_warnings)))
            self.begin(client, platforms, snapshot=snapshot, on_ready=lambda: self.warn(message))

        if reset:
            window.dialogs.confirm(
                "Change Server?",
                f"Connecting to {server} resets installation records, download history, platform preferences, "
                "folder mappings and the server cache. ROMs and saves stay in place. "
                "Rommfolio will rescan the library using default platform folders.",
                apply, confirm_label="Change _Server", destructive=True)
        else:
            apply()

    def begin(self, client, platforms, *, cached=False, snapshot=None, error=None, on_ready=None):
        window = self.window
        self.set_changes([])
        window.replace_client(client)
        self.artwork_ready = False
        window.library_grid.set_cover_downloads(False)

        def disconnected(problem):
            if window.client is client and not self.unavailable:
                self.unavailable = problem
                self.update_connection()
                if window.view == View.SETTINGS:
                    self.show_cache()

        def report_error(exc):
            if not self.unavailable and (problem := connection_problem(exc)):
                window.tasks.post(disconnected, problem)

        def warn_low_space():
            if window.client is client and self.cancel is None and window.view != View.SETTINGS:
                self.warn(LOW_SPACE)

        client.on_low_space = lambda: window.tasks.post(warn_low_space)
        client.on_connection_error = report_error
        self.token.set_text("")
        self.fetched = None if cached or error else platforms
        self.sync_status = ""
        self.unavailable = ""

        def ready():
            if error:
                self.failed(error)
            elif window.view != View.SETUP:
                self.start_sync()
            if on_ready:
                on_ready()

        window.platforms_loaded(platforms if snapshot is None else snapshot, ready=ready)

    def update_connection(self):
        message = ""
        if self.unavailable:
            self.artwork_ready = False
            self.window.library_grid.set_cover_downloads(False)
            action = ("Check your token in Preferences" if self.unavailable == "Credentials rejected"
                      else "Reconnect and use Preferences → Refresh Metadata")
            message = f"{self.unavailable} · {snapshot_age(self.window.client.catalogue_revision)} · {action}"
        if self.window.view == View.DETAIL:
            detail = self.window.detail_view
            detail.render_installation(detail.current)
        self.window.status_bar.set_connection(message)
        self.window.navigation.problems.update_actions()

    def failed(self, error):
        if problem := connection_problem(error):
            self.unavailable = problem
            self.update_connection()
        action = "Check the server and retry."
        if isinstance(error, OSError) and error.errno in (ENOSPC, EDQUOT):
            action = "Low disk space. Free space on the cache drive and retry."
        elif isinstance(error, sqlite3.Error) or isinstance(error, OSError) and error.filename:
            action = "Check cache permissions and free disk space, then retry."
        elif problem == "Credentials rejected":
            action = "Check token permissions or change the token."
        self.set_status(f"Refresh failed: {error}. {action}")

    def set_status(self, text, fraction=None):
        self.sync_fraction = fraction
        self.sync_status = text
        panel = self.window.settings_view
        running = self.cancel is not None
        panel.cache_progress.set_visible(running and fraction is not None)
        panel.cache_spinner.set_visible(running and fraction is None)
        self.sync_panel.set_paintable(self.sync_spinner if fraction is None else None)
        self.sync_progress.set_visible(fraction is not None)
        if fraction is not None:
            panel.cache_progress.set_fraction(fraction)
            self.sync_progress.set_fraction(fraction)
        panel.cache_status.set_title(text)
        panel.cache_status.set_visible(bool(text))
        for button, covers in ((panel.refresh_cache, False), (panel.refresh_covers, True)):
            active = running and self.covers_only == covers
            button.set_refreshing(active)
            button.set_sensitive(not running or active and not self.cancel.is_set())
        panel.manage_cache.set_sensitive(not running)
        panel.server_group.set_sensitive(not running)

    def show_cache(self):
        window = self.window
        client = window.client
        self.set_status(self.sync_status, self.sync_fraction)
        panel = window.settings_view
        panel.server_url.set_subtitle(self.server.get_text())
        panel.api_token.set_subtitle("Saved" if self.token_saved else "Not saved")
        panel.sync_summary.set_text("")
        panel.sync_summary.set_visible(False)
        if not isinstance(client, RommClient):
            return
        self.update_connection()

        def display(size, details, warning=""):
            panel.cache_size.set_text(size)
            panel.cache_usage.set_subtitle(warning)
            self.cache_details = details
            if self.cache_dialog is not None:
                self.cache_dialog.set_extra_child(self.cache_summary())

        display("…", "Checking cache…")

        def loaded(info):
            date = (datetime.fromtimestamp(info.success).strftime("%Y-%m-%d %H:%M")
                    if info.success else "Never")
            totals = f"RomM Server: {info.platforms:,} platforms · {info.server_games:,} games\n" if info.success else ""
            panel.sync_summary.set_text(f"{totals}Last successful sync: {date}")
            panel.sync_summary.set_visible(True)
            details = (
                (f"Covers ({info.cached:,} of {info.referenced:,} cached)", info.covers),
                ("Screenshots", info.screenshots),
                ("Metadata", info.metadata),
                ("Platform icons", info.icons),
                ("Total on disk", info.size),
            )
            warnings = []
            if info.low_space:
                warnings.append(LOW_SPACE)
            if self.unavailable:
                warnings.append("Uncached screenshots, downloads and server verification require a connection.")
            display(GLib.format_size(info.size), details, " ".join(warnings))

        def failed(error):
            message = f"Cannot read cache: {error}"
            display("—", message, message)

        window.tasks.run(lambda: cache_info(client), loaded, key="cache-info",
                         accepts=lambda: window.client is client, on_error=failed)

    def edit_credentials(self, *, edit_url):
        dialog = CredentialDialog(self, edit_url)
        self.window.dialogs.present_dialog(dialog)

    def toggle_refresh(self, *, covers=False):
        if self.window.view != View.SETTINGS:
            return
        if self.cancel is None:
            self.start_sync(manual=True, covers_only=covers)
        else:
            self.stop_refresh()

    def stop_refresh(self):
        if self.cancel is not None:
            self.cancel.set()
            self.stop_button.set_sensitive(False)
            self.sync_panel.set_title("Canceling Refresh…")
            self.set_status("Canceling refresh…")

    def cache_summary(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        if isinstance(self.cache_details, str):
            box.append(Gtk.Label(label=self.cache_details, xalign=0, wrap=True))
        else:
            grid = Gtk.Grid(column_spacing=16, row_spacing=6)
            for index, (name, size) in enumerate(self.cache_details):
                label = Gtk.Label(label=name, xalign=0, hexpand=True, wrap=True)
                value = Gtk.Label(label=GLib.format_size(size), xalign=1)
                if index == len(self.cache_details) - 1:
                    label.add_css_class("heading")
                    value.add_css_class("heading")
                grid.attach(label, 0, index, 1, 1)
                grid.attach(value, 1, index, 1, 1)
            box.append(grid)
        box.append(Gtk.Label(
            label="Clear All removes cached covers, screenshots, game metadata, and platform icons "
                  "from this computer. "
                  "It won’t delete games, saves, or anything on RomM.",
            xalign=0, wrap=True, max_width_chars=40))
        return box

    def manage_cache(self):
        dialog = Adw.AlertDialog(heading="Manage Cache")
        self.cache_dialog = dialog
        dialog.set_extra_child(self.cache_summary())
        # Libadwaita stacks responses from bottom to top.
        dialog.add_response("close", "_Close")
        dialog.add_response("confirm", "Clear _All…")
        dialog.add_response("screenshots", "Clear _Screenshots")
        dialog.add_response("covers", "Clear C_overs")
        dialog.set_close_response("close")
        dialog.set_default_response("close")

        def respond(_, response):
            self.cache_dialog = None
            if response != "close":
                self.confirm_clear(None if response == "confirm" else response)

        dialog.connect("response", respond)
        self.window.dialogs.present_dialog(dialog)

    def confirm_clear(self, category=None):
        window = self.window
        client = window.client

        def clear():
            if window.view != View.SETTINGS or window.client is not client or self.cancel is not None:
                return
            if window.tasks.pending("acknowledge-changes"):
                self.set_status("Saving file change dismissal. Try clearing again in a moment.")
                return
            window.library_grid.artwork.stop()
            self.set_status("Clearing cache…")
            window.request(lambda: clear_cache(client, category), cleared,
                           on_error=lambda error: finished(error=f"Could not clear cache: {error}. Check permissions."))

        def cleared(_):
            if category:
                finished(f"{category.capitalize()} cleared.")
                return
            self.set_changes([])
            window.platform_settings.previous = None
            window.navigation.paused_games = None
            window.games_view.reset()
            window.platforms_view.pending_platforms = None
            window.platforms = []
            window.settings_view.set_platforms([], window.hidden_platforms)
            window.library_grid.set_rows([])
            finished("Cache cleared. Refresh Metadata to browse server games again.")

        def finished(message="", *, error=""):
            window.status_bar.set_message("")
            if message:
                window.status_bar.notify(message)
            self.sync_status = error
            self.show_cache()

        if self.cancel is None and window.view == View.SETTINGS:
            if category:
                clear()
                return
            window.dialogs.confirm(
                "Clear All Cached Data?",
                "This removes covers, screenshots, game metadata, and platform icons from this computer. "
                "Your installed games, saves, downloaded media and settings will stay in place.\n\n"
                "Choose Refresh Metadata to browse server games again.",
                clear, confirm_label="Clear _All", destructive=True)

    def set_changes(self, changes):
        self.changes = changes
        self.window.status_bar.set_changes(len(changes))

    def review_changes(self):
        window = self.window
        client, changes = window.client, self.changes
        if not changes or window.dialogs.active or window.tasks.pending("acknowledge-changes"):
            return

        def saved(_):
            self.set_changes([c for c in self.changes if c not in acknowledged])

        def acknowledge():
            window.tasks.run(lambda: acknowledge_changes(client, changes), saved,
                             key="acknowledge-changes", library_bound=True,
                             on_error=lambda error: self.warn(f"Could not save acknowledgment: {error}"),
                             accepts=lambda: window.client is client)

        acknowledged = set(changes)
        window.dialogs.server_changes([c.title for c in changes], acknowledge)

    def cancel_sync(self):
        if self.cancel is not None:
            self.cancel.set()
            self.cancel = None

    def start_sync(self, *, manual=False, covers_only=False):
        window = self.window
        client = window.client
        if self.cancel is not None:
            return
        download_all_covers = window.platform_settings.download_all_covers
        hidden = frozenset(window.hidden_platforms)
        fetched = None if manual else self.fetched
        self.fetched = None
        self.covers_only = covers_only
        cancel = self.cancel = Event()
        full = not manual and client.catalogue_revision is None
        self.set_status("Refreshing covers…" if covers_only else "Refreshing metadata…")
        self.stop_button.set_sensitive(True)
        if full:
            window.view = View.LOADING
            self.sync_panel.set_title("Syncing Games…")
            self.browse.set_visible(False)
            window.stack.set_visible_child_name("sync")
            self.stop_button.grab_focus()

        def current():
            return window.client is client and self.cancel is cancel

        def progress(message, fraction=None):
            if current() and not cancel.is_set():
                self.set_status(message, fraction)
                if full:
                    self.sync_panel.set_title(message)

        def games_progress(done, total):
            if done == total:
                window.tasks.post(progress, "Updating Game Metadata…")
            else:
                window.tasks.post(progress, f"Syncing Games: {done:,} of {total:,}…", done / total)

        def artwork_progress(done, total):
            window.tasks.post(progress, f"Checking Artwork: {done:,} of {total:,}…", done / total if total else None)

        def published(platforms):
            if not current():
                return
            self.set_changes([])
            self.unavailable = ""
            self.update_connection()
            self.artwork_ready = True
            window.library_grid.set_cover_downloads(not window.platform_settings.download_all_covers, online=True)
            progress("Downloading Artwork…")
            window.platforms_view.publish(platforms)
            window.navigation.problems.update_actions()
            if window.view == View.GAMES:
                window.games_view.listing.refresh_badges(published=True)
                if window.games_view.filters_open():
                    window.games_view.load_filter_choices()
            elif window.view == View.DOWNLOADS:
                window.downloads_view.changed()
            elif window.view in (View.DETAIL, View.CONFIRM_REMOVE):
                window.detail_view.refresh_availability()
            if not cancel.is_set() and window.stack.get_visible_child_name() == "sync":
                self.browse.set_visible(True)
                self.browse.grab_focus()

        generation = window.tasks.library_generation

        def notify(changes):
            if current() and generation == window.tasks.library_generation:
                self.set_changes(changes)

        def sync():
            try:
                if covers_only:
                    failures = refresh_covers(client, download_all_covers=download_all_covers,
                                              cancel=cancel, progress=artwork_progress)
                    if client.low_space:
                        return (LOW_SPACE,)
                    return (f"Could not refresh {failures:,} covers.",) if failures else ()
                result = sync_catalogue(client, manual=manual, platforms=fetched, cancel=cancel,
                                       download_all_covers=download_all_covers,
                                       hidden_platforms=hidden, inventory=window.inventory,
                                       settings_file=window.settings_file,
                                       changed=lambda changes: window.tasks.post(notify, changes),
                                       progress=games_progress,
                                       artwork_progress=artwork_progress,
                                       published=lambda rows: window.tasks.post(published, rows))
                return result.warnings
            except (OSError, ValueError, sqlite3.Error, DownloadCancelled) as exc:
                if not manual and client.catalogue_revision:
                    try:
                        changes = cached_changes(client, window.inventory, window.settings_file)
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # Keep the original sync failure.
                    else:
                        window.tasks.post(notify, changes)
                return DownloadCancelled() if cancel.is_set() else exc

        def finish(result):
            self.continue_browsing()
            self.cancel = None
            if isinstance(result, DownloadCancelled):
                self.set_status("Refresh canceled. Completed updates were kept.")
            elif isinstance(result, Exception):
                self.failed(result)
            else:
                self.set_status(" · ".join(result))
                if manual and not result and window.view == View.SETTINGS:
                    window.status_bar.notify("Covers refreshed." if covers_only else "Metadata refreshed.")
            if window.view == View.SETTINGS:
                self.show_cache()
            elif result:
                self.warn(self.sync_status)

        window.tasks.run(sync, finish, on_error=lambda error: finish(ValueError(error)),
                         key="startup-sync", accepts=current)

    def continue_browsing(self):
        window = self.window
        if window.stack.get_visible_child_name() == "sync":
            message = window.status_bar.get_message()
            window.navigation.restore_library()
            window.status_bar.set_message(message)
