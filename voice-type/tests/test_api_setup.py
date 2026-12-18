#!/usr/bin/env python3
"""API setup: token, self-signed certificate, LAN addresses, api-state.json.

Run:  .venv/bin/python tests/test_api_setup.py
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import api_setup as S  # noqa: E402
from voice_type.config import ApiConfig, Config  # noqa: E402

HAS_OPENSSL = shutil.which("openssl") is not None


class StubEngine:
    def ready(self) -> dict:
        return {"stt": "ready", "cleanup": "loaded"}


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._old_data = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(self.dir / "data")

    def tearDown(self) -> None:
        if self._old_data is None:
            os.environ.pop("XDG_DATA_HOME", None)
        else:
            os.environ["XDG_DATA_HOME"] = self._old_data
        self._tmp.cleanup()


class TokenTest(_Tmp):
    def test_ensure_token_generates_and_persists(self) -> None:
        cfg_file = self.dir / "config.toml"
        cfg_file.write_text("[api]\nenabled = true\n", encoding="utf-8")
        api = ApiConfig(enabled=True)
        token = S.ensure_token(api, cfg_file)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertEqual(api.token, token)
        data = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(data["api"]["token"], token)

    def test_ensure_token_makes_config_private(self) -> None:
        cfg_file = self.dir / "config.toml"
        cfg_file.write_text("[api]\n", encoding="utf-8")
        os.chmod(cfg_file, 0o644)
        S.ensure_token(ApiConfig(enabled=True), cfg_file)
        self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)

    def test_ensure_token_keeps_existing(self) -> None:
        cfg_file = self.dir / "config.toml"
        cfg_file.write_text('[api]\ntoken = "abc"\n', encoding="utf-8")
        self.assertEqual(S.ensure_token(ApiConfig(token="abc"), cfg_file), "abc")


@unittest.skipUnless(HAS_OPENSSL, "openssl not installed")
class CertTest(_Tmp):
    def test_ensure_self_signed_creates_and_reuses(self) -> None:
        d = self.dir / "api"
        cert, key = S.ensure_self_signed(d, ["192.0.2.10"])
        self.assertTrue(cert.is_file())
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        mtime = cert.stat().st_mtime_ns
        S.ensure_self_signed(d, ["192.0.2.10"])
        self.assertEqual(cert.stat().st_mtime_ns, mtime)
        san = subprocess.run(
            ["openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertIn("IP Address:192.0.2.10", san)
        self.assertIn("IP Address:127.0.0.1", san)
        self.assertIn("DNS:localhost", san)

    def test_ensure_self_signed_regenerates_on_host_change(self) -> None:
        d = self.dir / "api"
        cert, _ = S.ensure_self_signed(d, ["192.0.2.10"])
        first = cert.read_bytes()
        S.ensure_self_signed(d, ["192.0.2.11"])
        self.assertNotEqual(cert.read_bytes(), first)

    def test_ensure_self_signed_regenerates_when_files_missing(self) -> None:
        d = self.dir / "api"
        cert, key = S.ensure_self_signed(d, ["192.0.2.10"])
        key.unlink()
        cert2, key2 = S.ensure_self_signed(d, ["192.0.2.10"])
        self.assertTrue(key2.is_file())


class MissingOpensslTest(_Tmp):
    def test_missing_openssl_message(self) -> None:
        orig = S.shutil.which
        S.shutil.which = lambda name: None
        try:
            with self.assertRaises(RuntimeError) as cm:
                S.ensure_self_signed(self.dir / "api", ["192.0.2.10"])
        finally:
            S.shutil.which = orig
        self.assertIn("HTTP mode", str(cm.exception))


class LanTest(unittest.TestCase):
    def test_lan_addresses_are_ipv4_and_not_loopback(self) -> None:
        for a in S.lan_addresses():
            socket.inet_aton(a)
            self.assertFalse(a.startswith("127."))


class StartApiTest(_Tmp):
    def make_cfg(self, **api) -> Config:
        cfg_file = self.dir / "config.toml"
        cfg_file.write_text("[api]\n", encoding="utf-8")
        cfg = Config(config_path=cfg_file)
        for k, v in api.items():
            setattr(cfg.api, k, v)
        return cfg

    def state(self) -> dict:
        return json.loads((self.dir / "state" / "api-state.json").read_text())

    def test_start_api_disabled_writes_off(self) -> None:
        cfg = self.make_cfg(enabled=False)
        self.assertIsNone(S.start_api(cfg, StubEngine(), "test", self.dir / "state"))
        self.assertEqual(self.state(), {"state": "off"})

    def test_start_api_http_mode_running(self) -> None:
        cfg = self.make_cfg(enabled=True, tls=False, port=0, host="127.0.0.1")
        server = S.start_api(cfg, StubEngine(), "test", self.dir / "state")
        self.assertIsNotNone(server)
        try:
            st = self.state()
            self.assertEqual(st["state"], "running")
            self.assertEqual(st["scheme"], "http")
            self.assertEqual(st["port"], server.port)
            self.assertIsNone(st["error"])
            for url in st["urls"]:
                self.assertTrue(url.startswith("http://"))
                self.assertTrue(url.endswith(f":{server.port}"))
            raw = (self.dir / "state" / "api-state.json").read_text()
            self.assertNotIn(cfg.api.token, raw)
            self.assertNotIn("token", raw)
        finally:
            server.stop()

    @unittest.skipUnless(HAS_OPENSSL, "openssl not installed")
    def test_start_api_https_mode_running(self) -> None:
        cfg = self.make_cfg(enabled=True, tls=True, port=0, host="127.0.0.1")
        server = S.start_api(cfg, StubEngine(), "test", self.dir / "state")
        self.assertIsNotNone(server)
        try:
            self.assertEqual(self.state()["scheme"], "https")
            self.assertTrue((self.dir / "data" / "voice-type" / "api" / "cert.pem").is_file())
        finally:
            server.stop()

    def test_start_api_error_is_contained(self) -> None:
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        try:
            cfg = self.make_cfg(enabled=True, tls=False, host="127.0.0.1",
                                port=blocker.getsockname()[1])
            self.assertIsNone(S.start_api(cfg, StubEngine(), "test", self.dir / "state"))
            st = self.state()
            self.assertEqual(st["state"], "error")
            self.assertTrue(st["error"])
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
