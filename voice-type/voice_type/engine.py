"""Headless Quobi engine for the dictation API: WAV or text in, cleaned text out.

Reuses the daemon's loaded speech recognizer, its transcribe worker pool and the
current cleanup formatter, so API requests and hotkey dictations share one set
of models and run side by side. Nothing here records audio, pastes text or
touches the indicator, and API audio is never written to disk.
"""
from __future__ import annotations

import io
import struct
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from .chunking import quiet_cut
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
    """Parse a PCM WAV: ((channels, sample_width, rate), frames, n_frames).

    Reads the RIFF chunks itself rather than trusting the header sizes:
    WAVs streamed to a pipe (arecord, ffmpeg) can't seek back to fill them in
    and carry placeholders (0 or 0xFFFFFFFF). The frame count always comes
    from the audio actually sent."""
    b = wav_bytes
    if len(b) < 12 or b[0:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise AudioError("not a WAV file (expected a RIFF/WAVE header)")
    pos, fmt, frames = 12, None, None
    while pos + 8 <= len(b):
        cid = b[pos:pos + 4]
        size = struct.unpack("<I", b[pos + 4:pos + 8])[0]
        body = pos + 8
        if cid == b"fmt ":
            if size < 16 or body + 16 > len(b):
                raise AudioError("the WAV's format chunk is truncated")
            tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", b[body:body + 16])
            if tag not in (1, 0xFFFE):
                raise AudioError("expected PCM WAV audio")
            fmt = (channels, bits // 8, rate)
        elif cid == b"data":
            if fmt is None:
                raise AudioError("the WAV has no format chunk before its audio")
            end = len(b) if size in (0, 0xFFFFFFFF) or body + size > len(b) else body + size
            frames = b[body:end]
            break
        pos = body + size + (size & 1)
    if fmt is None or frames is None:
        raise AudioError("the WAV has no audio")
    channels, width, rate = fmt
    if width != 2:
        raise AudioError(f"expected 16-bit PCM WAV, got {width * 8}-bit")
    if channels <= 0 or rate <= 0:
        raise AudioError("the WAV's format is invalid")
    frame_size = channels * width
    n = len(frames) // frame_size
    if n <= 0:
        raise AudioError("the WAV has no audio")
    if n / rate > MAX_AUDIO_SEC:
        raise TooLong(f"audio is longer than {MAX_AUDIO_SEC} seconds")
    return fmt, frames[: n * frame_size], n


def _write_wav(params: tuple[int, int, int], frames: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        w.writeframes(frames)
    return out.getvalue()


def split_wav(wav_bytes: bytes, chunk_sec: float) -> tuple[list[bytes], float]:
    """Split a WAV at pauses, like the recorder does, keeping its own format so
    the pieces interleave with hotkey chunks. Returns (chunks, seconds)."""
    import numpy as np
    params, frames, nframes = _read_wav(wav_bytes)
    channels, width, rate = params
    frame_size = channels * width
    mono = np.frombuffer(frames, dtype=np.int16).reshape(-1, channels).mean(axis=1)
    chunks, start = [], 0
    while (cut := quiet_cut(mono[start:], rate, chunk_sec)) is not None:
        chunks.append(_write_wav(params, frames[start * frame_size:(start + cut) * frame_size]))
        start += cut
    chunks.append(_write_wav(params, frames[start * frame_size:]))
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
        timeout = self._cfg.transcribe.timeout_sec + 5
        parts: list[str] = []
        errors: list[str] = []
        # One chunk in flight at a time: the recognizer decodes serially anyway,
        # and this keeps the shared pool's queue short, so a hotkey chunk never
        # waits behind a whole uploaded clip.
        for i, c in enumerate(chunks):
            try:
                parts.append(self._pool.submit(self._transcriber.transcribe, c).result(timeout=timeout))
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
        if text.strip():  # filler-only clips ("Mm-hmm.") are the same as silence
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
