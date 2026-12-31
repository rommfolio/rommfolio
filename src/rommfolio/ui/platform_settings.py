"""Load session settings and serialize preference changes."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from ..config import (
    download_speed,
    history_retention_days,
    read_config,
    save_history_retention,
    save_platform_preferences,
    update_config,
)
from ..library.destinations import (
    check_selection,
    es_de_root,
    media_root,
    read_overrides,
)
from ..library.filesystem import (
    inspect_library_folder,
    library_accessible,
    library_display_path,
)
from ..library.media_formats import es_de, media_format, media_types
from ..library.operations import change_es_de_folder
from ..library.pending_gamelists import apply_pending
from ..library.startup_hook import disable_hook, install_hook
from ..romm.catalogue import cached_changes, hide_platforms
from ..romm.storage import maintain_storage, screenshot_limit
from . import folders
from .views import View


class PlatformSettings:
    def __init__(self, window):
        self.window = window
        self.previous = None
        self.download_all_covers = True
        self.refresh_pending = False
        # Preferences share a read-modify-write file. Preserve edit order across tabs.
        self.preferences = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preferences")

    def open_initial(self, *, ready=None):
        window = self.window
        client = window.client
        window.view = View.LOADING

        def fetch():
            warnings = []
            try:
                config = read_config(window.config_file)
            except (OSError, ValueError) as exc:
                config = {}
                warnings.append(f"Could not read platform preferences: {exc}")
            try:
                hide_platforms(client, config.get("hidden_platforms"))
            except (OSError, sqlite3.Error) as exc:
                warnings.append(f"Cannot update platform visibility: {exc}")
            try:
                selection = window.inventory.selection()
                available = library_accessible(selection.root, writable=True)
                check_selection(window.inventory, selection)
            except (OSError, ValueError, sqlite3.Error) as exc:
                selection, available = None, False
                warnings.append(f"Cannot read folder settings: {exc}")
            try:
                counts = window.inventory.platform_download_counts()
            except (OSError, sqlite3.Error):
                counts = {}
            return config, selection, available, counts, " · ".join(warnings)

        def loaded(result):
            config, selection, available, counts, warning = result
            window.platforms_view.counts = counts
            self.download_all_covers = config.get("download_all_covers") is not False
            window.setup_view.set_download_all_covers(self.download_all_covers)
            window.hidden_platforms = set(config.get("hidden_platforms", ()))
            window.platforms_view.restore_preferences(config)
            window.games_view.restore_preferences(config)
            window.rom_root = selection.root if selection else None
            if window.rom_root and config.get("rom_folder") != str(window.rom_root):
                self.remember_rom_folder(window.rom_root)
            if not available or "hidden_platforms" not in config:
                window.view = View.SETUP
                self.populate_platforms(window.setup_view)
                window.setup_view.enable_mappings(False)
                window.setup_view.enable_preferences(False)
                window.folder_settings.show_folder(selection)
                self.load_settings()
                if window.rom_root and not available and not warning:
                    warning = "Choose an accessible ROM library folder."
                window.status_bar.set_message(warning)
                window.stack.set_visible_child_name("setup")
                window.setup_view.focus_first()
            else:
                window.folder_settings.selection = selection
                window.navigation.restore_library()
            if ready:
                ready()

        window.tasks.run(fetch, loaded, key="initial-settings", library_bound=True,
                         accepts=lambda: window.client is client and window.view == View.LOADING)

    def populate_platforms(self, panel):
        platforms = sorted(self.window.platforms_view.latest_platforms,
                           key=lambda platform: platform["title"].casefold())
        panel.set_platforms(platforms, self.window.hidden_platforms)

    def update_platforms(self):
        window = self.window
        self.populate_platforms(window.settings_view)
        self.load_mappings(window.folder_settings.selection)

    def load_mappings(self, selection, *, recheck=False):
        window = self.window
        view, client = window.view, window.client
        panel = window.setup_view if view == View.SETUP else window.settings_view
        if not recheck:
            panel.enable_mappings(False)
        if selection is None or (view == View.SETUP and selection.root is None):
            return

        def fetch():
            mappings = read_overrides(window.settings_file)
            check_selection(window.inventory, selection)
            return mappings, window.inventory.platform_layouts()

        def loaded(mappings):
            panel.set_folder_overrides(*mappings, recheck=recheck)
            panel.enable_mappings(True)

        window.tasks.run(fetch, loaded, key="folder-mappings", library_bound=True,
                         accepts=lambda: (window.client is client and window.view == view
                                          and window.folder_settings.selection == selection),
                         on_error=lambda error: window.status_bar.set_message(f"Cannot read folder mappings: {error}"))

    def show(self):
        window = self.window
        panel = window.settings_view
        self.previous = window.view
        window.library_grid.artwork.stop()
        window.view = View.SETTINGS
        window.connection_view.show_cache()
        window.status_bar.set_message("")
        window.folder_settings.show_folder(None)
        panel.enable_preferences(False)
        self.update_platforms()
        window.input.clear_held()
        panel.dialog.set_focus(panel.edit_server if panel.server_group.get_sensitive() else panel.folder_button)
        panel.dialog.present(window)
        self.load_settings()

    def closed(self, dialog):
        window = self.window
        window.folder_settings.usage_cancel.set()
        if window.dialogs.quitting or window.view != View.SETTINGS:
            return
        window.input.clear_held()
        window.library_grid.set_cover_downloads(window.connection_view.artwork_ready and not self.download_all_covers,
                                                online=window.connection_view.artwork_ready)
        if self.previous is None:
            # The folder or catalogue changed; the previous page no longer exists.
            window.navigation.resume_games()
            return
        window.view = self.previous
        window.platforms_view.refresh()
        window.folder_settings.refresh_inventory()
        if window.view == View.DETAIL:
            window.detail_view.render_installation(window.detail_view.current)
            window.detail_view.refresh_availability()
        if window.view == View.GAMES:
            window.library_grid.queue_artwork_update()

    def apply_pending(self):
        window = self.window

        def start():
            window.settings_view.dialog.close()
            window.status_bar.set_message("Applying pending gamelist updates…")
            window.tasks.run(
                lambda: apply_pending(window.inventory, window.config_file, window.settings_file),
                window.status_bar.set_message, key="apply-gamelists", library_bound=True,
                on_error=lambda error: window.status_bar.set_message(f"Gamelist update incomplete: {error}"))

        window.dialogs.confirm("Apply Pending Updates?",
                               "Close all ES-DE windows first. An open copy can overwrite these changes.",
                               start, confirm_label="_Apply")

    def load_settings(self, *, choose=False):
        window = self.window
        view, client = window.view, window.client
        panel = window.setup_view if view == View.SETUP else window.settings_view

        def fetch():
            try:
                config = read_config(window.config_file)
                warning = ""
            except (OSError, ValueError) as exc:
                config = {}
                warning = f"Cannot read settings: {exc}"
            selection = window.inventory.selection()
            media = media_root(config)
            try:
                data = es_de_root(config) if config.get("es_de_folder") is not None else None
            except ValueError as exc:
                warning = str(exc)
                data = None
            info = inspect_library_folder(media, writable=True)
            return (config, warning, selection, media, info, window.inventory.pending_gamelists(),
                    data, library_display_path(data) if data else None)

        def loaded(result):
            config, warning, selection, media, info, pending, data, data_display = result
            window.folder_settings.show_folder(selection)
            window.folder_settings.media_folder = media
            panel.set_frontend(es_de(config), pending=pending)
            panel.set_media_format(media_format(config))
            panel.set_media_types(media_types(config))
            panel.set_media_folder(*info)
            if view == View.SETTINGS:
                self.download_all_covers = config.get("download_all_covers") is not False
                panel.set_download_all_covers(self.download_all_covers)
            window.navigation.restore_prompts(config)
            panel.screenshot_cache.set_value(screenshot_limit(config))
            panel.set_startup_updates(config.get("defer_gamelists") is True, data, data_display)
            panel.set_download_speed(*download_speed(config))
            panel.set_verify_downloads(config.get("verify_downloads") is True)
            panel.set_history_retention(history_retention_days(config))
            panel.enable_preferences(True)
            self.load_mappings(selection)
            if warning or choose:
                window.status_bar.set_message(warning)
            if choose:
                window.folder_settings.choose_folder()

        window.tasks.run(fetch, loaded, key="settings", library_bound=True, executor=self.preferences,
                         accepts=lambda: window.client is client and window.view == view,
                         on_error=lambda error: window.status_bar.set_message(f"Cannot read settings: {error}"))

    def remember_rom_folder(self, root):
        self.save_preference(lambda: update_config(self.window.config_file, rom_folder=str(root)), "ROM folder")

    def save_choices(self, platform_ids, hidden, *, download_all_covers=None):
        try:
            hide_platforms(self.window.client, hidden)
            save_platform_preferences(self.window.config_file, platform_ids, hidden,
                                      download_all_covers=download_all_covers)
        except (OSError, ValueError, sqlite3.Error) as exc:
            return f"Could not save platform preferences: {exc}"
        return ""

    def save_preference(self, save, name, *, rollback=None, saved=None):
        window = self.window
        client, view = window.client, window.view

        def failed(error):
            if rollback:
                rollback()
            window.status_bar.set_message(f"Could not save {name}: {error}")

        window.tasks.run(save, saved, key=("preference", name), executor=self.preferences,
                         accepts=lambda: window.client is client and window.view == view, on_error=failed)

    def save_visibility(self):
        window = self.window
        ids, hidden = window.settings_view.visibility_choices()
        client = window.client
        connection = window.connection_view
        shown = (window.hidden_platforms & ids) - hidden
        window.hidden_platforms = (window.hidden_platforms - ids) | hidden
        # Showing a platform again must wait for a fresh listing.
        for platform in window.platforms_view.latest_platforms:
            if platform["id"] in hidden:
                platform["catalogue_count"] = 0
        self.refresh_pending |= connection.cancel is not None or bool(shown)
        connection.cancel_sync()

        def save():
            hide_platforms(client, hidden)
            save_platform_preferences(window.config_file, ids, hidden)
            if connection.changes:
                return cached_changes(client, window.inventory, window.settings_file)

        def applied(changes):
            if changes is not None:
                connection.set_changes(changes)
            if window.view == View.SETTINGS:
                connection.show_cache()
            elif window.view == View.GAMES:
                window.games_view.listing.refresh_badges(published=True)
            elif window.view == View.DETAIL:
                window.detail_view.refresh_availability()
            if self.refresh_pending:
                self.refresh_pending = False
                if client is not None:
                    connection.start_sync(manual=client.catalogue_revision is None)

        def failed(error):
            applied(None)
            window.status_bar.set_message(f"Could not save platform preferences: {error}")

        window.tasks.run(save, applied, executor=self.preferences, key="visibility",
                         accepts=lambda: window.client is client, on_error=failed)

    def choose_es_de_folder(self):
        window = self.window
        view, client = window.view, window.client
        panel = window.setup_view if view == View.SETUP else window.settings_view
        selection = window.folder_settings.selection

        def selected(root):
            if (window.view != view or window.client is not client or panel.startup_updates.get_active()
                    or window.folder_settings.selection != selection):
                return
            if window.download_manager.active:
                window.status_bar.set_message("Wait for the download to finish before changing folders.")
                return

            def save():
                change_es_de_folder(window.inventory, window.config_file, root, selection=selection)

            panel.enable_startup_controls(False)
            self.save_preference(save, "ES-DE data folder", rollback=self.load_settings, saved=self._es_de_saved)

        folders.choose_base_folder(window, panel.es_de_folder, selected, window.status_bar.set_message,
                                   title="Choose ES-DE Data Folder")

    def startup_updates(self, enabled):
        window = self.window
        panel = window.setup_view if window.view == View.SETUP else window.settings_view
        root = panel.es_de_folder
        panel.enable_startup_controls(False)
        if window.download_manager.active:
            self.load_settings()
            window.status_bar.set_message("Wait for the download to finish before changing startup updates.")
            return

        def change():
            if enabled:
                return install_hook(window.config_file, root)
            return disable_hook(window.config_file)

        self.save_preference(change, "startup updates", rollback=self.load_settings, saved=self._es_de_saved)

    def _es_de_saved(self, warning):
        self.load_settings()
        self.window.status_bar.set_message(warning or "")

    def save_frontend(self, enabled):
        def save():
            if not enabled:
                return disable_hook(self.window.config_file, manual=True)
            update_config(self.window.config_file, frontend="es-de")

        self.save_preference(save, "frontend", rollback=self.load_settings, saved=self._es_de_saved)

    def save_media_format(self, key):
        self.save_preference(lambda: update_config(self.window.config_file, media_download_format=key),
                             "media download format", rollback=self.load_settings)

    def save_media_types(self, enabled):
        self.save_preference(lambda: update_config(self.window.config_file, media_download_types=sorted(enabled)),
                             "media types", rollback=self.load_settings)

    def save_button_prompts(self, style):
        self.window.navigation.set_prompts(style)
        self.save_preference(lambda: update_config(self.window.config_file, button_prompts=style),
                             "button prompts", rollback=self.load_settings)

    def save_screenshot_limit(self, limit):
        window = self.window
        client = window.client

        def save():
            update_config(window.config_file, screenshot_cache_bytes=limit)
            client.screenshot_limit = limit
            maintain_storage(client, client.cache_epoch)

        self.save_preference(save, "screenshot cache limit", rollback=self.load_settings,
                             saved=(lambda _: window.connection_view.show_cache()) if window.view == View.SETTINGS else None)

    def save_download_all_covers(self, enabled):
        self.download_all_covers = enabled

        def save():
            update_config(self.window.config_file, download_all_covers=enabled)

        def rollback():
            self.download_all_covers = not enabled
            self.window.settings_view.set_download_all_covers(not enabled)

        self.save_preference(save, "game cover preference", rollback=rollback)

    def save_download_speed(self, rate, unit):
        client = self.window.client

        def save():
            update_config(self.window.config_file, download_bytes_per_second=rate, download_speed_unit=unit)
            client.download_limit = rate

        self.save_preference(save, "download speed", rollback=self.load_settings)

    def save_verify_downloads(self, enabled):
        window = self.window
        panel = window.setup_view if window.view == View.SETUP else window.settings_view

        def save():
            update_config(self.window.config_file, verify_downloads=enabled)

        self.save_preference(save, "download verification preference",
                             rollback=lambda: panel.set_verify_downloads(not enabled))

    def save_history_retention(self, days):
        self.save_preference(lambda: save_history_retention(self.window.config_file, days),
                             "download history retention")
