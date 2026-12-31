"""Coordinate ROM library setup, folder changes and rescans."""
from pathlib import Path
from threading import Event

from ..config import read_config
from ..library.destinations import (
    check_gamelist_root,
    check_media_roots,
    check_selection,
    default_media_folder,
    media_root,
    normalized_library_root,
)
from ..library.filesystem import (
    inspect_library_folder,
    library_accessible,
    library_disk_usage,
)
from ..library.operations import (
    FolderSelectionResult,
    change_mapping,
    change_media_folder,
    refresh,
    rescan_library,
    select_library,
)
from ..library.relocation import move_library
from ..library.results import LibrarySwitchCancelled, with_recovery_hint
from .gtk import Gio, GLib, Gtk
from .views import View


def choose_base_folder(parent, root, selected_folder, report, *, title="Choose ROM Library Folder",
                       on_cancel=None):
    def chosen(dialog, result):
        try:
            selected = dialog.select_folder_finish(result)
        except GLib.Error as exc:
            if on_cancel:
                on_cancel()
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                report(f"Could not choose folder: {exc.message}")
            return
        path = selected.get_path()
        if not path:
            if on_cancel:
                on_cancel()
            report("Choose a local filesystem folder.")
            return
        selected_folder(Path(path))

    dialog = Gtk.FileDialog(title=title, modal=True)
    if root is not None:
        dialog.set_initial_folder(Gio.File.new_for_path(str(root)))
    dialog.select_folder(parent, None, chosen)


def scan_message(scan):
    message = (f"ROM library scanned: {scan.verified} verified · {scan.incomplete} incomplete · "
               f"{scan.conflicting} conflicting · {scan.skipped} skipped")
    if scan.missing:
        message += f" · {scan.missing} missing"
    if scan.unmapped:
        message += " · Unmapped: " + ", ".join(f"{folder} ({title})" for folder, title in scan.unmapped)
    return message


class FolderSettings:
    def __init__(self, window):
        self.window = window
        self.usage_cancel = Event()
        self.selection = None
        self.moving = self.move_pending = False
        self.media_folder = None
        self.initial_folder = None
        self._folder_scan_cancel = None
        self._close_after_folder_scan = False

    @property
    def scanning(self):
        return self._folder_scan_cancel is not None

    def begin_folder_scan(self):
        self._folder_scan_cancel = Event()
        return self._folder_scan_cancel

    def cancel_folder_scan(self, *, close_on_finish=False):
        if self._folder_scan_cancel is None:
            return False
        self._close_after_folder_scan |= close_on_finish
        self._folder_scan_cancel.set()
        self.window.status_bar.mark_scan_canceling(moving=self.moving)
        return True

    def finish_folder_scan(self, message):
        self._folder_scan_cancel = None
        self.moving = False
        self.window.status_bar.set_message(message)
        if self._close_after_folder_scan:
            self._close_after_folder_scan = False
            self.window.close()
            return True
        return False

    def show_folder(self, selection, *, recheck=False):
        window = self.window
        view, client = window.view, window.client
        panel = window.setup_view if view == View.SETUP else window.settings_view
        self.usage_cancel.set()
        cancel = self.usage_cancel = Event()
        if view == View.SETUP and not recheck:
            panel.set_scan_summary("")
        self.selection = selection
        if not recheck:
            panel.recovery_button.set_visible(False)
            self.initial_folder = None
            panel.set_library_folder("", available=False, checking=selection is not None)
        if selection is None:
            return

        def current():
            return not cancel.is_set() and window.view == view and window.client is client and self.selection == selection

        def inspect():
            root = selection.root
            if root is None and view == View.SETUP:
                saved = read_config(window.config_file).get("rom_folder")
                if isinstance(saved, str) and "\0" not in saved and Path(saved).is_absolute():
                    root = Path(saved)
            info = inspect_library_folder(root, writable=view == View.SETUP)
            check_selection(window.inventory, selection)
            pending = selection.root is not None and window.inventory.has_pending_work()
            return root, info, pending, pending and bool(window.inventory.pending_library_move())

        def loaded(result):
            root, (display, available, free), pending, self.move_pending = result
            retry = pending and window.download_manager.active is None
            if not retry and window.get_focus() == panel.recovery_button:
                panel.folder_button.grab_focus()
            panel.recovery_button.set_visible(retry)
            self.initial_folder = root if available else None
            if selection.root is None and root is not None:
                panel.set_library_folder(display, available=available, free=free, suggested=True)
                return
            panel.set_library_folder(display, available=available, free=free)
            if available and view == View.SETTINGS:
                window.tasks.run(lambda: library_disk_usage(selection.root, cancel),
                                 lambda used: panel.update_available_space(free, used),
                                 key="folder-usage", library_bound=True, accepts=current)

        def failed(error):
            self.initial_folder = None
            panel.set_library_folder("", available=False)
            window.status_bar.set_message(error)

        window.tasks.run(inspect, loaded, key="folder-info", library_bound=True, accepts=current,
                         on_error=failed)

    def retry_recovery(self):
        window = self.window
        selection, client = self.selection, window.client
        if (window.view not in (View.SETUP, View.SETTINGS) or selection is None or selection.root is None
                or window.tasks.pending("local-recovery")):
            return

        if self.move_pending:
            self._move(None)
            return

        def recover():
            warning = refresh(window.inventory, window.settings_file, selection=selection, config_file=window.config_file)
            check_selection(window.inventory, selection)
            return warning

        def finished(message):
            window.status_bar.set_message(message or "")
            if not message:
                window.status_bar.notify("Local recovery complete.")
            self.refresh_after_recovery()

        def failed(error):
            finished(with_recovery_hint(f"Could not complete local recovery: {error}"))

        window.status_bar.set_message("Recovering local operations…")
        window.tasks.run(recover, finished, on_error=failed, key="local-recovery", library_bound=True,
                         accepts=lambda: window.client is client and self.selection == selection)

    def refresh_after_recovery(self):
        # Some journals may have completed even when another operation failed.
        window = self.window
        self.refresh_inventory()
        if window.view in (View.SETUP, View.SETTINGS) and self.selection is not None:
            self.show_folder(self.selection, recheck=True)
            window.platform_settings.load_mappings(self.selection, recheck=True)

    def refresh_inventory(self):
        window = self.window
        window.navigation.problems.refresh()
        window.platforms_view.refresh_counts()
        if window.view == View.GAMES:
            window.games_view.listing.refresh_badges()
        elif window.view == View.DETAIL:
            window.detail_view.refresh_installation()
        elif window.view == View.DOWNLOADS:
            window.downloads_view.changed()

    def finish_setup(self):
        window = self.window
        selection, client = self.selection, window.client
        if window.view != View.SETUP:
            return
        if selection is None or selection.root is None or self.initial_folder is None:
            self.choose_folder(suggested=self.initial_folder)
            return
        ids, hidden = window.setup_view.visibility_choices()
        covers = window.setup_view.download_all_covers.get_active()

        def finish():
            if not library_accessible(selection.root, writable=True):
                return None
            check_selection(window.inventory, selection)
            return window.platform_settings.save_choices(ids, hidden, download_all_covers=covers)

        def finished(warning):
            if window.client is not client or self.selection != selection or window.view != View.SETUP:
                return
            if warning is None:
                self.show_folder(selection)
                window.status_bar.set_message("Choose an accessible ROM library folder.")
                return
            window.platform_settings.download_all_covers = covers
            window.hidden_platforms = (window.hidden_platforms - ids) | hidden
            window.navigation.resume_games(warning=warning)
            window.connection_view.fetched = None
            window.connection_view.start_sync()

        # Commit visibility and covers after any edits still queued from Setup.
        window.request(finish, finished, executor=window.platform_settings.preferences)

    def _confirm_rescan(self, start):
        self.window.dialogs.confirm(
            "Rescan ROM Folder?",
            "Checking every recorded ROM file and looking for new games can take a long time. "
            "You can cancel without changing the inventory.",
            start, confirm_label="_Rescan")

    def _move(self, root):
        window = self.window
        selection = self.selection
        if window.download_manager.active is not None:
            window.status_bar.set_message("Wait for the download to finish before changing folders.")
            return

        def work(cancel, progress, on_warning):
            try:
                selected = move_library(window.inventory, root, selection=selection, config_file=window.config_file,
                                        cancel=cancel, progress=progress)
                return FolderSelectionResult(selected)
            except (LibrarySwitchCancelled, OSError, ValueError) as exc:
                if window.inventory.pending_library_move():
                    reason = "Move paused." if isinstance(exc, LibrarySwitchCancelled) else str(exc)
                    raise ValueError(with_recovery_hint(reason)) from exc
                raise

        self._run_folder_work(work, "Could not finish ROM folder move", rescan=False, moving=True)

    def _run_folder_work(self, work, error_prefix, *, rescan, moving=False):
        window = self.window
        view, client = window.view, window.client
        selection = self.selection
        generation = window.tasks.library_generation
        inspecting = window.tasks.pending("folder-info")
        loading_mappings = window.tasks.pending("folder-mappings")
        self.moving = moving
        cancel = self.begin_folder_scan()
        if view == View.SETUP:
            window.setup_view.continue_button.set_label("Moving…" if moving else "Scanning…")
            window.setup_view.continue_button.set_sensitive(False)
        progress = window.status_bar.reporter(window.tasks)

        warnings = []

        def fetch():
            try:
                result = work(cancel, progress, warnings.append)
                check_selection(window.inventory, result.selection)
                return result
            except LibrarySwitchCancelled:
                return None

        def finished(result, error=None):
            if (window.view != view or window.client is not client or self.selection != selection
                    or generation != window.tasks.library_generation):
                self.finish_folder_scan("Library changed. Refresh to see the current inventory.")
                return
            current = result.selection if result else selection
            if current != selection:
                window.library_folder_changed(current.root)
                window.platform_settings.remember_rom_folder(current.root)
                if view == View.SETTINGS:
                    window.platform_settings.load_settings()
            else:
                window.navigation.problems.refresh()
            # Retry inspections that may have finished while the panel was in View.LOADING.
            if view == View.GAMES:
                window.platforms_view.refresh_counts()
                window.games_view.listing.refresh_badges()
            elif view == View.SETUP or result or inspecting or moving:
                self.show_folder(current)
            if view in (View.SETUP, View.SETTINGS) and (loading_mappings or current != selection):
                window.platform_settings.load_mappings(current)
            canceled = "ROM library scan canceled." if rescan else str(LibrarySwitchCancelled())
            message = error or canceled
            if result:
                message = "Managed ROMs moved." if moving else scan_message(result.scan)
                if view == View.SETUP and not moving:
                    window.setup_view.set_scan_summary(message)
                    message = ""
            self.finish_folder_scan(" · ".join(filter(None, (message, *warnings))))

        window.request(fetch, finished, on_error=lambda error: finished(None, f"{error_prefix}: {error}"))

    def choose_media(self):
        window = self.window
        selection, client, view = self.selection, window.client, window.view

        def selected(root):
            if window.view == view and self.selection is selection and window.client is client:
                self.set_media(root)

        if view in (View.SETTINGS, View.SETUP):
            choose_base_folder(window, self.media_folder or default_media_folder(), selected,
                               window.status_bar.set_message,
                               title="Choose Media Folder")

    def set_media(self, root):
        window = self.window
        selection, client, view = self.selection, window.client, window.view
        panel = window.setup_view if view == View.SETUP else window.settings_view
        if view not in (View.SETTINGS, View.SETUP) or selection is None:
            return
        if window.download_manager.active is not None:
            window.status_bar.set_message("Wait for the download to finish before changing folders.")
            return

        def save():
            change_media_folder(window.inventory, window.config_file, root, selection=selection)
            return inspect_library_folder(root, writable=True)

        def saved(info):
            self.media_folder = root
            panel.set_media_folder(*info)
            window.status_bar.set_message("")

        window.tasks.run(save, saved, key="media-folder", library_bound=True,
                         executor=window.platform_settings.preferences,
                         accepts=lambda: window.view == view and window.client is client,
                         on_error=lambda error: window.status_bar.set_message(
                             f"Could not save media folder: {error}"))

    def choose_folder(self, *, suggested=None):
        window = self.window
        if window.view not in (View.SETUP, View.SETTINGS):
            return
        if window.download_manager.active is not None:
            window.status_bar.set_message("Wait for the download to finish before changing folders.")
            return
        if window.tasks.pending("media-folder"):
            window.status_bar.set_message("Saving media folder…")
            return
        view = window.view
        client = window.client
        selection = self.selection
        if selection is None:
            window.status_bar.set_message("Checking ROM library folder…")
            window.platform_settings.load_settings(choose=True)
            return

        def current_panel():
            return window.view == view and window.client is client and self.selection is selection

        def selected(root):
            if not current_panel() or window.download_manager.active is not None:
                return
            try:
                chosen = normalized_library_root(root)
            except ValueError as exc:
                window.status_bar.set_message(str(exc))
                return
            current = selection.root
            changing = current is not None and normalized_library_root(current) != chosen
            if current is None:
                error_prefix = "Could not set ROM library"
            elif changing:
                error_prefix = "Could not switch ROM library"
            else:
                error_prefix = "Could not rescan ROM library"
            platforms = tuple(window.platforms_view.latest_platforms)

            def scan():
                if not current_panel():
                    return
                if window.download_manager.active is not None:
                    window.status_bar.set_message("Wait for the download to finish before changing folders.")
                    return

                def work(cancel, progress, on_warning):
                    config = read_config(window.config_file)
                    if "media_folder" in config:
                        check_media_roots(root, media_root(config))
                    if "es_de_folder" in config:
                        check_gamelist_root(config, root)
                    return select_library(window.inventory, window.settings_file, client, platforms, root,
                                          selection=selection, cancel=cancel, progress=progress,
                                          config_file=window.config_file, on_warning=on_warning)

                self._run_folder_work(work, error_prefix, rescan=current is not None and not changing)

            if changing:
                window.dialogs.confirm(
                    "Change ROM Library Folder?",
                    "Move managed ROMs to the new folder and keep media ownership. "
                    "Originals are removed only after verification. Saves and other files stay behind.\n\n"
                    "Or scan the new folder without moving files. This forgets current media ownership.",
                    scan, confirm_label="_Scan Only",
                    alternative=("_Move Managed ROMs", lambda: current_panel() and self._move(root)))
            elif current is not None:
                self._confirm_rescan(scan)
            else:
                scan()

        def report(message):
            if current_panel():
                window.status_bar.set_message(message)

        if suggested is not None:
            selected(suggested)
        else:
            choose_base_folder(window, self.initial_folder or Path.home() / "ROMs", selected, report)

    def rescan(self):
        window = self.window
        view = window.view
        if view not in (View.SETUP, View.SETTINGS) and not (
                view == View.GAMES and window.games_view.listing.installed_scope):
            return
        if window.download_manager.active is not None:
            window.status_bar.set_message("Wait for the download to finish before rescanning.")
            return
        selection = self.selection
        if selection is None or selection.root is None:
            return
        client, platforms = window.client, tuple(window.platforms_view.latest_platforms)

        def work(cancel, progress, on_warning):
            summary = rescan_library(window.inventory, window.settings_file, client, platforms,
                                     selection=selection, cancel=cancel, progress=progress)
            return FolderSelectionResult(selection, summary)

        def start():
            if window.view != view or window.client is not client or self.selection is not selection:
                return
            if window.download_manager.active is not None:
                window.status_bar.set_message("Wait for the download to finish before rescanning.")
                return
            self._run_folder_work(work, "Could not rescan ROM library", rescan=True)

        self._confirm_rescan(start)

    def save_folder(self, ident, slug, override):
        window = self.window
        view = window.view
        if view not in (View.SETUP, View.SETTINGS):
            return
        if window.download_manager.active is not None:
            window.status_bar.set_message("Wait for the download to finish before changing folders.")
            return
        client = window.client
        platforms = tuple(window.platforms_view.latest_platforms)
        panel = window.setup_view if view == View.SETUP else window.settings_view
        entry = panel.folder_fields[ident][1]
        selection = self.selection
        if selection is None:
            return

        progress = window.status_bar.reporter(window.tasks)

        def save():
            message = change_mapping(window.inventory, window.settings_file, slug,
                                     override, platforms, selection=selection, progress=progress,
                                     config_file=window.config_file)
            check_selection(window.inventory, selection)
            return message

        def saved(message):
            if window.view != view or window.client is not client or self.selection is not selection:
                return
            window.platform_settings.load_mappings(selection)
            window.status_bar.set_message("")
            window.status_bar.notify(message)

        def failed(error):
            window.status_bar.set_message(error)
            self.show_folder(selection, recheck=True)

        def start():
            if window.view == view and window.client is client and self.selection is selection:
                window.request(save, saved, on_error=failed, changes_inventory=True,
                               loading="Checking platform folder…")

        def preview():
            with window.inventory.transaction() as db:
                return db.execute("SELECT count(*) FROM installs WHERE platform_id=?", (ident,)).fetchone()[0]

        def reviewed(count):
            if not count:
                start()
                return
            window.dialogs.confirm("Move Managed Files?",
                                   f"Close ES-DE first. This affects {count} game(s).\n\n"
                                   f"ROMs, media and matching gamelist entries: {entry.saved} → {override}",
                                   start, confirm_label="_Apply")

        window.tasks.run(preview, reviewed, key="mapping-preview", library_bound=True, on_error=failed,
                         accepts=lambda: window.view == view and self.selection is selection and window.client is client)
