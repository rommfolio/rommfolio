"""Setup and settings controls."""
import locale

from ..config import DOWNLOAD_UNITS, MAX_DOWNLOAD_RATE, MAX_HISTORY_RETENTION_DAYS
from ..library.media_formats import MEDIA_FORMATS
from ..library.results import RECOVERY_ACTION
from ..romm.storage import SCREENSHOT_LIMITS
from .gtk import Adw, GLib, Gtk, Pango
from .sorting import ChoiceMenu
from .styles import icon_button, name_control

SETTINGS_MARGIN = 12
SETTINGS_MIN_WIDTH = 540
SETTINGS_MAX_WIDTH = 800
SETTINGS_COMPACT_WIDTH = 520

MEDIA_TYPE_LABELS = {
    "box2d": "Covers", "box2d_back": "Back Covers", "box3d": "3D Boxes",
    "box2d_side": "Box Spines", "physical": "Physical Media", "fanart": "Fan Art",
    "marquee": "Marquees", "logo": "Logos", "miximage": "Mix Images",
    "miximage_v2": "Mix Images (Version 2)", "bezel": "Bezels", "artwork": "Other Artwork",
    "title_screen": "Title Screens", "screenshot": "Screenshots", "video": "Videos",
    "manual": "Manuals",
}


class FolderEntry(Gtk.Entry):
    def __init__(self, platform, on_mapping):
        self.slug = platform["fs_slug"]
        self.saved = self.slug
        super().__init__(text=self.slug, max_width_chars=15)
        self.apply_button = icon_button("object-select-symbolic", "Apply Local Folder Change",
                                       css_classes=["flat"], visible=False)
        self.reset_button = icon_button("edit-undo-symbolic", f"Reset to ‘{self.slug}’",
                                        hexpand=True, halign=Gtk.Align.END, css_classes=["flat"], visible=False)
        self.reset_button.connect("clicked", self.reset)
        self.apply_button.connect("clicked", lambda _: self.emit("activate"))
        self.connect("changed", self.update_actions)

        def apply(_):
            if self.get_text() != self.saved:
                on_mapping(platform["id"], self.slug, self.get_text().strip() or self.slug)

        self.connect("activate", apply)

    def reset(self, _):
        self.grab_focus()
        self.set_text(self.slug)

    def update_actions(self, *_):
        self.apply_button.set_visible(self.get_text() != self.saved)
        self.reset_button.set_visible(self.get_text() != self.slug)

    def restore(self, value, *, recheck=False):
        pending = self.get_text() != self.saved
        self.saved = value or self.slug
        if not (pending and recheck) and self.get_text() != self.saved:
            self.set_text(self.saved)
        self.update_actions()


class PlatformRow(Gtk.Box):
    def __init__(self, toggle, entry, server_column, folder_column):
        super().__init__(spacing=8)
        self.entry = entry
        toggle.set_hexpand(True)
        self.append(toggle)
        self.server = Gtk.Label(xalign=0, tooltip_text=entry.slug, ellipsize=Pango.EllipsizeMode.END,
                                max_width_chars=18)
        server_column.add_widget(self.server)
        self.append(self.server)
        self.local_label = Gtk.Label(label="Local folder", xalign=0, mnemonic_widget=entry)
        self.append(self.local_label)
        fields = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
        fields.append(entry)
        # Reserve both icon slots so editing never shifts the column or puts Apply under Reset.
        actions = Gtk.Box(width_request=72)
        actions.append(entry.apply_button)
        actions.append(entry.reset_button)
        fields.append(actions)
        folder_column.add_widget(fields)
        self.append(fields)

    def reflow(self, compact):
        self.set_orientation(Gtk.Orientation.VERTICAL if compact else Gtk.Orientation.HORIZONTAL)
        self.entry.set_width_chars(8 if compact else 15)
        self.server.set_width_chars(-1 if compact else 18)
        self.server.set_label(f"RomM folder: {self.entry.slug}" if compact else self.entry.slug)
        self.local_label.set_visible(compact)


class RefreshRow(Adw.ActionRow):
    def __init__(self, title, subtitle):
        super().__init__(title=title, subtitle=subtitle, activatable=True, use_underline=True)
        self.refresh_title = title
        self.refresh_hint = subtitle
        self.icon = Gtk.Image(icon_name="view-refresh-symbolic")
        self.add_suffix(self.icon)

    def set_refreshing(self, active):
        self.set_title("Cancel Refre_sh" if active else self.refresh_title)
        self.set_subtitle("" if active else self.refresh_hint)
        self.icon.set_from_icon_name("process-stop-symbolic" if active else "view-refresh-symbolic")


class SettingsView:
    def __init__(self, title, choose_folder=None, *, on_continue=None, on_change=None, on_mapping=None,
                 on_frontend=None, on_media=None, on_download_media=None, on_media_format=None, on_media_types=None,
                 on_refresh_gamelists=None, on_apply_pending=None, on_startup_updates=None,
                 on_es_de_folder=None,
                 on_download_all_covers=None, on_screenshot_limit=None, on_button_prompts=None,
                 on_download_speed=None, on_history_retention=None, on_verify_downloads=None,
                 on_rescan=None, on_recover=None, connection=None):
        self.setup = on_continue is not None or on_mapping is None
        self.compact = False
        self.on_change = on_change
        self.on_mapping = on_mapping
        layout = self._build_layout(title, on_continue)
        self._build_server(connection)
        self._build_library(choose_folder, on_recover, on_rescan)

        self.frontend = None
        self.download_media = None
        self.media_button = None
        self.startup_updates = None
        self.media_actions = []
        self.media_section = None
        self.media_types = {}
        self.media_handlers = {}
        self.on_media_types = on_media_types
        self.media_available = False
        if on_media is not None:
            self._build_frontend(on_frontend, on_refresh_gamelists, on_apply_pending,
                                 on_startup_updates, on_es_de_folder)
        self._build_platforms()
        if on_media is not None:
            self._build_media(on_media, on_media_format, on_download_media)
        self._build_downloads(on_download_speed, on_history_retention, on_verify_downloads)
        self._build_controller(on_button_prompts)
        self._build_cache(connection, on_download_all_covers, on_screenshot_limit)

        if self.frontend is not None:
            self.set_frontend(True)
        elif on_mapping is not None:
            self.describe_platforms(False)
        condition = Adw.BreakpointCondition.parse(f"max-width: {SETTINGS_COMPACT_WIDTH}sp")
        layout.add_breakpoint(Adw.Breakpoint.new(condition))
        layout.connect("notify::current-breakpoint", self.reflow)

    def _build_layout(self, title, on_continue):
        self.continue_button = None
        if self.setup:
            self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                                   margin_start=SETTINGS_MARGIN, margin_end=SETTINGS_MARGIN,
                                   margin_top=SETTINGS_MARGIN, margin_bottom=SETTINGS_MARGIN)
            self.viewport = Gtk.Viewport(child=self.content, scroll_to_focus=True)
            scroll = Gtk.ScrolledWindow(child=self.viewport, propagate_natural_height=True, overlay_scrolling=False,
                                        vscrollbar_policy=Gtk.PolicyType.ALWAYS,
                                        hscrollbar_policy=Gtk.PolicyType.NEVER)
            setup_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
            setup_box.append(scroll)
            layout = Adw.BreakpointBin(child=setup_box, width_request=320, height_request=200)
            self.widget = Adw.Clamp(child=layout, tightening_threshold=SETTINGS_MIN_WIDTH,
                                    maximum_size=SETTINGS_MAX_WIDTH)
            if on_continue is not None:
                self.continue_button = Gtk.Button(
                    use_underline=True, label="Checking Folder…", sensitive=False, halign=Gtk.Align.CENTER,
                    margin_top=SETTINGS_MARGIN, margin_bottom=SETTINGS_MARGIN,
                    css_classes=["pill", "suggested-action"])
                self.continue_button.connect("clicked", lambda *_: on_continue())
                setup_box.append(self.continue_button)
        else:
            self.dialog = Adw.PreferencesDialog(title="Preferences", search_enabled=False,
                                                width_request=320, height_request=240)
            self.widget = Adw.PreferencesPage(title="Preferences")
            self.dialog.add(self.widget)
            self.banner = Adw.Banner(use_markup=False)
            self.widget.set_banner(self.banner)
            layout = self.dialog
        if title:
            heading = Gtk.Label(label=title, wrap=True, accessible_role=Gtk.AccessibleRole.HEADING)
            heading.add_css_class("title-1")
            self.content.append(heading)
        return layout

    def _add_group(self, group):
        if self.setup:
            self.content.append(group)
        else:
            self.widget.add(group)

    def _build_server(self, connection):
        self.edit_server = None
        if connection is not None:
            server = Adw.PreferencesGroup(title="RomM Server")
            self._add_group(server)
            self.server_group = Adw.PreferencesGroup()
            server.add(self.server_group)

            def connection_row(title, label, edit_url):
                button = Gtk.Button(label=label, use_underline=True, valign=Gtk.Align.CENTER)
                action = label.replace("_", "").rstrip("…")
                button.connect("clicked", lambda _: connection.edit_credentials(edit_url=edit_url))
                row = Adw.ActionRow(title=title, use_markup=False, activatable_widget=button, focusable=False)
                row.add_suffix(button)
                name_control(button, f"{action} {title}")
                self.server_group.add(row)
                return row, button

            self.server_url, self.edit_server = connection_row("Server URL", "_Edit…", True)
            self.api_token, self.change_token = connection_row("Client API token", "_Change…", False)
            self.sync_summary = Gtk.Label(xalign=0, selectable=True, wrap=True, visible=False, margin_top=12,
                                          css_classes=["dim-label"])
            server.add(self.sync_summary)

    def _build_library(self, choose_folder, on_recover, on_rescan):
        self.folder_path = self.folder_button = self.rescan_button = None
        self.folder_space = None
        if choose_folder is not None or on_recover is not None or on_rescan is not None:
            library = Adw.PreferencesGroup(title="ROM Folder")
            self._add_group(library)
        if choose_folder is not None:
            self.folder_path = Gtk.Label(label="Not selected", xalign=0, hexpand=True, wrap=True)
            self.folder_space = Gtk.Label(xalign=0, visible=False, wrap=True,
                                          css_classes=["dim-label", "caption"])
            path = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
            path.append(self.folder_path)
            path.append(self.folder_space)
            self.folder_button = Gtk.Button(use_underline=True, label="Choose _Folder…", valign=Gtk.Align.CENTER)
            self.folder_button.connect("clicked", lambda *_: choose_folder())
            row = Adw.ActionRow(activatable_widget=self.folder_button, focusable=False)
            row.add_prefix(path)
            row.add_suffix(self.folder_button)
            name_control(self.folder_button, "Choose ROM Folder")
            library.add(row)
        self.recovery_button = None
        if on_recover is not None:
            self.recovery_button = Adw.ButtonRow(title=RECOVERY_ACTION, visible=False)
            self.recovery_button.connect("activated", lambda *_: on_recover())
            library.add(self.recovery_button)
        if on_rescan is not None:
            self.rescan_button = RefreshRow(
                "_Rescan ROM Folder…", "Verify recorded files and look for new games")
            self.rescan_button.set_sensitive(False)
            self.rescan_button.connect("activated", lambda *_: on_rescan())
            library.add(self.rescan_button)
        if self.setup and choose_folder is not None:
            self.scan_summary = Gtk.Label(xalign=0, selectable=True, wrap=True, visible=False, margin_top=12,
                                          wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["dim-label"])
            library.add(self.scan_summary)

    def set_scan_summary(self, message):
        self.scan_summary.set_text(message)
        self.scan_summary.set_visible(bool(message))
        if message:
            self.scan_summary.announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _build_frontend(self, on_frontend, on_refresh_gamelists, on_apply_pending,
                        on_startup_updates, on_es_de_folder):
        self.frontend_group = Adw.PreferencesGroup(title="Frontend")
        self._add_group(self.frontend_group)

        def frontend_changed(_):
            enabled = self.frontend.value == "es-de"
            self.set_frontend(enabled)
            on_frontend(enabled)

        self.frontend = ChoiceMenu({"manual": "None", "es-de": "ES-DE"}, None, frontend_changed)
        self.frontend.button.set_valign(Gtk.Align.CENTER)
        self.frontend_row = Adw.ActionRow(title="Frontend", activatable_widget=self.frontend.button,
                                          focusable=False)
        self.frontend_row.add_suffix(self.frontend.button)
        self.frontend.set_caption("Frontend")
        self.frontend_group.add(self.frontend_row)

        if on_startup_updates:
            self.es_de_button = Gtk.Button(label="Choose Folder…", valign=Gtk.Align.CENTER)
            self.es_de_button.connect("clicked", lambda _: on_es_de_folder())
            self.es_de_row = Adw.ActionRow(title="ES-DE data folder", use_markup=False,
                                           activatable_widget=self.es_de_button, focusable=False)
            self.es_de_row.add_suffix(self.es_de_button)
            name_control(self.es_de_button, "Choose ES-DE Data Folder")
            self.frontend_group.add(self.es_de_row)
            self.startup_updates = Adw.SwitchRow(title="Apply Updates When ES-DE Starts")
            self.startup_handler = self.startup_updates.connect(
                "notify::active", lambda row, _: on_startup_updates(row.get_active()))
            self.set_startup_updates(False)
            self.frontend_group.add(self.startup_updates)
        self.gamelist_action = RefreshRow(
            "Refresh Gamelists", "Add missing games, update metadata and retry failed updates")
        self.gamelist_action.connect("activated", lambda *_: on_refresh_gamelists())
        if on_refresh_gamelists:
            self.frontend_group.add(self.gamelist_action)
        self.pending_action = Adw.ButtonRow(title="Apply Pending Updates…", visible=False)
        self.pending_action.connect("activated", lambda *_: on_apply_pending())
        if on_apply_pending:
            self.frontend_group.add(self.pending_action)
        self.pending_count = 0

    def _build_media(self, on_media, on_media_format, on_download_media):
        media = Adw.PreferencesGroup(title="Media")
        self._add_group(media)

        self.format_row = Adw.ActionRow(title="Media download format", subtitle=MEDIA_FORMATS["es-de"].label)
        media.add(self.format_row)
        self.download_media = Adw.SwitchRow(
            title="Download Media", subtitle="Save all available files for the selected media types")
        media.add(self.download_media)

        def changed(row, _):
            self.update_media_controls()
            if on_media_format:
                on_media_format("all" if row.get_active() else "none")

        self.download_handler = self.download_media.connect("notify::active", changed)
        self.media_button = Gtk.Button(label="Choose Folder…", valign=Gtk.Align.CENTER)
        self.media_button.connect("clicked", lambda *_: on_media())
        self.media_row = Adw.ActionRow(activatable_widget=self.media_button, focusable=False,
                                       use_markup=False)
        self.media_row.add_suffix(self.media_button)
        name_control(self.media_button, "Choose Media Folder")
        media.add(self.media_row)

        self.media_section = Adw.ExpanderRow(title="Media _Types", use_underline=True)
        media.add(self.media_section)
        for kind, label in sorted(MEDIA_TYPE_LABELS.items(), key=lambda item: item[1]):
            row = Adw.SwitchRow(title=label, active=True)
            self.media_section.add_row(row)
            self.media_types[kind] = row
            self.media_handlers[kind] = row.connect("notify::active", self.media_type_changed)
        if on_download_media:
            missing = Adw.ActionRow(title="Download Missing Media", activatable=True,
                                    subtitle="Download missing files without replacing existing ones")
            missing.add_suffix(Gtk.Image(icon_name="folder-download-symbolic"))
            refresh = RefreshRow("Refresh Media", "Download missing files and replace unchanged files "
                                                  "managed by Rommfolio")
            missing.connect("activated", lambda _: on_download_media(False))
            refresh.connect("activated", lambda _: on_download_media(True))
            self.media_actions = [missing, refresh]
            for action in self.media_actions:
                action.set_sensitive(False)
                media.add(action)

    def _build_downloads(self, on_download_speed, on_history_retention, on_verify_downloads):
        self.verify_downloads = None
        self.retention_spin = None
        self.speed_spin = self.speed_unit = None
        if on_download_speed or on_history_retention or on_verify_downloads:
            downloads = Adw.PreferencesGroup(title="Downloads")
            self._add_group(downloads)
        if on_download_speed:
            def format_speed(spin):
                # Preserve byte precision without displaying six trailing zeros.
                text = locale.format_string("%.*f", (spin.get_digits(), spin.get_value()))
                spin.set_text(text.rstrip("0").rstrip(locale.localeconv()["decimal_point"]))
                return True

            def change_speed(spin):
                on_download_speed(round(spin.get_value() * self.speed_scale), self.speed_unit.value)

            def change_unit(_):
                rate = round(self.speed_spin.get_value() * self.speed_scale)
                self.set_download_speed(rate, self.speed_unit.value)
                on_download_speed(rate, self.speed_unit.value)

            self.speed_spin = Gtk.SpinButton.new_with_range(0, MAX_DOWNLOAD_RATE / DOWNLOAD_UNITS["MB/s"], 1)
            self.speed_spin.set_valign(Gtk.Align.CENTER)
            self.speed_spin.set_width_chars(9)
            name_control(self.speed_spin, "Maximum download speed")
            self.speed_spin.connect("output", format_speed)
            self.speed_handler = self.speed_spin.connect("value-changed", change_speed)
            self.speed_unit = ChoiceMenu({unit: unit for unit in DOWNLOAD_UNITS}, None, change_unit)
            self.speed_unit.set_caption("Download speed unit")
            self.speed_unit.button.set_valign(Gtk.Align.CENTER)
            self.set_download_speed(0, "MB/s")
            row = Adw.ActionRow(title="Maximum download speed", focusable=False,
                                subtitle="Shared by ROM and media downloads. Use 0 for unlimited speed.")
            row.add_suffix(self.speed_spin)
            row.add_suffix(self.speed_unit.button)
            downloads.add(row)

        if on_history_retention is not None:
            self.retention_spin = Adw.SpinRow.new_with_range(0, MAX_HISTORY_RETENTION_DAYS, 1)
            self.retention_spin.set_use_underline(True)
            self.retention_spin.set_title("_History retention (days)")
            self.retention_spin.set_subtitle("Cleanup runs at startup. Use 0 to keep history indefinitely.")
            self.retention_spin.set_width_chars(4)
            self.retention_handler = self.retention_spin.connect(
                "notify::value", lambda row, _: on_history_retention(round(row.get_value())))
            downloads.add(self.retention_spin)

        if on_verify_downloads is not None:
            self.verify_downloads = Adw.SwitchRow(
                use_underline=True, title="_Verify Downloaded Files on Disk",
                subtitle="When enabled, Rommfolio rereads each downloaded file from disk and compares its "
                         "checksum with the one calculated during download. If they differ, installation stops.")
            self.verify_handler = self.verify_downloads.connect(
                "notify::active", lambda row, _: on_verify_downloads(row.get_active()))
            downloads.add(self.verify_downloads)

    def _build_controller(self, on_button_prompts):
        self.button_prompts = None
        if on_button_prompts:
            controller = Adw.PreferencesGroup(title="Controller")
            self._add_group(controller)
            self.button_prompts = ChoiceMenu(
                {"automatic": "Automatic", "xbox": "Xbox", "playstation": "PlayStation", "disabled": "Disabled"},
                None, lambda _: on_button_prompts(self.button_prompts.value))
            button = self.button_prompts.button
            button.set_valign(Gtk.Align.CENTER)
            row = Adw.ActionRow(title="Button Prompts", activatable_widget=button, focusable=False,
                                subtitle="Automatic follows the last controller used. Button bindings stay the same.")
            row.add_suffix(button)
            self.button_prompts.set_caption("Button Prompts")
            controller.add(row)

    def _build_cache(self, connection, on_download_all_covers, on_screenshot_limit):
        self.cache_buttons = []
        cache = Adw.PreferencesGroup(title="Cache")
        self._add_group(cache)
        self.download_all_covers = Adw.SwitchRow(
            title="Download All Game Covers", active=True,
            subtitle="When off, covers are downloaded while browsing, as games appear on screen.")
        cache.add(self.download_all_covers)
        self.covers_handler = None
        if on_download_all_covers:
            self.covers_handler = self.download_all_covers.connect(
                "notify::active", lambda row, _: on_download_all_covers(row.get_active()))
        self.screenshot_cache = None
        if on_screenshot_limit:
            self.screenshot_cache = ChoiceMenu(
                SCREENSHOT_LIMITS, None, lambda _: on_screenshot_limit(self.screenshot_cache.value))
            button = self.screenshot_cache.button
            button.set_valign(Gtk.Align.CENTER)
            row = Adw.ActionRow(title="Screenshot cache", activatable_widget=button, focusable=False,
                                subtitle="Keep recently viewed screenshots on disk for offline use, up to the selected "
                                         "limit. Off clears cached screenshots and keeps them only in memory.")
            row.add_suffix(button)
            self.screenshot_cache.set_caption("Screenshot cache")
            cache.add(row)
        if connection is not None:
            self.cache_usage = Adw.ActionRow(title="Cache usage", use_markup=False)
            self.cache_size = Gtk.Label(css_classes=["dim-label"])
            self.cache_usage.add_suffix(self.cache_size)
            cache.add(self.cache_usage)
            self.cache_status = Adw.ActionRow(use_markup=False, visible=False)
            self.cache_spinner = Adw.Spinner(visible=False, valign=Gtk.Align.CENTER)
            self.cache_status.add_prefix(self.cache_spinner)
            cache.add(self.cache_status)
            self.cache_progress = Gtk.ProgressBar(visible=False)
            self.cache_progress.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh progress"])
            cache.add(self.cache_progress)
            self.refresh_cache = RefreshRow(
                "Refresh _Metadata", "Update game listings, descriptions, game lengths and platform icons from RomM")
            self.refresh_covers = RefreshRow(
                "Refresh _Covers", "Check for updated covers without refreshing game metadata. "
                "When Download All Game Covers is off, check only cached covers.")
            self.manage_cache = Adw.ButtonRow(use_underline=True, title="Manage C_ache")
            for button, action in ((self.refresh_cache, connection.toggle_refresh),
                                   (self.refresh_covers, lambda: connection.toggle_refresh(covers=True)),
                                   (self.manage_cache, connection.manage_cache)):
                button.connect("activated", lambda _, run=action: run())
                self.cache_buttons.append(button)
                cache.add(button)

    def _build_platforms(self):
        platforms = Adw.PreferencesGroup(title="Show Platforms" if self.on_mapping is None else "Platforms")
        self.platform_group = platforms
        self._add_group(platforms)
        self.platform_toggles = {}
        self.folder_fields = {}
        self.server_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.folder_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        def folder_heading():
            heading = Gtk.Box(spacing=8, visible=False, css_classes=["heading"])
            heading.append(Gtk.Label(label="Platform", xalign=0, hexpand=True))
            for title, group in (("RomM Folder", self.server_column), ("Local Folder", self.folder_column)):
                label = Gtk.Label(label=title, xalign=0)
                group.add_widget(label)
                heading.append(label)
            return heading

        def platform_table(heading, rows):
            table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                            margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
            table.append(heading)
            table.append(rows)
            return Adw.PreferencesRow(child=table, activatable=False, focusable=False)

        self.folder_heading = folder_heading()
        self.platform_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if self.setup:
            platforms.add(self.folder_heading)
            platforms.add(self.platform_list)
        else:
            self.visible_table = platform_table(self.folder_heading, self.platform_list)
            platforms.add(self.visible_table)
            self.hidden_section = Adw.ExpanderRow(title="Disabled Platforms", visible=False)
            self.hidden_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            hidden_heading = folder_heading()
            self.folder_heading.bind_property("visible", hidden_heading, "visible")
            self.hidden_section.add_row(platform_table(hidden_heading, self.hidden_list))
            platforms.add(self.hidden_section)
            self.viewport = self.platform_list.get_ancestor(Gtk.Viewport)
            self.viewport.get_vadjustment().connect("changed", self.viewport_changed)

    def reflow(self, widget, _):
        # Setup and Preferences can both unmap their content across a breakpoint.
        if root := widget.get_root():
            focus = root.get_focus()
            if focus is not None and focus.is_ancestor(widget) and not focus.get_mapped():
                def restore_focus():
                    if focus.get_mapped() and (self.setup or self.dialog.get_focus() is None):
                        focus.grab_focus()
                    return False

                def remapped(control):
                    control.disconnect(handler)
                    GLib.idle_add(restore_focus)

                handler = focus.connect("map", remapped)

        self.compact = widget.get_current_breakpoint() is not None
        self.folder_heading.set_visible(bool(self.folder_fields) and not self.compact)
        for ident in self.folder_fields:
            self.platform_toggles[ident].get_parent().reflow(self.compact)

    def viewport_changed(self, adjustment):
        # Switching between sheet and floating layouts can resize the page after reflow.
        GLib.idle_add(self.scroll_to_focus, priority=GLib.PRIORITY_LOW)

    def scroll_to_focus(self):
        focus = self.dialog.get_focus()
        if focus is not None and focus.is_ancestor(self.viewport):
            self.viewport.scroll_to(self.focused_folder_entry(focus) or focus, None)
        return False

    def set_platforms(self, platforms, hidden):
        while child := self.platform_list.get_first_child():
            self.platform_list.remove(child)
        if not self.setup:
            self.hidden_section.set_expanded(False)
            while child := self.hidden_list.get_first_child():
                self.hidden_list.remove(child)
        self.platform_toggles.clear()
        self.folder_fields.clear()
        # count is RomM's rom_count; hidden platforms have no synced catalogue entries.
        platforms = [platform for platform in platforms if (platform.get("count") or 0) > 0]
        if not platforms:
            self.platform_list.append(Gtk.Label(label="No platforms available", xalign=0))
        for platform in platforms:
            ident = platform["id"]
            title = f"{platform['title']} ({platform['count']:,})"
            if self.on_mapping is None:
                toggle = Gtk.CheckButton(label=title, active=ident not in hidden)
            else:
                label = Gtk.Label(label=title, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
                toggle = Gtk.CheckButton(child=label, active=ident not in hidden)
                toggle.update_property([Gtk.AccessibleProperty.LABEL], [title])
            toggle.add_css_class("rommfolio-settings-option")
            row = self.platform_row(platform, toggle)

            def changed(button, platform_row=row):
                self.set_row_visibility_style(platform_row, button.get_active())
                if not self.setup:
                    self.move_platform_row(button, platform_row)
                if self.on_change is not None:
                    self.on_change()

            toggle.connect("toggled", changed)
            self.set_row_visibility_style(row, ident not in hidden)
            self.platform_toggles[ident] = toggle
            target = self.hidden_list if not self.setup and ident in hidden else self.platform_list
            target.append(row)
        if not self.setup:
            self.update_hidden_section()
        self.folder_heading.set_visible(bool(self.folder_fields) and not self.compact)

    def update_hidden_section(self):
        self.visible_table.set_visible(self.platform_list.get_first_child() is not None)
        has_hidden = self.hidden_list.get_first_child() is not None
        self.hidden_section.set_visible(has_hidden)
        if not has_hidden:
            self.hidden_section.set_expanded(False)

    def move_platform_row(self, toggle, row):
        shown = toggle.get_active()
        target = self.platform_list if shown else self.hidden_list
        previous = None
        for ident, other in self.platform_toggles.items():
            if other == toggle:
                break
            other_row = other.get_parent() if ident in self.folder_fields else other
            if other_row.get_parent() == target:
                previous = other_row
        root = row.get_root()
        focus = root.get_focus() if root is not None else None
        restore_focus = self.focused_control(focus, (row,)) is not None
        row.get_parent().remove(row)
        target.insert_child_after(row, previous)
        self.update_hidden_section()
        if restore_focus:
            (focus if shown or self.hidden_section.get_expanded() else self.hidden_section).grab_focus()

    @staticmethod
    def set_row_visibility_style(row, shown):
        if shown:
            row.remove_css_class("rommfolio-platform-hidden")
        else:
            row.add_css_class("rommfolio-platform-hidden")

    def platform_row(self, platform, toggle):
        slug = platform.get("fs_slug")
        if self.on_mapping is None or not slug:
            return toggle
        ident = platform["id"]
        entry = FolderEntry(platform, self.on_mapping)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda _: self.viewport.scroll_to(entry, None))
        entry.add_controller(focus)
        row = PlatformRow(toggle, entry, self.server_column, self.folder_column)
        name_control(entry, f"Local folder name for {platform['title']}")
        row.reflow(self.compact)
        self.folder_fields[ident] = (slug, entry)
        return row

    def set_folder_overrides(self, overrides, pinned=None, *, recheck=False):
        for ident, (slug, entry) in self.folder_fields.items():
            layout = (pinned or {}).get(ident)
            entry.restore(layout.folder if layout else overrides.get(slug), recheck=recheck)
            entry.set_tooltip_text(f"Local folder: {entry.saved}")

    def mapping_entries(self):
        yield from (entry for _, entry in self.folder_fields.values())

    def describe_platforms(self, enabled):
        hint = ("Disable a platform to hide it from the sidebar and stop syncing its games and artwork. "
                "Disabled platforms with installed games stay visible and show only those games.\n\n"
                "The local folder name determines where Rommfolio stores ROMs and downloaded media. "
                "Changing the name moves managed files on this computer, not on RomM.")
        if enabled:
            hint += ("\nUse the ES-DE system name for each local folder. "
                     "ES-DE uses this name to find the platform’s gamelist.")
        self.platform_group.set_description(hint)

    def set_frontend(self, enabled, *, pending=None):
        self.frontend.set_value("es-de" if enabled else "manual")
        self.frontend_group.set_description(
            "Close ES-DE before installs and refreshes unless startup updates are on. "
            "Always close it for replacements, moves and removals." if enabled else "")
        self.frontend_row.set_subtitle(
            "Apply folder changes separately" if enabled else "")
        if self.startup_updates:
            self.es_de_row.set_visible(enabled)
            self.startup_updates.set_visible(enabled)
        self.gamelist_action.set_visible(enabled and self.gamelist_action.get_parent() is not None)
        if pending is not None:
            self.pending_count = pending
            self.pending_action.set_title(f"Apply Pending Updates ({pending})…")
        self.pending_action.set_visible(enabled and bool(self.pending_count) and self.pending_action.get_parent() is not None)
        self.describe_platforms(enabled)
        self.format_row.set_visible(enabled)
        self.download_media.set_visible(not enabled)
        self.media_row.set_title("ES-DE media directory" if enabled else "Media directory")
        self.update_media_controls()

    def set_startup_updates(self, enabled, folder=None, display=None):
        self.es_de_folder = folder
        self.es_de_row.set_subtitle(
            display or "Choose the folder containing gamelists and scripts (default: ~/ES-DE)")
        self.es_de_button.set_label("Change Folder…" if folder else "Choose Folder…")
        name_control(self.es_de_button, "Change ES-DE Data Folder" if folder else "Choose ES-DE Data Folder")
        with self.startup_updates.handler_block(self.startup_handler):
            self.startup_updates.set_active(enabled)
        self.startup_updates.set_subtitle(
            "Review all ES-DE event scripts before turning on Other settings → Enable custom event scripts. "
            "This runs every enabled script. Use only one ES-DE instance. Turn off startup updates to change "
            "the data folder." if enabled else
            "Install games and refresh gamelists while ES-DE is open. Rommfolio adds a startup script "
            "to apply changes the next time ES-DE starts.")

    def enable_startup_controls(self, enabled):
        active = self.startup_updates.get_active()
        self.es_de_button.set_sensitive(enabled and not active)
        self.startup_updates.set_sensitive(enabled and (active or self.es_de_folder is not None))

    def enable_mappings(self, enabled):
        for entry in self.mapping_entries():
            entry.set_sensitive(enabled)
            entry.apply_button.set_sensitive(enabled)
            entry.reset_button.set_sensitive(enabled)

    def set_media_format(self, key):
        with self.download_media.handler_block(self.download_handler):
            self.download_media.set_active(key == "all")
        self.update_media_controls()

    def update_media_controls(self):
        es_de = self.frontend.value == "es-de"
        enabled = es_de or self.download_media.get_active()
        self.media_row.set_visible(enabled)
        self.media_section.set_visible(enabled)
        for kind in MEDIA_FORMATS["all"].types - MEDIA_FORMATS["es-de"].types:
            self.media_types[kind].set_subtitle("Unavailable with ES-DE" if es_de else "")
        self.media_types["logo"].set_subtitle("Used as a fallback for marquees" if es_de else "")
        self.media_types["miximage_v2"].set_subtitle("Used as a fallback for mix images" if es_de else "")
        for action in self.media_actions:
            action.set_visible(enabled)
        self.update_media_actions()

    def set_media_types(self, enabled):
        for kind, row in self.media_types.items():
            with row.handler_block(self.media_handlers[kind]):
                row.set_active(kind in enabled)
        self.update_media_actions()

    def media_type_changed(self, *_):
        enabled = self.update_media_actions()
        if self.on_media_types:
            self.on_media_types(enabled)

    def update_media_actions(self):
        enabled = {kind for kind, row in self.media_types.items() if row.get_active()}
        self.media_section.set_subtitle(f"{len(enabled)} of {len(self.media_types)} enabled")
        supported = MEDIA_FORMATS["es-de" if self.frontend.value == "es-de" else "all"].types
        for action in self.media_actions:
            action.set_sensitive(bool(self.media_available and enabled & supported))
        return enabled

    def set_media_folder(self, display, available, free):
        self.media_row.set_tooltip_text(display or None)
        subtitle = f"{GLib.format_size(free)} available" if free is not None else ""
        if display and not available:
            subtitle = "Folder unavailable"
        path = display or "No folder selected"
        self.media_row.set_subtitle(f"{path}\n{subtitle}" if subtitle else path)
        self.media_available = available
        self.update_media_controls()

    def enable_preferences(self, enabled):
        if self.media_button is not None:
            self.frontend.button.set_sensitive(enabled)
            self.download_media.set_sensitive(enabled)
            self.media_row.set_sensitive(enabled)
            if self.startup_updates:
                self.enable_startup_controls(enabled)
            self.gamelist_action.set_sensitive(enabled)
            self.pending_action.set_sensitive(enabled)
            self.media_section.set_sensitive(enabled)
            if not enabled:
                for action in self.media_actions:
                    action.set_sensitive(False)
        self.download_all_covers.set_sensitive(enabled)
        if self.button_prompts:
            self.button_prompts.button.set_sensitive(enabled)
        if self.screenshot_cache:
            self.screenshot_cache.button.set_sensitive(enabled)
        if self.speed_spin:
            self.speed_spin.set_sensitive(enabled)
            self.speed_unit.button.set_sensitive(enabled)
        self.verify_downloads.set_sensitive(enabled)
        self.retention_spin.set_sensitive(enabled)

    def cancel_folder_edit(self, focus):
        for entry in self.mapping_entries():
            if self.focused_control(focus, (entry.get_parent(),)) and entry.get_text() != entry.saved:
                entry.grab_focus()
                entry.set_text(entry.saved)
                return True
        return False

    def focused_folder_entry(self, focus):
        return self.focused_control(focus, self.mapping_entries())

    def visibility_choices(self):
        return set(self.platform_toggles), {ident for ident, toggle in self.platform_toggles.items()
                                            if not toggle.get_active()}

    def focus_first(self):
        rows = self.control_rows()
        if rows:
            rows[0][0].grab_focus()

    def set_library_folder(self, display, *, available, free=None, suggested=False, checking=False):
        self.folder_path.set_text(display or "Not selected")
        self.folder_path.set_wrap(not display)
        self.folder_path.set_ellipsize(Pango.EllipsizeMode.MIDDLE if display else Pango.EllipsizeMode.NONE)
        self.folder_path.set_tooltip_text(display or None)
        self.folder_button.set_label("Change _Folder…" if display else "Choose _Folder…")
        name_control(self.folder_button, "Change ROM Folder" if display else "Choose ROM Folder")
        self.update_available_space(free)
        if self.continue_button is not None:
            if checking:
                label = "Checking Folder…"
            elif not available:
                label = "_Change Folder…" if display else "_Choose Folder…"
            else:
                label = "_Scan ROM Folder" if suggested else "_Continue"
            self.continue_button.set_label(label)
            self.continue_button.set_sensitive(not checking)
        if self.rescan_button is not None:
            self.rescan_button.set_visible(not self.setup or (available and not suggested))
            self.rescan_button.set_sensitive(available and not suggested)

    def update_available_space(self, free, used=None):
        parts = []
        if used is not None:
            parts.append(f"{GLib.format_size(used)} used")
        if free is not None:
            parts.append(f"{GLib.format_size(free)} available")
        text = " · ".join(parts)
        self.folder_space.set_text(text)
        self.folder_space.set_visible(bool(text))

    def set_download_all_covers(self, enabled):
        if self.covers_handler is None:
            self.download_all_covers.set_active(enabled)
        else:
            with self.download_all_covers.handler_block(self.covers_handler):
                self.download_all_covers.set_active(enabled)

    def set_download_speed(self, rate, unit):
        self.speed_unit.set_value(unit)
        self.speed_scale = DOWNLOAD_UNITS[unit]
        with self.speed_spin.handler_block(self.speed_handler):
            self.speed_spin.set_range(0, MAX_DOWNLOAD_RATE / self.speed_scale)
            self.speed_spin.set_digits(6 if unit == "MB/s" else 3)
            self.speed_spin.set_value(rate / self.speed_scale)

    def set_verify_downloads(self, enabled):
        with self.verify_downloads.handler_block(self.verify_handler):
            self.verify_downloads.set_active(enabled)

    def set_history_retention(self, days):
        if self.retention_spin is not None:
            with self.retention_spin.handler_block(self.retention_handler):
                self.retention_spin.set_value(days)

    @staticmethod
    def focused_control(focus, controls):
        if focus is None:
            return None
        return next((control for control in controls
                     if focus == control or focus.is_ancestor(control) is True), None)

    def platform_control_rows(self):
        rows = []
        hidden_rows = []
        for ident, toggle in self.platform_toggles.items():
            target = hidden_rows if not self.setup and not toggle.get_active() else rows
            if ident in self.folder_fields and self.folder_fields[ident][1].get_sensitive():
                _, entry = self.folder_fields[ident]
                fields = (entry, *(button for button in (entry.apply_button, entry.reset_button)
                                   if button.get_visible()))
                if self.compact:
                    target.extend(((toggle,), fields))
                else:
                    target.append((toggle, *fields))
            else:
                target.append((toggle,))
        if hidden_rows:
            rows.append((self.hidden_section,))
            if self.hidden_section.get_expanded():
                rows.extend(hidden_rows)
        return rows

    def control_rows(self):
        rows = []
        if self.edit_server is not None and self.server_group.get_sensitive():
            rows.extend([(self.edit_server,), (self.change_token,)])
        if self.folder_button is not None:
            rows.append((self.folder_button,))
        if self.recovery_button is not None and self.recovery_button.get_visible():
            rows.append((self.recovery_button,))
        if self.rescan_button is not None and self.rescan_button.get_sensitive():
            rows.append((self.rescan_button,))
        if self.frontend is not None and self.frontend.button.get_sensitive():
            rows.append((self.frontend.button,))
            if self.frontend.value == "es-de":
                if self.startup_updates:
                    if self.es_de_button.is_sensitive():
                        rows.append((self.es_de_button,))
                    if self.startup_updates.is_sensitive():
                        rows.append((self.startup_updates,))
                if self.gamelist_action.get_visible():
                    rows.append((self.gamelist_action,))
                if self.pending_action.get_visible():
                    rows.append((self.pending_action,))
        rows.extend(self.platform_control_rows())
        if self.download_media is not None and self.download_media.get_visible() and self.download_media.get_sensitive():
            rows.append((self.download_media,))
        if self.media_button is not None and self.media_row.get_visible() and self.media_row.get_sensitive():
            rows.append((self.media_button,))
        if self.media_section is not None and self.media_section.get_visible() and self.media_section.get_sensitive():
            rows.append((self.media_section,))
            if self.media_section.get_expanded():
                rows.extend((row,) for row in self.media_types.values())
            rows.extend((action,) for action in self.media_actions if action.get_visible() and action.get_sensitive())
        if self.speed_spin and self.speed_spin.get_sensitive():
            rows.append((self.speed_spin, self.speed_unit.button))
        if self.retention_spin is not None and self.retention_spin.get_sensitive():
            rows.append((self.retention_spin,))
        if self.verify_downloads is not None and self.verify_downloads.get_sensitive():
            rows.append((self.verify_downloads,))
        if self.button_prompts and self.button_prompts.button.get_sensitive():
            rows.append((self.button_prompts.button,))
        if self.download_all_covers.get_sensitive():
            rows.append((self.download_all_covers,))
        if self.screenshot_cache and self.screenshot_cache.button.get_sensitive():
            rows.append((self.screenshot_cache.button,))
        rows.extend((button,) for button in self.cache_buttons
                    if button.get_visible() and button.get_sensitive())
        if self.continue_button is not None:
            rows.append((self.continue_button,))
        return rows

    def move(self, focus, direction):
        """Return true when Up moves past the first control toward the navbar."""
        rows = self.control_rows()
        # Match expanded children before their enclosing expander row.
        for index in reversed(range(len(rows))):
            row = rows[index]
            control = self.focused_control(focus, row)
            if control is None:
                continue
            step = -1 if direction in ("up", "left") else 1
            column = row.index(control)
            if direction in ("left", "right"):
                if control is self.retention_spin:
                    control.set_value(control.get_value() + step)
                elif 0 <= column + step < len(row):
                    row[column + step].grab_focus()
            elif index + step < 0:
                return True
            elif index + step < len(rows):
                target_row = rows[index + step]
                target_row[min(column, len(target_row) - 1)].grab_focus()
            return False
        self.focus_first()
        return not rows and direction == "up"

    def activate(self, focus):
        controls = (control for row in reversed(self.control_rows()) for control in row)
        control = self.focused_control(focus, controls)
        if isinstance(control, Adw.ExpanderRow):
            control.set_expanded(not control.get_expanded())
        elif (control in self.platform_toggles.values() or control in self.media_types.values()
              or (control is not None and control is self.startup_updates)):
            control.set_active(not control.get_active())
        elif isinstance(control, Gtk.MenuButton):
            control.popup()
        elif control is not None and control in (self.retention_spin, self.speed_spin):
            control.update()
        elif control is not None:
            control.activate()
        else:
            self.focus_first()
