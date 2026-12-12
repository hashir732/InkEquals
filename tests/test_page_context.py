"""Reading definitions such as 'v = 12' from the lines above an equation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from page_context import writing_pieces  # noqa: E402
from state import DEFAULTS  # noqa: E402


def dark_page(height=300, width=700):
    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    rgb[:] = (32, 31, 30)
    for y in range(40, height, 73):
        rgb[y, :] = (19, 59, 87)              # ruled lines are ignored
    return rgb


def test_lines_come_nearest_first():
    rgb = dark_page()
    rgb[30:60, 100:120] = 255                 # top line, 30 px tall
    rgb[150:170, 100:120] = 255               # bottom line, 20 px tall
    pieces = writing_pieces(rgb)
    assert len(pieces) == 2
    assert pieces[0].shape[0] < pieces[1].shape[0]   # the 20 px line (nearest) first


def test_far_apart_writing_on_one_line_is_split():
    rgb = dark_page()
    rgb[100:130, 50:70] = 255
    rgb[100:130, 400:420] = 255               # 330 px further right
    assert len(writing_pieces(rgb)) == 2


def test_long_lines_of_working_are_skipped():
    rgb = dark_page()
    rgb[100:130, 50:650] = 255                # 600 px wide line of working
    rgb[200:230, 50:150] = 255                # 100 px wide, like 'v = 12'
    pieces = writing_pieces(rgb, max_width=300)
    assert len(pieces) == 1 and pieces[0].shape[1] < 200


def test_empty_page_has_no_pieces():
    assert writing_pieces(dark_page()) == []


def test_pieces_are_dark_ink_on_white():
    rgb = dark_page()
    rgb[100:130, 50:70] = 255
    piece = writing_pieces(rgb)[0]
    assert piece[0, 0].tolist() == [255, 255, 255] and piece.min() < 60


# ----------------------------------------------------------- learning values
def math_solver():
    pytest.importorskip("sympy")
    pytest.importorskip("sympy.parsing.latex")
    from math_solver import MathSolver
    return MathSolver({"math": DEFAULTS["math"]})


@pytest.mark.parametrize("line", ["v = 12", "v=12=", "v = 12 = 12"])
def test_definition_is_learned_with_or_without_extra_equals(line):
    engine = math_solver()
    assert engine.learn_definition(line, wanted={"v"}) == ("v", "12")
    assert engine.solve_latex("\\frac{1}{2} \\cdot 3 v^{2} =").output == "216"


def test_only_wanted_letters_are_learned():
    engine = math_solver()
    assert engine.learn_definition("a = 5", wanted={"v"}) is None
    assert engine.var_count == 0


def test_lookalike_capital_counts_for_the_wanted_letter():
    engine = math_solver()
    assert engine.learn_definition("V = 12", wanted={"v"}) == ("v", "12")


def test_working_lines_are_not_definitions():
    engine = math_solver()
    assert engine.learn_definition("2x + 6 = 14", wanted={"x"}) is None
    assert engine.learn_definition("\\frac{1}{2}mv^{2}=", wanted={"m"}) is None
    assert engine.learn_definition("v = u + 3", wanted={"v"}) is None   # u unknown


def test_unknowns_are_reported():
    out = math_solver().solve_latex("\\frac{1}{2}mv^{2}=")
    assert not out.ok and out.unknowns == ("m", "v")
