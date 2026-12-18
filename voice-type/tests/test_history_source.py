#!/usr/bin/env python3
"""History records say where a dictation came from (hotkey or an API client).

Run:  .venv/bin/python tests/test_history_source.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type.history import History  # noqa: E402


class HistorySourceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "history.jsonl"
        self.h = History(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_api_record_fields(self) -> None:
        self.h.append("r", "c", 1.0, source="api", client="dev-console")
        rec = self.h.read_all()[-1]
        self.assertEqual(rec["source"], "api")
        self.assertEqual(rec["client"], "dev-console")
        self.assertEqual(rec["audio"], "")

    def test_default_source_is_hotkey(self) -> None:
        self.h.append("r", "c", 1.0)
        rec = self.h.read_all()[-1]
        self.assertEqual(rec["source"], "hotkey")
        self.assertEqual(rec["client"], "")

    def test_old_lines_backfilled(self) -> None:
        old = {"id": "1", "ts": "2026-01-01T00:00:00+0000", "kind": "dictation",
               "status": "ok", "duration": 1.0, "raw": "r", "cleaned": "c",
               "audio": "", "error": ""}
        self.path.write_text(json.dumps(old) + "\n", encoding="utf-8")
        rec = self.h.read_all()[-1]
        self.assertEqual(rec["source"], "hotkey")
        self.assertEqual(rec["client"], "")

    def test_empty_clean_is_skipped(self) -> None:
        self.h.append("", "", 0, kind="clean", source="api")
        self.assertEqual(self.h.read_all(), [])


if __name__ == "__main__":
    unittest.main()
