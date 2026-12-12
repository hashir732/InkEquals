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


def test_layout_matches_the_measured_paste():
    # A real paste at 29.5 pt on a 150% screen: the '9' was 30 px tall and its
    # top sat 27 px below the click point.
    em = 29.5 * 144 / 72
    assert abs(BOX_TOP_PX * 1.5 + DIGIT_TOP_EM * em - 27) <= 1
    assert abs(DIGIT_HEIGHT_EM * em - 30) <= 1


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


def _caret_inserter(monkeypatch, grabs, tap_ok=True):
    np = pytest.importorskip("numpy")
    import inserter as mod
    calls = {"undo": 0, "click": 0, "tap": 0}
    sequence = list(grabs)
    monkeypatch.setattr(mod, "grab_patch", lambda box: sequence.pop(0))
    monkeypatch.setattr(mod, "_inject_touch_tap",
                        lambda point: calls.__setitem__("tap", calls["tap"] + 1) or tap_ok)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ins = inserter()
    monkeypatch.setattr(ins, "_undo", lambda: calls.__setitem__("undo", calls["undo"] + 1))
    monkeypatch.setattr(ins, "_click", lambda point: calls.__setitem__("click", calls["click"] + 1))
    return ins, calls, np


def test_touch_tap_without_a_dot_never_presses_undo(monkeypatch):
    np = pytest.importorskip("numpy")
    blank = np.zeros((17, 17, 3), dtype=np.uint8)
    ins, calls, _ = _caret_inserter(monkeypatch, [blank, blank.copy()])
    ins._place_caret((500, 300))
    assert calls == {"undo": 0, "click": 0, "tap": 1}


def test_a_dot_is_undone_once(monkeypatch):
    np = pytest.importorskip("numpy")
    blank = np.zeros((17, 17, 3), dtype=np.uint8)
    dotted = blank.copy()
    dotted[7:10, 7:10] = 255                     # a 3x3 ink dot appeared at the target
    ins, calls, _ = _caret_inserter(monkeypatch, [blank, dotted, blank.copy()])
    ins._place_caret((500, 300))
    assert calls["undo"] == 1


def test_mouse_click_is_the_fallback_when_touch_is_unavailable(monkeypatch):
    np = pytest.importorskip("numpy")
    blank = np.zeros((17, 17, 3), dtype=np.uint8)
    ins, calls, _ = _caret_inserter(monkeypatch, [blank, blank.copy()], tap_ok=False)
    ins._place_caret((500, 300))
    assert calls["click"] == 1 and calls["undo"] == 0


def test_without_screen_capture_undo_is_never_pressed(monkeypatch):
    ins, calls, _ = _caret_inserter(monkeypatch, [None, None])
    ins._place_caret((500, 300))
    assert calls["undo"] == 0


def test_changed_pixels_counts_real_changes_only():
    np = pytest.importorskip("numpy")
    from inserter import changed_pixels
    a = np.full((10, 10, 3), 32, dtype=np.uint8)
    b = a.copy()
    b[0, 0] = 40                                  # faint flicker: ignored
    b[5, 5] = 240                                 # real ink
    assert changed_pixels(a, b) == 1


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
