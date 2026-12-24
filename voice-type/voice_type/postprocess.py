"""Text post-processing shared by every way into Quobi (hotkey and API):
cleanup model -> spoken-symbol normalization -> personal corrections."""
from __future__ import annotations

import re
import time

from .format import FormatError, Formatter
from .log import log
from .symbols import normalize_symbols


# A sentence that is nothing but a hesitation sound: "Mm-hmm." "Um?" "uh".
# Parakeet often hears one in the silent sliver at the end of a recording.
# Only sounds, never words: "Yeah." and "Okay." can be the actual answer. "Uh-uh"
# and "Mm-mm" mean no, and all-caps ("MM.", "UM.") is an abbreviation.
_FILLER = r"(?:[Mm]+[- ]?h+m+|[Hh]+m+(?:[- ]?h+m+)?|[Uu]+h+[- ]?h+u+h+|[Uu]+[hm]+|[Mm]m*|[Ee]rm+)"
_FILLER_SENTENCE_RE = re.compile(rf"(?:^|(?<=[.?!])[ \t]*(?<=\s)){_FILLER}(?:[.?!]+(?=\s|$)|$)")


def drop_filler_sentences(text: str) -> str:
    """Remove filler-only sentences. Filler inside a sentence is left alone."""
    out = _FILLER_SENTENCE_RE.sub("", text)
    return out if out == text else re.sub(r"[ \t]+(?=\n|$)", "", re.sub(r"[ \t]{2,}", " ", out)).strip()


def parse_corrections(text: str) -> list[tuple[str, list[str]]]:
    """Parse the corrections config into (target, [variants]) rules.

    Format: one rule per line, "Target: variant1, variant2, ...".
    e.g.  "Quobi: cobi, kobe, coby"
    """
    rules: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        target, rest = line.split(":", 1)
        target = target.strip()
        variants = [v.strip() for v in rest.split(",") if v.strip()]
        if target and variants:
            rules.append((target, variants))
    return rules


def apply_corrections(text: str, rules: list[tuple[str, list[str]]]) -> str:
    """Replace each variant (case-insensitive, whole-word, multi-word aware)
    with its target spelling. Deterministic — this is what reliably fixes
    mis-heard names and terms."""
    for target, variants in rules:
        # longest first so multi-word variants win over their sub-words
        for v in sorted(variants, key=len, reverse=True):
            parts = [re.escape(w) for w in v.split()]
            pattern = r"\b" + r"\s+".join(parts) + r"\b"
            text = re.sub(pattern, target, text, flags=re.IGNORECASE)
    return text


def postprocess(
    raw: str,
    formatter: Formatter | None,
    corrections: list[tuple[str, list[str]]],
    style: str | None = None,
) -> tuple[str, bool]:
    """Turn a raw transcript into final text. Returns (text, cleaned), where
    `cleaned` is True only when the cleanup model ran and returned text.
    `style=None` keeps the formatter's own configured style."""
    cleaned = raw
    did_clean = False
    if formatter is not None:
        t1 = time.monotonic()
        try:
            polished = formatter.clean(raw) if style is None else formatter.clean(raw, style=style)
            if polished:
                cleaned = polished
                did_clean = True
        except FormatError as e:
            log().warning("cleanup failed (%s); using raw transcript", e)
        log().info("cleanup %.2fs -> %dch", time.monotonic() - t1, len(cleaned))

    cleaned = drop_filler_sentences(cleaned)

    # Deterministic spoken-symbol normalization — fill in @ / . / newlines
    # that the cleanup model may have left literal (model-independent).
    normalized = normalize_symbols(cleaned)
    if normalized != cleaned:
        log().debug("symbols normalized")
        cleaned = normalized

    # Deterministic corrections — fix mis-heard names/terms regardless of what
    # the recognizer heard or the cleanup model preserved.
    if corrections:
        corrected = apply_corrections(cleaned, corrections)
        if corrected != cleaned:
            log().debug("corrections applied")
            cleaned = corrected
    return cleaned, did_clean
