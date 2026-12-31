"""Test indexing and cache behavior without importing GTK."""
import unittest
from unittest.mock import Mock

from rommfolio.romm.letters import LetterIndex


class LetterIndexTests(unittest.TestCase):
    def test_ranges_normalize_initials_and_keep_disjoint_spans(self):
        index = LetterIndex().with_offsets(20, {
            "negative": -1, "À": 2, "A": 5, "9": 8, "★": 10, "２": 12, "Z": 16, "~": 20,
        })

        self.assertEqual(index.letters, ("#", "A", "Z", "*"))
        self.assertEqual(index.ranges, {
            "#": ((8, 2), (12, 4)),
            "A": ((2, 3), (5, 3)),
            "Z": ((16, 4),),
            "*": ((0, 2), (10, 2)),
        })
        self.assertEqual(index.start("#"), 8)
        self.assertIsNone(index.start("B"))
        for offset, letter in ((0, "*"), (2, "A"), (8, "#"), (10, "*"), (12, "#"), (19, "Z")):
            with self.subTest(offset=offset):
                self.assertEqual(index.letter_at(offset), letter)

    def test_cached_index_is_scoped_to_the_revision_and_effective_query(self):
        client = Mock(catalogue_revision="server")
        filters = {"genres": "Action", "search_term": "Game"}
        index = LetterIndex().for_query(client, 7, False, filters).with_offsets(1, {"A": 0})
        self.assertIs(index.for_query(client, 7, False, dict(reversed(filters.items()))), index)

        variations = (
            (Mock(catalogue_revision="other"), 7, False, filters),
            (client, 8, False, filters),
            (client, 7, True, filters),
            (client, 7, False, {**filters, "search_term": "Zelda"}),
            (client, 7, False, {**filters, "genres": "Adventure"}),
        )
        for args in variations:
            with self.subTest(args=args):
                uncached = index.for_query(*args)
                self.assertIsNone(uncached.total)
                self.assertFalse(uncached.ranges)
        self.assertEqual(index.ranges, {"A": ((0, 1),)})
