"""Where to cut a long recording.

Pieces are transcribed while the user is still talking, so the text is ready soon
after they stop. A cut in the middle of a word garbles it, and a sliver left at
the end gets heard as "Mm-hmm" or "Yeah", so cut in the quietest spot of a
six-second span and never leave less than MIN_TAIL_SEC behind.
"""
from __future__ import annotations

import numpy as np

MIN_TAIL_SEC = 2.0
_QUIET_SEC = 0.3  # length of the pause to look for


def cut_threshold(rate: int, min_sec: float) -> int:
    """Frames needed before a cut is considered."""
    return int((2 * min_sec + MIN_TAIL_SEC) * rate)


def quiet_cut(mono: np.ndarray, rate: int, min_sec: float) -> int | None:
    """Frame at which to cut `mono`, between min_sec and 2 * min_sec in the
    middle of the quietest stretch, or None while it is too short to cut."""
    if len(mono) <= cut_threshold(rate, min_sec):
        return None
    lo, hi = int(min_sec * rate), int(2 * min_sec * rate)
    win = max(1, int(_QUIET_SEC * rate))
    total = np.concatenate(([0.0], np.cumsum(np.abs(mono[lo:hi].astype(np.float64)))))
    return lo + int(np.argmin(total[win:] - total[:-win])) + win // 2
