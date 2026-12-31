"""Exercise the same SQLite queries for offline and connected game views."""
import unittest
from dataclasses import replace
from unittest.mock import Mock

from _catalogue_fixtures import seed_catalogue

from rommfolio.library.inventory import InstalledGame
from rommfolio.romm.browsing import (
    GROUPED_TITLE,
    GameBrowser,
    GameQuery,
    GameRefresh,
    filter_choices,
)
from rommfolio.romm.client import DEFAULT_BATCH_SIZE


def ids(batch):
    return [row["id"] for row in batch.items]


class GameBrowserTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(server="offline")
        self.browser = GameBrowser(self.client)
        seed_catalogue(self.client, [
            dict(id=1, name="Straße Racer", fs_name="U_S.zip", alternative_names=["Éclair"],
                 metadatum=dict(genres=["Sport"], average_rating=90, player_count="2"),
                 regions=["US", "EU"], languages=["fr"], hltb_metadata=dict(main_story=3600),
                 rom_user=dict(status="finished", now_playing=True)),
            dict(id=2, name="Other", fs_name="100%.rom", alternative_names=["Racer"],
                 metadatum=dict(genres=["Sport"], average_rating=95),
                 rom_user=dict(backlogged=True)),
            dict(id=3, name="Racer", platform_id=2, metadatum=dict(genres=["Arcade"])),
        ])

    def tearDown(self):
        self.assertEqual(self.client.mock_calls, [])

    def test_refresh_distinguishes_catalogue_filter_and_inventory_membership(self):
        all_games = GameQuery(None)
        filtered = GameQuery(None, filters={"installed_only": "yes"}, installed_ids=frozenset({1}))
        local = InstalledGame(1, "Local", 1, None, 10, "a.zip")
        installed = GameQuery(None, installations=(local,))
        action = self.browser.refresh_action
        self.assertIs(action(all_games), GameRefresh.REPLACE)
        self.browser.load(all_games)
        self.assertIs(action(all_games), GameRefresh.BADGES)
        self.assertIs(action(filtered), GameRefresh.REPLACE)
        self.browser.load(filtered)
        self.assertIs(action(installed), GameRefresh.REPLACE)
        self.assertIs(action(replace(filtered, installed_ids=frozenset())), GameRefresh.INVENTORY)
        self.browser.load(installed)
        self.assertIs(action(installed), GameRefresh.BADGES)
        self.assertIs(action(replace(installed, search="local")), GameRefresh.REPLACE)
        seed_catalogue(self.client, [])
        self.assertIs(action(installed), GameRefresh.CATALOGUE)
        changed = replace(installed, installations=(local._replace(title="Renamed"),))
        self.assertIs(action(changed), GameRefresh.INVENTORY)

    def test_search_ands_across_fields_ors_groups_and_preserves_filters_and_sort(self):
        query = GameQuery(None, "average_rating", True, " STRASSE u_s ÉCLAIR | 100% racer | ",
                          {"genres": "Sport"})
        first = self.browser.load(query, limit=1)
        self.assertEqual((ids(first), first.total), ([2], 2))
        self.assertEqual(ids(self.browser.read_at(1)), [1])
        for platform, installed, expected in ((1, None, [2, 1]), (2, None, []),
                                              (None, frozenset({1, 3}), [1]), (1, frozenset(), [])):
            with self.subTest(platform=platform, installed=installed):
                self.assertEqual(ids(self.browser.load(replace(
                    query, platform_id=platform, installed_ids=installed))), expected)
        self.assertEqual(ids(self.browser.load(GameQuery(None, search="%"))), [2])
        self.assertEqual(ids(self.browser.load(GameQuery(None, search="racer", filters={"genres": "Sport"}))),
                         [2, 1])

    def test_installed_join_preserves_local_only_rows_across_pages_filters_and_cache_loss(self):
        query = GameQuery(None, installations=(
            InstalledGame(1, "Old title", 1, None, 10, "a.zip"),
            InstalledGame(9, "Äther", 2, "local.png", 30, "one.bin\nDisc Two.bin"),
        ))
        first = self.browser.load(query, limit=1)
        self.assertEqual((ids(first), first.total), ([1], 2))
        self.assertIs(first.items[0]["available"], True)
        local, = self.browser.read_at(1).items
        self.assertIs(local["available"], False)
        self.assertEqual((local["id"], local["name"], local["fs_size_bytes"], local["path_cover_small"]),
                         (9, "Äther", 30, "local.png"))
        self.assertEqual(ids(self.browser.load(replace(query, search="éCLAIR old", filters={"genres": "Sport"}))), [1])
        self.assertEqual(ids(self.browser.load(replace(query, sort=GROUPED_TITLE, letter="A"))), [9])

        self.client.memory_catalogue = b"invalid"
        batch = self.browser.load(replace(query, search="ÄTHER two.BIN"))
        self.assertEqual(ids(batch), [9])
        self.assertIsNone(batch.items[0]["available"])
        self.client.memory_catalogue = None
        batch = self.browser.load(replace(query, sort="fs_size_bytes", descending=True))
        self.assertEqual(ids(batch), [9, 1])
        self.assertTrue(all(row["available"] is None for row in batch.items))

        seed_catalogue(self.client, [dict(id=9, name="Returned", fs_size_bytes=999)])
        missing, returned = self.browser.load(query).items
        self.assertEqual((missing["name"], missing["fs_size_bytes"]), ("Old title", 10))
        self.assertIs(missing["available"], False)
        self.assertIs(returned["available"], True)
        self.assertEqual(returned["fs_size_bytes"], 30)

    def test_installed_order_tracks_inventory_changes_and_disjoint_letter_spans(self):
        games = tuple(InstalledGame(i, title, 1, None, i, f"{i}.zip")
                      for i, title in enumerate(("Äther", "Zoo", "Atlas", "Axe"), 10))
        query = GameQuery(None, installations=games)
        self.assertEqual(ids(self.browser.load(query, limit=1)), [12])
        index = self.browser.letter_index
        self.assertEqual(ids(self.browser.read_at(self.browser.jump_target("Z"))), [11, 10])
        self.assertEqual(ids(self.browser.load(query, limit=2)), [12, 13])
        self.assertIs(self.browser.letter_index, index)
        grouped = replace(query, sort=GROUPED_TITLE, letter="A")
        self.assertEqual(ids(self.browser.load(grouped)), [12, 13, 10])
        self.assertEqual(ids(self.browser.load(grouped, limit=2, anchor=(10, 1))), [13, 10])

        self.assertEqual(ids(self.browser.load(replace(grouped, letter=None), anchor=(11, 0))), [11])

        changed = (games[0]._replace(title="Abc"), *games[1:])
        self.assertEqual(ids(self.browser.load(replace(grouped, installations=changed))), [10, 12, 13])
        self.assertEqual(ids(self.browser.load(replace(query, descending=True))), [10, 11, 13, 12])
        self.assertEqual(ids(self.browser.load(replace(query, search="axe"))), [13])

    def test_descending_group_restores_moved_anchor_then_clamps_after_removal(self):
        games = tuple(InstalledGame(i, title, 1, None, i, f"{i}.zip")
                      for i, title in enumerate(("Á", "À", "Zoo", "Axe", "Atlas", "Apple"), 10))
        query = GameQuery(None, GROUPED_TITLE, descending=True, letter="A", installations=games)
        batch = self.browser.load(query, offset=1, limit=2)
        self.assertEqual((ids(batch), batch.total), ([11, 13], 5))
        self.assertEqual(ids(self.browser.read_at(0)), [10, 11, 13, 14, 15])
        self.assertEqual(ids(self.browser.read_at(batch.offset + len(batch.items))), [14, 15])

        # A catalogue title now sorts the selected local game into the final span.
        seed_catalogue(self.client, [dict(id=11, name="Aaa")])
        moved = self.browser.load(query, offset=0, limit=2, anchor=(11, 1))
        self.assertEqual((ids(moved), moved.offset), ([15, 11], 3))

        remaining = replace(query, installations=games[2:])
        fallback = self.browser.load(remaining, offset=moved.offset, limit=2, anchor=(11, 1))
        self.assertEqual((ids(fallback), fallback.offset), ([14, 15], 1))

    def test_player_count_matches_party_size_not_just_maximum(self):
        counts = ["1-2", "1-3", "2 – 4", "3-4", "2", "1", None, "unknown", "4-1", "12", "0-4", "1-9223372036854775808"]
        seed_catalogue(self.client, [
            dict(id=i, name=f"Game {i}", metadatum={"player_count": count})
            for i, count in enumerate(counts, 1)
        ])
        for players, expected in [(1, {1, 2, 6}), (2, {1, 2, 3, 5}), (3, {2, 3, 4}), (5, set())]:
            query = GameQuery(None, filters={"players": players})
            batch = self.browser.load(query)
            assert set(ids(batch)) == expected
            assert batch.total == len(expected)
        assert self.browser.load(GameQuery(None)).total == len(counts)

    def test_players_use_only_current_metadata_for_installed_and_mixed_results(self):
        games = tuple(InstalledGame(i, f"Local {i}", 1, None, i, f"{i}.zip") for i in (1, 2, 10))
        query = GameQuery(1, filters={"players": 2}, local_games=games)
        assert ids(self.browser.load(query)) == [1]
        installed = replace(query, local_games=(), installations=games, installed_scope=True)
        assert ids(self.browser.load(installed)) == [1]
        assert set(ids(self.browser.load(replace(installed, filters={})))) == {1, 2, 10}

    def test_status_flags_facets_and_inclusive_lengths_exclude_unknown(self):
        filters = dict(players=2, regions="EU", languages="fr", statuses="finished",
                       hltb_main_story_min=3600, hltb_main_story_max=3600)
        self.assertEqual(ids(self.browser.load(GameQuery(None, filters=filters))), [1])
        for field, value, expected in (("statuses", "backlogged", [2]), ("statuses", "now_playing", [1]),
                                       ("hltb_main_story_min", 0, [1]), ("hltb_main_story_max", 3599, [])):
            self.assertEqual(ids(self.browser.load(GameQuery(None, filters={field: value}))), expected)
        self.assertEqual(filter_choices(self.client, 1)["genres"], ["Sport"])
        self.assertEqual(filter_choices(self.client, None)["genres"], ["Arcade", "Sport"])

    def test_sort_columns_and_stable_ties(self):
        seed_catalogue(self.client, [
            dict(id=i, name="Same", name_sort_key=key, fs_size_bytes=i, created_at=f"2026-01-0{i}",
                 metadatum=dict(first_release_date=i, average_rating=i), regions=[key],
                 hltb_metadata=dict(main_story=i)) for i, key in [(1, "Z"), (2, "A"), (3, "A")]])
        for sort in ("name", "regions", "fs_size_bytes", "created_at", "first_release_date",
                     "average_rating", "hltb_main_story"):
            expected = [2, 3, 1] if sort in ("name", "regions") else [1, 2, 3]
            with self.subTest(sort=sort):
                self.assertEqual(ids(self.browser.load(GameQuery(1, sort))), expected)
                self.assertEqual(ids(self.browser.load(GameQuery(1, sort, True))), expected[::-1])

    def test_refresh_tracks_selection_across_page_boundaries_and_disjoint_letter_spans(self):
        seed_catalogue(self.client, [dict(id=i, name=name) for i, name in
                                    enumerate(("A", "B", "À", "Á", "Apple", "Banana"))])
        for sort, expected in (("name", [5, 2]), (GROUPED_TITLE, [4, 2])):
            with self.subTest(sort=sort):
                query = GameQuery(None, sort, letter="A")
                batch = self.browser.load(query, limit=2, anchor=(2, 1))
                self.assertEqual(ids(batch), expected)
                self.assertEqual(ids(self.browser.read_at(batch.offset + len(batch.items))), [3])

    def test_grouped_pages_merge_disjoint_spans_and_reindex_after_inventory_change(self):
        seed_catalogue(self.client, [dict(id=i, name=name) for i, name in
                                    enumerate(("A", "B", "À", "Á", "2", "★"))])
        for platform in (1, None):
            query = GameQuery(platform, GROUPED_TITLE, letter="A", installed_ids=frozenset(range(6)))
            batch = self.browser.load(query, limit=2)
            self.assertEqual((ids(batch), batch.total), ([0, 2], 3))
            self.assertEqual(ids(self.browser.read_at(batch.offset + len(batch.items))), [3])
            self.assertEqual(self.browser.letter_index.letters, ("#", "A", "B", "*"))
            self.assertEqual(ids(self.browser.load_letter("*")), [5])
            batch = self.browser.load(replace(query, installed_ids=frozenset({1})), offset=9)
            self.assertEqual((ids(batch), batch.offset, self.browser.letter), ([1], 0, "B"))
            self.browser.invalidate_local_library()
            self.assertIsNone(self.browser.query)

    def test_letter_targets_and_absolute_pages_do_not_mix_snapshots(self):
        seed_catalogue(self.client, [dict(id=i, name="A" if i < 50 else "Z") for i in range(100)])
        self.browser.load(GameQuery(None))
        self.assertEqual(self.browser.jump_target("A"), 0)
        self.assertIsNone(self.browser.jump_target("B"))
        target = self.browser.jump_target("Z")
        self.assertEqual(target, 50)
        page = self.browser.read_at(target)
        self.assertEqual(page.offset, target)
        self.assertEqual(ids(self.browser.read_at(target - 4))[:4], [46, 47, 48, 49])
        seed_catalogue(self.client, [dict(id=1, name="New")])
        with self.assertRaisesRegex(ValueError, "catalogue changed"):
            self.browser.read_at(target + DEFAULT_BATCH_SIZE)
        self.browser.load(GameQuery(None))
        self.assertEqual(self.browser.letter_index.letters, ("N",))

    def test_no_remote_fallback_for_invalid_snapshot(self):
        self.client.memory_catalogue = b"invalid"
        with self.assertRaisesRegex(ValueError, "catalogue"):
            self.browser.load(GameQuery(None, search="test"))


def test_all_games_pages_local_only_rows_and_prefers_current_metadata():
    from rommfolio.romm.catalogue import hide_platforms

    client = Mock()
    browser = GameBrowser(client)
    games = [dict(id=1, name="Alpha"), dict(id=2, name="Zulu", platform_id=2),
             dict(id=3, name="Uninstalled", platform_id=2), dict(id=4, name="Bravo")]
    seed_catalogue(client, games)
    inventory = Mock()
    inventory.installed_games.return_value = (
        InstalledGame(1, "Old title", 1, None, 4, "one.zip"),
        InstalledGame(2, "Charlie", 2, None, 8, "two.zip"),
        InstalledGame(5, "Delta", 1, None, 2, "five.zip"),
        InstalledGame(6, "Unknown", 3, None, 3, "six.zip"),
    )
    query = GameQuery(None).with_inventory(inventory)
    assert ids(browser.load(query)) == [1, 4, 5, 3, 2]
    hide_platforms(client, {2})
    page = browser.load(query, limit=2)
    assert (page.total, ids(page)) == (4, [1, 4])
    assert ids(browser.read_at(2)) == [2, 5]
    assert ids(browser.load(replace(query, search="two.zip"))) == [2]
    assert not browser.load(replace(query, search="Zulu")).items
    assert ids(browser.load(replace(query, sort=GROUPED_TITLE, letter="C"))) == [2]
    installed = GameQuery(None, filters={"installed_only": "yes"}).with_inventory(inventory)
    assert ids(browser.load(installed)) == [1, 2, 5]
    seed_catalogue(client, games)
    assert ids(browser.load(query)) == [1, 4, 5, 3, 2]


def test_platform_destination_shares_local_rows_and_keeps_fixed_scope_on_reset():
    client = Mock()
    seed_catalogue(client, [dict(id=1, name="Alpha"), dict(id=2, name="Beta"),
                            dict(id=3, name="Other", platform_id=2)])
    inventory = Mock()
    inventory.installed_games.return_value = (
        InstalledGame(1, "Old", 1, None, 10, "one.zip"),
        InstalledGame(3, "Other", 2, None, 10, "three.zip"),
        InstalledGame(4, "Charlie", 1, None, 10, "four.zip"),
    )
    browser = GameBrowser(client)
    platform = GameQuery(1, descending=True)
    assert ids(browser.load(platform.with_inventory(inventory))) == [4, 2, 1]
    filtered = replace(platform, filters={"installed_only": "yes"})
    fixed = replace(platform, installed_scope=True)
    for query in (filtered, fixed):
        assert ids(browser.load(query.with_inventory(inventory), limit=1)) == [4]
        assert ids(browser.read_at(1)) == [1]
        assert not browser.replaces_query(query)
    assert browser.replaces_query(filtered)
    assert ids(browser.load(replace(fixed, search="four").with_inventory(inventory))) == [4]
    assert ids(browser.load(fixed.with_inventory(inventory))) == [4, 1]


def test_filtered_totals_follow_search_scope_and_letter_groups():
    client = Mock(server="offline")
    seed_catalogue(client, [
        dict(id=1, name="A Quest", metadatum={"genres": ["Sport"]}),
        dict(id=2, name="B Quest", metadatum={"genres": ["Sport"]}),
        dict(id=3, name="C Quest"), dict(id=4, name="Other"),
        dict(id=5, name="D Quest", platform_id=2),
    ])
    browser = GameBrowser(client)
    query = GameQuery(1, GROUPED_TITLE, search="Quest", filters={"genres": "Sport"})
    second = browser.load(replace(query, letter="B"))
    assert (second.total, second.group_start, second.matching, second.excluded) == (1, 1, 2, 1)

    games = (InstalledGame(1, "A Quest", 1, None, 10, "a.zip"),
             InstalledGame(9, "Local Quest", 1, None, 20, "b.zip"))
    optional = replace(query, installations=games, filters={"installed_only": "yes"})
    assert browser.load(optional, limit=1).excluded == 2
    locked = replace(query, installations=games, installed_scope=True)
    assert browser.load(locked).excluded == 1
    assert browser.load(replace(locked, search="Other")).excluded == 0


def test_absolute_pages_cross_ties_and_null_boundary_in_both_directions():
    client = Mock()
    games = [dict(id=i, name=f"Title {i % 3}", fs_size_bytes=i % 5 if i < 70 else None)
             for i in range(120)]
    seed_catalogue(client, games)
    local = (InstalledGame(120, "Title 1", 1, None, 2, "extra.zip"),)
    for sort in ("name", "fs_size_bytes", "created_at"):
        for descending in (False, True):
            query = GameQuery(None, sort, descending, local_games=local)
            browser = GameBrowser(client)
            expected = ids(browser.load(query, limit=200))
            assert sorted(expected) == list(range(121))
            if sort == "fs_size_bytes":
                assert expected[71:] == sorted(range(70, 120), reverse=descending)
            elif sort == "created_at":
                assert expected == sorted(range(121), reverse=descending)
            # Walk back from the partial last page, then read across page boundaries.
            for offset in (96, 48, 0, 27, 75, 120):
                page = browser.read_at(offset)
                assert page.offset == offset
                assert ids(page) == expected[offset:offset + DEFAULT_BATCH_SIZE]


def test_absolute_reads_preserve_filtered_order_and_letter_scope():
    client = Mock(server="offline")
    seed_catalogue(client, [dict(id=i, name=f"{'A' if i < 96 else 'Z'} {i:03}", fs_size_bytes=i,
                                 metadatum={"genres": ["Sport" if i < 151 else "Action"]})
                            for i in range(180)])
    for sort in ("name", "fs_size_bytes", GROUPED_TITLE):
        browser = GameBrowser(client)
        query = GameQuery(None, sort, sort == "fs_size_bytes", filters={"genres": "Sport"})
        first = browser.load(query)
        expected = list(range(151))
        if sort == GROUPED_TITLE:
            first = browser.load_letter("Z")
            expected = expected[96:]
        elif sort == "fs_size_bytes":
            expected.reverse()
        else:
            assert browser.jump_target("Z") == 96
            assert ids(browser.read_at(96))[0] == 96
        assert first.total == len(expected)
        last = (first.total - 1) // DEFAULT_BATCH_SIZE * DEFAULT_BATCH_SIZE
        for offset in (last, 0, DEFAULT_BATCH_SIZE):
            page = browser.read_at(offset)
            assert page.offset == offset
            assert ids(page) == expected[offset:offset + DEFAULT_BATCH_SIZE]


def test_platform_order_pages_and_filters_use_current_ids_and_local_only_titles():
    client = Mock()
    browser = GameBrowser(client)
    seed_catalogue(client, [dict(id=1, name="Alpha"), dict(id=2, name="Zulu", platform_id=2),
                            dict(id=3, name="Beta", platform_id=3)],
                   platform_names={1: "Zeta", 2: "alpha", 3: "Gamma"})
    games = (InstalledGame(1, "Old", 3, None, 1, "one.zip"),
             InstalledGame(2, "Zulu", 2, None, 1, "two.zip"),
             InstalledGame(4, "Beta", 2, None, 1, "four.zip"))
    query = GameQuery(None, sort="platform_name", local_games=games)
    assert ids(browser.load(query, limit=2)) == [4, 2]
    assert ids(browser.read_at(2)) == [3, 1]
    assert ids(browser.load(replace(query, descending=True))) == [1, 3, 2, 4]
    assert filter_choices(client, None, query=query)["platform_id"] == {1, 2, 3}

    installed = GameQuery(None, sort="platform_name", installations=games, installed_scope=True)
    assert ids(browser.load(installed)) == [4, 2, 1]
    assert filter_choices(client, None, query=installed)["platform_id"] == {1, 2}
    for scope, excluded in ((query, 2), (installed, 1)):
        batch = browser.load(replace(scope, sort="name", filters={"platform_id": 2}))
        assert (ids(batch), batch.excluded) == ([4, 2], excluded)
        assert browser.letter_index.letters == ("B", "Z")
