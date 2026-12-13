"""Stylus stroke tracking and '=' sign recognition (Mode A: auto_pen_up).

Windows maps pen input to mouse events for desktop hooks, so a single
``pynput`` mouse listener sees Surface Pen strokes: pen-down is a left press,
pen-up a left release. Each stroke is reduced to a bounding box; two short,
flat, vertically stacked boxes written in quick succession are an '=' sign.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

log = logging.getLogger(__name__)

try:  # pragma: no cover - optional until requirements are installed
    from pynput import mouse
except ImportError:  # pragma: no cover
    mouse = None  # type: ignore[assignment]


@dataclass
class Stroke:
    """Bounding box and timing of one pen-down/pen-up stroke."""

    x_min: int
    y_min: int
    x_max: int
    y_max: int
    t_start: float
    t_end: float = 0.0
    points: int = 1

    @classmethod
    def started_at(cls, x: int, y: int, now: float | None = None) -> "Stroke":
        now = time.monotonic() if now is None else now
        return cls(x_min=x, y_min=y, x_max=x, y_max=y, t_start=now)

    def extend(self, x: int, y: int) -> None:
        self.x_min = min(self.x_min, x)
        self.x_max = max(self.x_max, x)
        self.y_min = min(self.y_min, y)
        self.y_max = max(self.y_max, y)
        self.points += 1

    def finish(self, x: int, y: int, now: float | None = None) -> "Stroke":
        self.extend(x, y)
        self.t_end = time.monotonic() if now is None else now
        return self

    @property
    def width(self) -> int:
        return self.x_max - self.x_min

    @property
    def height(self) -> int:
        return self.y_max - self.y_min

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x_min + self.x_max) / 2.0, (self.y_min + self.y_max) / 2.0)

    @property
    def duration_ms(self) -> float:
        return max(0.0, (self.t_end - self.t_start) * 1000.0)


@dataclass(frozen=True)
class EqualsAnchor:
    """Where the '=' was drawn, in screen pixels.

    The pen keeps moving after it lifts, so by the time a solve runs the pointer
    is somewhere else. Capture and paste use these fixed points instead.
    """

    right: int        # right edge of the '=' (the equation ends here)
    lower_y: int      # height of the lower bar (where the pen lifted)
    middle_y: int     # vertical middle of the '=' (where the answer goes)

    @classmethod
    def from_strokes(cls, first: Stroke, second: Stroke) -> "EqualsAnchor":
        lower = max(first.center[1], second.center[1])
        middle = (first.center[1] + second.center[1]) / 2.0
        return cls(right=max(first.x_max, second.x_max), lower_y=round(lower), middle_y=round(middle))

    @property
    def capture_point(self) -> tuple[int, int]:
        return self.right + 2, self.lower_y

    @property
    def paste_point(self) -> tuple[int, int]:
        return self.right, self.middle_y


class EqualsDetector:
    """Feed pointer events in, get a debounced callback when '=' is written."""

    def __init__(
        self,
        detector_cfg: dict[str, Any],
        on_equals: Callable[[Stroke, Stroke], None],
        gate: Callable[[], bool] | None = None,
    ) -> None:
        self.cfg = detector_cfg
        self.on_equals = on_equals
        self.gate = gate or (lambda: True)
        self._lock = threading.RLock()
        self._current: Stroke | None = None
        self._previous: Stroke | None = None
        self._timer: threading.Timer | None = None

    # ------------------------------------------------------------ geometry
    def is_equals_pair(self, first: Stroke, second: Stroke) -> bool:
        """Two bars stacked vertically, close together, written back to back."""
        return self.why_not_equals(first, second) is None

    def bar_problem(self, stroke: Stroke) -> str | None:
        """Why one stroke is not an '=' bar, or None if it is."""
        cfg = self.cfg
        low, high = int(cfg.get("min_stroke_px", 8)), int(cfg.get("max_stroke_px", 170))
        if not low <= stroke.width <= high:
            return f"{stroke.width} px wide (allowed {low}-{high})"
        if stroke.height > int(cfg.get("max_stroke_height_px", 26)):
            return f"{stroke.height} px tall (max {cfg.get('max_stroke_height_px', 26)})"
        if stroke.width and stroke.height / stroke.width > float(cfg.get("max_aspect_ratio", 0.45)):
            return f"not flat enough ({stroke.width}x{stroke.height})"
        max_duration = float(cfg.get("max_stroke_duration_ms", 700))
        if stroke.t_end and stroke.duration_ms > max_duration:
            return f"drawn in {stroke.duration_ms:.0f} ms (max {max_duration:.0f})"
        return None

    def why_not_equals(self, first: Stroke, second: Stroke) -> str | None:
        """Why two strokes are not an '=' sign, or None if they are."""
        cfg = self.cfg
        gap_ms = (second.t_end - first.t_end) * 1000.0
        window = float(cfg.get("stroke_window_ms", 2000))
        if gap_ms < 0 or gap_ms > window:
            return f"second stroke came {gap_ms:.0f} ms after the first (max {window:.0f})"
        for label, stroke in (("first", first), ("second", second)):
            problem = self.bar_problem(stroke)
            if problem:
                return f"{label} stroke {problem}"
        (x1, y1), (x2, y2) = first.center, second.center
        vertical_gap = abs(y2 - y1)
        low, high = float(cfg.get("min_vertical_gap_px", 3)), float(cfg.get("max_vertical_gap_px", 70))
        if not low <= vertical_gap <= high:
            return f"bars {vertical_gap:.0f} px apart (allowed {low:.0f}-{high:.0f})"
        if abs(x2 - x1) > float(cfg.get("max_horizontal_offset_px", 55)):
            return f"bars {abs(x2 - x1):.0f} px apart sideways"
        # The two bars should overlap horizontally rather than sit side by side.
        overlap = min(first.x_max, second.x_max) - max(first.x_min, second.x_min)
        if overlap < 0.4 * min(max(first.width, 1), max(second.width, 1)):
            return "bars side by side rather than one above the other"
        return None

    # -------------------------------------------------------------- events
    def pointer_down(self, x: int, y: int) -> None:
        if not self.gate():
            return
        with self._lock:
            self._cancel_timer()  # still writing: a pending solve is stale
            self._current = Stroke.started_at(x, y)

    def pointer_move(self, x: int, y: int) -> None:
        with self._lock:
            if self._current is not None:
                self._current.extend(x, y)

    def pointer_up(self, x: int, y: int) -> None:
        with self._lock:
            stroke = self._current
            self._current = None
            if stroke is None or not self.gate():
                self._previous = stroke.finish(x, y) if stroke else None
                return
            stroke.finish(x, y)
            previous, self._previous = self._previous, stroke
            if previous is None:
                return
            reason = self.why_not_equals(previous, stroke)
            if reason is not None:
                # Only worth reporting when both strokes were short dashes:
                # ordinary handwriting produces a rejection on every stroke.
                close_in_time = stroke.t_end - previous.t_end <= 3 * float(self.cfg.get("stroke_window_ms", 2000)) / 1000
                if close_in_time and all(s.width <= 200 and s.height <= 40 and s.height <= s.width
                                         for s in (previous, stroke)):
                    log.info("Two short strokes not counted as '=': %s", reason)
                return
            log.info(
                "Detected '=' (bars %dx%d and %dx%d, gap %.0fpx)",
                previous.width, previous.height, stroke.width, stroke.height,
                abs(stroke.center[1] - previous.center[1]),
            )
            self._previous = None  # don't let a third bar re-trigger
            self._schedule(previous, stroke)

    def reset(self) -> None:
        """Drop stroke history - called whenever the plugin is toggled."""
        with self._lock:
            self._cancel_timer()
            self._current = None
            self._previous = None

    # ------------------------------------------------------------ debounce
    def _schedule(self, first: Stroke, second: Stroke) -> None:
        delay = float(self.cfg.get("debounce_ms", 500)) / 1000.0

        def fire() -> None:
            if not self.gate():
                log.debug("Debounced trigger dropped: gate closed")
                return
            self.on_equals(first, second)

        self._cancel_timer()
        self._timer = threading.Timer(delay, fire)
        self._timer.daemon = True
        self._timer.start()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


class PointerListener:
    """Non-blocking pynput mouse/stylus listener wired to an EqualsDetector.

    Windows silently removes a low-level mouse hook whose callback is too slow
    (e.g. while the OCR model loads and Python is busy). A watchdog notices
    when the pointer moves on screen but no event has arrived, and reinstalls
    the hook.
    """

    WATCH_SECONDS = 2.0

    def __init__(self, detector: EqualsDetector, gate: Callable[[], bool],
                 cursor: Callable[[], tuple[int, int]] | None = None,
                 on_blocked: Callable[[], None] | None = None) -> None:
        self.detector = detector
        self.gate = gate
        self.cursor = cursor          # reads the real pointer position, for the watchdog
        self.on_blocked = on_blocked  # told when a pen-down is ignored by the gate
        self._listener = None
        self._last_event = time.monotonic()
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._watchdog: threading.Thread | None = None
        self.restarts = 0
        self._raw = None

    def start(self) -> None:
        if mouse is None:
            raise RuntimeError("Stroke detection requires pynput (pip install pynput)")
        self._install()
        log.info("Pointer listener started (Mode A: auto '=' detection)")
        # OneNote does not turn pen strokes into mouse events, so read the pen
        # straight from the digitiser as well.
        try:
            from pen_raw import RawPen
            self._raw = RawPen(self._pen_down, self._pen_move, self._pen_up)
            if not self._raw.start():
                self._raw = None
        except Exception:  # pragma: no cover - mouse events still work
            log.warning("Could not read the pen directly; using mouse events only", exc_info=True)
            self._raw = None
        if self.cursor is not None and self._watchdog is None:
            self._watchdog = threading.Thread(target=self._watch, name="pointer-watchdog", daemon=True)
            self._watchdog.start()

    def _install(self) -> None:
        with self._lock:
            if self._listener is not None:
                try:
                    self._listener.stop()
                except Exception:  # pragma: no cover
                    pass
            self._listener = mouse.Listener(on_click=self._on_click, on_move=self._on_move)
            self._listener.daemon = True
            self._listener.start()
            self._last_event = time.monotonic()

    def stop(self) -> None:
        self._stopping.set()
        if self._raw is not None:
            self._raw.stop()
        with self._lock:
            if self._listener is not None:
                self._listener.stop()
                self._listener = None

    # watchdog -------------------------------------------------------------
    def hook_seems_dead(self, moved: bool, now: float) -> bool:
        """The pointer moved, yet no event arrived for a whole check period."""
        return moved and now - self._last_event > self.WATCH_SECONDS

    def _watch(self) -> None:
        last = None
        while not self._stopping.wait(self.WATCH_SECONDS):
            try:
                here = self.cursor()
            except Exception:  # pragma: no cover
                continue
            moved = last is not None and here != last
            last = here
            if self._raw is not None and time.monotonic() - self._raw.last_report < 5:
                continue  # the pen moves the pointer without mouse events: that is normal
            if self.hook_seems_dead(moved, time.monotonic()):
                self.restarts += 1
                log.warning("Pen/mouse events stopped arriving (Windows dropped the hook); "
                            "reconnecting (%d)", self.restarts)
                self._install()

    # direct pen callbacks (digitiser) ---------------------------------------
    def _pen_down(self, x: int, y: int) -> None:
        if not self.gate():
            if self.on_blocked is not None:
                self.on_blocked()
            return
        self.detector.pointer_down(x, y)

    def _pen_move(self, x: int, y: int) -> None:
        if self.gate():
            self.detector.pointer_move(x, y)

    def _pen_up(self, x: int, y: int) -> None:
        if self.gate():
            self.detector.pointer_up(x, y)

    def _pen_active(self) -> bool:
        """The digitiser reported recently: ignore mouse events so no stroke counts twice."""
        return self._raw is not None and time.monotonic() - self._raw.last_report < 1.0

    # pynput callbacks -----------------------------------------------------
    def _on_move(self, x: int, y: int) -> None:
        self._last_event = time.monotonic()
        if self._pen_active() or not self.gate():  # cheapest possible exit while OFF
            return
        self.detector.pointer_move(int(x), int(y))

    def _on_click(self, x: int, y: int, button, pressed: bool) -> None:
        self._last_event = time.monotonic()
        if self._pen_active():
            return
        if not self.gate():
            if pressed and self.on_blocked is not None:
                self.on_blocked()
            return
        if mouse is not None and button != mouse.Button.left:
            return
        if pressed:
            self.detector.pointer_down(int(x), int(y))
        else:
            self.detector.pointer_up(int(x), int(y))
