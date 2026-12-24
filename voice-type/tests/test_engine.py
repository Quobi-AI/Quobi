#!/usr/bin/env python3
"""Headless engine: audio or text in, Quobi-cleaned text out, shared with the
hotkey path's post-processing. No models, no devices: stub transcriber and
formatter, WAVs generated here.

Run:  .venv/bin/python tests/test_engine.py
"""
from __future__ import annotations

import io
import math
import struct
import sys
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_type import engine as E  # noqa: E402
from voice_type import postprocess as PP  # noqa: E402
from voice_type.config import Config  # noqa: E402
from voice_type.format import FormatError  # noqa: E402
from voice_type.symbols import normalize_symbols  # noqa: E402
from voice_type.transcribe import TranscriptionError  # noqa: E402


def make_wav(seconds: float, rate: int = 16000, channels: int = 1,
             amplitude: int = 8000, width: int = 2) -> bytes:
    n = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        if width == 2:
            frames = bytearray()
            for i in range(n):
                v = int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
                frames += struct.pack("<h", v) * channels
            w.writeframes(bytes(frames))
        else:
            w.writeframes(b"\x80" * n * channels)
    return buf.getvalue()


class StubTranscriber:
    def __init__(self, text: str = "hello world", fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.calls = 0
        self._lock = threading.Lock()

    def transcribe(self, wav_bytes: bytes) -> str:
        with self._lock:
            self.calls += 1
        if self.fail:
            raise TranscriptionError("boom")
        return self.text


class StubFormatter:
    def __init__(self, fail: bool = False, out: str | None = None) -> None:
        self.fail = fail
        self.out = out
        self.styles: list[str | None] = []

    def clean(self, raw: str, style: str | None = None) -> str:
        self.styles.append(style)
        if self.fail:
            raise FormatError("down")
        if self.out is not None:
            return self.out
        return f"[{style}]{raw.upper()}"


class StubHistory:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def append(self, raw, cleaned, duration_sec, **kw) -> None:
        self.records.append({"raw": raw, "cleaned": cleaned,
                             "duration": duration_sec, **kw})


def make_engine(transcriber=None, formatter=None, cap="formatted",
                corrections="", style="tidy"):
    cfg = Config()
    cfg.personalize.style = style
    cfg.personalize.corrections = corrections
    hist = StubHistory()
    pool = ThreadPoolExecutor(max_workers=4)
    fmt = formatter
    eng = E.Engine(cfg, transcriber or StubTranscriber(), pool,
                   lambda: fmt, hist, style_cap=cap)
    return eng, hist


class SplitWavTest(unittest.TestCase):
    def test_split_wav_chunks_and_duration(self) -> None:
        # Where the cuts land is covered by test_chunking.py.
        chunks, dur = E.split_wav(make_wav(21.0), 6.0)
        self.assertGreater(len(chunks), 1)
        self.assertAlmostEqual(dur, 21.0, places=2)

    def test_split_wav_keeps_48k_stereo(self) -> None:
        chunks, _ = E.split_wav(make_wav(2.0, rate=48000, channels=2), 6.0)
        self.assertEqual(len(chunks), 1)
        with wave.open(io.BytesIO(chunks[0])) as w:
            self.assertEqual(w.getframerate(), 48000)
            self.assertEqual(w.getnchannels(), 2)

    def test_split_wav_rejects_non_wav(self) -> None:
        with self.assertRaises(E.AudioError):
            E.split_wav(b"hello", 6.0)

    def test_split_wav_rejects_8bit(self) -> None:
        with self.assertRaises(E.AudioError):
            E.split_wav(make_wav(1.0, width=1), 6.0)

    def test_split_wav_rejects_empty(self) -> None:
        with self.assertRaises(E.AudioError):
            E.split_wav(make_wav(0.0), 6.0)

    def test_split_wav_streamed_header_sizes(self) -> None:
        """arecord/ffmpeg writing to a pipe can't seek back, so the RIFF and
        data sizes are placeholders (0 or 0xFFFFFFFF). Use the real data."""
        real = make_wav(2.0)
        pcm = real[44:]
        for placeholder in (0, 0xFFFFFFFF):
            wav = (b"RIFF" + struct.pack("<I", placeholder) + b"WAVE"
                   + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
                   + b"LIST" + struct.pack("<I", 4) + b"INFO"
                   + b"data" + struct.pack("<I", placeholder) + pcm)
            chunks, dur = E.split_wav(wav, 6.0)
            self.assertAlmostEqual(dur, 2.0, places=2, msg=f"placeholder={placeholder:#x}")
            self.assertEqual(len(chunks), 1)
            self.assertGreater(E.mean_amplitude(wav), 4000)

    def test_split_wav_too_long_by_real_data(self) -> None:
        """A placeholder header can't hide audio over the limit."""
        frames = b"\x00\x00" * (16000 * 301)
        wav = (b"RIFF" + struct.pack("<I", 0) + b"WAVE"
               + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
               + b"data" + struct.pack("<I", 0) + frames)
        with self.assertRaises(E.TooLong):
            E.split_wav(wav, 6.0)

    def test_mean_amplitude(self) -> None:
        self.assertEqual(E.mean_amplitude(make_wav(1.0, amplitude=0)), 0.0)
        self.assertGreater(E.mean_amplitude(make_wav(1.0, amplitude=8000)), 4000)


class DictateTest(unittest.TestCase):
    def test_dictate_cleans_and_records_history(self) -> None:
        eng, hist = make_engine(formatter=StubFormatter())
        r = eng.dictate(make_wav(3.0), None, "t")
        self.assertEqual(r.text, "[tidy]HELLO WORLD")
        self.assertTrue(r.cleaned)
        self.assertEqual(r.raw, "hello world")
        self.assertEqual(len(hist.records), 1)
        rec = hist.records[0]
        self.assertEqual(rec["source"], "api")
        self.assertEqual(rec["client"], "t")
        self.assertEqual(rec.get("audio", ""), "")
        self.assertEqual(rec.get("status", "ok"), "ok")

    def test_dictate_transcribes_every_chunk_in_order(self) -> None:
        class Seq(StubTranscriber):
            def transcribe(self, wav_bytes):
                with wave.open(io.BytesIO(wav_bytes)) as w:
                    return f"n{w.getnframes()}"
        eng, _ = make_engine(transcriber=Seq())
        wav = make_wav(21.0)
        want = []
        for c in E.split_wav(wav, 6.0)[0]:
            with wave.open(io.BytesIO(c)) as w:
                want.append(f"n{w.getnframes()}")
        self.assertGreater(len(want), 1)
        self.assertEqual(eng.dictate(wav, None, "t").raw, " ".join(want))

    def test_dictate_style_capped(self) -> None:
        f = StubFormatter()
        eng, _ = make_engine(formatter=f, cap="verbatim")
        eng.dictate(make_wav(3.0), "formatted", "t")
        self.assertEqual(f.styles, ["verbatim"])

    def test_dictate_explicit_style_used(self) -> None:
        f = StubFormatter()
        eng, _ = make_engine(formatter=f)
        eng.dictate(make_wav(3.0), "formatted", "t")
        self.assertEqual(f.styles, ["formatted"])

    def test_dictate_unknown_style_raises_value_error(self) -> None:
        eng, _ = make_engine(formatter=StubFormatter())
        with self.assertRaises(ValueError):
            eng.dictate(make_wav(3.0), "shouty", "t")

    def test_dictate_silence_returns_empty_no_history(self) -> None:
        eng, hist = make_engine(transcriber=StubTranscriber("Thank you."),
                                formatter=StubFormatter())
        r = eng.dictate(make_wav(1.0, amplitude=0), None, "t")
        self.assertEqual(r.text, "")
        self.assertEqual(hist.records, [])

    def test_dictate_empty_transcript_returns_empty(self) -> None:
        eng, hist = make_engine(transcriber=StubTranscriber(""),
                                formatter=StubFormatter())
        r = eng.dictate(make_wav(2.0), None, "t")
        self.assertEqual((r.text, r.cleaned), ("", False))
        self.assertEqual(hist.records, [])

    def test_dictate_cleanup_unloaded(self) -> None:
        eng, _ = make_engine(formatter=None)
        r = eng.dictate(make_wav(3.0), None, "t")
        self.assertEqual(r.text, "hello world")
        self.assertFalse(r.cleaned)

    def test_dictate_cleanup_error_falls_back_to_raw(self) -> None:
        eng, _ = make_engine(formatter=StubFormatter(fail=True))
        r = eng.dictate(make_wav(3.0), None, "t")
        self.assertEqual(r.text, "hello world")
        self.assertFalse(r.cleaned)

    def test_dictate_all_chunks_fail(self) -> None:
        eng, hist = make_engine(transcriber=StubTranscriber(fail=True))
        with self.assertRaises(RuntimeError):
            eng.dictate(make_wav(3.0), None, "t")
        self.assertEqual(len(hist.records), 1)
        self.assertEqual(hist.records[0]["status"], "failed")
        self.assertEqual(hist.records[0]["source"], "api")

    def test_dictate_applies_corrections(self) -> None:
        eng, _ = make_engine(transcriber=StubTranscriber("ask cobi"),
                             corrections="Quobi: cobi")
        self.assertEqual(eng.dictate(make_wav(3.0), None, "t").text, "ask Quobi")

    def test_ready(self) -> None:
        eng, _ = make_engine(formatter=StubFormatter())
        self.assertEqual(eng.ready(), {"stt": "ready", "cleanup": "loaded"})
        eng2, _ = make_engine(formatter=None)
        self.assertEqual(eng2.ready()["cleanup"], "unloaded")


class FillerOnlyTest(unittest.TestCase):
    def test_filler_only_clip_is_empty_and_not_saved(self) -> None:
        class Mm(StubTranscriber):
            def transcribe(self, wav_bytes):
                return "Mm-hmm."

        hist = StubHistory()
        with ThreadPoolExecutor(max_workers=1) as pool:
            eng = E.Engine(Config(), Mm(), pool, lambda: None, hist, style_cap="formatted")
            self.assertEqual(eng.dictate(make_wav(3.0), None, "t").text, "")
        self.assertEqual(hist.records, [])


class SharedPoolTest(unittest.TestCase):
    def test_hotkey_chunk_not_starved_by_long_api_clip(self) -> None:
        """A hotkey chunk submitted while a long API clip is transcribing
        waits for at most about one API chunk, not the whole clip."""
        import time as _t

        class Serial(StubTranscriber):
            # Like ParakeetTranscriber: one decode at a time behind a lock.
            def __init__(self):
                super().__init__()
                self.decode_lock = threading.Lock()

            def transcribe(self, wav_bytes):
                with self.decode_lock:
                    _t.sleep(0.1)
                return "x"

        tr = Serial()
        cfg = Config()
        pool = ThreadPoolExecutor(max_workers=4)
        eng = E.Engine(cfg, tr, pool, lambda: None, StubHistory(), style_cap="formatted")
        api = threading.Thread(target=eng.dictate, args=(make_wav(60.0, amplitude=0), None, "t"))
        api.start()
        _t.sleep(0.15)
        t0 = _t.monotonic()
        pool.submit(tr.transcribe, b"hotkey").result(timeout=10)
        waited = _t.monotonic() - t0
        api.join()
        self.assertLess(waited, 0.45, f"hotkey chunk waited {waited:.2f}s")


class CleanTest(unittest.TestCase):
    def test_clean_records_kind_clean(self) -> None:
        eng, hist = make_engine(formatter=StubFormatter())
        r = eng.clean("some text", "verbatim", "my-app")
        self.assertEqual(r.text, "[verbatim]SOME TEXT")
        self.assertTrue(r.cleaned)
        rec = hist.records[0]
        self.assertEqual(rec["kind"], "clean")
        self.assertEqual(rec["source"], "api")
        self.assertEqual(rec["client"], "my-app")

    def test_clean_too_long(self) -> None:
        eng, _ = make_engine(formatter=StubFormatter())
        with self.assertRaises(E.TooLong):
            eng.clean("x" * (E.MAX_CLEAN_CHARS + 1), None, "t")


class PostprocessTest(unittest.TestCase):
    def test_postprocess_matches_hotkey_order(self) -> None:
        rules = PP.parse_corrections("Quobi: cobi")
        f = StubFormatter(out="cobi at example dot com")
        text, cleaned = PP.postprocess("raw", f, rules)
        expected = PP.apply_corrections(normalize_symbols("cobi at example dot com"), rules)
        self.assertEqual(text, expected)
        self.assertTrue(cleaned)

    def test_postprocess_empty_cleanup_is_not_cleaned(self) -> None:
        text, cleaned = PP.postprocess("raw words", StubFormatter(out=""), [])
        self.assertEqual(text, "raw words")
        self.assertFalse(cleaned)

    def test_pipeline_reexports_corrections(self) -> None:
        from voice_type import pipeline as P
        self.assertIs(P.parse_corrections, PP.parse_corrections)
        self.assertIs(P.apply_corrections, PP.apply_corrections)


if __name__ == "__main__":
    unittest.main()
