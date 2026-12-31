"""Shared fake GTK bindings and window fixture for headless UI tests."""
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType, ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from _inventory_fixtures import configure_window_library, set_library

import rommfolio.ui
from rommfolio.library.inventory import Inventory
from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.ui.tasks import BackgroundTasks


def run_inline(fetch, apply, **kwargs):
    result = fetch()
    if apply:
        apply(result)


def load_window_module():
    # Import a private copy of the views without replacing GI or unloading
    # the real GTK classes used by display tests in the same process.
    ui = ModuleType("rommfolio._mock_ui")
    ui.__path__ = rommfolio.ui.__path__
    ui.gtk = ModuleType(f"{ui.__name__}.gtk")
    keys = ("Up", "Down", "Left", "Right", "Escape", "Return", "KP_Enter", "F9")
    ui.gtk.Gdk = SimpleNamespace(
        ModifierType=SimpleNamespace(CONTROL_MASK=4, SHIFT_MASK=1, ALT_MASK=8),
        **{f"KEY_{key}": index for index, key in enumerate(keys)},
    )
    ui.gtk.Gtk = SimpleNamespace(
        accelerator_get_default_mod_mask=lambda: 13,
        Editable=type("Editable", (), {}),
        Entry=object,
        Box=object,
        MenuButton=type("MenuButton", (), {}),
        AccessibleProperty=Mock(),
    )
    ui.gtk.Adw = SimpleNamespace(
        Dialog=object,
        ActionRow=type("ActionRow", (), {}),
        ExpanderRow=type("ExpanderRow", (), {}),
        ApplicationWindow=type("ApplicationWindow", (), {}),
    )
    for name in ("GdkPixbuf", "Gly", "GlyGtk4", "GObject", "Gio", "GLib", "Pango"):
        setattr(ui.gtk, name, Mock())
    ui.gtk.GObject.Object = type("Object", (), {})
    ui.gtk.Gio.ListModel = type("ListModel", (), {})
    controller = ModuleType("rommfolio.controller")
    controller.Controller = Mock()
    with patch.dict(sys.modules, {
        ui.__name__: ui, ui.gtk.__name__: ui.gtk, controller.__name__: controller,
    }):
        import_module(f"{ui.__name__}.window")
    return ui


class MockWindowFixture:
    @classmethod
    def setUpClass(cls):
        cls.ui = load_window_module()
        cls.module = cls.ui.window
        cls.navigation = cls.ui.navigation
        cls.platforms = cls.ui.platforms
        cls.games = cls.ui.games
        cls.downloads = cls.ui.download_manager
        cls.Gdk = cls.ui.gtk.Gdk

    def settings_controls(self):
        with patch.multiple(self.ui.settings, Gtk=Mock(), Adw=Mock()):
            return self.module.SettingsView(title=None)

    def grid(self):
        # Use the real grid state and methods without starting artwork workers.
        gtk = Mock()
        gtk.Label.side_effect = lambda **kwargs: Mock()
        with patch.multiple(self.ui.grid, Gtk=gtk, Adw=Mock(), artwork_loader=Mock()):
            grid = self.module.LibraryGrid(activate=Mock(), browse_client=Mock(), load_batch=Mock(),
                                           post=Mock(), sort_game_list=Mock())
        grid.selection.get_selected.return_value = 0
        grid.columns = 4
        grid.artwork_width = 128
        return grid

    def window(self):
        def settings_panel():
            panel = SimpleNamespace(
                dialog=Mock(),
                widget=Mock(),
                focus_first=Mock(),
                enable_preferences=Mock(),

                server_group=Mock(),
                server_url=Mock(),
                api_token=Mock(),
                edit_server=Mock(),
                sync_summary=Mock(),

                folder_button=None,
                continue_button=Mock(),
                set_library_folder=Mock(),
                set_scan_summary=Mock(),
                update_available_space=Mock(),
                rescan_button=None,
                recovery_button=Mock(),

                platform_toggles={},
                folder_fields={},
                set_platforms=Mock(),
                enable_mappings=Mock(),
                set_folder_overrides=Mock(),

                frontend=None,
                set_frontend=Mock(),
                set_startup_updates=Mock(),
                media_button=None,
                set_media_folder=Mock(),
                set_media_format=Mock(),
                set_media_types=Mock(),

                retention_spin=None,
                set_history_retention=Mock(),
                speed_unit=None,
                set_download_speed=Mock(),
                verify_downloads=None,
                set_verify_downloads=Mock(),
                button_prompts=Mock(**{"button.get_active.return_value": False}),

                download_all_covers=Mock(),
                set_download_all_covers=Mock(),
                screenshot_cache=Mock(**{"button.get_active.return_value": False}),
                cache_buttons=[],
                cache_usage=Mock(),
                cache_size=Mock(),
                cache_status=Mock(),
                cache_progress=Mock(),
                cache_spinner=Mock(),
                refresh_cache=Mock(),
                refresh_covers=Mock(),
                manage_cache=Mock(),
            )
            panel.visibility_choices = MethodType(self.module.SettingsView.visibility_choices, panel)
            return panel

        game_layout, game_menu_button, game_order_button = Mock(), Mock(), Mock()
        game_sort = SimpleNamespace(
            toolbar=Mock(), menu_button=game_menu_button, size=MagicMock(), cover_toggle=MagicMock(),
            layout=SimpleNamespace(value=False, set_value=Mock(), widget=game_layout),
            update_layout_controls=Mock(), set_cross_platform=Mock(),
            buttons=(game_layout, game_menu_button, game_order_button),
            menu_is_open=Mock(return_value=False), preferences=("name", False))
        game_filters = Mock(timer=None, installation=SimpleNamespace(widget=Mock(), value=False, set_value=Mock()))
        game_filters.button.get_active.return_value = False
        game_filters.focused.return_value = False

        window = SimpleNamespace(
            tasks=BackgroundTasks(lambda callback: self.module.GLib.idle_add(callback)),
            _save_window_state=Mock(),
            library_grid=self.grid(), setup_view=settings_panel(), settings_view=settings_panel(),
            controller_keyboard=None, hidden_platforms=set(), rom_root=Path("/roms"),
            downloads_view=Mock(),
            client=SimpleNamespace(server="server"), view=self.module.View.DETAIL,
            status_bar=Mock(widget=Mock(get_focus_child=Mock(return_value=None)),
                            focus_step=Mock(return_value=False)), stack=Mock(),
            get_dialogs=Mock(return_value=[]), get_visible_dialog=Mock(return_value=None), set_focus_visible=Mock(), get_focus=Mock(return_value=None),
            platforms=[{"id": 1, "title": "SNES"}])
        window.settings_file = Path(self.enterContext(TemporaryDirectory())) / "platform-folders.json"
        window.config_file = window.settings_file.with_name("config.json")
        window.inventory = Inventory(window.settings_file.with_name("inventory.sqlite3"))
        set_library(window.inventory, window.rom_root)
        window.navigation = self.navigation.Navigation(window)
        window.dialogs = self.module.WindowDialogs(window)
        window.navigation.sidebar_content = Mock()
        window.navigation.menu_content = Mock()
        window.navigation.icons = Mock()
        window.navigation.transfer_count = Mock()
        window.navigation.split = Mock(get_collapsed=Mock(return_value=False))
        window.navigation.content = Mock()
        window.navigation.title = Mock()
        window.navigation.sidebar_button = Mock()
        window.navigation.divider = Mock()
        window.navigation.sidebar_divider = Mock()
        window.navigation.problem_slot = Mock()
        window.navigation.set_platform_order = Mock()
        window.navigation.platform_sort = Mock()
        window.navigation.platform_sort.get_active.return_value = False
        window.navigation.platform_sort.get_focus_child.return_value = None
        window.navigation.set_platforms = Mock()
        window.navigation.select_row = Mock()
        window.navigation.pages = Mock()
        window.navigation.back_button = Mock()
        window.navigation.menu = Mock()
        window.navigation.menu.get_active.return_value = False
        window.navigation.menu.get_focus_child.return_value = None
        window.navigation.problems = Mock()
        window.navigation.problems.button.get_visible.return_value = False
        window.navigation.rows = {view: Mock() for view in self.navigation.PRIMARY_VIEWS}
        window.navigation.history = Mock()
        window.navigation.root = Mock()
        window.navigation.details = Mock()
        window.navigation.detail_stack = Mock()
        window.update_chrome = Mock()
        window.platforms_view = self.platforms.Platforms(window)
        window.platforms_view.refresh_counts = Mock()
        game_gtk = SimpleNamespace(
            Orientation=SimpleNamespace(HORIZONTAL=0), Box=Mock(side_effect=lambda **_: Mock()),
            SearchEntry=Mock(return_value=Mock(get_text=Mock(return_value=""))), Button=Mock(),
        )
        with patch.multiple(self.games, Gtk=game_gtk, browse_controls=Mock(), GameSortControls=Mock(return_value=game_sort),
                            GameFilterPanel=Mock(return_value=game_filters), LetterRail=Mock(return_value=Mock(selected=None))):
            window.games_view = self.games.GamesView(window)
        window.download_manager = self.downloads.DownloadManager(window)
        connection_gtk = SimpleNamespace(
            Orientation=SimpleNamespace(VERTICAL=0), Align=SimpleNamespace(CENTER=0),
            Box=Mock(), Label=Mock(), ProgressBar=Mock(), AccessibleProperty=Mock(), InputPurpose=Mock(), Button=Mock(),
        )
        with patch.multiple(self.ui.connection, Gtk=connection_gtk, Adw=Mock()):
            window.connection_view = self.ui.connection.ConnectionView(window)
        window.platform_settings = self.ui.platform_settings.PlatformSettings(window)
        window.folder_settings = self.ui.folders.FolderSettings(window)
        window.replace_client = MethodType(self.module.Library.replace_client, window)
        window.platforms_loaded = MethodType(self.module.Library.platforms_loaded, window)
        window.library_folder_changed = MethodType(self.module.Library.library_folder_changed, window)
        detail_gtk = SimpleNamespace(
            Orientation=SimpleNamespace(VERTICAL=0), Align=Mock(), Justification=Mock(),
            AccessibleRole=Mock(), PolicyType=Mock(), ContentFit=Mock(), SizeGroupMode=Mock(),
            **{name: Mock(side_effect=lambda **_: Mock())
               for name in ("Box", "Label", "ScrolledWindow", "Button", "Overlay", "Picture",
                            "AspectFrame", "SizeGroup", "Spinner")},
        )
        with patch.multiple(self.ui.detail, Gtk=detail_gtk, Adw=Mock(), catalogue_notice=Mock(),
                            ScreenshotStrip=Mock(return_value=Mock(controls=Mock(return_value=[])))):
            window.detail_view = self.ui.detail.GameDetailView(window)
            window.removal_view = self.ui.detail.RemovalView(window)
        window.detail_view.show = Mock()
        window.detail_view.current = self.ui.detail.GameDetail(
            {"id": 1, "fs_name": "game.rom"}, "/roms",
            InstallationResult(InstallationStatus.READY, "Ready"))
        window.input = self.module.WindowInput(window)
        return window


class SettingsFixture(MockWindowFixture):
    def window(self):
        window = super().window()
        window.input.clear_held = Mock()
        window.tasks.run = run_inline
        window.folder_settings.selection = window.inventory.selection()
        return window

    def settings_window(self):
        window = self.window()
        configure_window_library(window, window.settings_file.parent)
        return window


class ConnectionFixture(MockWindowFixture):
    def connection_window(self, token):
        window = self.window()
        window.view = self.module.View.CONNECT
        set_library(window.inventory, None)
        window.connection_view.server = Mock()
        window.connection_view.server.get_text.return_value = "https://romm.example"
        window.connection_view.token = Mock()
        window.connection_view.token.get_text.return_value = token
        window.platforms_loaded = Mock(side_effect=lambda *args, ready, **kwargs: ready())
        window.status_bar.get_message.return_value = ""
        window.request = run_inline
        window.tasks.run = run_inline
        self.enterContext(patch.object(self.ui.connection, "cached_platforms", return_value=None))
        self.enterContext(patch.object(self.ui.startup, "cached_platforms", return_value=None))
        window.connection_view.start_sync = Mock()
        return window
