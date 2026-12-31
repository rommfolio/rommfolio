import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ._fakes import MockWindowFixture


class GridTests(MockWindowFixture, unittest.TestCase):
    def test_moving_down_stops_at_the_final_tile(self):
        grid = self.grid()
        grid.selection.get_n_items.return_value = 5
        grid.selection.get_selected.return_value = 3
        with patch.object(self.module.Gtk, "ListScrollFlags", SimpleNamespace(FOCUS=1), create=True):
            grid.move("down")
            grid.selection.set_selected.assert_called_once_with(4)
        grid.selection.set_selected.reset_mock()
        grid.selection.get_selected.return_value = 4
        grid.move("down")
        grid.selection.set_selected.assert_not_called()

    def test_grid_reflows_and_sizes_artwork_without_replacing_the_model(self):
        grid = self.grid()
        tile = Mock()
        grid.bound_tiles[0] = tile
        grid.rows = [{"title": "A game"}]
        grid.scroll.get_root.return_value = None
        width = grid.scroll.get_hadjustment.return_value.get_page_size
        height = grid.scroll.get_vadjustment.return_value.get_page_size
        width.return_value, height.return_value = 1920, 900

        grid.reflow()

        self.assertEqual(grid.columns, 7)
        tile.resize.assert_called_once_with(224)
        grid.selection.set_model.assert_not_called()
        grid.selection.set_selected.assert_not_called()

        grid.selection.get_n_items.return_value = 20
        grid.selection.get_selected.return_value = 2
        with patch.object(self.module.Gtk, "ListScrollFlags", SimpleNamespace(FOCUS=1), create=True):
            grid.move("down")
        grid.selection.set_selected.assert_called_once_with(9)

        for step, expected in enumerate((134, 152, 174, 197, 224, 255, 291, 331, 376), start=-4):
            grid.size_step = step
            grid.reflow()
            self.assertEqual(grid.artwork_width, expected)

        height.return_value = 200
        grid.reflow()
        self.assertEqual(grid.columns, 10)
        tile.resize.assert_called_with(135)

        width.return_value = 500
        for step, expected in enumerate((80, 88, 96, 104, 112), start=-4):
            grid.size_step = step
            grid.reflow()
            self.assertEqual(grid.artwork_width, expected)

    def test_viewport_update_requests_only_nearby_allocated_tiles(self):
        grid = self.grid()
        grid.scroll.get_height.return_value = 500
        for position, y in enumerate((-500, -140, 0, 400, 1200)):
            bounds = Mock()
            bounds.get_y.return_value = y
            bounds.get_height.return_value = 134
            tile = Mock()
            tile.compute_bounds.return_value = (True, bounds)
            grid.rows.append({"path": str(y)})
            grid.bound_tiles[position] = SimpleNamespace(widget=tile)
        grid.rows.append({"path": "not bound"})
        grid.update_artwork()
        grid.artwork.load.assert_called_once_with(grid.browse_client.return_value, grid.rows, [2, 3, 1], fetch_covers=False, repair=False)

    def test_viewport_updates_coalesce_until_next_frame(self):
        grid = self.grid()
        for _ in range(100):
            grid.queue_artwork_update()
        grid.scroll.add_tick_callback.assert_called_once_with(grid.artwork_frame_ready)

    def test_viewport_geometry_is_not_read_in_pre_layout_tick(self):
        grid = self.grid()
        grid.update_artwork = Mock()
        with patch.object(self.module.GLib, "idle_add") as idle:
            self.assertFalse(grid.artwork_frame_ready())
            grid.update_artwork.assert_not_called()
            idle.assert_called_once_with(grid.update_artwork,
                                         priority=self.module.GLib.PRIORITY_LOW)
            # The main loop runs this only after the current frame's layout/paint.
            idle.call_args.args[0]()
            grid.update_artwork.assert_called_once()
