"""Find the lines of writing above an equation, to look up definitions there.

When ``1/2 m v^2 =`` has unknown letters, the values are usually written a few
lines higher (``v = 12``, ``m = 3``) - often without the extra '=' that would
have stored them. This module captures-and-cleans the area above the equation
and cuts it into single lines (and, on a line, separate pieces of writing),
nearest first, so each can be read and checked for a definition.

Everything stays in memory; nothing is written to disk.
"""

from __future__ import annotations

import numpy as np

from ink_cleanup import INK_THRESHOLD, find_blobs, ink_strength, render

MIN_LINE_GAP = 6       # blank pixel rows that separate two lines of writing
MIN_PIECE_GAP = 80     # blank pixel columns that separate two pieces on one line
MARGIN = 10


def _runs(flags: np.ndarray, min_gap: int) -> list[tuple[int, int]]:
    """[start, end) runs of True, merging runs separated by fewer than *min_gap* Falses."""
    runs: list[tuple[int, int]] = []
    start = None
    gap = 0
    for index, flag in enumerate(flags):
        if flag:
            if start is None:
                start = index
            gap = 0
            end = index + 1
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                runs.append((start, end))
                start = None
    if start is not None:
        runs.append((start, end))
    return runs


def writing_pieces(rgb: np.ndarray, max_pieces: int = 8,
                   max_width: int | None = None) -> list[np.ndarray]:
    """Clean dark-on-white images of each piece of writing: nearest line (the
    bottom one) first, and right to left within a line.

    *max_width* skips pieces wider than that: a definition such as ``v = 12``
    is short, and reading every long line of working costs ~1.5 s each.
    """
    strength = ink_strength(rgb)
    mask = strength > INK_THRESHOLD
    if not mask.any():
        return []
    labels, blobs = find_blobs(mask)
    keep = np.isin(labels, [b.label for b in blobs if not b.is_frame]) & mask
    if not keep.any():
        return []
    clean = render(strength, keep)
    pieces: list[np.ndarray] = []
    for top, bottom in reversed(_runs(keep.any(axis=1), MIN_LINE_GAP)):
        if bottom - top < 8:  # a stray dot or the tail of a letter
            continue
        row = keep[top:bottom]
        for left, right in reversed(_runs(row.any(axis=0), MIN_PIECE_GAP)):
            if right - left < 8 or (max_width and right - left > max_width):
                continue
            y0, y1 = max(0, top - MARGIN), min(rgb.shape[0], bottom + MARGIN)
            x0, x1 = max(0, left - MARGIN), min(rgb.shape[1], right + MARGIN)
            pieces.append(clean[y0:y1, x0:x1])
            if len(pieces) >= max_pieces:
                return pieces
    return pieces
