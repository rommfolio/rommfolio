import unittest
from threading import Event
from unittest.mock import Mock, patch

from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.romm.client import DEFAULT_BATCH_SIZE

from ._fixtures import GtkWindowFixture


class GtkPagingTests(GtkWindowFixture, unittest.TestCase):
    def test_destination_switch_hides_reused_cells_until_the_current_query_succeeds(self):
        window = self.window
        screen, grid = window.games_view, window.library_grid
        self.seed_games([dict(id=i, name=f"Game {i}", platform_id=i) for i in (1, 2)])
        window.platforms = [{"id": i, "title": str(i), "count": 1} for i in (1, 2)]
        window.hidden_platforms = set()
        screen.sort_controls.layout.set_value(True)
        screen.open_platform(0)
        self.wait_for(lambda: grid.rows and grid.scroll.get_mapped(), "first platform")
        cell = grid.table.names[0]
        stale, current = Event(), Event()
        self.addCleanup(stale.set)
        self.addCleanup(current.set)
        reads = self.delay_pages(stale, current)
        screen.open_platform(None)
        self.wait_for(lambda: reads.call_count == 1, "delayed All Games")
        screen.open_platform(1)
        self.wait_for(lambda: reads.call_count == 2, "second platform")
        assert not grid.scroll.get_mapped() and not grid.rows
        current.set()
        self.wait_for(lambda: grid.scroll.get_mapped() and not window.tasks.replacing, "new games")
        assert grid.table.names[0] is cell
        assert cell.title.get_text() == "Game 2"
        deliveries = []
        with patch.object(window.tasks, "_dispatch", deliveries.append):
            stale.set()
            self.wait_for(lambda: deliveries, "late All Games response")
        for deliver in deliveries:
            deliver()
        assert [row["id"] for row in grid.rows] == [2]
        screen.open_platform(None, installed_scope=True)
        self.wait_for(grid.empty.get_mapped, "empty Installed destination")
        assert not grid.selection.get_n_items()
        screen.open_platform(1)
        self.wait_for(lambda: grid.rows, "return from empty destination")
        reads.side_effect = ValueError("read failed")
        screen.open_platform(0)
        self.wait_for(lambda: not window.tasks.replacing, "failed platform")
        assert grid.heading.get_text() == "read failed"
        assert not grid.rows and not grid.selection.get_n_items()
        window.open_row(0)
        assert window.view == self.View.GAMES

    def test_filtered_page_survives_details_and_downloads(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        screen, grid, nav = window.games_view, window.library_grid, window.navigation
        self.seed_games([dict(id=i, name=f"Game {i:03}", metadatum={"genres": ["Sport"]})
                         for i in range(150)])
        grid.prefetch = Mock(return_value=False)
        screen.reset()
        screen.search_entry.set_text("Game")
        screen.load(filters={"genres": "Sport"}, offset=40, limit=60)
        adjustment = grid.scroll.get_vadjustment()
        self.wait_for(lambda: len(grid.rows) == 150 and adjustment.get_upper() > 1200, "filtered page")
        screen.filters.button.set_active(True)
        self.wait_for(lambda: screen.filters.widget.get_width() > 0, "open filters before details")
        batch = grid.batch_info
        assert batch.total == 150
        position = 40 + grid.columns * 2
        ident = grid.rows[position]["id"]
        grid.selection.set_selected(position)
        adjustment.set_value(350)
        window.detail_view.inspect = Mock(return_value=GameDetail(
            {"id": ident, "fs_name": "Game.rom"}, "/roms", InstallationResult(InstallationStatus.READY, "Ready")))
        window.open_row(position)
        self.wait_for(lambda: window.view == self.View.DETAIL, "details")
        nav.back()
        for destination in ("details", "downloads"):
            if destination == "downloads":
                nav.open_destination(self.View.DOWNLOADS)
                self.wait_for_history()
                nav.open_destination(self.View.GAMES)
            self.wait_for(lambda: window.view == self.View.GAMES and screen.pending_scroll is None,
                          f"restored from {destination}")
            assert screen.filters_open() == (destination == "details")
            assert grid.batch_info == batch
            assert grid.rows[grid.selection.get_selected()]["id"] == ident
            assert screen.listing.applied_filters == {"genres": "Sport"}
            assert screen.search_text == "Game"
            self.assertAlmostEqual(adjustment.get_value(), 350, delta=2)

    def test_browsing_past_the_last_loaded_detail_reads_the_next_batch(self):
        from rommfolio.ui.detail import GameDetail

        window = self.window
        screen = window.games_view
        grid = window.library_grid
        total = DEFAULT_BATCH_SIZE + 2
        games = [{"id": i, "name": f"Game {i:03d}"} for i in range(total)]

        self.seed_games(games)
        grid.prefetch = Mock(return_value=False)
        detail = window.detail_view
        detail.inspect = Mock(side_effect=lambda ident, selection: GameDetail(
            {"id": ident, "fs_name": f"Game {ident}.rom"}, "/roms",
            InstallationResult(InstallationStatus.READY, "Ready")))
        screen.reset()
        screen.load()
        self.wait_for(lambda: window.view == self.View.GAMES, "first batch")
        self.assertEqual(len(grid.rows), total)

        window.open_row(DEFAULT_BATCH_SIZE - 1)
        self.wait_for(lambda: window.view == self.View.DETAIL, "last loaded game")
        window.input.move("right")
        window.input.move("right")
        self.wait_for(lambda: window.view == self.View.DETAIL and detail.current.game["id"] == DEFAULT_BATCH_SIZE,
                      "first game from the next batch")

        window.navigation.back()
        self.assertEqual(grid.selection.get_selected(), DEFAULT_BATCH_SIZE)
        self.wait_for(lambda: window.get_focus() and window.get_focus().is_ancestor(grid.scroll), "game grid focus")
        self.assertEqual([row["id"] for row in grid.rows], list(range(total)))
        self.assertEqual(grid.batch_info.total, total)

    def test_delayed_seek_preserves_range_cells_and_focus_and_skips_intervening_batches(self):
        from rommfolio.romm.browsing import GameBrowser

        window = self.window
        screen, grid = window.games_view, window.library_grid
        total = 4801
        self.seed_games([dict(id=i, name=f"Game {i:05} " + "Long title " * 8, regions=["US"])
                         for i in range(total)])
        window.hidden_platforms = set()
        adjustment = grid.scroll.get_vadjustment()
        original = GameBrowser.read_at

        def check_layout(list_view):
            screen.sort_controls.layout.set_value(list_view)
            window.navigation.open_games(1)
            self.wait_for(lambda: len(grid.rows) == total and (grid.table is not None) == list_view
                          and "id" in grid.rows[48] and not window.tasks.loading_more, "adjacent page")
            model = grid.selection.get_model()
            assert model.get_n_items() == total
            assert grid.selection.get_selected_item() == model.get_item(grid.selection.get_selected())
            assert len(model.items) < total // 2
            settled = []
            grid.after_layout(lambda: grid.after_layout(lambda: settled.append(True)))
            self.wait_for(lambda: settled, "initial allocation")
            upper = adjustment.get_upper()
            pending, reads = Event(), []
            self.addCleanup(pending.set)

            def delayed(browser, offset):
                reads.append(offset)
                assert pending.wait(5)
                return original(browser, offset)

            def top():
                return next((y for i, y, _ in grid.tile_bounds(mapped_only=True) if i == target), None)

            with patch.object(GameBrowser, "read_at", delayed):
                _, bar = grid.scroll.get_vscrollbar().compute_bounds(window)
                x = bar.get_x() + bar.get_width() / 2
                self.move_pointer(x, bar.get_y() + 10)
                self.send_input("press")
                try:
                    self.move_pointer(x, bar.get_y() + bar.get_height() / 2)
                    self.wait_for(lambda: reads and adjustment.get_value() > upper * .4, "drag to middle")
                finally:
                    self.send_input("release")
                assert total * .4 < reads[0] < total * .65
                assert "id" not in grid.rows[reads[0]]
                window.open_row(reads[0])
                assert window.view == self.View.GAMES
                grid.grab_focus()
                grid.select_and_scroll(3600)
                target = total - 1
                grid.select_and_scroll(target)
                self.wait_for(lambda: top() is not None and adjustment.get_value() > upper * .98,
                              "last placeholder")
                self.send_input("Up")
                previous = target - (1 if list_view else grid.columns)
                self.wait_for(lambda: grid.selection.get_selected() == previous, "Up over placeholders")
                event = Mock()
                event.get_button.return_value = True, 545  # D-pad down
                window.input.controller.button(None, event, True)
                window.input.controller.button(None, event, False)
                assert grid.selection.get_selected() == target
                before = top()
                if list_view:
                    for position, item in grid.table.text_cells["regions"].items():
                        label = item.get_child()
                        if label is not None and "id" not in grid.rows[position]:
                            assert label.get_text() == ""
                            assert label.get_tooltip_text() is None
                pending.set()
                self.wait_for(lambda: grid.rows[target].get("id") == target and not window.tasks.loading_more,
                              "final partial batch")
                settled.clear()
                grid.after_layout(lambda: grid.after_layout(lambda: settled.append(True)))
                self.wait_for(lambda: settled, "filled allocation")
                cells = grid.table.names if list_view else grid.bound_tiles
                assert cells[target].title.get_text().startswith("Game 04800")
                if list_view:
                    region = grid.table.text_cells["regions"][target].get_child()
                    assert region.get_text() == region.get_tooltip_text() == "US"
                assert grid.selection.get_selected() == target
                assert window.get_focus().is_ancestor(grid.scroll)
                assert grid.selection.get_model() is model
                assert adjustment.get_upper() == upper
                assert abs(top() - before) <= 2
                assert all(offset >= total - 3 * DEFAULT_BATCH_SIZE for offset in reads[1:])
                assert len(grid.rows.loaded) <= 4 * DEFAULT_BATCH_SIZE
                assert "id" not in grid.rows[0]
                self.hover(grid.scroll)
                end = adjustment.get_value()
                self.send_input("scroll-up")
                self.wait_for(lambda: adjustment.get_value() < end, "wheel up")
                self.send_input("scroll")
                self.wait_for(lambda: adjustment.get_value() >= end - 1, "wheel down")

        for list_view in (False, True):
            check_layout(list_view)
