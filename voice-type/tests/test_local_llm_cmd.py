#!/usr/bin/env python3
"""llama-server launch flags: two slots so a hotkey cleanup and an API cleanup
generate at once, each with the configured per-slot context.

Run:  .venv/bin/python tests/test_local_llm_cmd.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type.local_llm import PARALLEL_SLOTS, LocalLLMServer  # noqa: E402


def flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


class BuildCmdTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cmd = LocalLLMServer("llama-server", "/x.gguf", ctx=4096).build_cmd()

    def test_parallel_two_slots(self) -> None:
        self.assertEqual(PARALLEL_SLOTS, 2)
        self.assertEqual(flag(self.cmd, "--parallel"), "2")
        self.assertEqual(flag(self.cmd, "-c"), "8192")

    def test_keeps_memory_flags(self) -> None:
        self.assertEqual(flag(self.cmd, "--cache-ram"), "0")
        self.assertEqual(flag(self.cmd, "--ctx-checkpoints"), "1")

    def test_binds_loopback_only(self) -> None:
        self.assertEqual(flag(self.cmd, "--host"), "127.0.0.1")

    def test_threads_only_when_set(self) -> None:
        self.assertNotIn("--threads", self.cmd)
        cmd = LocalLLMServer("llama-server", "/x.gguf", threads=6).build_cmd()
        self.assertEqual(flag(cmd, "--threads"), "6")


if __name__ == "__main__":
    unittest.main()
