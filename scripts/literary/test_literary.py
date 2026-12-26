import unittest
from unittest.mock import patch

import numpy as np

from diacritize import decode, render, tokenize
from train import fit


class LiteraryTests(unittest.TestCase):
    def test_typed_marks_and_spacing(self):
        with patch("diacritize.predict", side_effect=lambda model, text: np.ones((len(text), 15))):
            self.assertEqual(render(None, {}, "عَليّ،  123\nمُحَمَّد"), "عَليّ،  123\nمُحَمَّد")

    def test_vocab_index(self):
        self.assertEqual(next(tokenize("عَلِيٌّ"))[1], "علي")

    def test_uncertain_only(self):
        scores = np.zeros((5, 15))
        scores[:, 1] = 0.7
        scores[:, 3] = 0.3
        words = ["و", "ب", "ت"]
        lex = {"و ب ت": [3]}
        self.assertEqual(list(decode(words, scores, lex))[1], ("ُ",))
        scores[2, 1] = 0.9
        self.assertEqual(list(decode(words, scores, lex))[1], ("َ",))

    def test_no_unmarked_labels(self):
        self.assertEqual(fit([("test", "قال زيد كلاما")]), {})

    def test_packaged_model(self):
        from phrase_model import PhraseModel
        model = PhraseModel()
        self.assertEqual(len(model.entries), 209102)
        self.assertEqual(model.get("الحمد لله الذي"), bytes([5, 9, 5]))
        self.assertIsNone(model.get("absent"))
