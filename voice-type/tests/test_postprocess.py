#!/usr/bin/env python3
"""Filler-only sentences ("Mm-hmm.", "Um.") are dropped; real words never are.

Run:  .venv/bin/python tests/test_postprocess.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type.postprocess import drop_filler_sentences, postprocess  # noqa: E402


class DropFillerSentencesTest(unittest.TestCase):
    def check(self, before, after):
        self.assertEqual(drop_filler_sentences(before), after, before)

    def test_trailing_filler(self):
        for f in ("Mm-hmm.", "mm-hmm?", "Hm-hmm?", "Mm hmm.", "Mm.", "mm", "Hmm.", "Umm?", "um",
                  "Uh.", "uh", "Uh-huh.", "Erm...", "Mhm."):
            self.check(f"Close the ticket. {f}", "Close the ticket.")

    def test_filler_between_and_before_sentences(self):
        self.check("I think so. Um. We should ship.", "I think so. We should ship.")
        self.check("Um. We should ship.", "We should ship.")
        self.check("Ship it? Mm. Mm-hmm.", "Ship it?")

    def test_only_filler_becomes_empty(self):
        self.check("Mm-hmm.", "")
        self.check("um", "")

    def test_real_one_word_sentences_stay(self):
        for w in ("Yeah.", "Yes.", "No.", "Okay.", "Raspberry.", "encryption", "Fuck.", "Right?",
                  "Uh-uh.", "Mm-mm.", "MM.", "UM."):
            self.check(f"Is it done? {w}", f"Is it done? {w}")

    def test_filler_inside_a_sentence_is_left_alone(self):
        for t in ("So um we should go.", "Um, we should go.", "It is five mm.", ""):
            self.check(t, t)

    def test_line_breaks_survive(self):
        self.check("One.\n\nTwo. Um.\nThree.", "One.\n\nTwo.\nThree.")

    def test_applies_without_a_cleanup_model(self):
        self.assertEqual(postprocess("Ship it. Mm-hmm.", None, []), ("Ship it.", False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
