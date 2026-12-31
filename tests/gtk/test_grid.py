import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rommfolio.romm.artwork import artwork_root, cover_path

from ._fixtures import GtkWidgetFixture


class GtkGridWidgetTests(GtkWidgetFixture, unittest.TestCase):
    def setUp(self):
        from rommfolio.ui.grid import LibraryGrid

        self.client = SimpleNamespace(server="romm.example")
        self.grid = LibraryGrid(activate=Mock(), browse_client=lambda: self.client,
                                load_batch=Mock(), post=self.GLib.idle_add,
                                sort_game_list=Mock())
        self.addCleanup(self.grid.artwork.close)
        self.host(self.grid.widget)
        self.cover = str(Path(__file__).resolve().parents[2] / "data/icons/io.github.rommfolio.rommfolio.png")

    def test_bound_game_tiles_show_the_correct_status(self):
        from rommfolio.ui.gtk import Gtk

        grid = self.grid
        game = {"id": 1, "title": "Game", "installation_state": "installed"}
        grid.set_rows([game])
        self.wait_for(lambda: 0 in grid.bound_tiles, "game tile binding")
        tile = grid.bound_tiles[0]
        self.assertEqual(tile.title.get_text(), "Game")
        theme = Gtk.IconTheme.get_for_display(tile.badge.get_display())
        installed_icon = tile.badge.get_icon_name()
        assert tile.badge.get_visible() and theme.has_icon(installed_icon)

        for state in ("missing", "incomplete", "modified", "pending", None):
            with self.subTest(state=state):
                game["installation_state"] = state
                grid.refresh_tile(0)
                self.assertFalse(tile.badge.get_visible())
        self.assertEqual(tile.title.get_text(), "Game")

    def test_game_list_refresh_replaces_badge_with_problem_without_losing_platform(self):
        game = {"id": 1, "title": "Game", "platform_name": "NES", "installation_state": "installed"}
        self.grid.set_rows([game], game_list=True)
        self.wait_for(lambda: 0 in self.grid.table.names, "game list binding")
        cell = self.grid.table.names[0]
        self.assertTrue(cell.badge.get_visible())
        self.assertEqual(cell.subtitle.get_text(), "Installed")
        assert self.grid.table.text_cells["platform_name"][0].get_child().get_text() == "NES"

        self.grid.set_list_covers(False)
        self.wait_for(lambda: 0 in self.grid.table.names and self.grid.table.names[0].picture is None,
                      "compact game list")
        cell = self.grid.table.names[0]
        self.assertTrue(cell.badge.get_mapped())
        game["installation_state"] = "missing"
        self.grid.refresh_tile(0)
        self.assertFalse(cell.badge.get_visible())
        self.assertEqual(cell.subtitle.get_text(), "Missing")

    def test_result_changes_rebind_survivors_and_signal_only_the_tail(self):
        from rommfolio.ui.images import artwork_texture

        grid = self.grid
        model = grid.selection.get_model()
        changes = []
        model.connect("items-changed", lambda _, *change: changes.append(change))
        cover = artwork_texture(self.cover)
        first = dict(id=1, title="First", installation_state="installed", cover=cover, average_rating=80)
        second = dict(id=2, title="Second", average_rating=90, available=False)

        for game_list in (False, True):
            rows = [first, second]
            grid.set_rows(rows, game_list=game_list)
            cells = grid.table.names if game_list else grid.bound_tiles
            self.wait_for(lambda cells=cells: 1 in cells, "initial bindings")
            cell = cells[0]
            assert cell.badge.get_visible() and cell.picture.get_paintable() is not None
            grid.selection.set_selected(1)
            grid.set_rows([second, first], game_list=game_list)
            grid.set_cover(rows, 0, cover, Event())
            assert grid.selection.get_selected() == 1
            assert cells[0] is cell and cell.title.get_text() == "Second"
            assert cell.notice.get_visible()
            assert not cell.badge.get_visible() and cell.picture.get_paintable() is None
            assert cells[1].badge.get_visible() and cells[1].picture.get_paintable() is not None
            if game_list:
                assert grid.table.text_cells["average_rating"][0].get_child().get_text() == "90"

            grid.set_rows([first], game_list=game_list)
            assert cells[0].title.get_text() == "First"
            assert not cells[0].notice.get_visible()
            grid.set_rows([second, first], game_list=game_list)
            assert cells[0].title.get_text() == "Second"
            grid.set_rows([], game_list=game_list)
            assert grid.selection.get_model() is model
            assert changes == [(0, 0, 2), (1, 1, 0), (1, 0, 1), (0, 2, 0)]
            changes.clear()

    def test_list_metadata_appears_on_page_fill_and_clears_on_eviction(self):
        from rommfolio.ui.game_rows import GameRows

        grid = self.grid
        rows = GameRows(200, 0, [])
        grid.set_rows(rows, game_list=True)
        regions = grid.table.text_cells["regions"]
        self.wait_for(lambda: 0 in regions, "placeholder binding")
        assert regions[0].get_child() is None

        rows.window([0])
        grid.fill_batch(0, [{"id": 1, "title": "First", "regions": ["EU"]}])
        label = regions[0].get_child()
        assert label.get_text() == label.get_tooltip_text() == "EU"

        del rows.loaded[0]
        grid.rebind(0)
        assert not label.get_text() and label.get_tooltip_text() is None

    def test_recycled_list_name_clears_game_state_until_the_next_batch(self):
        from rommfolio.ui.game_rows import GameRows
        from rommfolio.ui.images import artwork_texture

        grid = self.grid
        cover = artwork_texture(self.cover)
        rows = GameRows(200, 0, [{"id": 1, "title": "First", "cover": cover,
                                  "installation_state": "installed", "available": False}])
        grid.set_rows(rows, game_list=True)
        self.wait_for(lambda: 0 in grid.table.names, "initial list binding")
        cell = grid.table.names[0]
        assert cell.picture.get_paintable() is not None
        assert cell.badge.get_visible() and cell.notice.get_visible()

        del rows.loaded[0]
        grid.rebind(0)
        grid.set_cover(rows, 0, cover, Event())
        grid.rebind(0)
        assert cell.picture.get_paintable() is None
        assert not cell.badge.get_visible() and not cell.notice.get_visible()
        assert not cell.title.get_text() and not cell.title.get_tooltip_text()

        rows.window([0])
        grid.fill_batch(0, [{"id": 2, "title": "Second", "installation_state": "missing"}])
        assert cell.title.get_text() == "Second"
        assert cell.subtitle.get_text() == "Missing"
        assert cell.picture.get_paintable() is None

    def test_scroll_recycles_tiles_without_delivering_old_artwork_to_the_new_row(self):
        from rommfolio.ui.images import artwork_texture

        grid = self.grid
        rows = [{"id": i, "title": f"Game {i}"} for i in range(1000)]
        texture = artwork_texture(self.cover)
        rows[1]["cover"] = texture
        grid.set_rows(rows)
        self.wait_for(lambda: 1 in grid.bound_tiles, "initial tile binding")
        self.assertIsNotNone(grid.bound_tiles[1].picture.get_paintable())
        initial_tiles = set(grid.bound_tiles.values())

        grid.select_and_scroll(900)
        self.wait_for(lambda: 900 in grid.bound_tiles and not {1, 2}.intersection(grid.bound_tiles),
                      "grid to recycle tiles after scrolling")
        self.assertTrue(initial_tiles.intersection(grid.bound_tiles.values()))
        self.assertTrue(all(tile.picture.get_paintable() is None
                            for tile in grid.bound_tiles.values()))
        row_with_late_cover = 2
        grid.set_cover(rows, row_with_late_cover, texture, Event())
        self.assertEqual(rows[row_with_late_cover]["cover"], texture)
        self.assertTrue(all(tile.picture.get_paintable() is None
                            for tile in grid.bound_tiles.values()))
        self.assertEqual(grid.selection.get_selected(), 900)

        grid.select_and_scroll(row_with_late_cover)
        self.wait_for(lambda: row_with_late_cover in grid.bound_tiles, "previous row to bind again")
        tile = grid.bound_tiles[row_with_late_cover]
        self.assertEqual(tile.title.get_text(), "Game 2")
        self.assertIsNotNone(tile.picture.get_paintable())
        self.assertEqual(grid.selection.get_selected(), row_with_late_cover)

    def test_filling_positions_and_fitting_covers_preserves_caption_and_scroll_range(self):
        from rommfolio.ui.gtk import Gdk, Gtk

        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-xft-dpi", settings.get_property("gtk-xft-dpi"))
        settings.set_property("gtk-xft-dpi", 120 * 1024)
        grid = self.grid
        rows = [{"title": ""} for _ in range(100)]
        grid.set_rows(rows)
        adjustment = grid.scroll.get_vadjustment()

        def geometry():
            tile = grid.bound_tiles[0]
            return adjustment.get_upper(), tile.title.compute_bounds(grid.scroll)[1].get_y()

        self.wait_for(lambda: 0 in grid.bound_tiles and grid.bound_tiles[0].title.get_height() > 0,
                      "placeholder allocation")
        tile = grid.bound_tiles[0]
        self.assertFalse(tile.fallback.get_visible())
        upper, top = geometry()
        # A remaining placeholder in the same row can mask a change in caption height.
        for index in range(grid.columns):
            rows[index].update(id=index + 1, title="Long title " * 20, platform_name="NES",
                               installation_state="missing")
            grid.rebind(index)
        self.assertTrue(tile.fallback.get_visible())
        self.assertEqual(tile.subtitle.get_text(), "Missing · NES")
        for width, height in ((2, 3), (1, 1), (2, 1)):
            pixels = self.GLib.Bytes.new(bytes(width * height * 3))
            texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8, pixels, width * 3)
            grid.set_cover(rows, 0, texture, Event())
            settled = Event()
            grid.after_layout(settled.set)
            self.wait_for(settled.is_set, "cover allocation")
            self.assertFalse(tile.fallback.get_visible())
            self.assertGreater(tile.picture.get_height(), 0)
            self.assertAlmostEqual(tile.picture.get_width(), tile.picture.get_height() * width / height, delta=1)
            ok, bounds = tile.picture.compute_bounds(tile.slot)
            self.assertTrue(ok)
            self.assertAlmostEqual(bounds.get_x() * 2 + bounds.get_width(), tile.slot.get_width(), delta=1)
            self.assertAlmostEqual(bounds.get_y() * 2 + bounds.get_height(), tile.slot.get_height(), delta=1)
            current_upper, current_top = geometry()
            self.assertEqual(current_upper, upper)
            self.assertAlmostEqual(current_top, top, delta=2)

    def test_artwork_updates_bound_tile_without_replacing_model_or_selection(self):
        grid = self.grid
        old_rows = [{"id": 1, "title": "Old"}]
        rows = [{"id": 2, "title": "New"}, {"id": 3, "title": "Selected"}]
        grid.set_rows(old_rows)
        grid.set_rows(rows)
        grid.select_and_scroll(1)
        self.wait_for(lambda: 0 in grid.bound_tiles, "replacement tile binding")
        tile = grid.bound_tiles[0]
        self.assertEqual(tile.title.get_text(), "New")
        model = grid.selection.get_model()

        cancelled = Event()
        cancelled.set()
        grid.set_cover(rows, 0, self.cover, cancelled)
        grid.set_cover(old_rows, 0, self.cover, Event())
        self.assertIsNone(tile.picture.get_paintable())
        self.assertNotIn("cover", rows[0])
        self.assertNotIn("cover", old_rows[0])

        from rommfolio.romm.artwork import _sync_image
        from rommfolio.romm.client import RommClient

        self.assertTrue(tile.fallback.get_visible())
        self.assertEqual(tile.title.get_opacity(), 1)
        cache = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", XDG_CACHE_HOME=cache))
        client = self.client = RommClient("https://example.org", "token")
        client.read_artwork = Mock(return_value=(Path(self.cover).read_bytes(), None, None))
        rows[0]["path"] = "/assets/small.png?ts=1"
        grid.update_artwork()
        file = cover_path(artwork_root(), 2)
        _sync_image(client, file, ("/assets/small.png?ts=2",), False, None)
        self.wait_for(lambda: tile.picture.get_paintable() is not None, "artwork worker delivery")
        self.assertIs(grid.selection.get_model(), model)
        self.assertEqual(grid.selection.get_selected(), 1)
        self.assertIs(rows[0]["cover"], tile.picture.get_paintable())
        client.read_artwork.assert_called_once()
        self.assertFalse(tile.fallback.get_visible())
        self.assertEqual(tile.title.get_opacity(), 1)

    def test_on_demand_only_fetches_visible_grid_and_list_covers(self):
        from rommfolio.romm.client import RommClient

        cache = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", XDG_CACHE_HOME=cache))
        client = self.client = RommClient("https://example.org", "token")
        client.read_artwork = Mock(return_value=(Path(self.cover).read_bytes(), None, None))
        grid = self.grid
        grid.set_cover_downloads(True)

        for layout in ("grid", "list"):
            rows = [dict(id=i + (200 if layout == "list" else 0), title=f"Game {i}", path=f"/assets/{layout}/{i}") for i in range(200)]
            grid.set_rows(rows, game_list=layout == "list")

            def visible():
                return {index for index, top, bottom in grid.tile_bounds(mapped_only=True)
                        if bottom > 0 and top < grid.scroll.get_height()}

            def loaded(rows=rows):
                indices = visible()
                return indices and not grid.artwork_update_pending and all(rows[i].get("cover") for i in indices)

            self.wait_for(loaded, f"initial {layout} viewport")
            paths = {rows[i]["path"] for i in visible()}
            assert len(paths) < len(rows)
            self.assertCountEqual([c.args[0] for c in client.read_artwork.call_args_list], paths)
            client.read_artwork.reset_mock()
            grid.select_and_scroll(90)
            grid.select_and_scroll(160)
            self.wait_for(lambda: 160 in visible() and loaded(), f"scrolled {layout} viewport")
            assert not cover_path(artwork_root(), rows[90]["id"]).exists()
            for i in visible():
                assert cover_path(artwork_root(), rows[i]["id"]).exists()
            client.read_artwork.reset_mock()
            grid.set_rows([dict(id=rows[0]["id"], title="Game 0", path=rows[0]["path"])], game_list=layout == "list")
            self.wait_for(lambda: grid.rows[0].get("cover"), "filtered cached game")
            assert cover_path(artwork_root(), rows[0]["id"]).exists()
            client.read_artwork.assert_not_called()
