"""Bring up the dictation API at daemon start: access token, self-signed
certificate (HTTPS mode), LAN addresses, and api-state.json for the GUI.

Linux only. Any failure leaves the daemon running without the API and is
reported in api-state.json, which never contains the token.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
from pathlib import Path

from . import config as config_mod
from .api import ApiServer
from .config import ApiConfig, Config
from .log import log

STATE_FILE = "api-state.json"


def lan_addresses() -> list[str]:
    """Non-loopback IPv4 addresses of this machine, the primary one first."""
    found: list[str] = []
    try:
        # UDP connect sends nothing; it only asks the kernel which local
        # address would route to a (documentation-range) remote host.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out: list[str] = []
    for a in found:
        if a.startswith("127.") or a == "0.0.0.0" or a in out:
            continue
        out.append(a)
    return out[:1] + sorted(out[1:])


def ensure_token(api: ApiConfig, cfg_file: Path) -> str:
    """Return the API token, generating and saving one if the config has none."""
    if api.token:
        return api.token
    token = secrets.token_hex(32)
    config_mod.set_section_keys("api", {"token": token}, cfg_file)
    try:
        os.chmod(cfg_file, 0o600)  # the config now holds a secret
    except OSError as e:
        log().warning("api: could not make %s private: %s", cfg_file.name, e)
    api.token = token
    log().info("api: generated a new access token")
    return token


def _san_entry(host: str) -> str:
    try:
        ipaddress.ip_address(host)
        return f"IP:{host}"
    except ValueError:
        return f"DNS:{host}"


def ensure_self_signed(directory: Path, hosts: list[str]) -> tuple[Path, Path]:
    """Quobi's own certificate for HTTPS mode, valid for `hosts` plus
    localhost. Reused while the host list is unchanged; regenerated otherwise."""
    names = set(hosts) | {"localhost", "127.0.0.1", socket.gethostname()}
    names.discard("")
    names = sorted(names)
    cert, key, marker = directory / "cert.pem", directory / "key.pem", directory / "hosts.json"
    try:
        if cert.is_file() and key.is_file() and json.loads(marker.read_text()) == names:
            return cert, key
    except (OSError, ValueError):
        pass

    openssl = shutil.which("openssl")
    if openssl is None:
        raise RuntimeError(
            "HTTPS mode needs the openssl command. Install openssl, or switch the "
            "API to HTTP mode, or set [api] cert and key."
        )
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    tmp_cert, tmp_key = directory / "cert.pem.tmp", directory / "key.pem.tmp"
    san = ",".join(_san_entry(n) for n in names)
    try:
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
             "-subj", "/CN=Quobi", "-addext", f"subjectAltName={san}",
             "-keyout", str(tmp_key), "-out", str(tmp_cert)],
            check=True, capture_output=True, timeout=60,
        )
    except subprocess.CalledProcessError as e:
        msg = (e.stderr or b"").decode(errors="replace").strip().splitlines()
        raise RuntimeError(f"openssl could not create a certificate: {msg[-1] if msg else e}") from e
    os.chmod(tmp_key, 0o600)
    tmp_key.replace(key)
    tmp_cert.replace(cert)
    marker.write_text(json.dumps(names))
    log().info("api: created a self-signed certificate for %d host name(s)", len(names))
    return cert, key


def _write_state(state_dir: Path, payload: dict) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / STATE_FILE
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        log().warning("could not write %s: %s", STATE_FILE, e)


def _urls(scheme: str, host: str, port: int, lan: list[str]) -> list[str]:
    if host in ("0.0.0.0", ""):
        hosts = lan or ["localhost"]
    else:
        hosts = [host]
    return [f"{scheme}://{h}:{port}" for h in hosts]


def start_api(cfg: Config, engine, version: str, state_dir: Path) -> ApiServer | None:
    """Start the API if it's enabled on Linux. Returns the running server, or
    None (off, or failed: the reason is in api-state.json and the log)."""
    api = cfg.api
    if not sys.platform.startswith("linux") or not api.enabled:
        _write_state(state_dir, {"state": "off"})
        return None
    scheme = "https" if api.tls else "http"
    try:
        token = ensure_token(api, cfg.config_path)
        lan = lan_addresses()
        context = None
        if api.tls:
            if api.cert and api.key:
                cert, key = Path(api.cert).expanduser(), Path(api.key).expanduser()
            else:
                extra = [] if api.host in ("0.0.0.0", "") else [api.host]
                cert, key = ensure_self_signed(config_mod.user_data_dir() / "api", lan + extra)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(cert), str(key))
        server = ApiServer(api.host, api.port, token, engine, version, ssl_context=context)
        server.start()
    except Exception as e:  # noqa: BLE001
        log().warning("api: not started: %s", e)
        _write_state(state_dir, {"state": "error", "scheme": scheme, "port": api.port,
                                 "urls": [], "error": str(e)})
        return None
    urls = _urls(scheme, api.host, server.port, lan)
    _write_state(state_dir, {"state": "running", "scheme": scheme, "port": server.port,
                             "urls": urls, "error": None})
    log().info("api: listening (%s, port %d)", scheme, server.port)
    return server
