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


@pytest.fixture(autouse=True)
def isolated_calibration(tmp_path, monkeypatch):
    """Never read or write the real paste calibration during tests."""
    import inserter as mod
    monkeypatch.setattr(mod, "_calibration_file", lambda: tmp_path / "calibration.json")


def _caret_inserter(monkeypatch, tap_ok=True):
    import inserter as mod
    calls = {"click": 0, "tap": 0}
    monkeypatch.setattr(mod, "_inject_touch_tap",
                        lambda point: calls.__setitem__("tap", calls["tap"] + 1) or tap_ok)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ins = inserter()
    monkeypatch.setattr(ins, "_click", lambda point: calls.__setitem__("click", calls["click"] + 1))
    return ins, calls


def test_with_select_mode_on_a_plain_click_places_the_cursor(monkeypatch):
    ins, calls = _caret_inserter(monkeypatch)
    assert ins._place_caret((500, 300), select_mode_on=True) == "click"
    assert calls == {"click": 1, "tap": 0}


def test_without_select_mode_a_touch_tap_avoids_the_ink_dot(monkeypatch):
    ins, calls = _caret_inserter(monkeypatch)
    assert ins._place_caret((500, 300)) == "touch"
    assert calls == {"click": 0, "tap": 1}


def test_mouse_click_is_the_last_fallback(monkeypatch):
    ins, calls = _caret_inserter(monkeypatch, tap_ok=False)
    assert ins._place_caret((500, 300)) == "click"
    assert calls["click"] == 1


class FakeTools:
    """Stands in for OneNoteTools: records what was switched."""

    def __init__(self, pen="Pen: White, 0.35 mm", select_ok=True):
        self.pen, self.select_ok, self.restored = pen, select_ok, []

    def current_tool(self):
        return self.pen

    def select_mode(self):
        return self.select_ok

    def restore(self, name):
        self.restored.append(name)
        return True


def _insert_with(monkeypatch, fake, fail_paste=False, colour=None, dark_page=False):
    import onenote_tools
    import inserter as mod
    monkeypatch.setattr(onenote_tools, "OneNoteTools", lambda: fake)
    monkeypatch.setattr(mod, "grab_patch", lambda box: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ins = inserter()
    used = []
    monkeypatch.setattr(ins, "_place_caret", lambda target, select_on=False: used.append(select_on) or "click")
    copied = []
    monkeypatch.setattr(ins, "_copy_text", lambda text, points=None, colour=None: copied.append(colour))
    monkeypatch.setattr(ins, "_press_escape", lambda: None)
    monkeypatch.setattr(ins, "_move", lambda point: None)

    def paste():
        if fail_paste:
            raise RuntimeError("clipboard busy")
    monkeypatch.setattr(ins, "_paste", paste)
    ok = ins.insert("4", (1000, 500), dpi=144, colour=colour, dark_page=dark_page)
    _insert_with.copied = copied
    return ok, used


def test_your_pen_is_switched_back_after_pasting(monkeypatch):
    fake = FakeTools()
    ok, used = _insert_with(monkeypatch, fake)
    assert ok and used == [True]                       # cursor placed with Select on
    assert fake.restored == ["Pen: White, 0.35 mm"]


def test_your_pen_is_switched_back_even_if_pasting_fails(monkeypatch):
    fake = FakeTools()
    ok, _ = _insert_with(monkeypatch, fake, fail_paste=True)
    assert not ok and fake.restored == ["Pen: White, 0.35 mm"]


def test_nothing_is_restored_when_no_pen_was_in_use(monkeypatch):
    fake = FakeTools(pen=None)
    _insert_with(monkeypatch, fake)
    assert fake.restored == []


def test_inkequals_never_presses_undo():
    import inserter as mod
    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert '"z"' not in source and "'z'" not in source   # no Ctrl+Z anywhere
    assert not hasattr(Inserter, "_undo")


def _paste_frames(np, digit_rows=(40, 70), caret=True, comma=True):
    before = np.full((120, 200, 3), 32, dtype=np.uint8)
    after = before.copy()
    top, bottom = digit_rows
    after[top:bottom, 60:80] = 235               # a digit
    after[top:bottom, 90:110] = 235              # another digit
    if caret:
        after[30:80, 130:132] = 235              # blinking text cursor: thin and tall
    if comma:
        after[bottom - 4:bottom + 4, 115:119] = 235  # a comma: small
    return before, after


def test_answer_box_covers_the_digits_only():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    from inserter import answer_box
    before, after = _paste_frames(np)
    assert answer_box(before, after) == (60, 40, 110, 70)


def test_answer_box_is_none_when_nothing_appeared():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    from inserter import answer_box
    frame = np.full((50, 50, 3), 32, dtype=np.uint8)
    assert answer_box(frame, frame.copy()) is None


def test_alignment_learns_from_where_the_answer_landed():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    ins = inserter()
    points, dpi = 22.0, 144
    em = points * dpi / 72
    anchor = (1000, 500)
    before_fix = ins.click_point(anchor, points, dpi, "touch")
    # the digits landed 30 px too low: rows 40-70 of a capture area starting at y=455
    before, after = _paste_frames(np, caret=False, comma=False)
    area = (anchor[0] - 60, 455, anchor[0] + 140, 575)
    ins._learn_alignment("touch", before, after, area, anchor, points, dpi)
    after_fix = ins.click_point(anchor, points, dpi, "touch")
    assert after_fix[1] < before_fix[1]                        # now aims higher
    assert abs((before_fix[1] - after_fix[1]) - 0.7 * 10) <= 1  # 70% of the 10 px error
    assert ins.click_point(anchor, points, dpi, "click") == before_fix  # per method


def test_implausible_measurements_are_ignored():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    import inserter as mod
    ins = inserter()
    before, after = _paste_frames(np, digit_rows=(0, 118), caret=False, comma=False)  # far too tall
    ins._learn_alignment("touch", before, after, (0, 0, 200, 120), (60, 60), 11.0, 144)
    assert mod.load_calibration() == {}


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


# ------------------------------------------------------------- pen colour
def test_answer_is_pasted_in_the_pen_colour(monkeypatch):
    _insert_with(monkeypatch, FakeTools(), colour=(255, 102, 227))
    assert _insert_with.copied == [(255, 102, 227)]


def test_pen_colour_matching_can_be_turned_off(monkeypatch):
    import onenote_tools
    import inserter as mod
    monkeypatch.setattr(onenote_tools, "OneNoteTools", lambda: FakeTools())
    monkeypatch.setattr(mod, "grab_patch", lambda box: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ins = Inserter({"inserter": {**DEFAULTS["inserter"], "match_pen_colour": False}})
    copied = []
    monkeypatch.setattr(ins, "_place_caret", lambda target, select_on=False: "click")
    monkeypatch.setattr(ins, "_copy_text", lambda text, points=None, colour=None: copied.append(colour))
    for name in ("_paste", "_press_escape"):
        monkeypatch.setattr(ins, name, lambda: None)
    monkeypatch.setattr(ins, "_move", lambda point: None)
    ins.insert("4", (1000, 500), dpi=144, colour=(255, 102, 227))
    assert copied == [None]


def test_clipboard_html_carries_the_colour(monkeypatch):
    import inserter as mod
    written = {}

    class FakeClipboard:
        @staticmethod
        def RegisterClipboardFormat(name):
            return 49000
        @staticmethod
        def SetClipboardText(text, fmt):
            written["text"] = text
        @staticmethod
        def SetClipboardData(fmt, data):
            written["html"] = data.decode("utf-8")
        OpenClipboard = EmptyClipboard = CloseClipboard = staticmethod(lambda: None)

    monkeypatch.setattr(mod, "win32clipboard", FakeClipboard)
    monkeypatch.setattr(mod, "win32con", type("C", (), {"CF_UNICODETEXT": 13}))
    inserter()._copy_text("4", 22.0, (255, 102, 227))
    assert "color:#ff66e3" in written["html"] and written["text"] == "4"


def test_answer_colour_reads_the_digits_on_screen():
    np = pytest.importorskip("numpy")
    from inserter import answer_colour
    after = np.full((60, 80, 3), 32, dtype=np.uint8)
    after[10:50, 20:30] = (255, 102, 227)          # digit core
    after[10:50, 19] = (140, 70, 130)              # anti-aliased edge
    assert answer_colour(after, (15, 5, 35, 55)) == (255, 102, 227)


def test_dark_mode_colour_is_sent_pre_flipped(monkeypatch):
    # measured: pink #ff66e3 pasted as-is showed as #99007d in OneNote dark mode
    _insert_with(monkeypatch, FakeTools(), colour=(255, 102, 227), dark_page=True)
    assert _insert_with.copied == [(153, 0, 125)]                     # #99007d


def test_flipping_twice_gives_the_pen_colour_back():
    from inserter import invert_lightness
    for colour in [(255, 102, 227), (237, 235, 233), (231, 18, 37)]:
        back = invert_lightness(invert_lightness(colour))
        assert all(abs(a - b) <= 1 for a, b in zip(back, colour))


def test_answer_box_ignores_onenotes_text_box_frame():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    from inserter import answer_box
    before, after = _paste_frames(np, caret=False, comma=False)   # digits rows 40-70
    after[5:115, 20:24] = 235          # tall frame edge
    after[5:8, 20:190] = 235           # frame top line
    assert answer_box(before, after, max_height=40) == (60, 40, 110, 70)
