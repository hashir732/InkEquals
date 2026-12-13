"""Turn a raw OneNote crop into a clean single-equation image for the OCR models.

A real crop is messy: dark or light theme, white/red/pink/green ink, ruled
lines and a margin line, the lines of working above and below, answer boxes,
and sometimes a second equation further left on the same row. Formula models
expect one equation in dark ink on white, so this module:

1. measures every pixel's distance from the background colour, which turns any
   theme and any ink colour into dark ink on white;
2. removes ruled lines and the margin line (full-width 1-colour rows/columns);
3. keeps only the equation that ends at the pointer: the writing at the height
   of the '=' the user just drew, plus the numerators and denominators of
   fractions whose bar sits on that line. Boxes, neighbouring lines and
   anything beyond a wide horizontal gap are dropped.

Everything happens in memory on numpy arrays; nothing is written to disk.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

try:  # pragma: no cover - optional until requirements are installed
    from scipy import ndimage
except ImportError:  # pragma: no cover
    ndimage = None  # type: ignore[assignment]

INK_THRESHOLD = 70        # colour distance from the background that counts as ink
RULE_MATCH = 24           # colour distance that counts as "the rule line's colour"
RULE_COVERAGE = 0.5       # a row/column this full of one colour is a ruled line


@dataclass
class Blob:
    """One connected piece of ink."""

    label: int
    top: int
    bottom: int           # exclusive
    left: int
    right: int            # exclusive
    pixels: int

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def cx(self) -> float:
        return (self.left + self.right) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def is_bar(self) -> bool:
        """Flat stroke: a fraction bar, a minus sign or one bar of '='."""
        return self.width >= 12 and self.width >= 2.2 * self.height

    @property
    def is_frame(self) -> bool:
        """A hand-drawn box (or long underline) around earlier working."""
        area = max(1, self.width * self.height)
        return self.width > 120 and self.height > 30 and self.pixels / area < 0.12


# ---------------------------------------------------------------- colours
def background_colour(rgb: np.ndarray) -> np.ndarray:
    """Most common colour on the crop's border (the page itself)."""
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]]).reshape(-1, 3)
    colours, counts = np.unique(border, axis=0, return_counts=True)
    return colours[counts.argmax()].astype(np.int16)


def colour_distance(rgb: np.ndarray, colour) -> np.ndarray:
    return np.abs(rgb.astype(np.int16) - np.asarray(colour, dtype=np.int16)).max(axis=2)


def remove_rule_lines(rgb: np.ndarray, background: np.ndarray) -> np.ndarray:
    """Paint ruled lines and the margin line with the background colour.

    A ruled line is a row (or column) where most pixels share one colour that
    is not the background. Only pixels of that colour are repainted, so ink
    that crosses the line survives.
    """
    out = rgb.copy()
    not_bg = colour_distance(rgb, background) > 8
    for axis in (0, 1):  # 0: rows, 1: columns
        coverage = not_bg.mean(axis=1 - axis)
        for index in np.nonzero(coverage >= RULE_COVERAGE)[0]:
            line = out[index] if axis == 0 else out[:, index]
            pixels = line[not_bg[index] if axis == 0 else not_bg[:, index]]
            if pixels.size == 0:
                continue
            values, counts = np.unique(pixels.reshape(-1, 3), axis=0, return_counts=True)
            rule_colour = values[counts.argmax()]
            match = colour_distance(line[None], rule_colour)[0] <= RULE_MATCH
            line[match] = background
    return out


def ink_strength(rgb: np.ndarray) -> np.ndarray:
    """0 = page, larger = more ink, whatever the theme or ink colour."""
    background = background_colour(rgb)
    cleaned = remove_rule_lines(rgb, background)
    return colour_distance(cleaned, background)


def render(strength: np.ndarray, keep: np.ndarray | None = None) -> np.ndarray:
    """Dark ink on white, as an RGB uint8 array."""
    level = np.clip((strength.astype(np.float32) - 30.0) * (255.0 / 140.0), 0, 255)
    if keep is not None:
        level = np.where(keep, level, 0)
    gray = (255 - level).astype(np.uint8)
    return np.repeat(gray[:, :, None], 3, axis=2)


# ---------------------------------------------------------------- isolation
def find_blobs(mask: np.ndarray) -> tuple[np.ndarray, list[Blob]]:
    """Label ink after a small dilation so broken pen strokes join up."""
    joined = ndimage.binary_dilation(mask, iterations=2)
    labels, count = ndimage.label(joined, structure=np.ones((3, 3), dtype=bool))
    blobs = []
    for index, box in enumerate(ndimage.find_objects(labels), start=1):
        if box is None:
            continue
        pixels = int((mask[box] & (labels[box] == index)).sum())
        if pixels < 6:  # specks
            continue
        blobs.append(Blob(index, box[0].start, box[0].stop, box[1].start, box[1].stop, pixels))
    return labels, blobs


def find_trigger_equals(blobs: list[Blob], focus: tuple[int, int]) -> tuple[float, set[int]]:
    """The '=' just drawn at the pointer: (bar spacing, labels of its two bars).

    The spacing is the scale for everything else. Defaults to 12 px with no
    trigger bars when no '=' is found next to the pointer.
    """
    fx, fy = focus
    bars = [b for b in blobs if b.is_bar and b.right >= fx - 70 and abs(b.cy - fy) < 40]
    bars.sort(key=lambda b: (-b.right, abs(b.cy - fy)))
    for i, first in enumerate(bars):
        for second in bars[i + 1:]:
            gap = abs(first.cy - second.cy)
            overlap = min(first.right, second.right) - max(first.left, second.left)
            similar = min(first.width, second.width) >= 0.5 * max(first.width, second.width)
            if 4 <= gap <= 40 and overlap > 0 and similar:
                return gap, {first.label, second.label}
    return 12.0, set()


def select_equation(blobs: list[Blob], focus: tuple[int, int]) -> list[Blob]:
    """Pick the blobs that make up the equation ending at *focus*."""
    fx, fy = focus
    d, trigger = find_trigger_equals(blobs, focus)
    candidates = [b for b in blobs if not b.is_frame]

    # 1. The line itself: anything crossing the band around the '='.
    band_top, band_bottom = fy - 1.6 * d, fy + 0.8 * d
    line = [b for b in candidates if b.top <= band_bottom and b.bottom >= band_top]
    if not line:
        return []
    # A tall stroke through several rows (a divider, a long bracket, a margin
    # line drawn by hand) is not part of the equation: left in, it would stretch
    # the line over every row it crosses and pull their working in too.
    heights = sorted(b.height for b in line if not b.is_bar)
    if heights:
        typical = heights[len(heights) // 2]
        too_tall = max(2.5 * typical, 6 * d)
        line = [b for b in line if b.height <= too_tall]
        candidates = [b for b in candidates if b.height <= too_tall]
        if not line:
            return []
    line_top = min(b.top for b in line)
    line_bottom = max(b.bottom for b in line)
    chosen = {b.label: b for b in line}

    # 2. Same-line extras (superscripts, tall brackets) that mostly sit on the line.
    for b in candidates:
        if b.label in chosen:
            continue
        overlap = min(b.bottom, line_bottom) - max(b.top, line_top)
        if overlap >= 0.3 * b.height:
            chosen[b.label] = b

    # 2b. Exponents and subscripts: a smaller piece just right of a character on
    #     the line, overlapping its upper (x^2) or lower (v_0) half. A raised
    #     '2' can sit almost entirely above the line, so step 2 alone misses it.
    bases = [b for b in chosen.values() if not b.is_bar and b.label not in trigger]
    for b in candidates:
        if b.label in chosen or b.is_bar:
            continue
        for base in bases:
            beside = base.left + 0.3 * base.width <= b.left <= base.right + 2 * d
            if not beside or b.height > base.height:
                continue
            # must overlap the base's upper (or lower) half, not just sit near it:
            # writing on the next line is close but does not overlap
            raised = base.top <= b.bottom <= base.cy and b.top >= base.top - base.height
            lowered = base.cy <= b.top <= base.bottom and b.bottom <= base.bottom + base.height
            if raised or lowered:
                chosen[b.label] = b
                break

    # 3. Fractions: a bar on the line with writing both above and below it
    #    (the '=' just drawn and minus signs have nothing on one side). Take
    #    the numerator and denominator, and the rest of their rows (nested too).
    reach = 2.6 * d

    def stacked(bar: Blob, b: Blob, above: bool) -> bool:
        overlap = min(b.right, bar.right + 6) - max(b.left, bar.left - 6)
        if b is bar or overlap < 0.5 * b.width or b.height > 6 * d:
            return False
        gap = bar.top - b.bottom if above else b.top - bar.bottom
        return -2 <= gap <= reach and ((b.cy < bar.cy) == above)

    done_bars: set[int] = set()
    changed = True
    while changed:
        changed = False
        for bar in [b for b in chosen.values() if b.is_bar and b.width >= 1.8 * d
                    and b.label not in trigger and b.label not in done_bars]:
            ups = [b for b in candidates if stacked(bar, b, above=True)]
            downs = [b for b in candidates if stacked(bar, b, above=False)]
            if not ups or not downs:
                continue
            done_bars.add(bar.label)
            span_left, span_right = bar.left - 2 * d, bar.right + 2 * d
            for piece in ups + downs:
                for b in candidates:
                    if b.label in chosen and b is not piece:
                        continue
                    same_row = min(b.bottom, piece.bottom) - max(b.top, piece.top) >= 0.5 * b.height
                    inside = min(b.right, span_right) - max(b.left, span_left) > 0
                    if b is piece or (same_row and inside):
                        if b.label not in chosen:
                            chosen[b.label] = b
                            changed = True

    # 4. Walk left from the pointer; stop at a gap wider than a few characters.
    pieces = sorted(chosen.values(), key=lambda b: b.right, reverse=True)
    max_gap = max(80.0, 8 * d)
    kept: list[Blob] = []
    frontier = None
    for b in pieces:
        if frontier is not None and frontier - b.right > max_gap:
            break
        kept.append(b)
        frontier = b.left if frontier is None else min(frontier, b.left)
    return kept


def _find_drawn_equals(rgb: np.ndarray, focus: tuple[int, int], reach: tuple[int, int] = (90, 70)):
    """The two bars of the '=' drawn near *focus*: (labels, strength, first, second) or None."""
    if ndimage is None:
        return None
    strength = ink_strength(rgb)
    mask = strength > INK_THRESHOLD
    if not mask.any():
        return None
    # No dilation here: a tightly written '=' (bars ~9 px apart) would merge into one blob.
    labels, _count = ndimage.label(mask, structure=np.ones((3, 3), dtype=bool))
    blobs = [Blob(i, box[0].start, box[0].stop, box[1].start, box[1].stop,
                  int((labels[box] == i).sum()))
             for i, box in enumerate(ndimage.find_objects(labels), start=1) if box is not None]
    fx, fy = focus
    bars = [b for b in blobs if b.is_bar and abs(b.right - fx) <= reach[0] and abs(b.cy - fy) <= reach[1]]
    best = None
    for i, first in enumerate(bars):
        for second in bars[i + 1:]:
            gap = abs(first.cy - second.cy)
            overlap = min(first.right, second.right) - max(first.left, second.left)
            similar = min(first.width, second.width) >= 0.5 * max(first.width, second.width)
            if 4 <= gap <= 40 and overlap > 0 and similar:
                right = max(first.right, second.right) - 1
                middle = (first.cy + second.cy) / 2
                distance = abs(right - fx) + abs(middle - fy)
                if best is None or distance < best[0]:
                    best = (distance, first, second)
    return None if best is None else (labels, strength, best[1], best[2])


def locate_equals(rgb: np.ndarray, focus: tuple[int, int],
                  reach: tuple[int, int] = (90, 70)) -> tuple[int, int] | None:
    """Where the '=' near *focus* is actually drawn: (right edge, vertical middle).

    The pen's reported position can sit tens of pixels away from the ink
    OneNote draws, so the paste is aligned to the ink found in the screenshot.
    None when no '=' is found.
    """
    found = _find_drawn_equals(rgb, focus, reach)
    if found is None:
        return None
    _labels, _strength, first, second = found
    return max(first.right, second.right) - 1, round((first.cy + second.cy) / 2)


def equals_ink_colour(rgb: np.ndarray, focus: tuple[int, int]) -> tuple[int, int, int] | None:
    """The colour of the pen the '=' was drawn with, as shown on screen.

    Uses the solid middle of the strokes (the strongest half of the pixels),
    not their anti-aliased edges, which blend into the page. None when no '='
    is found.
    """
    found = _find_drawn_equals(rgb, focus)
    if found is None:
        return None
    labels, strength, first, second = found
    stroke = np.isin(labels, [first.label, second.label])
    if stroke.sum() < 6:
        return None
    core = stroke & (strength >= np.percentile(strength[stroke], 50))
    colour = np.median(rgb[core].reshape(-1, 3), axis=0)
    return tuple(int(round(c)) for c in colour)


def measure_writing_height(rgb: np.ndarray, focus: tuple[int, int] | None = None) -> float | None:
    """Typical height in pixels of the handwritten characters on the '=' line.

    Used to paste the answer at the same size as the writing. Ignores bars
    (the '=', minus signs, fraction bars), boxes and fraction parts above or
    below the line. None when nothing measurable is found.
    """
    if ndimage is None:
        return None
    height, width = rgb.shape[:2]
    if focus is None:
        focus = (width - 1, height // 2)
    mask = ink_strength(rgb) > INK_THRESHOLD
    if not mask.any():
        return None
    _, blobs = find_blobs(mask)
    d, trigger = find_trigger_equals(blobs, focus)
    fy = focus[1]
    band_top, band_bottom = fy - 1.6 * d, fy + 0.8 * d
    heights = [b.height - 4 for b in blobs  # -4: undo the 2 px dilation on each side
               if b.top <= band_bottom and b.bottom >= band_top
               and b.label not in trigger and not b.is_bar and not b.is_frame
               and b.height >= 1.2 * d]
    if not heights:
        return None
    return float(np.median(heights))


# ---------------------------------------------------------------- entry point
def clean_crop(rgb: np.ndarray, focus: tuple[int, int] | None = None, margin: int = 12) -> np.ndarray:
    """Raw RGB crop -> dark-on-white RGB of just the equation at *focus*.

    *focus* is the pointer position inside the crop (the pen tip after the '=').
    Without it, the pointer is assumed at the right edge, half-way down, which
    is where capture.py puts it unless the crop was clamped at a screen edge.
    Falls back to colour cleanup only if no equation can be isolated.
    """
    height, width = rgb.shape[:2]
    if focus is None:
        focus = (width - 1, height // 2)
    strength = ink_strength(rgb)
    mask = strength > INK_THRESHOLD
    if ndimage is None or not mask.any():
        return render(strength)

    labels, blobs = find_blobs(mask)
    chosen = select_equation(blobs, focus)
    if not chosen:
        log.debug("Could not isolate an equation at %s; using the whole crop", focus)
        return render(strength)
    keep = np.isin(labels, [b.label for b in chosen])
    top = max(0, min(b.top for b in chosen) - margin)
    bottom = min(height, max(b.bottom for b in chosen) + margin)
    left = max(0, min(b.left for b in chosen) - margin)
    right = min(width, max(b.right for b in chosen) + margin)
    return render(strength, keep)[top:bottom, left:right]
