#!/usr/bin/env python3
"""The [api] config section and the generic in-place section writer.

Run:  .venv/bin/python tests/test_api_config.py
"""
from __future__ import annotations

import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import config as C  # noqa: E402


class _TmpConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "config.toml"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, text: str) -> None:
        self.path.write_text(text, encoding="utf-8")

    def parsed(self) -> dict:
        return tomllib.loads(self.path.read_text(encoding="utf-8"))


class ApiConfigTest(_TmpConfig):
    def test_defaults(self) -> None:
        self.write('[cleanup]\nenabled = true\n')
        orig = C._find_or_seed
        C._find_or_seed = lambda: self.path
        try:
            cfg = C.load()
        finally:
            C._find_or_seed = orig
        self.assertIs(cfg.api.enabled, False)
        self.assertEqual(cfg.api.port, 7393)
        self.assertIs(cfg.api.tls, True)
        self.assertEqual(cfg.api.token, "")
        self.assertEqual(cfg.api.host, "0.0.0.0")

    def test_load_reads_api_section(self) -> None:
        self.write('[api]\nenabled = true\nport = 8443\ntls = false\n')
        orig = C._find_or_seed
        C._find_or_seed = lambda: self.path
        try:
            cfg = C.load()
        finally:
            C._find_or_seed = orig
        self.assertIs(cfg.api.enabled, True)
        self.assertEqual(cfg.api.port, 8443)
        self.assertIs(cfg.api.tls, False)

    def test_default_config_has_api_section(self) -> None:
        api = tomllib.loads(C.DEFAULT_CONFIG)["api"]
        self.assertIs(api["enabled"], False)
        self.assertEqual(api["port"], 7393)
        self.assertIs(api["tls"], True)


class SetSectionKeysTest(_TmpConfig):
    def test_appends_missing_section(self) -> None:
        self.write('[cleanup]\nenabled = true\n')
        C.set_section_keys("api", {"enabled": True, "port": 8443, "token": "ab"}, self.path)
        data = self.parsed()
        self.assertEqual(data["api"], {"enabled": True, "port": 8443, "token": "ab"})
        self.assertEqual(data["cleanup"], {"enabled": True})

    def test_updates_in_place_and_keeps_comments(self) -> None:
        self.write('[api]\n# note\nport = 1\n\n[history]\nenabled = true\n')
        C.set_section_keys("api", {"port": 2}, self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# note", text)
        data = self.parsed()
        self.assertEqual(data["api"]["port"], 2)
        self.assertEqual(data["history"], {"enabled": True})

    def test_adds_key_to_existing_section_not_last(self) -> None:
        self.write('[api]\nport = 1\n\n[history]\nenabled = true\n')
        C.set_section_keys("api", {"token": "t"}, self.path)
        data = self.parsed()
        self.assertEqual(data["api"], {"port": 1, "token": "t"})
        self.assertNotIn("token", data["history"])

    def test_string_escaping(self) -> None:
        self.write('[api]\n')
        C.set_section_keys("api", {"token": 'a"b\\c'}, self.path)
        self.assertEqual(self.parsed()["api"]["token"], 'a"b\\c')

    def test_cleanup_wrapper_still_writes_strings(self) -> None:
        self.write('[cleanup]\nlocal_model = ""\n')
        orig = C.user_config_dir
        C.user_config_dir = lambda: self.path.parent
        try:
            C.set_cleanup_keys({"local_model": "/x.gguf"})
        finally:
            C.user_config_dir = orig
        self.assertEqual(self.parsed()["cleanup"]["local_model"], "/x.gguf")


if __name__ == "__main__":
    unittest.main()
