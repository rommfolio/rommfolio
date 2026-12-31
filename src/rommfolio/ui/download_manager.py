"""Display the active transfer and deliver its outcome to the current view."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from time import monotonic

from ..library.download_queue import DownloadQueue, MediaBatch
from ..library.history import TransferEvent
from ..library.inventory import LocalInstallation
from ..library.media_downloads import MediaSession
from ..library.results import InstallationResult, InstallationStatus
from ..library.transfers import DownloadRequest, Transfer
from .views import View


class DownloadManager(DownloadQueue):
    def __init__(self, window):
        super().__init__()
        self.window = window
        # Order history mutations without holding up clears during a ROM stream.
        self.history_writes = ThreadPoolExecutor(max_workers=1, thread_name_prefix="download-history")
        self.close_on_finish = False
        self.cancel_prompt = None

    def activate(self):
        window = self.window
        if window.view != View.DETAIL:
            return
        if not window.detail_view.download_button.get_sensitive():
            return
        detail = window.detail_view.current
        platform = window.detail_view.platform_for(detail.game)
        if platform is None:
            window.status_bar.set_message("This game's platform is no longer available.")
            return
        self.start(detail.game, platform, detail.selection)

    def retry(self, event):
        window = self.window
        platform = next((item for item in window.platforms_view.latest_platforms
                         if item["id"] == event.platform_id), None)
        if platform is None:
            window.status_bar.set_message("This game's platform is no longer available.")
            return
        self.start(event, platform)

    def start_media(self, refresh, *, gamelists=False):
        window = self.window
        selection = window.folder_settings.selection
        client = window.client
        if self.active or window.folder_settings.scanning or window.tasks.pending("media-folder"):
            window.status_bar.set_message("Wait for the current library operation to finish.")
            return
        if not client or window.connection_view.unavailable:
            window.status_bar.set_message("Connect to RomM to refresh gamelists." if gamelists else
                                          "Connect to RomM to download media.")
            return
        if not selection or not selection.root:
            window.status_bar.set_message("Choose a ROM folder first.")
            return
        if not gamelists and not window.folder_settings.media_folder:
            window.status_bar.set_message("Choose a media folder first.")
            return
        platforms = list(window.platforms_view.latest_platforms)
        cancel = Event()
        self.active = job = MediaBatch(client, "gamelists" if gamelists else "game media", cancel)
        window.navigation.transfer_count.set_label("1")
        window.settings_view.dialog.close()
        window.status_bar.start_download(job.title)
        last = 0

        def update(title, done, total):
            if self.active is job and not job.canceling:
                window.status_bar.update_download(title, done, total)

        def progress(title, done, total):
            nonlocal last
            now = monotonic()
            if not done or done == total or now - last >= 0.1:
                last = now
                window.tasks.post(update, title, done, total)

        # Read settings after any queued switch changes, without blocking later
        # preference writes for the duration of the download.
        session = window.platform_settings.preferences.submit(
            MediaSession, window.inventory, client, window.config_file, selection,
            cancel, lambda: window.client is client)

        def work():
            if gamelists:
                return session.result().refresh_gamelists(window.settings_file, platforms, progress)
            return session.result().batch(window.settings_file, platforms, progress, refresh=refresh)

        def finish(message):
            self.active = None
            if window.view == View.DETAIL:
                window.detail_view.render_installation(window.detail_view.current)
            window.status_bar.finish_download(message)
            window.navigation.problems.refresh()
            if self.close_on_finish:
                window.close()

        window.tasks.run(work, finish, on_error=finish)

    def start(self, game, platform, selection=None):
        window = self.window
        if isinstance(self.active, MediaBatch) or self.close_on_finish:
            window.status_bar.set_message("Wait for the current library operation to finish.")
            return
        if not window.client or window.connection_view.unavailable:
            window.status_bar.set_message("Downloads require a connection. Refresh Metadata in Preferences.")
            return
        if selection is None:
            selection = self.active.request.selection if self.active else window.folder_settings.selection
        try:
            if isinstance(game, LocalInstallation):
                request = DownloadRequest.redownload(game, platform, selection)
            elif isinstance(game, TransferEvent):
                request = DownloadRequest.retry(game, platform, selection)
            else:
                request = DownloadRequest.from_game(game, platform, selection)
        except ValueError as exc:
            window.status_bar.set_message(str(exc))
            return
        job = self.enqueue(window.client, request)
        if job is None:
            return
        if job is self.active:
            self.begin(job)
        else:
            self.queue_changed()

    def queue_changed(self):
        window = self.window
        window.navigation.transfer_count.set_label(str(1 + len(self.waiting)))
        if window.view == View.DETAIL:
            window.detail_view.render_installation(window.detail_view.current)
        window.downloads_view.changed()

    def begin(self, job):
        window = self.window
        request = job.request
        window.status_bar.start_download(request.title)
        self.queue_changed()

        def current():
            return (window.client is job.client and not window.connection_view.unavailable
                    and request.platform_id not in window.hidden_platforms
                    and any(p["id"] == request.platform_id and p.get("fs_slug") == request.slug
                            for p in window.platforms_view.latest_platforms))

        def prepare():
            return job.prepare(window.inventory, window.settings_file, window.config_file, current)

        window.tasks.run(prepare, self.prepared, on_error=self.prepare_failed, executor=self.history_writes)

    def next_download(self):
        if self.close_on_finish:
            self.window.close()
        elif self.active:
            self.begin(self.active)
        else:
            self.window.downloads_view.changed()

    def showing_active_game(self):
        window = self.window
        return (window.view == View.DETAIL and self.active.client is window.client
                and self.active.request.rom_id == window.detail_view.current.game["id"])

    def prepare_failed(self, error):
        window = self.window
        visible_download = self.showing_active_game()
        self.dismiss_cancel_prompt()
        self.advance()
        if window.view == View.DETAIL:
            detail = window.detail_view
            if visible_download and detail.current.local is None:
                detail.current = replace(detail.current, retryable=True,
                                         result=InstallationResult(InstallationStatus.ERROR, error))
            detail.render_installation(detail.current)
        window.navigation.problems.refresh()
        window.status_bar.finish_download(error)
        self.next_download()
        if self.active:
            window.status_bar.set_message(error)

    def prepared(self, transfer):
        window = self.window
        self.prepared_attempt(transfer)
        window.downloads_view.panel.start()
        window.downloads_view.changed()
        last_update = 0
        kind = "game"
        last_stage = None

        def progress(received, total, verifying=False):
            nonlocal last_update, last_stage
            stage = kind, verifying
            now = monotonic()
            if stage != last_stage or now - last_update >= 0.1 or received == total or not received:
                last_update, last_stage = now, stage
                window.tasks.post(self.update_progress, transfer, received, total, verifying, kind)

        panel = window.downloads_view.panel

        def display(callback, *args):
            if self.active is transfer and not transfer.canceling and window.client is transfer.client:
                callback(*args)

        def installed(result, local):
            if self.showing_active_game():
                detail = window.detail_view
                detail.current = replace(detail.current, folder=transfer.folder, result=result, local=local,
                                         selection=transfer.request.selection, retryable=False)
                detail.render_installation(detail.current)
            window.downloads_view.progress(transfer)
            if self.cancel_prompt:
                self.cancel_prompt.set_body(self.cancel_message())

        def item_changed(key, state):
            nonlocal kind
            kind = key
            window.tasks.post(display, panel.set_state, key, state)

        def finish_history(*args):
            self.history_writes.submit(transfer.inventory.history.finish, *args).result()

        def verification(checked, size):
            progress(checked, size, verifying=True)

        window.tasks.run(lambda: transfer.run(progress, finish_history=finish_history,
                                              verification=verification,
                                              on_installed=lambda *args: window.tasks.post(display, installed, *args),
                                              planned=lambda kinds: window.tasks.post(display, panel.plan, kinds),
                                              item_changed=item_changed), self.finish)

    def update_progress(self, transfer, received, total, verifying=False, kind="game"):
        window = self.window
        if self.active is transfer and window.client is transfer.client and not transfer.canceling:
            panel = window.downloads_view.panel
            panel.update(kind, received, total, verifying)
            if kind != "game":
                window.status_bar.update_download(f"{panel.name(kind)} · {transfer.request.title}",
                                                  received, total, verifying=verifying)
                return
            if verifying:
                # Read-back counts are per file, not the size of a multi-file transfer.
                transfer.verifying = received / total if total else 0
                window.status_bar.update_download(transfer.request.title, received, total, verifying=True)
            else:
                transfer.verifying = None
                transfer.received, transfer.total = received, total
                window.status_bar.update_download(transfer.request.title, received, total)
            window.downloads_view.progress(transfer)

    def is_downloading(self, game):
        return self.find(self.window.client, game["id"]) is not None

    def cancel_game(self, rom_id):
        job = self.find(self.window.client, rom_id)
        if job is self.active and job is not None:
            self.request_cancel()
        elif job:
            self.cancel_job(job)
            self.queue_changed()

    def cancel_message(self):
        if isinstance(self.active, Transfer) and self.active.downloading_media:
            return ("The game is installed. Completed media will be kept. "
                    "You can download missing media later in Preferences.")
        return ("An unfinished game download will need to start again. "
                "Installed games and completed media will be kept.")

    def request_cancel(self):
        if not self.active or self.active.canceling or self.cancel_prompt:
            return
        if isinstance(self.active, MediaBatch):
            self.cancel()  # Separate Preferences batch, not a game download.
            return

        def confirm():
            if self.cancel_prompt is prompt:
                self.cancel()

        def clear(*_):
            if self.cancel_prompt is prompt:
                self.cancel_prompt = None

        prompt = self.window.dialogs.confirm(
            "Cancel Download?", self.cancel_message(), confirm, destructive=True,
            cancel_label="_Keep Downloading", confirm_label="_Cancel Download")
        if prompt:
            self.cancel_prompt = prompt
            prompt.connect("response", clear)

    def dismiss_cancel_prompt(self):
        if self.cancel_prompt:
            self.cancel_prompt.close()

    def cancel(self):
        transfer = self.active
        if transfer is None:
            return
        window = self.window
        self.cancel_job(transfer, clear_queue=self.close_on_finish)
        if isinstance(transfer, MediaBatch):
            window.status_bar.mark_canceling(transfer.title)
            return
        window.status_bar.mark_canceling(transfer.request.title)
        if isinstance(transfer, Transfer):
            window.downloads_view.panel.canceling()
            window.downloads_view.progress(transfer)
        if self.showing_active_game():
            window.detail_view.show_download_canceling()

    def finish(self, outcome):
        window = self.window
        visible_download = self.showing_active_game()
        transfer = self.active
        self.dismiss_cancel_prompt()
        self.advance()
        result, local = outcome.result, outcome.local
        installed = result.status is InstallationStatus.INSTALLED
        if (transfer.request.missing is not None and window.view == View.DETAIL
                and window.client is transfer.client):
            detail = window.detail_view
            detail.render_installation(detail.current)
            if visible_download:
                detail.refresh_installation()
        elif visible_download:
            current = window.detail_view.current
            window.detail_view.show(replace(current, folder=transfer.folder, result=result,
                                            local=local if installed else local or current.local,
                                            selection=transfer.request.selection, retryable=not installed))
        elif window.view == View.DETAIL and window.client is transfer.client:
            window.detail_view.render_installation(window.detail_view.current)
        # Update the matching row in place, including if its tile is scrolled out of view.
        if window.client is transfer.client:
            window.navigation.problems.refresh()
            window.platforms_view.refresh_counts()
            window.games_view.update_badge(transfer.request.rom_id, local, result.status)
            if window.view == View.GAMES:
                window.games_view.listing.refresh_badges()
        if window.view == View.SETTINGS and window.folder_settings.selection is not None:
            window.folder_settings.show_folder(window.folder_settings.selection, recheck=True)
        window.status_bar.finish_download(result.message, success=installed and not outcome.has_warnings)
        self.next_download()

    def cancel_on_close(self):
        """Keep the window open until an active transfer finishes canceling."""
        if self.active is None:
            self.history_writes.shutdown(wait=False)
            return False
        self.close_on_finish = True
        self.cancel()
        return True
