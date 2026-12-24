#!/usr/bin/env python3
"""Long recordings are cut at pauses, never mid-word, and never leave a sliver.

Run:  .venv/bin/python tests/test_chunking.py
"""
from __future__ import annotations

import io
import sys
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type.audio import Recorder  # noqa: E402
from voice_type.chunking import quiet_cut  # noqa: E402
from voice_type.engine import split_wav  # noqa: E402

RATE = 16000


def speech(seconds: float, pauses=(), rate: int = RATE) -> np.ndarray:
    """Loud noise with half-second quiet pauses centered at the given times."""
    x = np.random.default_rng(1).integers(-8000, 8000, int(seconds * rate)).astype(np.int16)
    for p in pauses:
        x[int((p - 0.25) * rate):int((p + 0.25) * rate)] //= 200
    return x


def to_wav(x: np.ndarray, channels: int = 1, rate: int = RATE) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())
    return b.getvalue()


def samples(wav: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


class QuietCutTest(unittest.TestCase):
    def test_short_audio_is_not_cut(self):
        self.assertIsNone(quiet_cut(speech(13.9, [8]), RATE, 6.0))

    def test_cuts_inside_the_pause(self):
        for pause in (6.5, 8.3, 11.5):
            cut = quiet_cut(speech(14.1, [pause]), RATE, 6.0) / RATE
            self.assertAlmostEqual(cut, pause, delta=0.25)

    def test_without_a_pause_it_still_cuts_in_range(self):
        cut = quiet_cut(speech(14.1), RATE, 6.0) / RATE
        self.assertTrue(6.0 <= cut <= 12.0, cut)


class SplitWavTest(unittest.TestCase):
    def test_nothing_is_lost_and_no_sliver_is_left(self):
        for secs in (6.1, 14.05, 20.2, 47.3):
            x = speech(secs, [8, 17, 26, 35])
            chunks, dur = split_wav(to_wav(x), 6.0)
            self.assertTrue(np.array_equal(np.concatenate([samples(c) for c in chunks]), x))
            self.assertAlmostEqual(dur, secs, places=2)
            self.assertGreaterEqual(min(len(samples(c)) for c in chunks), 2 * RATE)

    def test_48k_stereo_is_cut_at_the_pause_too(self):
        x = np.repeat(speech(15.0, [9.0], 48000), 2)
        chunks, _ = split_wav(to_wav(x, 2, 48000), 6.0)
        self.assertEqual(len(chunks), 2)
        self.assertAlmostEqual(len(samples(chunks[0])) / 96000, 9.0, delta=0.25)
        self.assertTrue(np.array_equal(np.concatenate([samples(c) for c in chunks]), x))


class RecorderTest(unittest.TestCase):
    def record(self, x: np.ndarray) -> list[np.ndarray]:
        got: dict[int, bytes] = {}
        rec = Recorder(RATE, 1, 6.0, got.__setitem__)
        rec._recording = True
        for i in range(0, len(x), 512):
            rec._callback(x[i:i + 512].reshape(-1, 1), 0, None, None)
        rec.stop()
        self.assertEqual(sorted(got), list(range(len(got))))
        return [samples(got[k]) for k in sorted(got)]

    def test_live_recording_cuts_at_pauses_and_keeps_every_sample(self):
        x = speech(30.0, [8.3, 17.0])
        parts = self.record(x)
        self.assertTrue(np.array_equal(np.concatenate(parts), x))
        self.assertAlmostEqual(len(parts[0]) / RATE, 8.3, delta=0.25)
        self.assertAlmostEqual((len(parts[0]) + len(parts[1])) / RATE, 17.0, delta=0.25)
        self.assertGreaterEqual(len(parts[-1]), 2 * RATE)

    def test_just_past_six_seconds_is_one_piece(self):
        self.assertEqual(len(self.record(speech(6.2))), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
