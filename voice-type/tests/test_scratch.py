#!/usr/bin/env python3
""""Scratch that" erases the last paste only when it is clearly the command.

Run:  .venv/bin/python tests/test_scratch.py
"""
from __future__ import annotations

import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import pipeline as P  # noqa: E402
from voice_type.config import Config  # noqa: E402
from voice_type.indicator import NullIndicator  # noqa: E402


class _Output:
    def __init__(self):
        self.log = []

    def paste_text(self, text, *_a, **_k):
        self.log.append(text)

    def erase(self, n):
        self.log.append(-n)


class ScratchTest(unittest.TestCase):
    def setUp(self):
        cfg = Config()
        cfg.output.release_delay_sec = 0.0
        self.out = _Output()
        self.pipe = P.Pipeline(cfg, None, None, self.out, NullIndicator(), mock.Mock())
        self.addCleanup(self.pipe.shutdown)
        patcher = mock.patch.object(P, "clear_mic_issue")
        patcher.start()
        self.addCleanup(patcher.stop)

    def say(self, text):
        f = Future()
        f.set_result(text)
        self.pipe._futures[0] = f
        self.pipe._finalize(3.0)

    def test_erases_the_last_paste(self):
        for command in ("Scratch that.", "scratch that", "Scratch that!"):
            self.out.log.clear()
            self.say("Hello.")
            self.say(command)
            self.assertEqual(self.out.log, ["Hello.", -6], command)

    def test_ordinary_sentences_are_typed(self):
        self.say("Hello.")
        for text in ("Never mind the cost, ship it.", "Never mind.", "Forget that idea.",
                     "Ignore that error for now.", "Delete that.", "Undo that.",
                     "Scratch that itch."):
            self.say(text)
            self.assertEqual(self.out.log[-1], text)

    def test_an_old_paste_is_never_erased(self):
        self.say("Hello.")
        self.pipe._last_paste_at -= P.SCRATCH_WINDOW_SEC + 1
        self.say("Scratch that.")
        self.assertEqual(self.out.log, ["Hello.", "Scratch that."])

    def test_only_erases_once(self):
        self.say("Hello.")
        self.say("Scratch that.")
        self.say("Scratch that.")
        self.assertEqual([x for x in self.out.log if isinstance(x, int)], [-6])


if __name__ == "__main__":
    unittest.main(verbosity=2)
