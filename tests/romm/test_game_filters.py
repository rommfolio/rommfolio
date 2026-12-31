import unittest

from rommfolio.romm.filters import length_filter_params


class GameFilterTests(unittest.TestCase):
    def test_optional_lengths_are_sent_as_seconds(self):
        self.assertEqual(length_filter_params("", " "), {})
        self.assertEqual(length_filter_params("", " 5 "), {"hltb_main_story_max": 18000})
        self.assertEqual(length_filter_params("0", ""), {"hltb_main_story_min": 0})
        for bounds in (("4", "2"), ("-2", ""), ("1.5", ""), ("", "9" * 16)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                length_filter_params(*bounds)
