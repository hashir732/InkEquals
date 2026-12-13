"""Crop cleanup tests on synthetic OneNote-like crops (dark mode, ruled lines)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from ink_cleanup import clean_crop, ink_strength  # noqa: E402

BG = (32, 31, 30)          # OneNote dark page
RULE = (19, 59, 87)        # ruled line colour
MARGIN = (145, 0, 0)       # red margin line
WHITE = (237, 235, 233)    # white pen
PINK = (255, 102, 227)


def page(height: int = 240, width: int = 750) -> np.ndarray:
    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    rgb[:] = BG
    for y in range(20, height, 73):
        rgb[y, :] = RULE
    rgb[:, 15] = MARGIN
    return rgb


def stroke(rgb, top, left, height, width, colour=WHITE):
    rgb[top:top + height, left:left + width] = colour


def draw_equals(rgb, right, y, colour=WHITE):
    """The '=' just drawn: two 26 px bars 12 px apart; returns the pen position."""
    stroke(rgb, y - 12, right - 26, 3, 26, colour)
    stroke(rgb, y, right - 26, 3, 26, colour)
    return right, y + 1


def ink_rows(clean: np.ndarray) -> np.ndarray:
    return np.nonzero((clean[:, :, 0] < 128).any(axis=1))[0]


def test_dark_page_becomes_dark_ink_on_white():
    rgb = page()
    stroke(rgb, 100, 300, 30, 4)                   # a '1'
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus)
    assert clean[0, 0].tolist() == [255, 255, 255]           # white page
    assert (clean[:, :, 0] < 60).any()                        # dark ink


def test_rule_lines_and_margin_are_removed():
    rgb = page()
    strength = ink_strength(rgb)
    assert strength.max() == 0                                # nothing but page left


def test_ink_crossing_a_rule_line_survives():
    rgb = page()
    stroke(rgb, 80, 300, 30, 4)                    # crosses the rule at y=93
    strength = ink_strength(rgb)
    assert strength[93, 301] > 100


def test_neighbouring_lines_are_dropped():
    rgb = page()
    stroke(rgb, 30, 200, 30, 4)                    # line above
    stroke(rgb, 100, 200, 30, 4)                   # the equation's line
    stroke(rgb, 100, 260, 30, 4)
    stroke(rgb, 190, 200, 30, 4)                   # line below
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[0] <= 32                               # only one line tall


def test_fraction_parts_are_kept():
    rgb = page()
    stroke(rgb, 74, 660, 25, 4)                    # numerator
    stroke(rgb, 104, 640, 3, 50)                   # fraction bar at the '=' level
    stroke(rgb, 112, 660, 25, 4)                   # denominator
    stroke(rgb, 25, 660, 25, 4)                    # previous line, too far above
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    rows = ink_rows(clean)
    assert rows.size and rows[-1] - rows[0] >= 60             # numerator (74) to denominator (137)
    assert clean.shape[0] < 90                                # but not the line above


def test_minus_sign_does_not_pull_in_the_line_below():
    rgb = page()
    stroke(rgb, 100, 300, 30, 4)
    stroke(rgb, 112, 320, 3, 16)                   # minus sign on the line
    stroke(rgb, 125, 322, 25, 4)                   # writing just below, on the next line
    stroke(rgb, 100, 350, 30, 4)
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[0] <= 32


def test_second_equation_far_left_is_dropped():
    rgb = page()
    stroke(rgb, 100, 60, 30, 4)                    # another equation on the same row
    stroke(rgb, 100, 90, 30, 4)
    stroke(rgb, 100, 600, 30, 4)                   # the equation being solved
    stroke(rgb, 100, 640, 30, 4)
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[1] < 200


def test_raised_exponent_above_the_line_is_kept():
    rgb = page()
    stroke(rgb, 100, 640, 40, 20)                # base '2', y 100-140
    stroke(rgb, 80, 664, 26, 14)                 # raised '2', y 80-106: mostly above the line
    focus = draw_equals(rgb, 749, 125)
    clean = clean_crop(rgb, focus, margin=0)
    rows = ink_rows(clean)
    assert rows[-1] - rows[0] >= 55              # exponent (80) to base bottom (140)


def test_writing_on_the_next_line_is_not_a_subscript():
    rgb = page()
    stroke(rgb, 100, 640, 40, 20)                # base, y 100-140
    stroke(rgb, 150, 664, 20, 14)                # next line's mark, starts below the base
    focus = draw_equals(rgb, 749, 125)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[0] <= 46                  # base (40) + 2 px border each side; with the mark it is ~70


def test_answer_box_is_dropped():
    rgb = page()
    stroke(rgb, 60, 100, 3, 400)                   # box around earlier working
    stroke(rgb, 140, 100, 3, 400)
    stroke(rgb, 60, 100, 83, 3)
    stroke(rgb, 60, 497, 83, 3)
    stroke(rgb, 100, 600, 30, 4)
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[1] < 200


def test_drawn_equals_is_found_even_when_the_pen_position_is_off():
    from ink_cleanup import locate_equals
    rgb = page()
    stroke(rgb, 100, 600, 30, 4)
    pen = draw_equals(rgb, 700, 115)             # bars end at x=700, middle y=109
    found = locate_equals(rgb, (pen[0] + 20, pen[1] + 37))   # pen reports 20 right, 37 low
    assert found is not None
    assert abs(found[0] - 700) <= 2 and abs(found[1] - 109) <= 2


def test_tightly_written_equals_is_found():
    from ink_cleanup import locate_equals
    rgb = page()
    stroke(rgb, 100, 600, 30, 4)
    stroke(rgb, 104, 680, 4, 18)                 # bars 9 px apart, centre to centre
    stroke(rgb, 113, 682, 4, 16)
    found = locate_equals(rgb, (699, 115))
    assert found is not None and abs(found[0] - 697) <= 2 and abs(found[1] - 110) <= 2


def test_no_equals_means_no_location():
    from ink_cleanup import locate_equals
    rgb = page()
    stroke(rgb, 100, 600, 30, 4)
    assert locate_equals(rgb, (749, 115)) is None


def test_coloured_ink_on_light_page_also_works():
    rgb = np.full((240, 750, 3), 255, dtype=np.uint8)
    stroke(rgb, 100, 600, 30, 4, PINK)
    focus = draw_equals(rgb, 749, 115, PINK)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[1] < 200 and (clean[:, :, 0] < 128).any()


def test_pen_colour_is_read_from_the_equals_strokes():
    from ink_cleanup import equals_ink_colour
    rgb = page()
    stroke(rgb, 100, 600, 30, 4, WHITE)             # other writing in white
    pen = draw_equals(rgb, 700, 115, PINK)          # the '=' just drawn in pink
    assert equals_ink_colour(rgb, pen) == PINK


def test_no_equals_means_no_pen_colour():
    from ink_cleanup import equals_ink_colour
    rgb = page()
    stroke(rgb, 100, 600, 30, 4)
    assert equals_ink_colour(rgb, (749, 115)) is None


def test_any_onenote_window_counts_as_onenote(monkeypatch):
    import capture
    monkeypatch.setattr(capture, "foreground_window_info",
                        lambda: {"hwnd": 1, "class_name": "MsoCommandBar", "title": "Pen Toolbar"})
    monkeypatch.setattr(capture, "window_process_name", lambda hwnd: "onenote.exe")
    assert capture.is_target_window_active({"enabled": True, "class_names": ["Framework::CFrame"],
                                            "title_contains": ["OneNote"], "process_names": ["onenote.exe"]})
    monkeypatch.setattr(capture, "window_process_name", lambda hwnd: "notepad.exe")
    assert not capture.is_target_window_active({"enabled": True, "class_names": ["Framework::CFrame"],
                                                "title_contains": ["OneNote"], "process_names": ["onenote.exe"]})


def test_f9_finds_an_equals_further_from_the_pen():
    from ink_cleanup import locate_equals
    rgb = page()
    stroke(rgb, 100, 300, 30, 4)
    draw_equals(rgb, 400, 115)                     # '=' ends at x=400
    pen = (700, 180)                               # pen hovering 300 px right, 65 px lower
    assert locate_equals(rgb, pen) is None         # normal search: too far
    assert locate_equals(rgb, pen, (400, 110)) is not None


def test_a_tall_divider_does_not_pull_in_other_rows():
    rgb = page()
    stroke(rgb, 5, 560, 230, 3)                   # hand-drawn divider through every row
    stroke(rgb, 30, 600, 30, 20)                  # working on the row above
    stroke(rgb, 100, 600, 30, 20)                 # the equation's row
    stroke(rgb, 100, 640, 30, 20)
    stroke(rgb, 180, 600, 30, 20)                 # working on the row below
    focus = draw_equals(rgb, 749, 115)
    clean = clean_crop(rgb, focus, margin=0)
    assert clean.shape[0] <= 40                   # one row only
