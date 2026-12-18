"""Quobi dictation API: a small HTTP(S) server inside the daemon.

Other apps on the LAN send a WAV (or text) and get Quobi-cleaned text back.
Every endpoint but the CORS preflight and the certificate-trust page needs
`Authorization: Bearer <token>`. See docs/INTEGRATION.md for the contract.
"""
from __future__ import annotations

import hmac
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .engine import AudioError, TooLong
from .log import log

MAX_BODY = 64 * 1024 * 1024
# Connections served at once; more are closed straight away, so slow or idle
# clients can't exhaust the daemon's threads.
MAX_CONNECTIONS = 32
# ... and per client address, so one machine can't take every slot.
MAX_CONNECTIONS_PER_IP = 8
# Time to finish the TLS handshake and send headers with a valid token.
PRE_AUTH_DEADLINE_SEC = 10.0
# Time an authorized client gets to send its body. Lifted once the body has
# arrived (and the connection then closes after the response), so a long
# dictation still has time to process.
CONNECTION_DEADLINE_SEC = 120.0
_CLIENT_MAX = 64

_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Quobi-Client",
    "Access-Control-Max-Age": "600",
    "Cache-Control": "no-store",
}

_ROOT_PAGE = b"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Quobi API</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:34rem;margin:4rem auto;padding:0 1rem;color:#222}</style>
</head><body>
<h1>Quobi API is reachable</h1>
<p>If you opened this page to trust Quobi's certificate, you're done: this browser
can now reach the API. You can close this tab and go back to your app.</p>
</body></html>
"""


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, *, token: str, engine, version: str) -> None:
        self.token = token
        self.engine = engine
        self.version = version
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._count_lock = threading.Lock()
        self.active_connections = 0
        self._per_ip: dict[str, int] = {}
        super().__init__(addr, handler)

    def process_request(self, request, client_address) -> None:
        ip = client_address[0]
        with self._count_lock:
            over_ip = self._per_ip.get(ip, 0) >= MAX_CONNECTIONS_PER_IP
            if not over_ip:
                self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
        if over_ip or not self._slots.acquire(blocking=False):
            if not over_ip:
                self._release_ip(ip)
            log().debug("api: connection limit reached; dropping %s", ip)
            self.shutdown_request(request)
            return
        with self._count_lock:
            self.active_connections += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(ip)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(client_address[0])

    def _release_ip(self, ip: str) -> None:
        with self._count_lock:
            n = self._per_ip.get(ip, 0) - 1
            if n > 0:
                self._per_ip[ip] = n
            else:
                self._per_ip.pop(ip, None)

    def _release(self, ip: str) -> None:
        self._release_ip(ip)
        with self._count_lock:
            self.active_connections -= 1
        self._slots.release()

    def handle_error(self, request, client_address) -> None:
        # Failed TLS handshakes, dropped clients, timeouts: log quietly instead
        # of socketserver's traceback on stderr.
        import sys
        log().debug("api connection error from %s: %s", client_address[0], sys.exc_info()[1])


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    server_version = "Quobi"
    sys_version = ""
    # Per-connection socket timeout: a client that stalls (no TLS handshake,
    # half-sent request) only ties up its own thread, and not forever.
    timeout = 30
    deadline = CONNECTION_DEADLINE_SEC
    pre_auth_deadline = PRE_AUTH_DEADLINE_SEC
    _timer: threading.Timer | None = None

    def _arm(self, seconds: float) -> None:
        self._lift_deadline()
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.name = "api-deadline"
        self._timer.start()

    def _expire(self) -> None:
        # Unblocks any pending read; the handler then fails and the thread ends.
        try:
            self.request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _lift_deadline(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def finish(self) -> None:
        self._lift_deadline()
        try:
            super().finish()
        except OSError:
            pass

    def setup(self) -> None:
        self._arm(self.pre_auth_deadline)
        self.request.settimeout(self.timeout)
        if isinstance(self.request, ssl.SSLSocket):
            # Handshake here, in this connection's thread, not in the accept loop.
            self.request.do_handshake()
        super().setup()

    # ---- plumbing ---------------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401
        # Path only (no query string), never headers: the token stays out of logs.
        log().debug("api %s %s -> %s", self.command, urlsplit(self.path).path,
                    args[1] if len(args) > 1 else "")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        for k, v in _CORS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def _error(self, err: _HttpError) -> None:
        # The request body may be unread (401/411/413): don't reuse the socket.
        self.close_connection = True
        self._json(err.status, {"error": err.code, "message": err.message})

    def _authorize(self) -> None:
        header = self.headers.get("Authorization", "")
        scheme, _, given = header.partition(" ")
        expected = self.server.token
        if (scheme.lower() != "bearer" or not expected
                or not hmac.compare_digest(given.strip().encode(), expected.encode())):
            raise _HttpError(401, "unauthorized", "Missing or wrong access token.")
        self._arm(self.deadline)

    def _body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if length is None:
            raise _HttpError(411, "length_required", "Send a Content-Length header.")
        try:
            n = int(length)
        except ValueError:
            raise _HttpError(400, "bad_request", "Content-Length is not a number.") from None
        if n < 0:
            raise _HttpError(400, "bad_request", "Content-Length is negative.")
        if n > MAX_BODY:
            raise _HttpError(413, "too_large", "The request body is larger than 64 MiB.")
        body = self.rfile.read(n)
        if len(body) < n:
            raise _HttpError(400, "bad_request", "The request body was cut short.")
        self._lift_deadline()
        # Nothing guards this connection any more: serve this request, then close.
        self.close_connection = True
        return body

    def _client(self) -> str:
        return (self.headers.get("X-Quobi-Client") or "unknown").strip()[:_CLIENT_MAX] or "unknown"

    def _style(self) -> str | None:
        values = parse_qs(urlsplit(self.path).query).get("style")
        return values[0] if values else None

    def _run(self, fn) -> None:
        try:
            fn()
        except _HttpError as e:
            self._error(e)
        except AudioError as e:
            self._error(_HttpError(400, "bad_audio", str(e)))
        except TooLong as e:
            self._error(_HttpError(413, "too_large", str(e)))
        except ValueError as e:
            self._error(_HttpError(400, "bad_request", str(e)))
        except Exception as e:  # noqa: BLE001
            log().warning("api request failed: %s", e)
            self._error(_HttpError(500, "engine_error",
                                   "Quobi couldn't process this request. See the Quobi log."))

    # ---- routes -------------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, b"", "text/plain")

    def do_GET(self) -> None:  # noqa: N802
        def handle() -> None:
            path = urlsplit(self.path).path
            if path == "/":
                self._send(200, _ROOT_PAGE, "text/html; charset=utf-8")
                return
            self._authorize()
            if path == "/v1/health":
                self._json(200, {"ok": True, "version": self.server.version,
                                 **self.server.engine.ready()})
                return
            raise _HttpError(404, "not_found", "No such endpoint.")
        self._run(handle)

    def do_POST(self) -> None:  # noqa: N802
        def handle() -> None:
            path = urlsplit(self.path).path
            self._authorize()
            if path == "/v1/dictate":
                body = self._body()
                r = self.server.engine.dictate(body, self._style(), self._client())
            elif path == "/v1/clean":
                body = self._body()
                try:
                    data = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    raise _HttpError(400, "bad_request", "The body must be JSON.") from None
                text = data.get("text") if isinstance(data, dict) else None
                if not isinstance(text, str):
                    raise _HttpError(400, "bad_request", 'Send {"text": "..."}.')
                r = self.server.engine.clean(text, self._style(), self._client())
            else:
                raise _HttpError(404, "not_found", "No such endpoint.")
            self._json(200, {"text": r.text, "raw": r.raw, "cleaned": r.cleaned, "ms": r.ms})
        self._run(handle)


class ApiServer:
    def __init__(self, host: str, port: int, token: str, engine, version: str,
                 ssl_context: ssl.SSLContext | None = None) -> None:
        self._httpd = _Server((host, port), _Handler, token=token, engine=engine,
                              version=version)
        if ssl_context is not None:
            self._httpd.socket = ssl_context.wrap_socket(
                self._httpd.socket, server_side=True, do_handshake_on_connect=False)
        self._thread: threading.Thread | None = None

    @property
    def active_connections(self) -> int:
        return self._httpd.active_connections

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.1},
                                        daemon=True, name="api")
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
