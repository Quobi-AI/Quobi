"""Headless Quobi engine for the dictation API: WAV or text in, cleaned text out.

Reuses the daemon's loaded speech recognizer, its transcribe worker pool and the
current cleanup formatter, so API requests and hotkey dictations share one set
of models and run side by side. Nothing here records audio, pastes text or
touches the indicator, and API audio is never written to disk.
"""
from __future__ import annotations

import io
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from .config import Config
from .format import Formatter
from .log import log
from .pipeline import _is_whisper_hallucination
from .postprocess import parse_corrections, postprocess

MAX_AUDIO_SEC = 300
MAX_CLEAN_CHARS = 12_000

# Editing latitude, least to most. A style above what the loaded model was
# trained for is clamped down to its cap.
_STYLE_RANK = {"verbatim": 0, "tidy": 1, "formatted": 2}

# Same thresholds as the hotkey path's hallucination filter (pipeline._finalize).
_HALLUCINATION_MAX_SEC = 2.5
_HALLUCINATION_MAX_AMP = 300.0


class AudioError(Exception):
    """The upload isn't a readable 16-bit PCM WAV."""


class TooLong(Exception):
    """Audio or text over the API's limit."""


@dataclass
class Result:
    text: str
    raw: str
    cleaned: bool
    ms: int


def _read_wav(wav_bytes: bytes) -> tuple[tuple[int, int, int], bytes, int]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            params = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            nframes = w.getnframes()
            if params[1] != 2:
                raise AudioError(f"expected 16-bit PCM WAV, got {params[1] * 8}-bit")
            if nframes <= 0 or params[2] <= 0:
                raise AudioError("the WAV has no audio")
            if nframes / params[2] > MAX_AUDIO_SEC:
                raise TooLong(f"audio is longer than {MAX_AUDIO_SEC} seconds")
            frames = w.readframes(nframes)
    except (wave.Error, EOFError) as e:
        raise AudioError(f"not a readable WAV: {e}") from e
    frame_size = params[0] * params[1]
    n = len(frames) // frame_size
    if n <= 0:
        raise AudioError("the WAV has no audio")
    return params, frames[: n * frame_size], n


def _write_wav(params: tuple[int, int, int], frames: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        w.writeframes(frames)
    return out.getvalue()


def split_wav(wav_bytes: bytes, chunk_sec: float) -> tuple[list[bytes], float]:
    """Split a WAV into chunk_sec pieces with the source's own format, so they
    interleave with hotkey chunks in the shared pool. Returns (chunks, seconds)."""
    params, frames, nframes = _read_wav(wav_bytes)
    channels, width, rate = params
    frame_size = channels * width
    per_chunk = max(1, int(chunk_sec * rate))
    chunks = [
        _write_wav(params, frames[i * frame_size:(i + per_chunk) * frame_size])
        for i in range(0, nframes, per_chunk)
    ]
    return chunks, nframes / rate


def mean_amplitude(wav_bytes: bytes) -> float:
    """Mean absolute int16 sample, on the recorder's scale (0 = silence)."""
    import numpy as np
    _, frames, _ = _read_wav(wav_bytes)
    samples = np.frombuffer(frames, dtype=np.int16)
    return float(np.abs(samples.astype(np.int32)).mean()) if samples.size else 0.0


class Engine:
    def __init__(
        self,
        cfg: Config,
        transcriber,
        pool: ThreadPoolExecutor,
        get_formatter: Callable[[], Formatter | None],
        history,
        style_cap: str,
    ) -> None:
        self._cfg = cfg
        self._transcriber = transcriber
        self._pool = pool
        self._get_formatter = get_formatter
        self._history = history
        self._style_cap = style_cap if style_cap in _STYLE_RANK else "formatted"
        self._corrections = parse_corrections(cfg.personalize.corrections)

    def _resolve_style(self, style: str | None) -> str:
        if style is None:
            style = self._cfg.personalize.style
            if style not in _STYLE_RANK:
                style = "tidy"
        elif style not in _STYLE_RANK:
            raise ValueError(f"unknown style {style!r}; use verbatim, tidy or formatted")
        if _STYLE_RANK[style] > _STYLE_RANK[self._style_cap]:
            style = self._style_cap
        return style

    def ready(self) -> dict:
        return {
            "stt": "ready",
            "cleanup": "loaded" if self._get_formatter() is not None else "unloaded",
        }

    def dictate(self, wav_bytes: bytes, style: str | None, client: str) -> Result:
        t0 = time.monotonic()
        style = self._resolve_style(style)
        chunks, duration = split_wav(wav_bytes, self._cfg.audio.chunk_sec)
        futures = [self._pool.submit(self._transcriber.transcribe, c) for c in chunks]
        timeout = self._cfg.transcribe.timeout_sec + 5
        parts: list[str] = []
        errors: list[str] = []
        for i, f in enumerate(futures):
            try:
                parts.append(f.result(timeout=timeout))
            except Exception as e:  # noqa: BLE001
                log().error("api chunk %d failed: %s", i, e)
                errors.append(str(e))
        raw = " ".join(p for p in parts if p).strip()

        def ms() -> int:
            return int((time.monotonic() - t0) * 1000)

        if not raw:
            if errors:
                self._history.append(
                    "", "", duration, status="failed", error=errors[0],
                    source="api", client=client,
                )
                raise RuntimeError(f"transcription failed: {errors[0]}")
            return Result("", "", False, ms())

        if (duration < _HALLUCINATION_MAX_SEC
                and mean_amplitude(wav_bytes) < _HALLUCINATION_MAX_AMP
                and _is_whisper_hallucination(raw)):
            log().info("api: suppressed hallucination on near-silent clip (%.2fs)", duration)
            return Result("", "", False, ms())

        text, cleaned = postprocess(raw, self._get_formatter(), self._corrections, style)
        self._history.append(raw, text, duration, source="api", client=client)
        return Result(text, raw, cleaned, ms())

    def clean(self, text: str, style: str | None, client: str) -> Result:
        t0 = time.monotonic()
        if len(text) > MAX_CLEAN_CHARS:
            raise TooLong(f"text is longer than {MAX_CLEAN_CHARS} characters")
        style = self._resolve_style(style)
        raw = text.strip()
        if not raw:
            return Result("", "", False, int((time.monotonic() - t0) * 1000))
        out, cleaned = postprocess(raw, self._get_formatter(), self._corrections, style)
        self._history.append(raw, out, 0, kind="clean", source="api", client=client)
        return Result(out, raw, cleaned, int((time.monotonic() - t0) * 1000))
