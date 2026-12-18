#!/usr/bin/env python3
"""Silent-mic reporting: the daemon names the input it recorded silence from.

When a dictation comes back silent, the daemon records which input device it
listened to in `mic-issue.json`, so the GUI can say "Quobi recorded silence
from <device>" instead of leaving the user guessing. A dictation that hears
speech clears the record.

Run:  .venv/bin/python tests/test_mic_issue.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import audio  # noqa: E402
from voice_type import pipeline as P  # noqa: E402
from voice_type import readiness as R  # noqa: E402
from voice_type.config import Config  # noqa: E402
from voice_type.indicator import NullIndicator  # noqa: E402

CAPTURE_CARD = "alsa_input.usb-Example_Capture_Card-02.analog-stereo"
USB_MIC = "alsa_input.usb-Example_USB_Microphone-00.mono-fallback"
# Shape of `pactl -f json list sources` (only the fields we read).
SOURCES = [
    {"name": USB_MIC, "description": "USB Microphone"},
    {"name": CAPTURE_CARD, "description": "Capture Card Analog Stereo"},
]


class _StateDirTest(unittest.TestCase):
    """Points XDG_STATE_HOME at a temp dir so nothing touches the real one."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = self._tmp.name

    def tearDown(self):
        if self._old_state is None:
            os.environ.pop("XDG_STATE_HOME", None)
        else:
            os.environ["XDG_STATE_HOME"] = self._old_state
        self._tmp.cleanup()


class MicIssueFileTest(_StateDirTest):
    def test_write_records_device_and_amplitude(self):
        R.write_mic_issue(device="Capture Card Analog Stereo", mean_amplitude=5.3)
        data = json.loads(R.mic_issue_path().read_text())
        self.assertEqual(data["device"], "Capture Card Analog Stereo")
        self.assertAlmostEqual(data["mean_amplitude"], 5.3)
        self.assertIsInstance(data["ts"], int)

    def test_unknown_device_is_recorded_as_null(self):
        R.write_mic_issue(device=None, mean_amplitude=0.0)
        self.assertIsNone(json.loads(R.mic_issue_path().read_text())["device"])

    def test_clear_removes_the_record(self):
        R.write_mic_issue(device="x", mean_amplitude=1.0)
        R.clear_mic_issue()
        self.assertFalse(R.mic_issue_path().exists())

    def test_clear_without_a_record_is_harmless(self):
        R.clear_mic_issue()
        self.assertFalse(R.mic_issue_path().exists())


class DescribeSourceTest(unittest.TestCase):
    def test_uses_the_sound_servers_description(self):
        self.assertEqual(
            audio.describe_source(CAPTURE_CARD, SOURCES), "Capture Card Analog Stereo"
        )

    def test_falls_back_to_the_node_name_when_not_listed(self):
        self.assertEqual(audio.describe_source("some.node", SOURCES), "some.node")

    def test_falls_back_to_the_node_name_when_description_is_blank(self):
        sources = [{"name": CAPTURE_CARD, "description": "  "}]
        self.assertEqual(audio.describe_source(CAPTURE_CARD, sources), CAPTURE_CARD)


class _FakeHistory:
    def __init__(self):
        self.entries = []

    def append(self, *args, **kwargs):
        self.entries.append((args, kwargs))


class _FakeOutput:
    def __init__(self):
        self.clipboard = None

    def set_clipboard(self, text):
        self.clipboard = text


class PipelineMicIssueTest(_StateDirTest):
    def setUp(self):
        super().setUp()
        self._real_default_input_name = P.default_input_name
        P.default_input_name = lambda: "Capture Card Analog Stereo"
        cfg = Config()
        cfg.output.mode = "clipboard"   # no focused-window side effects
        cfg.output.release_delay_sec = 0.0
        self.output = _FakeOutput()
        self.pipe = P.Pipeline(cfg, None, None, self.output, NullIndicator(), _FakeHistory())

    def tearDown(self):
        P.default_input_name = self._real_default_input_name
        self.pipe.shutdown()
        super().tearDown()

    def _transcribed(self, text):
        f = Future()
        f.set_result(text)
        self.pipe._futures[0] = f

    def test_silent_dictation_records_the_device_it_listened_to(self):
        self.pipe._finalize(3.0)  # nothing transcribed, zero amplitude
        data = json.loads(R.mic_issue_path().read_text())
        self.assertEqual(data["device"], "Capture Card Analog Stereo")

    def test_dictation_that_hears_speech_clears_the_record(self):
        R.write_mic_issue(device="Capture Card Analog Stereo", mean_amplitude=5.3)
        self._transcribed("hello there from the right microphone")
        self.pipe._finalize(5.0)
        self.assertEqual(self.output.clipboard, "hello there from the right microphone")
        self.assertFalse(R.mic_issue_path().exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
