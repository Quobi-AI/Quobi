"""Daemon entry point: `python -m voice_type` (dev) or the bundled `voice-type` binary."""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import tomllib
from pathlib import Path

from . import __version__
from .config import load
from .format import Formatter
from .history import History
from .indicator import make_indicator
from .input import make_listener
from .log import configure, log
from .output import detect_de, detect_session, make_backend
from .pipeline import Pipeline
from .readiness import classify, write_readiness
from .transcribe import make_transcriber


def _set_proc_name(name: str) -> None:
    """Brand this process as `name` in ps / top / System Monitor. Linux shows a
    process's `comm` (<=15 chars), which defaults to the binary basename
    ("voice-type"); prctl(PR_SET_NAME) overrides it. No-op off Linux / on error
    (Windows is branded via the PE version resource instead)."""
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL("libc.so.6", use_errno=True).prctl(15, name.encode()[:15], 0, 0, 0)
        except Exception:  # noqa: BLE001
            pass


def _state_dir() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return state / "voice-type"


def _history_path() -> Path:
    return _state_dir() / "history.jsonl"


def _audio_dir() -> Path:
    return _state_dir() / "audio"


def _notify(title: str, body: str, urgent: bool = False) -> None:
    """User-facing desktop notification via notify-send, so autostart-launched
    (no-terminal) daemons can still talk to the user. Used both for fatal setup
    errors and for slow one-time events like a first model download."""
    try:
        import shutil as _shutil
        import subprocess as _sp
        if _shutil.which("notify-send"):
            _sp.run(
                [
                    "notify-send", "-a", "Quobi",
                    "-u", "critical" if urgent else "normal",
                    f"Quobi - {title}", body,
                ],
                check=False,
            )
    except OSError:
        pass


def _notify_setup_error(title: str, body: str) -> None:
    """Critical notification for failures that mean the daemon can't start."""
    _notify(title, body, urgent=True)


def main() -> int:
    # The daemon has NO GUI of its own — Quobi (the Tauri desktop app) is the
    # single front end. This binary only runs the engine + its download/util
    # subcommands below.
    args = sys.argv[1:]
    _set_proc_name("quobi-daemon")  # ps/top/System Monitor shows "quobi-daemon"

    # Cleanup-model (Quill GGUF) download with progress + SHA-256 verify. The
    # GUI calls this for the first-run / Settings model download.
    if "--download-cleanup" in args:
        from .download import download_cleanup_model
        i = args.index("--download-cleanup")
        if i + 1 >= len(args):
            print("usage: voice-type --download-cleanup <0.8b|2b|4b>", file=sys.stderr)
            return 2
        return download_cleanup_model(args[i + 1])

    # Parakeet STT (sherpa-onnx ONNX bundle) download with progress + SHA-256
    # verify. Variant: "english" (default) or "multilingual".
    if "--download-parakeet" in args:
        from .download import DEFAULT_PARAKEET_VARIANT, download_parakeet_model
        i = args.index("--download-parakeet")
        variant = args[i + 1] if i + 1 < len(args) else DEFAULT_PARAKEET_VARIANT
        return download_parakeet_model(variant)

    # Post-install health check (`make restart` runs it): daemon up, keyboard
    # left clean, nothing stuck. Repairs what it can; exits 0 when all is well.
    if "--check" in args:
        from .selfcheck import run
        return run(args)

    cfg = load()
    configure(cfg.log.level, cfg.log.file)
    session = detect_session()
    de = detect_de()
    log().info(
        "voice-type %s starting (session=%s config=%s)",
        __version__, session, cfg.config_path,
    )
    # Backends resolved as startup progresses; recorded in readiness.json so the
    # GUI can show which one actually won (or which step failed).
    output_name: str | None = None
    hotkey_backend = cfg.hotkey.backend
    if hotkey_backend == "auto":
        hotkey_backend = "evdev" if session == "wayland" else "pynput"

    def _record_fail(err: Exception, backend: str) -> None:
        write_readiness(
            ok=False, session=session, de=de,
            output_backend=output_name, hotkey_backend=hotkey_backend,
            error_code=classify(str(err)), error_backend=backend,
            error_message=str(err),
        )

    # Everything is on-device: Parakeet STT + a local llama.cpp cleanup server.
    # No API key, no network in the dictation path.

    # Local STT (Parakeet) loads a pre-provisioned ONNX bundle that the GUI
    # downloads on first run, so there's no surprise synchronous model fetch here.
    try:
        whisper = make_transcriber(cfg.transcribe)
    except Exception as e:  # noqa: BLE001
        log().error("transcription init failed: %s", e)
        _record_fail(e, "transcribe")
        _notify_setup_error("transcription setup failed", str(e))
        return 3
    # Cleanup styles are gated by which Quill model is loaded — each size is only
    # trained for the styles it can actually do:
    #   0.8b -> verbatim;  2b -> verbatim, tidy;  4b -> verbatim, tidy, formatted.
    # Clamp a too-ambitious configured style DOWN to the model's cap so the output
    # stays sane (a small model asked for "formatted" produces garbage).
    from .engine import _STYLE_RANK

    def _model_style_cap(path: str) -> str:
        p = (path or "").lower()
        if "0.8b" in p:
            return "verbatim"
        if "2b" in p:
            return "tidy"
        if "4b" in p:
            return "formatted"
        return "formatted"  # unknown / custom model -> don't restrict

    effective_style = cfg.personalize.style
    cap = _model_style_cap(cfg.cleanup.local_model)
    if _STYLE_RANK.get(effective_style, 0) > _STYLE_RANK[cap]:
        log().info("cleanup style %r exceeds what the loaded model is trained for "
                   "(cap=%s); using %r", effective_style, cap, cap)
        effective_style = cap

    # Cleanup: spin up the bundled llama.cpp server on the fine-tuned Quill GGUF
    # and point the Formatter at its on-device /completion endpoint.
    from .local_llm import LocalLLMError, LocalLLMServer, resolve_ngl

    llm_server = None
    report = _state_dir() / "cleanup-state.json"

    def report_cleanup(state, error=None):
        try:
            report.parent.mkdir(parents=True, exist_ok=True)
            tmp = report.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"state": state, "error": error}), encoding="utf-8")
            tmp.replace(report)
        except OSError as e:
            log().warning("could not report cleanup state: %s", e)

    def start_cleanup():
        nonlocal llm_server
        report_cleanup("loading")
        ngl, reason = resolve_ngl(cfg.cleanup.local_accel, cfg.cleanup.local_ngl)
        log().info("cleanup acceleration: %s", reason)
        server = LocalLLMServer(
            binary=cfg.cleanup.local_bin, model_path=cfg.cleanup.local_model,
            port=cfg.cleanup.local_port, n_gpu_layers=ngl, ctx=cfg.cleanup.local_ctx,
            threads=cfg.cleanup.local_threads,
        )
        try:
            server.start()
        except (LocalLLMError, OSError) as e:
            server.stop()
            report_cleanup("error", str(e))
            log().warning("cleanup unavailable: %s", e)
            return None
        llm_server = server
        formatter = Formatter(
            completion_url=server.completion_url, timeout_sec=cfg.cleanup.timeout_sec,
            max_tokens=cfg.cleanup.max_tokens, temperature=cfg.cleanup.temperature,
            style=effective_style,
        )
        report_cleanup("loaded")
        return formatter

    formatter = start_cleanup() if cfg.cleanup.enabled else None
    if not cfg.cleanup.enabled:
        report_cleanup("unloaded")

    try:
        output = make_backend(
            cfg.output.backend,
            terminal_aware=cfg.output.terminal_paste_aware,
            force_terminal=cfg.output.force_terminal_paste,
        )
        output_name = output.name
    except RuntimeError as e:
        log().error("output backend init failed: %s", e)
        _record_fail(e, "output")
        whisper.stop()
        if llm_server:
            llm_server.stop()
        return 3

    indicator = make_indicator(cfg.indicator.mode, cfg.indicator.floating)
    indicator.start()

    history = History(_history_path(), max_entries=cfg.history.max_entries) \
        if cfg.history.enabled \
        else _NullHistory()

    from .audiostore import AudioStore
    audio_store = AudioStore(_audio_dir(), max_files=50) if cfg.history.enabled else None

    pipeline = Pipeline(cfg, whisper, formatter, output, indicator, history, audio_store)

    # Wayland's evdev backend needs to clear the compositor's "key held"
    # state after ungrab — see EvdevHotkeyListener docstring. Pass the
    # output backend's release_key if it has one.
    release_injector = getattr(output, "release_key", None)

    try:
        listener = make_listener(
            cfg.hotkey.key,
            cfg.hotkey.backend,
            pipeline.on_press,
            pipeline.on_release,
            release_injector=release_injector,
        )
    except (ValueError, RuntimeError, ImportError) as e:
        log().error("hotkey listener init failed: %s", e)
        _record_fail(e, "hotkey")
        _notify_setup_error("hotkey setup failed", str(e))
        indicator.stop()
        whisper.stop()
        if llm_server:
            llm_server.stop()
        return 4
    pipeline.set_listener_pre_erase(listener.requires_pre_erase())

    stop = threading.Event()

    def _handle_signal(signum, _frame):
        log().info("signal %d -> shutting down", signum)
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    if hasattr(signal, "SIGHUP"):       # Unix-only; absent on Windows
        signal.signal(signal.SIGHUP, _handle_signal)

    try:
        listener.start()
    except (RuntimeError, OSError, ImportError) as e:
        # On Wayland, evdev needs the user in the 'input' group. The error
        # message tells you how to fix it — surface it as a notification
        # so autostart-launched daemons aren't silently dead.
        log().error("hotkey listener start failed: %s", e)
        _record_fail(e, "hotkey")
        _notify_setup_error("hotkey setup needed", str(e))
        pipeline.shutdown()
        indicator.stop()
        whisper.stop()
        if llm_server:
            llm_server.stop()
        return 5

    # Dictation API for other apps on the LAN (Linux, opt-in). It shares the
    # loaded models and transcribe pool; a failure here never stops dictation.
    from .api_setup import start_api
    from .engine import Engine
    engine = Engine(cfg, whisper, pipeline.transcribe_pool, lambda: pipeline.formatter,
                    history, style_cap=cap)
    api = start_api(cfg, engine, __version__, _state_dir())

    write_readiness(
        ok=True, session=session, de=de,
        output_backend=output_name, hotkey_backend=hotkey_backend,
    )
    indicator.notify(
        "Quobi",
        f"Ready — {cfg.hotkey.mode} {cfg.hotkey.key} to dictate",
    )
    log().info(
        "ready. hotkey=%s mode=%s output=%s/%s cleanup=%s overlay=%s api=%s",
        cfg.hotkey.key, cfg.hotkey.mode, output.name, cfg.output.mode,
        "on" if formatter else "off",
        "on" if cfg.indicator.floating else "off",
        f"on ({'https' if cfg.api.tls else 'http'}, port {api.port})" if api else "off",
    )

    try:
        # Only the cleanup preference is live. Keep the keyboard and speech
        # recognizer running during both model loading and unloading.
        last_version = None
        while not stop.wait(0.4):
            if llm_server and not llm_server.running:
                pipeline.set_formatter(None)
                llm_server = None
                report_cleanup("error", "The cleanup server exited. Load it again.")
            try:
                version = cfg.config_path.stat().st_mtime_ns
                if version == last_version:
                    continue
                with cfg.config_path.open("rb") as config_file:
                    enabled = tomllib.load(config_file).get("cleanup", {}).get("enabled", True)
            except (OSError, ValueError):
                continue
            first_check = last_version is None
            last_version = version
            if enabled and llm_server is None and not (first_check and cfg.cleanup.enabled):
                pipeline.set_formatter(start_cleanup())
            elif not enabled and llm_server is not None:
                report_cleanup("unloading")
                pipeline.set_formatter(None)
                llm_server.stop()
                llm_server = None
                report_cleanup("unloaded")
            elif not enabled:
                report_cleanup("unloaded")
    finally:
        if api:
            api.stop()
        listener.stop()
        pipeline.shutdown()
        indicator.stop()
        whisper.stop()
        if llm_server:
            llm_server.stop()
    return 0


class _NullHistory:
    """Used when history is disabled — same shape, no I/O."""

    def append(self, *_a, **_kw) -> None:  # pragma: no cover
        return None


if __name__ == "__main__":
    sys.exit(main())
