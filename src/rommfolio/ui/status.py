"""Window-wide problems, page feedback and active download controls."""
from time import monotonic

from ..library.results import RECOVERY_HINT
from .gtk import Adw, GLib, Gtk, Pango


class StatusBar:
    def __init__(self, cancel_download, open_settings, retry_problems, preferences):
        self.preferences = preferences
        self.overlay = Adw.ToastOverlay()
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        # Hide the entire banner: an unrevealed button can still take directional focus.
        self.connection = Adw.Banner(visible=False, revealed=True, use_markup=False)
        self.recovery = Adw.Banner(visible=False, revealed=True, button_label="Preferences",
                                   title=f"Local operations are pending. {RECOVERY_HINT}")
        for banner in (self.connection, self.recovery):
            banner.connect("button-clicked", lambda *_: open_settings())
            self.widget.append(banner)
        self.changes = Adw.Banner(visible=False, revealed=True, button_label="Review")
        self.widget.append(self.changes)
        self.library_error = Adw.Banner(visible=False, revealed=True, button_label="Retry", use_markup=False)
        self.library_error.connect("button-clicked", lambda *_: retry_problems())
        self.widget.append(self.library_error)
        self.pending_recovery = False
        self.can_open_settings = False

        # Page errors and scan progress are also mirrored in the Downloads detail dialog.
        self.message = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, visible=False,
                                 margin_start=12, margin_end=12, margin_top=6)
        self.widget.append(self.message)
        self.busy = Gtk.Box(spacing=8, visible=False, margin_start=12, margin_end=12, margin_top=6)
        self.spinner = Adw.Spinner(halign=Gtk.Align.CENTER, hexpand=True, height_request=24)
        self.fraction = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER, visible=False)
        self.fraction.update_property([Gtk.AccessibleProperty.LABEL], ["Library operation progress"])
        self.cancel_scan = Gtk.Button(label="Cancel Scan", visible=False)
        for item in (self.spinner, self.fraction, self.cancel_scan):
            self.busy.append(item)
        self.widget.append(self.busy)
        self.busy_page = None
        self.report = None

        self.transfer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False,
                                margin_top=6, margin_start=12, margin_end=12)
        self.transfer_message = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.transfer.append(self.transfer_message)
        controls = Gtk.Box(spacing=8)
        self.progress = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER, width_request=96)
        self.progress.update_property([Gtk.AccessibleProperty.LABEL], ["Download progress"])
        self.transfer_spinner = Adw.Spinner(hexpand=True, halign=Gtk.Align.CENTER)
        controls.append(self.transfer_spinner)
        controls.append(self.progress)
        self.cancel_button = Gtk.Button(use_underline=True, label="Ca_ncel Download")
        self.cancel_button.connect("clicked", lambda *_: cancel_download())
        controls.append(self.cancel_button)
        self.transfer.append(controls)
        self.widget.append(self.transfer)

    def begin_work(self, message, *, preferences, scanning, moving=False):
        self.set_message(message or "Loading…", announce=bool(message))
        self.set_fraction(None)
        self.cancel_scan.set_label("Stop Move" if moving else "Cancel Scan")
        self.cancel_scan.set_visible(scanning)
        self.cancel_scan.set_sensitive(True)
        self.busy.set_visible(True)
        if preferences:
            # The preferences page is insensitive during a blocking request.
            # Keep cancellation and feedback outside that page.
            self.widget.remove(self.busy)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=3,
                              ellipsize=Pango.EllipsizeMode.MIDDLE, label=self.get_message())
            self.message.bind_property("label", label, "label")
            box.append(label)
            box.append(self.busy)
            title = "Scanning ROM Library" if scanning else "Updating Platform Folder"
            page = Adw.StatusPage(title="Moving Managed ROMs" if moving else title, child=box)
            self.busy_page = Adw.NavigationPage(title=page.get_title(), child=page, can_pop=False)
            self.preferences.dialog.push_subpage(self.busy_page)
        if scanning:
            self.cancel_scan.grab_focus()

    def set_fraction(self, fraction):
        self.spinner.set_visible(fraction is None)
        self.fraction.set_visible(fraction is not None)
        if fraction is not None:
            self.fraction.set_fraction(fraction)

    def reporter(self, tasks):
        next_update = 0

        def display(message, fraction):
            if self.report is report:
                self.set_message(message, announce=False)
                self.set_fraction(fraction)

        def report(message, fraction=None):
            nonlocal next_update
            now = monotonic()
            if now >= next_update:
                next_update = now + 0.1
                tasks.post(display, message, fraction)

        self.report = report
        return report

    def mark_scan_canceling(self, *, moving=False):
        self.report = None
        self.cancel_scan.set_sensitive(False)
        self.set_fraction(None)
        self.set_message("Stopping the move…" if moving else "Canceling the ROM library scan…")

    def end_work(self):
        self.report = None
        self.busy.set_visible(False)
        self.set_fraction(None)
        if self.busy_page:
            self.preferences.dialog.pop_subpage()
            self.busy_page = None
            self.busy.get_parent().remove(self.busy)
            self.widget.insert_child_after(self.busy, self.message)
        self.update_visibility()

    def set_changes(self, count):
        noun = "game" if count == 1 else "games"
        self.changes.set_title(f"Server files changed for {count:,} {noun}")
        self.changes.set_visible(bool(count))
        self.update_visibility()

    def set_connection(self, text):
        self.connection.set_title(text)
        self.connection.set_visible(bool(text))
        self.update_visibility()

    def set_library_error(self, text):
        self.library_error.set_title(text)
        self.library_error.set_visible(bool(text))
        self.update_visibility()

    def set_pending_recovery(self, pending):
        self.pending_recovery = pending
        self.update_visibility()

    def set_settings_available(self, available):
        self.can_open_settings = available
        self.connection.set_button_label("Preferences" if available else None)
        self.update_visibility()

    def update_visibility(self):
        # Setup and Preferences already have their own conditional recovery button.
        self.recovery.set_visible(self.pending_recovery and self.can_open_settings)
        self.widget.set_visible(any(item.get_visible() for item in self.widget))

    def focus_step(self, direction):
        # Use display order even before GTK allocates a newly shown banner.
        items = list(self.widget)
        if direction == "up":
            items.reverse()
        current = self.widget.get_focus_child()
        start = items.index(current) + 1 if current in items else 0
        return any(item.get_mapped() and item.child_focus(Gtk.DirectionType.TAB_FORWARD)
                   for item in items[start:])

    def feedback_target(self):
        dialog = self.preferences.dialog
        return dialog if dialog.get_mapped() else self.overlay

    def notify(self, message):
        self.feedback_target().add_toast(Adw.Toast(title=message, use_markup=False))

    def set_message(self, message, *, announce=True):
        if announce and message and message != self.get_message():
            self.feedback_target().announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.preferences.banner.set_title(message)
        self.preferences.banner.set_revealed(bool(message))
        self.message.set_text(message)
        self.message.set_visible(bool(message))
        self.update_visibility()

    def get_message(self):
        return self.message.get_text()

    def start_download(self, title):
        self.transfer_spinner.set_visible(True)
        self.progress.set_visible(False)
        self.transfer_message.set_text(f"Preparing {title}…")
        self.feedback_target().announce(self.transfer_message.get_text(), Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.cancel_button.set_sensitive(True)
        self.transfer.set_visible(True)
        self.set_message("")

    def update_download(self, title, received, total, *, verifying=False):
        finishing = bool(total) and received >= total and not verifying
        action = "Verifying" if verifying else "Finishing" if finishing else "Downloading"
        self.transfer_spinner.set_visible(not total or finishing)
        self.progress.set_visible(bool(total) and not finishing)
        amount = f"{GLib.format_size(received)} / {GLib.format_size(total)}" if total else GLib.format_size(received)
        self.progress.set_fraction(min(received / total, 1.0) if total else 0.0)
        self.transfer_message.set_text(f"{action} {title} · {amount}")

    def mark_canceling(self, title):
        self.transfer_spinner.set_visible(True)
        self.progress.set_visible(False)
        self.transfer_message.set_text(f"Canceling {title}…")
        self.cancel_button.set_sensitive(False)

    def finish_download(self, message, *, success=False):
        self.transfer.set_visible(False)
        if success:
            self.update_visibility()
            self.notify(message)
        else:
            self.set_message(message)
