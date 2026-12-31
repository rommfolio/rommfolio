import unittest

from rommfolio.romm.platform_order import order_platforms


class PlatformOrderTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"title": "SNES", "family_name": "Nintendo", "family_slug": "nintendo",
             "category": "console", "generation": 4},
            {"title": "3DO", "category": "console", "generation": 5},
            {"title": "Game Boy", "family_name": "Nintendo", "family_slug": "nintendo",
             "category": "portable_console", "generation": 4},
            {"title": "Xbox Series", "family_name": "Xbox", "category": "console", "generation": 9},
            {"title": "Future", "generation": 10},
            {"title": "!Unknown"},
        ]

    def order(self, mode, descending=False):
        return [(row["title"], row.get("section")) for row in order_platforms(self.rows, mode, descending)]

    def test_flat_order(self):
        flat = self.order("flat")
        self.assertEqual(flat[0], ("!Unknown", None))
        self.assertEqual(self.order("flat", True), flat[::-1])

    def test_family_and_category_use_metadata_and_keep_other_last(self):
        family = self.order("family")
        self.assertEqual(family[:2], [("Game Boy", "Nintendo"), ("SNES", "Nintendo")])
        self.assertEqual(self.order("family", True)[:3],
                         [("Xbox Series", "Xbox"), ("SNES", "Nintendo"), ("Game Boy", "Nintendo")])
        self.assertEqual(self.order("family", True)[-1][1], "Other")
        self.assertIn(("Game Boy", "Portable Console"), self.order("category"))
        self.assertEqual(self.order("category", True)[0], ("Game Boy", "Portable Console"))

    def test_generations_sort_numerically_and_keep_unknown_last(self):
        self.assertEqual([section for _, section in self.order("generation", True)],
                         ["Generation 10", "Generation 9", "Generation 5", "Generation 4",
                          "Generation 4", "Unknown Generation"])
