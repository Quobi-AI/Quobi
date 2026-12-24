#!/usr/bin/env python3
"""The recording bar: text and level meter must never overlap, at any DPI.

Paints on a hidden canvas, so nothing appears on screen. Skipped without a
display.

Run:  .venv/bin/python tests/test_overlay.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type.indicator import State  # noqa: E402
from voice_type.overlay import FloatingOverlay  # noqa: E402

try:
    import tkinter as tk
    _root = tk.Tk()
    _root.withdraw()
except Exception as e:  # noqa: BLE001
    raise SystemExit(print(f"skipped: no display ({e})") or 0)


class OverlayLayoutTest(unittest.TestCase):
    def paint(self, scale, state, detail, level=1.0):
        o = FloatingOverlay()
        o._scale = scale
        o._state, o._detail, o._mic_level = state, detail, level
        c = tk.Canvas(_root)
        width = o._paint(c)
        return c, width, round(o._H * scale)

    def test_meter_never_covers_the_timer(self):
        for scale in (1.0, 1.25, 1.5, 2.0):
            for t in ("0.0s", "15.0s", "237.9s", "1234.5s"):
                c, width, _ = self.paint(scale, State.RECORDING, t)
                label, meter = c.bbox("label"), c.bbox("meter")
                self.assertLess(label[2], meter[0], f"{t} at {scale}x")
                self.assertLessEqual(meter[2], width)

    def test_everything_fits_in_the_window(self):
        for scale in (1.0, 1.5, 2.0):
            for d in ("no speech", "can't open the mic", "couldn't transcribe"):
                c, width, height = self.paint(scale, State.ERROR, d)
                x0, y0, x1, y1 = c.bbox("all")
                self.assertGreaterEqual(min(x0, y0), 0)
                self.assertLessEqual(x1, width, d)
                self.assertLessEqual(y1, height, d)

    def test_width_holds_still_while_the_timer_counts(self):
        widths = {self.paint(1.5, State.RECORDING, t)[1] for t in ("0.0s", "9.9s", "88.8s", "120.4s")}
        self.assertEqual(len(widths), 1)

    def test_failures_say_failed(self):
        c, _, _ = self.paint(1.0, State.ERROR, "no speech")
        self.assertTrue(c.itemcget("label", "text").startswith("failed"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
