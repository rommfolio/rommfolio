import hashlib
import unittest
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _catalogue_fixtures import seed_catalogue
from _inventory_fixtures import configure_window_library, preflight

from rommfolio.config import write_config
from rommfolio.library.inventory import LocalInstallation
from rommfolio.library.media_downloads import MediaSession
from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.library.verification import Member
from rommfolio.romm.artwork import artwork_root, cover_path

from ._fixtures import GtkWidgetFixture, GtkWindowFixture


class GtkDetailWidgetTests(GtkWidgetFixture, unittest.TestCase):
    def setUp(self):
        from rommfolio.ui.detail import GameDetailView
        from rommfolio.ui.tasks import BackgroundTasks

        client = SimpleNamespace()
        downloads = SimpleNamespace(active=None, find=lambda client, rom_id: None)
        self.view = GameDetailView(SimpleNamespace(client=client, download_manager=downloads, tasks=BackgroundTasks(self.GLib.idle_add),
                                                        connection_view=SimpleNamespace(unavailable=""), hidden_platforms=set()))

    def tearDown(self):
        if self.view.cover_loader:
            self.view.cover_loader.close()
        super().tearDown()

    def test_details_show_cached_cover_and_metadata(self):
        from rommfolio.ui.detail import GameDetail
        view = self.view
        cover = "/assets/cover.png"
        game = {
            "id": 1, "name": "Game", "fs_name": "Game", "fs_path": "roms/snes", "path_cover_small": cover,
            "regions": ["USA"], "summary": "A game description.", "languages": ["English", "French"],
            "rom_user": {"status": "completed_100", "now_playing": True},
            "metadatum": {"first_release_date": 915148800000, "developers": ["Studio"], "genres": ["Action", "RPG"],
                          "publishers": [{"name": "Publisher Co."}], "average_rating": 87.5, "player_count": "1-3"},
            "hltb_metadata": {"main_story": 5400}, "fs_size_bytes": 1000,
            "files": [
                {"file_name": "game.chd", "file_path": "roms/snes/Game/Disc 1", "file_size_bytes": 400},
                {"file_name": "game.chd", "file_path": "roms/snes/Game/Disc 2", "file_size_bytes": 600},
            ],
        }

        with TemporaryDirectory() as cache, patch.dict("os.environ", XDG_CACHE_HOME=cache):
            path = cover_path(artwork_root(), 1)
            path.parent.mkdir(parents=True)
            copyfile(Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png", path)
            detail = GameDetail(game, "/roms", InstallationResult(InstallationStatus.READY, "Ready"))
            view.current = detail
            view.render_installation(detail)
            self.wait_for(view.artwork.get_visible, "cached cover")

        self.assertTrue(view.artwork.get_visible())
        self.assertIsNotNone(view.cover.get_paintable())
        self.assertEqual(view.title.get_text(), "Game [USA]")
        self.assertEqual(view.description.get_text(), "A game description.")
        self.assertEqual({name: label.get_text() for name, label in view.fields.items()}, {
            "Release date": "January 1, 1999",
            "Developer": "Studio", "Publisher": "Publisher Co.", "Rating": "88/100",
            "Language": "English, French", "Genre": "Action, RPG", "Players": "1-3", "HLTB": "1h 30m",
            "Status": "Now Playing, Completed 100%", "Size": self.GLib.format_size(1000),
        })
        self.assertTrue(view.files.get_visible())
        self.assertEqual(view.file_list.get_text().splitlines(), [
            f"Disc 1/game.chd — {self.GLib.format_size(400)}",
            f"Disc 2/game.chd — {self.GLib.format_size(600)}",
        ])
        self.assertTrue(view.download_button.get_visible())
        self.assertFalse(view.open_folder_button.get_visible())
        self.assertFalse(view.remove_button.get_visible())
        self.assertFalse(view.downloaded.get_visible())
        self.assertFalse(view.status.get_visible())

    def test_download_readiness_ignores_message_wording(self):
        from rommfolio.ui.detail import GameDetail

        cases = [(InstallationStatus.READY, "Installed: confusing wording", True)]
        cases += [(status, "Ready: confusing wording", False)
                  for status in InstallationStatus if status is not InstallationStatus.READY]
        for status, message, enabled in cases:
            with self.subTest(status=status):
                result = InstallationResult(status, message)
                self.view.render_installation(GameDetail({"id": 1, "fs_name": "game.rom"}, "/roms", result))
                self.assertEqual(self.view.download_button.get_sensitive(), enabled)
                self.assertEqual(self.view.status.get_text(), message)
                self.assertEqual(self.view.status.get_visible(),
                                 status not in (InstallationStatus.READY, InstallationStatus.INSTALLED))


class GtkDetailTests(GtkWindowFixture, unittest.TestCase):
    def test_screenshot_viewer_buttons_and_single_image(self):
        self.check_viewer_buttons(1)
        self.check_viewer_buttons(2)

    def check_viewer_buttons(self, count):
        from rommfolio.ui.detail import GameDetail
        from rommfolio.ui.gtk import Gdk, Gtk

        window = self.window
        window.client = self.new_client()
        window.client.screenshot = Mock(return_value=b"image")
        texture = Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8, self.GLib.Bytes.new(bytes(3)), 3)
        strip = window.detail_view.screenshots
        paths = [f"/assets/{i}.png" for i in range(count)]
        game = {"id": 1, "fs_name": "game.rom", "merged_screenshots": paths}
        with patch("rommfolio.ui.screenshots.screenshot_texture", return_value=texture):
            window.detail_view.show(GameDetail(game, "/roms", InstallationResult(InstallationStatus.READY, "Ready")))
            self.wait_for(lambda: len(strip.textures) == count, "thumbnails")
        button = strip.thumbnails[count - 1][0]
        button.grab_focus()
        button.emit("clicked")
        dialog = window.dialogs.active
        overlay = dialog.get_child()
        carousel = overlay.get_child()
        self.wait_for(lambda: dialog.is_active() and carousel.get_position() == count - 1, "last page")
        buttons = {child.get_tooltip_text(): child for child in overlay if isinstance(child, Gtk.Button)}
        previous, following = buttons["Previous Screenshot"], buttons["Next Screenshot"]
        self.assertFalse(following.get_visible())
        self.assertEqual(previous.get_visible(), count > 1)
        window.input.move("right")
        self.assertEqual(carousel.get_position(), count - 1)
        if count > 1:
            previous.emit("clicked")
            self.wait_for(following.get_visible, "first page")
            self.assertFalse(previous.get_visible())
            following.emit("clicked")
            self.wait_for(previous.get_visible, "last page")
        buttons["Close Screenshot"].emit("clicked")
        self.assertIs(window.get_focus(), button)

    def test_screenshots_page_lazily_and_open_a_dismissible_viewer(self):
        from rommfolio.ui.detail import GameDetail
        from rommfolio.ui.gtk import Gdk, Gtk

        window = self.window
        window.platforms = [{"id": 1, "title": "SNES"}]
        data = (Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png").read_bytes()
        fetch = Mock(return_value=data)
        window.client = self.new_client()
        window.client.screenshot = fetch
        paths = [f"/assets/game/screenshots/{index}.png" for index in range(7)]
        game = {"id": 1, "fs_name": "game.rom", "merged_screenshots": [*paths, paths[-1], "https://external.test"]}
        window.detail_view.show(GameDetail(game, "/roms", InstallationResult(InstallationStatus.READY, "Ready")))
        strip = window.detail_view.screenshots
        self.wait_for(lambda: len(strip.textures) == 5, "first five screenshots")
        self.assertEqual([call.args[0] for call in fetch.call_args_list], paths[:5])
        self.assertGreater(strip.thumbnail_size, 92)
        self.assertFalse(strip.previous.get_sensitive())
        self.assertTrue(strip.next.get_sensitive())
        download = window.detail_view.download_button
        self.assertTrue(download.grab_focus())
        window.input.move("down")
        self.assertIs(window.get_focus(), strip.thumbnails[0][0])
        window.input.move("up")
        self.assertIs(window.get_focus(), download)

        strip.next.emit("clicked")
        self.wait_for(lambda: len(strip.textures) == 5, "next screenshot")
        self.assertEqual([call.args[0] for call in fetch.call_args_list], paths[:6])
        strip.next.emit("clicked")
        self.wait_for(lambda: len(strip.textures) == 5, "last screenshot")
        self.assertFalse(strip.next.get_sensitive())
        self.assertEqual([call.args[0] for call in fetch.call_args_list], paths)

        button, thumbnail, _ = strip.thumbnails[0]
        self.wait_for(lambda: button.get_mapped() and button.get_width() > 0, "thumbnail layout")
        self.assertTrue(button.grab_focus())
        self.assertIs(window.get_focus(), button)
        window.input.activate()
        dialog = window.dialogs.active
        self.assertTrue(dialog.get_modal())
        carousel = dialog.get_child().get_child()
        self.wait_for(lambda: carousel.get_position() == 2, "selected page")
        self.assertIs(carousel.get_nth_page(2).get_paintable(), thumbnail.get_paintable())
        self.assertIn("Screenshot 3", dialog.get_title())
        keys = next(controller for controller in dialog.observe_controllers()
                    if isinstance(controller, Gtk.EventControllerKey))
        self.wait_for(dialog.is_active, "viewer focus")
        self.assertTrue(keys.emit("key-pressed", Gdk.KEY_Left, 0, Gdk.ModifierType(0)))
        self.wait_for(lambda: carousel.get_nth_page(1).get_paintable(), "previous screenshot")
        self.assertEqual(fetch.call_count, 7)
        window.input.move("left")
        self.wait_for(lambda: carousel.get_nth_page(0).get_paintable(), "first screenshot")
        self.assertEqual(fetch.call_count, 7)
        window.input.move("left")
        self.assertEqual(carousel.get_position(), 0)
        window.input.move("right")
        self.wait_for(lambda: "Screenshot 2" in dialog.get_title(), "controller next")
        self.assertTrue(keys.emit("key-pressed", Gdk.KEY_Escape, 0, Gdk.ModifierType(0)))
        self.assertIsNone(window.dialogs.active)
        self.assertIs(window.get_focus(), button)
        self.assertEqual(set(strip.textures), set(range(2, 7)))

        window.set_default_size(1460, 880)
        self.wait_for(lambda: strip.thumbnail_size == 184, "large thumbnails on a wide window")
        window.set_default_size(480, 640)
        self.wait_for(lambda: 0 < strip.slots < 5, "fewer thumbnails on a compact window")
        self.assertTrue(strip.next.get_visible())

        window.show_rows("", [])
        self.assertEqual(strip.textures, {})
        self.assertIsNone(thumbnail.get_paintable())

    def test_long_removal_preview_scrolls_without_selecting_remove(self):
        from rommfolio.library.local_library import RemovalPreview

        window = self.window
        window.set_default_size(480, 480)
        members = [Member(f"nes/{'x' * 180}-{i}.rom", 10, "sha256", "digest") for i in range(40)]
        entry = LocalInstallation(1, 2, "/roms", "installed", "Game", 1, None, members)
        preview = RemovalPreview(entry, window.inventory.selection(), "nes", None)
        page = window.removal_view
        page.render(preview)
        window.view = self.View.CONFIRM_REMOVE
        window.update_chrome()
        page.cancel_button.grab_focus()
        vertical = page.scroll.get_vadjustment()
        horizontal = page.scroll.get_hadjustment()
        self.wait_for(lambda: vertical.get_upper() > vertical.get_page_size() > 0, "scrollable file list")
        self.wait_for(lambda: page.widget.get_mapped() and window.get_width() == 480 and window.get_focus() == page.cancel_button,
                      "Cancel focus after compact layout")
        self.assertLessEqual(horizontal.get_upper(), horizontal.get_page_size())
        self.assertTrue(page.preview.get_text().endswith(members[-1].path))
        window.input.move("down")
        self.assertGreater(vertical.get_value(), 0)
        self.assertIs(window.get_focus(), page.cancel_button)
        window.input.move("right")
        self.assertIs(window.get_focus(), page.confirm_button)
        window.input.move("left")
        self.assertIs(window.get_focus(), page.cancel_button)
        page.render(preview)
        self.assertEqual(vertical.get_value(), 0)

    def test_installed_game_removal_previews_mapped_folder_and_updates_list(self):
        window = self.window
        window.client = self.new_client()
        window.platforms = [{"id": 8, "title": "SNES", "fs_slug": "snes"}]
        root = window.settings_file.parent / "roms"
        relative = "Nintendo-Super NES"
        rom = root / relative / "Game.rom"
        rom.parent.mkdir(parents=True)
        content = b"test ROM"
        rom.write_bytes(content)
        configure_window_library(window, root, {"snes": relative})
        window.rom_root = root
        game = {
            "id": 1, "name": "Game", "platform_id": 8, "fs_name": rom.name,
            "fs_path": "roms/snes", "has_simple_single_file": True,
            "files": [{"file_name": rom.name, "file_path": "roms/snes", "file_size_bytes": len(content),
                       "sha1_hash": hashlib.sha1(content).hexdigest()}],
        }
        window.client.api = Mock(return_value=game)
        preview = window.detail_view.inspect(1, window.inventory.selection())
        self.assertIs(preview.result.status, InstallationStatus.READY)
        self.assertEqual(window.inventory.entries(), [])
        window.detail_view.show(preview)
        self.assertTrue(window.detail_view.files.get_visible())
        self.assertIn(rom.name, window.detail_view.file_list.get_text())
        with patch("rommfolio.ui.detail.library_free_space", return_value=123456) as space:
            window.detail_view.download_button.emit("clicked")
            dialog = self.wait_for_dialog()
            self.wait_for(lambda: f"Available space: {self.GLib.format_size(123456)}" in dialog.get_body(),
                          "library space in download confirmation")
            space.assert_called_once_with(root)
            self.assertIn("?\nClose ES-DE first for immediate updates.", dialog.get_body())
            self.assertIn(f"Game size: {self.GLib.format_size(len(content))}\nAvailable space:",
                          dialog.get_body())
            dialog.close()
            self.wait_for(lambda: window.dialogs.active is None, "download canceled")
            write_config(window.config_file, {"frontend": "manual"})
            window.detail_view.download_button.emit("clicked")
            dialog = self.wait_for_dialog()
            self.wait_for(lambda: self.GLib.format_size(123456) in dialog.get_body(), "manual download space")
            self.assertNotIn("ES-DE", dialog.get_body())
            dialog.close()
            self.wait_for(lambda: window.dialogs.active is None, "download canceled")

        result = preflight(window.inventory, game, root, relative)
        self.assertIs(result.status, InstallationStatus.INSTALLED)
        media = root.with_name("media")
        media.mkdir()
        write_config(window.config_file, {"media_folder": str(media)})
        window.client.stream_media = lambda path, output, *_: output.write(b"\x89PNG\r\n\x1a\nimage")
        session = MediaSession(window.inventory, window.client, window.config_file,
                               window.inventory.selection(), Event(), lambda: True)
        shots = [f"/assets/romm/resources/roms/8/1/{name}.png" for name in ("shot", "other")]
        detail = dict(game, path_cover_large="roms/8/1/cover.png", merged_screenshots=shots)
        self.assertEqual(session.fetch(detail, relative, window.inventory.entries()[0], Mock()), [])
        assets = [media / relative / kind / "Game.png" for kind in ("covers", "screenshots")]
        seed_catalogue(window.client, [dict(game, summary="Cached description", merged_screenshots=shots,
                                            languages=["English"], rom_user={"backlogged": True},
                                            metadatum={"player_count": "1-4", "genres": ["Adventure"]})])
        icon = Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png"
        window.client.screenshot = Mock(return_value=icon.read_bytes())
        window.client.api = Mock(return_value=dict(game, name="New server title", fs_size_bytes=999,
                                                   merged_screenshots=shots, summary="Description from RomM", files=[]))

        window.games_view.reset()
        window.games_view.open_platform(None, installed_scope=True)
        self.wait_for(lambda: len(window.library_grid.rows) == 1, "recorded installation")
        window.open_row(0)
        self.wait_for(lambda: window.detail_view.description.get_text() == "Description from RomM",
                      "metadata for installed game")
        # ES-DE's single local screenshot must not replace even the first live thumbnail.
        strip = window.detail_view.screenshots
        self.wait_for(lambda: len(strip.textures) == len(shots), "installed game's live gallery")
        self.assertEqual([call.args[0] for call in window.client.screenshot.call_args_list], shots)
        self.assertTrue(all(strip.textures.values()))
        self.assertEqual(window.detail_view.title.get_text(), "Game")
        self.assertEqual(window.detail_view.fields["Size"].get_text(), self.GLib.format_size(len(content)))
        self.assertTrue(window.detail_view.files.get_visible())
        self.assertIn(f"{relative}/Game.rom", window.detail_view.file_list.get_text())

        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES and not window.tasks.replacing, "installed games")
        write_config(window.config_file, {"media_folder": str(media), "frontend": "manual"})
        window.connection_view.unavailable = "Server unavailable"
        window.client.api.reset_mock()
        with patch("rommfolio.library.verification.verify_open_member") as verify:
            window.open_row(0)
            self.assertTrue(window.status_bar.spinner.get_mapped())
            self.wait_for(lambda: window.view == self.View.DETAIL, "offline details")
            self.assertFalse(window.status_bar.spinner.get_mapped())
            verify.assert_not_called()
        self.wait_for(lambda: len(strip.textures) == len(shots), "cached offline gallery")
        self.assertTrue(all(strip.textures.values()))
        self.assertEqual(window.client.screenshot.call_count, len(shots))
        self.assertEqual(window.detail_view.description.get_text(), "Cached description")
        fields = window.detail_view.fields
        assert fields["Players"].get_text() == "1-4"
        assert fields["Genre"].get_text() == "Adventure"
        assert fields["Language"].get_text() == "English"
        assert fields["Status"].get_text() == "Backlogged"
        self.assertEqual(rom.read_bytes(), content)
        removal = window.removal_view
        remove_button = window.detail_view.remove_button
        self.assertTrue(remove_button.get_visible())
        self.assertFalse(window.detail_view.download_button.get_visible())
        open_button = window.detail_view.open_folder_button
        self.assertTrue(open_button.get_visible())
        self.assertTrue(window.detail_view.downloaded.get_visible())
        self.assertFalse(window.detail_view.status.get_visible())
        from rommfolio.ui.detail import launch_folder
        from rommfolio.ui.gtk import Gtk

        released = Event()

        def launch(*args):
            launch_folder(*args)
            released.set()

        with patch("rommfolio.ui.detail.launch_folder", launch), patch.object(Gtk.FileLauncher, "new") as launcher:
            launcher.return_value.launch.side_effect = lambda parent, cancel, done: done(launcher.return_value, None)
            window.input.move("down")
            self.assertEqual(window.get_focus(), open_button)
            window.input.move("down")
            self.assertEqual(window.get_focus(), remove_button)
            window.input.move("up")
            self.assertEqual(window.get_focus(), open_button)
            window.input.activate()
            self.wait_for(released.is_set, "file manager launch and library lock release")
            self.assertEqual(launcher.call_args.args[0].get_path(), str(rom.parent))
        host = {root: "/host/roms", media: "/host/media"}
        with patch("rommfolio.library.local_library.library_display_path", side_effect=lambda path: host[Path(path)]):
            remove_button.emit("clicked")
            self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "removal preview")
        self.assertIn(f"/host/roms/{relative}/Game.rom", removal.preview.get_text())
        for asset in assets:
            self.assertIn(f"/host/media/{asset.relative_to(media)}", removal.preview.get_text())
        self.assertIn(f"empty afterward:\n/host/roms/{relative}", removal.folders.get_text())
        self.assertEqual(window.get_focus(), removal.cancel_button)
        self.assertEqual(removal.cancel_button.get_child().get_text(), "Cancel")
        self.assertEqual(removal.confirm_button.get_child().get_text(), "Remove Local Files")

        removal.cancel_button.emit("clicked")
        self.assertIs(window.get_focus(), remove_button)
        self.assertIs(window.view, self.View.DETAIL)
        self.assertTrue(rom.is_file())
        self.assertTrue(all(asset.is_file() for asset in assets))

        remove_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.CONFIRM_REMOVE, "reopened removal preview")
        removal.confirm_button.emit("clicked")
        self.wait_for(lambda: window.view == self.View.DETAIL and window.detail_view.current.local is None,
                      "removed local copy")
        window.navigation.back()
        self.wait_for(lambda: window.view == self.View.GAMES and not window.tasks.replacing, "updated installed games")

        window.client.api.assert_not_called()
        self.assertFalse(rom.exists())
        self.assertFalse(any(asset.exists() for asset in assets))
        self.assertEqual(window.inventory.entries(), [])
        self.assertEqual(window.library_grid.rows, [])
