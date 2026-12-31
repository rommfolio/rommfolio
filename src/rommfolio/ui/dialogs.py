"""Shared modal dialogs for the library window."""
from importlib.metadata import PackageNotFoundError, version

from .gtk import Adw, Gtk, Pango
from .styles import icon_button


class WindowDialogs:
    def __init__(self, window):
        self.window = window
        self.quit_dialog = None
        self.quitting = False
        self.modal_window: Gtk.Window | None = None
        self.carousel = None

    @property
    def active(self):
        return self.quit_dialog or self.modal_window or self.window.get_visible_dialog()

    @property
    def blocking(self):
        # Preferences routes its own input.
        dialog = self.active
        if dialog is self.window.settings_view.dialog:
            return None
        return dialog

    def dismiss(self):
        """Close the active modal and report whether it handled the action."""
        if self.active is None:
            return False
        self.active.close()
        return True

    def show_about(self):
        try:
            app_version = version("rommfolio")
        except PackageNotFoundError:  # Running from an uninstalled checkout.
            app_version = "Development"
        self.present_dialog(Adw.AboutDialog(
            application_name="Rommfolio", application_icon="io.github.rommfolio.rommfolio",
            version=app_version, license_type=Gtk.License.GPL_3_0,
            website="https://rommfolio.github.io/",
        ))

    def show_shortcuts(self):
        dialog = Adw.ShortcutsDialog()
        navigation = Adw.ShortcutsSection(title="Navigation")
        for title, keys in (
            ("Move Focus", "Left Right Up Down"),
            ("Activate", "Return"),
            ("Go Back or Close", "Escape <Alt>Left"),
            ("Previous View", "<Control>Page_Up"),
            ("Next View", "<Control>Page_Down"),
            ("Previous Game Page", "Page_Up"),
            ("Next Game Page", "Page_Down"),
            ("First Game", "<Control>Home"),
            ("Last Game", "<Control>End"),
            ("Search", "<Control>f"),
            ("Filters", "F9"),
        ):
            navigation.add(Adw.ShortcutsItem.new(title, keys))
        dialog.add(navigation)
        general = Adw.ShortcutsSection(title="General")
        for title, keys in (
            ("Preferences", "<Control>comma"),
            ("Keyboard Shortcuts", "<Control>question"),
            ("Main Menu", "F10"),
            ("Close", "<Control>w"),
            ("Quit", "<Control>q"),
        ):
            general.add(Adw.ShortcutsItem.new(title, keys))
        dialog.add(general)
        self.present_dialog(dialog)

    def quit_warning(self):
        if self.window.download_manager.active is not None:
            if self.window.download_manager.waiting:
                return "Quitting cancels the current download and clears the queue. Retries start from scratch."
            return "Quitting cancels the download. If you retry, the download starts from scratch."
        if self.window.folder_settings.moving:
            return "Quitting stops the move. Use Retry Local Recovery to finish an interrupted move."
        if self.window.folder_settings.scanning:
            return "Quitting cancels the ROM library scan. You can start another scan later."
        return ""

    def confirm_quit(self):
        if self.quit_dialog is not None or self.quitting:
            return
        warning = self.quit_warning()
        dialog = Adw.AlertDialog(heading="Quit Rommfolio?", body=warning or "Would you like to quit Rommfolio?")
        dialog.add_response("cancel", "_Continue" if warning else "_Cancel")
        dialog.add_response("confirm", "_Quit")
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        if warning:
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)

        def respond(_, response):
            self.quit_dialog = None
            if response == "confirm":
                self.quitting = True
                self.window.close()

        self.quit_dialog = dialog
        dialog.connect("response", respond)
        self.present_dialog(dialog)

    def confirm(self, title, message, on_confirm, *, confirm_label, destructive=False, cancel_label="_Cancel",
                alternative=None):
        if self.blocking is not None:
            return
        dialog = Adw.AlertDialog(heading=title, body=message)
        dialog.add_response("cancel", cancel_label)
        dialog.add_response("confirm", confirm_label)
        if alternative:
            dialog.add_response("alternative", alternative[0])
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        if destructive:
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)

        def respond(_, response):
            if response == "confirm":
                on_confirm()
            elif response == "alternative":
                alternative[1]()

        dialog.connect("response", respond)
        self.present_dialog(dialog)
        return dialog

    def present_dialog(self, dialog):
        self.window.input.attach_keys(dialog)
        self.window.input.clear_held()
        dialog.connect("closed", lambda _: self.window.input.clear_held())
        dialog.present(self.modal_window or self.window)
        if isinstance(dialog, Adw.AlertDialog) and dialog.get_default_widget():
            dialog.set_focus(dialog.get_default_widget())

    def download_actions(self, title, current_event, progress_text, on_close, *, focus_details=False):
        window = self.window
        downloads = window.downloads_view
        dialog = Adw.Dialog(title="Download Details")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=20,
                       margin_bottom=20, margin_start=20, margin_end=20)
        heading = Gtk.Label(label=title, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48)
        heading.add_css_class("title-2")
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        info.append(heading)
        status = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48)
        info.append(status)
        body.append(Gtk.ScrolledWindow(child=info, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                       propagate_natural_height=True, max_content_height=420))
        actions = Adw.WrapBox(child_spacing=8, line_spacing=8, align=1.0)
        body.append(actions)
        dialog.set_child(body)

        def add_action(label, callback):
            button = Gtk.Button(use_underline=True, label=label)
            button.connect("clicked", callback)
            actions.append(button)
            return button

        def run_action(button, action):
            if (self.active is dialog and button.get_visible() and button.get_sensitive()
                    and (current := current_event()) is not None):
                dialog.close()
                action(current)

        def show_details(button):
            if self.active is dialog and (current := current_event()) is not None:
                dialog.close()
                downloads.open_details(current, from_actions=True)

        details = add_action("_Game Details", show_details)
        retry = add_action("_Retry", lambda button: run_action(button, downloads.retry))
        dismiss = add_action("_Dismiss", lambda button: run_action(button, downloads.dismiss))
        cancel = add_action("Ca_ncel Download", lambda button: run_action(button, downloads.cancel))
        close = add_action("_Close", lambda _: dialog.close())
        dialog.set_default_widget(close)

        def refresh():
            current = current_event()
            if current is None:
                dialog.close()
                return
            progress = progress_text()
            status.set_text(f"{progress}\n{current.message}" if current.message else progress)
            focus = dialog.get_focus()
            failed = current.state == "failed"
            retry.set_visible(failed)
            manager = window.download_manager
            job = manager.find(window.client, current.rom_id)
            retry.set_sensitive(job is None)
            panel = downloads.panel.widget
            if current.state == "active" and job and job.history_id == current.id and current.id > 0:
                if panel.get_parent() is not info:
                    if panel.get_parent():
                        panel.get_parent().remove(panel)
                    info.append(panel)
            elif panel.get_parent() is info:
                info.remove(panel)
            dismiss.set_visible(failed)
            cancel.set_visible(current.state in ("active", "queued"))
            cancel.set_sensitive(downloads.can_cancel(current))
            if focus in (retry, dismiss, cancel) and not (focus.get_visible() and focus.is_sensitive()):
                dialog.set_focus(close)

        # A narrow dialog switches to a bottom sheet during its first allocation.
        def focus_close(button, clock):
            if not button.get_width():
                return True
            if self.active is dialog and dialog.get_focus() is details:
                button.grab_focus()
            return False

        refresh()
        if not focus_details:
            close.add_tick_callback(focus_close)
        dialog.set_focus(details if focus_details else close)

        def closed(_):
            if downloads.panel.widget.get_parent() is info:
                info.remove(downloads.panel.widget)
            on_close()

        dialog.connect("closed", closed)
        self.present_dialog(dialog)
        return refresh

    def server_changes(self, titles, dismissed):
        dialog = Adw.AlertDialog(heading="Server Files Changed",
                                 body="Files changed on RomM. Your local copies are unchanged.")
        games = Gtk.Label(label="\n".join(sorted(titles, key=str.casefold)), wrap=True,
                          wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0)
        dialog.set_extra_child(Gtk.ScrolledWindow(child=games, propagate_natural_height=True,
                                                  hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                  max_content_height=320))
        dialog.add_response("later", "_Close")
        dialog.add_response("acknowledge", "_Acknowledge")
        dialog.set_default_response("later")
        dialog.set_close_response("later")
        dialog.connect("response", lambda _, response: response == "acknowledge" and dismissed())
        self.present_dialog(dialog)

    def move_screenshot(self, step):
        target = round(self.carousel.get_position()) + step
        if 0 <= target < self.carousel.get_n_pages():
            self.carousel.scroll_to(self.carousel.get_nth_page(target), True)

    def show_screenshot(self, strip, index):
        if self.blocking is not None:
            return
        window = self.window
        origin = window.get_focus()
        dialog = Gtk.Window(transient_for=window, modal=True, decorated=False,
                            destroy_with_parent=True, default_width=800, default_height=600)
        dialog.add_css_class("rommfolio-screenshot-viewer")
        total = len(strip.paths)
        carousel = self.carousel = Adw.Carousel(allow_mouse_drag=True, interactive=total > 1, opacity=0)
        for i in range(total):
            picture = Gtk.Picture(paintable=strip.textures.get(i), content_fit=Gtk.ContentFit.CONTAIN,
                                  can_shrink=True, hexpand=True, vexpand=True,
                                  alternative_text=f"{strip.title} — Screenshot {i + 1} of {total}")
            carousel.append(picture)

        # The carousel needs its first allocation before it can position a page.
        def select_page(widget, _clock):
            if not widget.get_width():
                return True
            widget.scroll_to(widget.get_nth_page(index), False)
            widget.set_opacity(1)
            return False

        carousel.add_tick_callback(select_page)
        overlay = Gtk.Overlay(child=carousel)
        close = icon_button("window-close-symbolic", "Close Screenshot",
                            halign=Gtk.Align.END, valign=Gtk.Align.START, margin_top=12, margin_end=12)
        overlay.add_overlay(close)
        close.connect("clicked", lambda _: dialog.close())
        previous = icon_button("go-previous-symbolic", "Previous Screenshot",
                              halign=Gtk.Align.START, valign=Gtk.Align.CENTER, margin_start=12)
        following = icon_button("go-next-symbolic", "Next Screenshot",
                               halign=Gtk.Align.END, valign=Gtk.Align.CENTER, margin_end=12)
        previous.connect("clicked", lambda _: self.move_screenshot(-1))
        following.connect("clicked", lambda _: self.move_screenshot(1))
        overlay.add_overlay(previous)
        overlay.add_overlay(following)
        status = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, can_target=False)
        for control in (status, previous, following, close):
            control.add_css_class("osd")
        overlay.add_overlay(status)

        def render(page, textures):
            picture = carousel.get_nth_page(page)
            picture.set_paintable(textures.get(page))
            status.set_visible(picture.get_paintable() is None)
            status.set_text("Screenshot Unavailable" if page in textures else "Loading Screenshot…")

        def changed(_, page):
            if self.modal_window is not dialog:
                return
            old = strip.viewer_index
            if old is not None and not strip.start <= old < strip.start + strip.slots:
                carousel.get_nth_page(old).set_paintable(None)
            dialog.set_title(carousel.get_nth_page(page).get_alternative_text())
            if (page == 0 and previous.has_focus()) or (page == total - 1 and following.has_focus()):
                close.grab_focus()
            previous.set_visible(page > 0)
            following.set_visible(page + 1 < total)
            strip.view_page(page, render)

        dialog.set_child(overlay)
        dialog.fullscreen()
        self.modal_window = dialog
        changed(carousel, index)
        page_handler = carousel.connect("page-changed", changed)

        def closed(_):
            carousel.disconnect(page_handler)
            self.modal_window = None
            self.carousel = None
            strip.view_page(None, None)
            window.input.clear_held()
            if origin and origin.get_mapped():
                origin.grab_focus()
            return False

        dialog.connect("close-request", closed)
        dialog.connect("notify::is-active", lambda *_: window.input.clear_held())
        window.input.attach_keys(dialog)
        dialog.present()
        close.grab_focus()
