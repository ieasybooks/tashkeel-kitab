import unittest
from collections import Counter

from build_font import select_vocalization


class VocalizationTests(unittest.TestCase):
    def setUp(self):
        self.active = ("َ", "َ", "َ")
        self.passive = ("ُ", "ِ", "َ")
        self.counts = Counter({self.active: 2, self.passive: 2})

    def test_default_uses_first_observed(self):
        self.assertEqual(select_vocalization("كتب", self.counts), self.active)

    def test_closest_observed_form_wins(self):
        prediction = ("ُ", "ِ", "")
        self.assertEqual(select_vocalization("كتب", self.counts, lambda _: prediction), self.passive)

    def test_equal_agreement_preserves_order(self):
        self.assertEqual(select_vocalization("كتب", self.counts, lambda _: ("", "", "")), self.active)

    def test_unique_winner_skips_prediction(self):
        self.counts[self.active] += 1
        self.assertEqual(select_vocalization("كتب", self.counts, self.fail), self.active)
