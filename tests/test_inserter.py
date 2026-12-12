"""Answer sizing, alignment and clipboard format. No Windows input is sent."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from inserter import DIGIT_HEIGHT_EM, DIGIT_TOP_EM, BOX_TOP_PX, Inserter, html_clipboard  # noqa: E402
from state import DEFAULTS  # noqa: E402


def inserter(**overrides) -> Inserter:
    return Inserter({"inserter": {**DEFAULTS["inserter"], **overrides}})


def test_auto_size_matches_handwriting_height():
    # 29 px digits on a 150% (144 DPI) screen -> digits of the same height
    points = inserter().font_size_pt(29, 144)
    digit_px = points * 144 / 72 * DIGIT_HEIGHT_EM
    assert abs(digit_px - 29) <= 1


def test_size_scale_makes_it_bigger():
    assert inserter(size_scale=1.5).font_size_pt(29, 144) > inserter().font_size_pt(29, 144)


def test_size_is_clamped():
    assert inserter().font_size_pt(2, 144) == 11
    assert inserter().font_size_pt(500, 144) == 48


def test_fixed_size_and_fallback():
    assert inserter(font_size_pt=30).font_size_pt(29, 144) == 30
    assert inserter().font_size_pt(None, 144) == 20


def test_digits_are_centred_on_the_equals_sign():
    ins = inserter()
    anchor = (1000, 500)                      # middle of the '='
    points = 22.0
    x, y = ins.click_point(anchor, points, 144)
    em = points * 144 / 72
    digit_top = y + BOX_TOP_PX * 1.5 + DIGIT_TOP_EM * em
    digit_middle = digit_top + DIGIT_HEIGHT_EM * em / 2
    assert abs(digit_middle - anchor[1]) <= 1
    assert x > anchor[0]                      # to the right of the '='


def test_click_offset_matches_the_measured_screenshot():
    # At OneNote's default 11 pt on a 150% screen, the pasted digit's top sat
    # 12 px below the click point.
    em = 11 * 144 / 72
    assert abs(BOX_TOP_PX * 1.5 + DIGIT_TOP_EM * em - 12) <= 1


def test_nudges_are_added():
    base = inserter().click_point((1000, 500), 22, 144)
    nudged = inserter(offset_x=5, offset_y=-3).click_point((1000, 500), 22, 144)
    assert nudged == (base[0] + 5, base[1] - 3)


def test_absolute_click_coordinates_cover_the_virtual_desktop():
    from inserter import absolute_coordinates
    screen = (0, 0, 1920, 1080)
    assert absolute_coordinates((0, 0), screen) == (0, 0)
    assert absolute_coordinates((1919, 1079), screen) == (65535, 65535)
    assert absolute_coordinates((960, 540), screen) == (32785, 32798)   # 540 * 65535 / 1079
    # a second monitor to the left shifts the origin
    assert absolute_coordinates((-1920, 0), (-1920, 0, 3840, 1080)) == (0, 0)


def test_html_clipboard_offsets_point_at_the_fragment():
    fragment = '<span style="font-size:22pt">x = 4</span>'
    data = html_clipboard(fragment)
    text = data.decode("utf-8")
    fields = dict(line.split(":", 1) for line in text.split("\r\n")[1:5])
    start, end = int(fields["StartFragment"]), int(fields["EndFragment"])
    assert data[start:end].decode("utf-8") == fragment
    assert data[int(fields["StartHTML"]):].decode("utf-8").startswith("<html>")
    assert int(fields["EndHTML"]) == len(data)


def test_writing_height_is_measured_on_the_equals_line():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    from ink_cleanup import measure_writing_height
    rgb = np.full((240, 750, 3), (32, 31, 30), dtype=np.uint8)
    for left in (500, 540, 580):              # three 30 px tall characters
        rgb[100:130, left:left + 4] = 237
    rgb[20:80, 500:504] = 237                 # a taller character on the line above
    rgb[103:106, 723:749] = 237               # the '=' just drawn
    rgb[115:118, 723:749] = 237
    assert measure_writing_height(rgb, (749, 116)) == pytest.approx(30, abs=1)
