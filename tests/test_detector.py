"""Pure-geometry tests for the '=' detector. No Windows APIs required."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from detector import EqualsAnchor, EqualsDetector, Stroke  # noqa: E402
from state import DEFAULTS  # noqa: E402

CFG = DEFAULTS["detector"]


def bar(x: int, y: int, width: int = 40, height: int = 4, t: float = 0.0,
        duration: float = 0.12) -> Stroke:
    return Stroke(x_min=x, y_min=y, x_max=x + width, y_max=y + height,
                  t_start=t, t_end=t + duration)


def make_detector(sink: list):
    return EqualsDetector(CFG, on_equals=lambda a, b: sink.append((a, b)))


def test_anchor_is_the_equals_sign_not_the_pointer():
    # bars at y 200-204 and 214-218, x up to 140 and 142
    anchor = EqualsAnchor.from_strokes(bar(100, 200), bar(102, 214))
    assert anchor.right == 142
    assert anchor.lower_y == 216                 # lower bar: where the pen lifted
    assert anchor.middle_y == 209                # between the bars: where the answer goes
    assert anchor.capture_point == (144, 216)
    assert anchor.paste_point == (142, 209)


def test_anchor_does_not_depend_on_stroke_order():
    a = EqualsAnchor.from_strokes(bar(100, 200), bar(102, 214))
    b = EqualsAnchor.from_strokes(bar(102, 214), bar(100, 200))
    assert a == b


def test_two_stacked_bars_are_an_equals_sign():
    det = make_detector([])
    assert det.is_equals_pair(bar(100, 200, t=0.0), bar(102, 214, t=0.2))


def test_vertical_bar_is_not_a_bar():
    det = make_detector([])
    assert det.bar_problem(Stroke(0, 0, 4, 60, t_start=0.0, t_end=0.2))


def test_long_underline_is_rejected():
    det = make_detector([])
    assert det.bar_problem(bar(0, 0, width=400))


def test_bars_too_far_apart_vertically_are_rejected():
    det = make_detector([])
    assert not det.is_equals_pair(bar(100, 200, t=0.0), bar(100, 400, t=0.2))


def test_bars_side_by_side_are_rejected():
    det = make_detector([])
    assert not det.is_equals_pair(bar(100, 200, t=0.0), bar(400, 208, t=0.2))


def test_second_bar_outside_the_time_window_is_rejected():
    det = make_detector([])
    assert not det.is_equals_pair(bar(100, 200, t=0.0), bar(100, 212, t=2.5))


def test_slow_scribble_is_rejected():
    det = make_detector([])
    assert det.bar_problem(bar(0, 0, duration=1.5))


def test_pointer_stream_fires_once_for_an_equals_sign():
    fired: list = []
    det = EqualsDetector({**CFG, "debounce_ms": 10}, on_equals=lambda a, b: fired.append(1))
    for y in (200, 212):
        det.pointer_down(100, y)
        det.pointer_move(120, y + 1)
        det.pointer_up(140, y + 2)
    import time
    time.sleep(0.1)
    assert len(fired) == 1


def test_new_stroke_cancels_a_pending_solve():
    fired: list = []
    det = EqualsDetector({**CFG, "debounce_ms": 200}, on_equals=lambda a, b: fired.append(1))
    for y in (200, 212):
        det.pointer_down(100, y)
        det.pointer_up(140, y + 2)
    det.pointer_down(300, 300)  # kept writing -> stale trigger dropped
    det.pointer_up(340, 302)
    import time
    time.sleep(0.3)
    assert fired == []


def test_watchdog_spots_a_dropped_hook():
    from detector import PointerListener
    listener = PointerListener(make_detector([]), gate=lambda: True, cursor=lambda: (0, 0))
    listener._last_event = 100.0
    assert listener.hook_seems_dead(moved=True, now=103.0)        # moved, nothing heard for 3 s
    assert not listener.hook_seems_dead(moved=False, now=103.0)   # pen idle: fine
    assert not listener.hook_seems_dead(moved=True, now=101.0)    # events still recent


def test_events_keep_the_watchdog_quiet_even_while_off():
    from detector import PointerListener
    listener = PointerListener(make_detector([]), gate=lambda: False)
    listener._last_event = 0.0
    listener._on_move(5, 5)
    assert listener._last_event > 0.0


def test_an_ignored_pen_down_is_reported():
    from detector import PointerListener
    told = []
    listener = PointerListener(make_detector([]), gate=lambda: False, on_blocked=lambda: told.append(1))
    listener._on_click(5, 5, None, True)
    listener._on_click(5, 5, None, False)          # pen-up is not reported again
    assert told == [1]
