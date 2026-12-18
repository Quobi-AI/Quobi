#!/usr/bin/env python3
"""The dictation API's HTTP(S) server: auth, CORS, routes, errors, limits,
concurrency. A stub engine stands in for the models.

Run:  .venv/bin/python tests/test_api_server.py
"""
from __future__ import annotations

import http.client
import json
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import api as A  # noqa: E402
from voice_type.engine import AudioError, Result, TooLong  # noqa: E402

TOKEN = "t" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class StubEngine:
    def __init__(self) -> None:
        self.raise_exc: Exception | None = None
        self.sleep = 0.0
        self.calls: list[tuple] = []

    def ready(self) -> dict:
        return {"stt": "ready", "cleanup": "loaded"}

    def dictate(self, wav: bytes, style, client) -> Result:
        self.calls.append(("dictate", len(wav), style, client))
        if self.sleep:
            time.sleep(self.sleep)
        if self.raise_exc:
            raise self.raise_exc
        return Result("Hello.", "hello", True, 12)

    def clean(self, text: str, style, client) -> Result:
        self.calls.append(("clean", text, style, client))
        if self.raise_exc:
            raise self.raise_exc
        return Result(text.upper(), text, True, 3)


class _ServerTest(unittest.TestCase):
    ssl_context = None

    def setUp(self) -> None:
        self.engine = StubEngine()
        self.server = A.ApiServer("127.0.0.1", 0, TOKEN, self.engine, "test",
                                  ssl_context=self.ssl_context)
        self.server.start()

    def tearDown(self) -> None:
        self.server.stop()

    def conn(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)

    def request(self, method, path, body=None, headers=None):
        c = self.conn()
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def json(self, data: bytes) -> dict:
        return json.loads(data.decode("utf-8"))


class CorsAndAuthTest(_ServerTest):
    def test_options_preflight_no_auth(self) -> None:
        r, _ = self.request("OPTIONS", "/v1/dictate", headers={
            "Origin": "https://192.0.2.20",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-quobi-client",
        })
        self.assertEqual(r.status, 204)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", r.getheader("Access-Control-Allow-Methods"))
        allow = r.getheader("Access-Control-Allow-Headers")
        for h in ("Authorization", "Content-Type", "X-Quobi-Client"):
            self.assertIn(h, allow)
        self.assertEqual(r.getheader("Access-Control-Max-Age"), "600")

    def test_root_page_no_auth(self) -> None:
        r, data = self.request("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn("text/html", r.getheader("Content-Type"))
        self.assertIn(b"Quobi API is reachable", data)
        self.assertNotIn(TOKEN.encode(), data)

    def test_health_requires_token(self) -> None:
        r, data = self.request("GET", "/v1/health")
        self.assertEqual(r.status, 401)
        self.assertEqual(self.json(data)["error"], "unauthorized")
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "*")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        r, data = self.request("GET", "/v1/health", headers=AUTH)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.json(data), {"ok": True, "version": "test",
                                           "stt": "ready", "cleanup": "loaded"})

    def test_wrong_token_401(self) -> None:
        r, _ = self.request("GET", "/v1/health", headers={"Authorization": "Bearer nope"})
        self.assertEqual(r.status, 401)

    def test_unknown_path_404(self) -> None:
        r, data = self.request("GET", "/v1/nope", headers=AUTH)
        self.assertEqual(r.status, 404)
        self.assertEqual(self.json(data)["error"], "not_found")


class DictateTest(_ServerTest):
    def post_wav(self, path="/v1/dictate?style=formatted", body=b"RIFF....", extra=None):
        h = {**AUTH, "Content-Type": "audio/wav", "X-Quobi-Client": "my-app"}
        h.update(extra or {})
        return self.request("POST", path, body=body, headers=h)

    def test_dictate_ok_passes_style_and_client(self) -> None:
        r, data = self.post_wav()
        self.assertEqual(r.status, 200)
        self.assertEqual(self.json(data), {"text": "Hello.", "raw": "hello",
                                           "cleaned": True, "ms": 12})
        self.assertEqual(self.engine.calls[0], ("dictate", 8, "formatted", "my-app"))

    def test_dictate_default_style_and_client(self) -> None:
        h = {**AUTH, "Content-Type": "audio/wav"}
        r, _ = self.request("POST", "/v1/dictate", body=b"x", headers=h)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.engine.calls[0][2:], (None, "unknown"))

    def test_client_label_trimmed(self) -> None:
        self.post_wav(extra={"X-Quobi-Client": "c" * 100})
        self.assertEqual(len(self.engine.calls[0][3]), 64)

    def test_dictate_bad_audio_400(self) -> None:
        self.engine.raise_exc = AudioError("not a WAV")
        r, data = self.post_wav()
        self.assertEqual(r.status, 400)
        self.assertEqual(self.json(data)["error"], "bad_audio")

    def test_dictate_too_long_413(self) -> None:
        self.engine.raise_exc = TooLong("too long")
        r, data = self.post_wav()
        self.assertEqual(r.status, 413)
        self.assertEqual(self.json(data)["error"], "too_large")

    def test_body_over_max_413(self) -> None:
        c = self.conn()
        c.putrequest("POST", "/v1/dictate")
        for k, v in AUTH.items():
            c.putheader(k, v)
        c.putheader("Content-Length", str(A.MAX_BODY + 1))
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.status, 413)
        self.assertEqual(json.loads(r.read())["error"], "too_large")
        c.close()
        self.assertEqual(self.engine.calls, [])

    def test_missing_length_411(self) -> None:
        c = self.conn()
        c.putrequest("POST", "/v1/dictate")
        for k, v in AUTH.items():
            c.putheader(k, v)
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.status, 411)
        self.assertEqual(json.loads(r.read())["error"], "length_required")
        c.close()

    def test_unknown_style_400(self) -> None:
        self.engine.raise_exc = ValueError("unknown style 'x'")
        r, data = self.post_wav(path="/v1/dictate?style=x")
        self.assertEqual(r.status, 400)
        self.assertEqual(self.json(data)["error"], "bad_request")

    def test_engine_error_500_generic_message(self) -> None:
        self.engine.raise_exc = RuntimeError("secret internal detail")
        r, data = self.post_wav()
        self.assertEqual(r.status, 500)
        body = self.json(data)
        self.assertEqual(body["error"], "engine_error")
        self.assertNotIn("secret internal detail", body["message"])
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "*")

    def test_dictate_requires_token(self) -> None:
        r, _ = self.request("POST", "/v1/dictate", body=b"x",
                            headers={"Content-Type": "audio/wav"})
        self.assertEqual(r.status, 401)
        self.assertEqual(self.engine.calls, [])

    def test_concurrent_requests(self) -> None:
        self.engine.sleep = 0.5
        statuses: list[int] = []

        def one() -> None:
            r, _ = self.post_wav()
            statuses.append(r.status)

        threads = [threading.Thread(target=one) for _ in range(3)]
        t0 = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(statuses, [200, 200, 200])
        self.assertLess(time.monotonic() - t0, 1.4)


class SlowClientTest(_ServerTest):
    def test_trickling_client_is_cut_off_at_the_deadline(self) -> None:
        import socket
        A._Handler.deadline = 0.6
        A._Handler.pre_auth_deadline = 0.6
        try:
            s = socket.create_connection(("127.0.0.1", self.server.port))
            s.settimeout(5)
            t0 = time.monotonic()
            closed = False
            for _ in range(40):  # one header byte every 0.1 s, never finishing
                try:
                    s.sendall(b"X")
                    time.sleep(0.1)
                except OSError:
                    closed = True
                    break
            if not closed:
                try:
                    closed = s.recv(1) == b""
                except OSError:
                    closed = True
            s.close()
            self.assertTrue(closed)
            self.assertLess(time.monotonic() - t0, 3.0)
        finally:
            A._Handler.deadline = A.CONNECTION_DEADLINE_SEC
            A._Handler.pre_auth_deadline = A.PRE_AUTH_DEADLINE_SEC

    def test_connection_cap_bounds_threads(self) -> None:
        import socket
        idle = [socket.create_connection(("127.0.0.1", self.server.port))
                for _ in range(A.MAX_CONNECTIONS + 5)]
        try:
            time.sleep(0.3)
            api_threads = [t for t in threading.enumerate()
                           if t.name.startswith("Thread-") and t.is_alive()
                           and not isinstance(t, threading.Timer)]
            self.assertLessEqual(self.server.active_connections, A.MAX_CONNECTIONS)
            self.assertLessEqual(len(api_threads), A.MAX_CONNECTIONS + 2)
        finally:
            for s in idle:
                s.close()


    def test_connection_closed_after_a_request_with_a_body(self) -> None:
        """No keep-alive after the deadline was lifted for a body: the next
        request on that socket would otherwise have no deadline at all."""
        import socket
        s = socket.create_connection(("127.0.0.1", self.server.port))
        s.settimeout(3)
        s.sendall(b"POST /v1/dictate HTTP/1.1\r\nHost: x\r\n"
                  b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                  b"Content-Type: audio/wav\r\nContent-Length: 1\r\n\r\nx")
        data = b""
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        finally:
            s.close()
        self.assertTrue(data.startswith(b"HTTP/1.1 200"), data[:40])

    def test_pre_auth_deadline_is_short(self) -> None:
        import socket
        old = A._Handler.pre_auth_deadline
        A._Handler.pre_auth_deadline = 0.5
        try:
            s = socket.create_connection(("127.0.0.1", self.server.port))
            s.settimeout(5)
            s.sendall(b"POST /v1/dictate HTTP/1.1\r\n")  # headers never finish
            t0 = time.monotonic()
            try:
                closed = s.recv(1) == b""
            except OSError:
                closed = True
            s.close()
            self.assertTrue(closed)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            A._Handler.pre_auth_deadline = old

    def test_per_ip_connection_cap(self) -> None:
        import socket
        idle = [socket.create_connection(("127.0.0.1", self.server.port))
                for _ in range(A.MAX_CONNECTIONS_PER_IP + 4)]
        try:
            time.sleep(0.3)
            self.assertLessEqual(self.server.active_connections, A.MAX_CONNECTIONS_PER_IP)
        finally:
            for s in idle:
                s.close()


class CleanTest(_ServerTest):
    def test_clean_ok(self) -> None:
        h = {**AUTH, "Content-Type": "application/json", "X-Quobi-Client": "my-app"}
        r, data = self.request("POST", "/v1/clean?style=verbatim",
                               body=json.dumps({"text": "hi there"}), headers=h)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.json(data)["text"], "HI THERE")
        self.assertEqual(self.engine.calls[0], ("clean", "hi there", "verbatim", "my-app"))

    def test_clean_bad_json_400(self) -> None:
        h = {**AUTH, "Content-Type": "application/json"}
        r, data = self.request("POST", "/v1/clean", body=b"{nope", headers=h)
        self.assertEqual(r.status, 400)
        self.assertEqual(self.json(data)["error"], "bad_request")

    def test_clean_missing_text_400(self) -> None:
        h = {**AUTH, "Content-Type": "application/json"}
        r, data = self.request("POST", "/v1/clean", body=b'{"txt": 1}', headers=h)
        self.assertEqual(r.status, 400)


def _throwaway_cert(directory: Path) -> tuple[Path, Path]:
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    return cert, key


@unittest.skipIf(shutil.which("openssl") is None, "openssl not installed")
class TlsTest(unittest.TestCase):
    def test_tls_mode(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cert, key = _throwaway_cert(Path(d))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            server = A.ApiServer("127.0.0.1", 0, TOKEN, StubEngine(), "test", ssl_context=ctx)
            server.start()
            try:
                # Verify for real: trust exactly this throwaway certificate.
                client_ctx = ssl.create_default_context(cafile=str(cert))
                c = http.client.HTTPSConnection("127.0.0.1", server.port,
                                                context=client_ctx, timeout=10)
                c.request("GET", "/")
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                r.read()
                c.close()
            finally:
                server.stop()


    def test_silent_client_does_not_block_others(self) -> None:
        """A LAN client that connects and never starts TLS must not stall the
        accept loop for everyone else."""
        import socket
        with tempfile.TemporaryDirectory() as d:
            cert, key = _throwaway_cert(Path(d))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            server = A.ApiServer("127.0.0.1", 0, TOKEN, StubEngine(), "test", ssl_context=ctx)
            server.start()
            idle = socket.create_connection(("127.0.0.1", server.port))
            try:
                time.sleep(0.2)
                client_ctx = ssl.create_default_context(cafile=str(cert))
                c = http.client.HTTPSConnection("127.0.0.1", server.port,
                                                context=client_ctx, timeout=3)
                c.request("GET", "/")
                self.assertEqual(c.getresponse().status, 200)
                c.close()
            finally:
                idle.close()
                server.stop()

    def test_plain_http_to_tls_port_does_not_break_server(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cert, key = _throwaway_cert(Path(d))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            server = A.ApiServer("127.0.0.1", 0, TOKEN, StubEngine(), "test", ssl_context=ctx)
            server.start()
            try:
                plain = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
                try:
                    plain.request("GET", "/")
                    plain.getresponse()
                except (OSError, http.client.HTTPException):
                    pass
                plain.close()
                client_ctx = ssl.create_default_context(cafile=str(cert))
                c = http.client.HTTPSConnection("127.0.0.1", server.port,
                                                context=client_ctx, timeout=3)
                c.request("GET", "/")
                self.assertEqual(c.getresponse().status, 200)
                c.close()
            finally:
                server.stop()


if __name__ == "__main__":
    unittest.main()
