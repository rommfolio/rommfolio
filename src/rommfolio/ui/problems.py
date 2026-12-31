"""Review recorded problems and act on one selected installation."""
import sqlite3

from ..library.destinations import check_selection
from ..library.filesystem import open_root
from ..library.local_library import containing_folder, preview_removal, recheck, remove
from ..library.results import RECOVERY_HINT
from .detail import RemovalPage, launch_folder
from .gtk import Adw, Gtk, Pango
from .inspection import STATUS, recorded_paths
from .views import View

DEFAULT_NOTICE = "Recorded status and expected paths. Select a game to act on it."


class LibraryProblems:
    def __init__(self, window):
        self.window = window
        self.entries = []
        self.selection = None
        self.busy = False
        self.confirmation = None
        self.dialog = None
        label = "Library Problems"
        content = Adw.ButtonContent(icon_name="dialog-warning-symbolic", label=label)
        self.button = Gtk.Button(child=content, visible=False, tooltip_text=label)
        self.button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self.button.connect("clicked", self.open)

    def refresh(self):
        inventory = self.window.inventory

        def read():
            selection = inventory.selection()
            entries = inventory.library_problems()
            pending = selection.root is not None and inventory.has_pending_work()
            check_selection(inventory, selection)
            return entries, selection, pending

        self.window.tasks.run(read, lambda result: self.update(*result),
                              key="library-problems", library_bound=True, on_error=self.failed)

    def failed(self, error):
        message = f"Could not read library problems: {error}"
        self.window.status_bar.set_library_error(message)
        if self.dialog is not None:
            self.notice.set_text(message)

    def update(self, entries, selection=None, pending=False):
        if selection != self.selection:
            self.busy = False
            self.selection = selection
            if self.dialog is not None:
                self.entries = []
                self.dialog.close()
        self.window.status_bar.set_library_error("")
        # An active download has its own journal until publication.
        if self.window.download_manager.active is None:
            self.window.status_bar.set_pending_recovery(pending)
        self.entries = entries
        focused = self.window.get_focus() == self.button
        self.button.set_visible(bool(entries))
        if self.dialog is not None:
            if entries:
                self.populate()
            else:
                self.dialog.close()
        elif focused and not entries:
            self.restore_focus()

    def restore_focus(self):
        nav = self.window.navigation
        if self.entries:
            self.button.grab_focus()
        elif nav.split.get_collapsed():
            nav.sidebar_button.grab_focus()
        else:
            nav.selected_row().grab_focus()

    def open(self, _):
        window = self.window
        if (self.busy or not self.entries or window.dialogs.active is not None or window.view == View.LOADING
                or window.controller_keyboard is not None):
            return
        self.dialog = Adw.Dialog(title="Library Problems", content_width=640, content_height=440)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.message = ""
        self.stack = Gtk.Stack(margin_top=16, margin_bottom=16, margin_start=16, margin_end=16)
        self.list_page = body
        self.stack.add_child(body)
        self.notice = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        body.append(self.notice)
        self.rows = Gtk.ListBox(show_separators=True, activate_on_single_click=False,
                                selection_mode=Gtk.SelectionMode.BROWSE)
        self.rows.update_property([Gtk.AccessibleProperty.LABEL], ["Library Problems"])
        body.append(Gtk.ScrolledWindow(child=self.rows, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.actions = Adw.WrapBox(child_spacing=6, line_spacing=6)

        def action(label):
            button = Gtk.Button(use_underline=True, label=label)
            button.connect("clicked", self.act)
            self.actions.append(button)
            return button

        self.folder = action("_Open Folder")
        self.recheck = action("_Recheck Locally")
        self.redownload = action("Re_download")
        self.remove = action("Re_move Remaining Files…")
        self.rows.connect("row-selected", self.selection_changed)
        body.append(self.actions)
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.dialog.set_child(toolbar)
        self.populate()

        def closed(_):
            self.confirmation = None
            self.dialog = self.rows = self.notice = self.stack = self.list_page = None
            self.actions = self.folder = self.recheck = self.redownload = self.remove = None
            self.restore_focus()

        self.dialog.set_focus(self.rows.get_selected_row())
        self.dialog.connect("closed", closed)
        window.dialogs.present_dialog(self.dialog)

    def populate(self):
        if not self.busy:
            self.notice.set_text(self.window.status_bar.library_error.get_title() or self.message or DEFAULT_NOTICE)
        selected = self.rows.get_selected_row()
        index = selected.get_index() if selected else 0
        ident = selected.entry.install_id if selected else None
        focused = self.dialog.get_focus()
        focus_list = focused is not None and focused.is_ancestor(self.rows)
        self.rows.remove_all()
        for position, entry in enumerate(self.entries):
            if entry.install_id == ident:
                index = position
            row = problem_row(entry)
            row.connect("activated", self.focus_actions)
            self.rows.append(row)
        target = self.rows.get_row_at_index(min(index, len(self.entries) - 1))
        self.rows.select_row(target)
        if self.stack.get_visible_child() != self.list_page and selected.entry != target.entry:
            self.cancel_confirmation()
        if focus_list:
            target.grab_focus()

    def selected(self):
        if self.dialog is not None and (row := self.rows.get_selected_row()) is not None:
            return row.entry

    def selection_changed(self, _, row):
        if row is None:
            return
        self.update_actions()
        self.folder.set_sensitive(False)
        entry = row.entry

        def available():
            with open_root(containing_folder(entry)):
                return True

        if entry.members:
            self.window.tasks.run(available, self.folder.set_sensitive, key="problem-folder",
                                  library_bound=True, accepts=lambda: self.selected() is entry,
                                  on_error=lambda _: None)

    def platform(self, entry):
        return next((p for p in self.window.platforms_view.latest_platforms
                     if p["id"] == entry.platform_id and p.get("fs_slug")), None)

    def update_actions(self):
        entry = self.selected()
        if entry is None:
            return
        focus = self.dialog.get_focus()
        self.redownload.set_visible(entry.state == "missing")
        self.remove.set_visible(entry.state == "incomplete")
        idle = self.window.download_manager.active is None
        self.remove.set_sensitive(idle)
        self.recheck.set_sensitive(idle)
        reason = ""
        if entry.state == "missing":
            if not idle:
                reason = "Wait for the current download to finish."
            elif not self.window.client or self.window.connection_view.unavailable:
                reason = "Redownload requires a connection to RomM."
            elif self.platform(entry) is None:
                reason = "This game's platform is no longer available."
        self.redownload.set_sensitive(not reason)
        self.redownload.set_tooltip_text(reason or None)
        if focus in (self.remove, self.recheck, self.redownload) and not (focus.get_visible() and focus.is_sensitive()):
            self.rows.get_selected_row().grab_focus()

    def focus_actions(self, row):
        self.rows.select_row(row)
        self.actions.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def act(self, button):
        entry = self.selected()
        if (entry is None or self.busy or not button.get_visible() or not button.is_sensitive()
                or self.stack.get_visible_child() != self.list_page):
            return
        window, selection = self.window, self.selection
        inventory = window.inventory
        if button == self.folder:
            self.run("Opening folder…", lambda: launch_folder(window, entry, selection))
        elif button == self.recheck:
            def verify():
                state = recheck(inventory, entry, selection=selection)
                return f"{entry.title}: {STATUS[state]}"
            self.run("Checking recorded files…", verify, changes=True)
        elif button == self.redownload:
            self.update_actions()
            if button.is_sensitive():
                self.dialog.close()
                window.download_manager.start(entry, self.platform(entry), selection)
        elif button == self.remove:
            platforms = tuple(window.platforms_view.latest_platforms)
            self.run("Checking removal…", lambda: preview_removal(
                inventory, entry, selection=selection, settings_file=window.settings_file,
                platforms=platforms), preview=True)

    def run(self, message, work, *, changes=False, preview=False):
        window, dialog = self.window, self.dialog
        self.busy = True
        self.notice.set_text(message)
        self.rows.get_selected_row().grab_focus()
        self.actions.set_sensitive(False)
        self.rows.set_sensitive(False)

        def finished(result, *, failed=False):
            self.busy = False
            if changes or failed:
                window.folder_settings.refresh_inventory()
            if dialog is self.dialog:
                self.actions.set_sensitive(True)
                self.rows.set_sensitive(True)
                self.rows.get_selected_row().grab_focus()
                if preview and not failed:
                    self.confirm(result)
                    return
                self.message = result or ""
                self.notice.set_text(self.message or DEFAULT_NOTICE)
            if result and (changes or failed):
                window.status_bar.set_message(result)

        window.tasks.run(work, finished, library_bound=True,
                         on_error=lambda error: finished(f"{message} {error}", failed=True))

    def cancel_confirmation(self):
        page = self.stack.get_visible_child()
        self.confirmation = None
        self.dialog.set_default_widget(None)
        self.stack.set_visible_child(self.list_page)
        self.stack.remove(page)
        self.notice.set_text(DEFAULT_NOTICE)
        self.rows.get_selected_row().grab_focus()

    def confirm(self, preview):
        entry = preview.entry
        self.confirmation = confirmation = RemovalPage("Remove Remaining Files")
        confirmation.render(preview)
        page = confirmation.widget
        no, yes = confirmation.cancel_button, confirmation.confirm_button

        def answer(button):
            if self.dialog is None or self.stack.get_visible_child() != page:
                return
            self.cancel_confirmation()
            if button == no:
                return
            window = self.window
            platforms = tuple(window.platforms_view.latest_platforms)

            def remove_files():
                try:
                    return remove(window.inventory, preview, settings_file=window.settings_file, config_file=window.config_file,
                                  platforms=platforms)
                except (OSError, ValueError, sqlite3.Error) as exc:
                    if entry.install_id in window.inventory.pending_removals():
                        raise ValueError(f"Removal pending: {exc}. {RECOVERY_HINT}") from exc
                    raise

            self.run("Removing remaining files…", remove_files, changes=True)

        no.connect("clicked", answer)
        yes.connect("clicked", answer)
        self.stack.add_child(page)
        self.stack.set_visible_child(page)
        self.dialog.set_default_widget(no)
        no.grab_focus()
        self.window.input.clear_held()


def problem_row(entry):
    row = Adw.ActionRow(use_markup=False, activatable=True)
    row.set_title(f"{entry.title} — {entry.state.capitalize()}")
    row.set_subtitle(recorded_paths(entry))
    row.entry = entry
    return row
