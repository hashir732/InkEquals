"""Solver tests.

The LaTeX string routines run everywhere. The SymPy-backed tests skip
automatically when sympy / antlr4-python3-runtime are not installed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from math_solver import (  # noqa: E402
    MathSolver,
    looks_like_bare_symbol,
    normalize_constants,
    split_top_level_equals,
    strip_trailing_equals,
    tidy_output,
)
from state import DEFAULTS  # noqa: E402

# ------------------------------------------------------- pure string handling
def test_strip_only_the_final_equals():
    assert strip_trailing_equals("2x + 6 = 14 =") == "2x + 6 = 14"


def test_strip_returns_none_without_trailing_equals():
    assert strip_trailing_equals("2 + 2") is None


def test_strip_tolerates_whitespace():
    assert strip_trailing_equals("  3 + 4 =   ") == "3 + 4"


def test_split_plain_expression_has_one_part():
    assert split_top_level_equals("3 \\times 47 + 18") == ["3 \\times 47 + 18"]


def test_split_finds_inner_equals():
    assert split_top_level_equals("2x + 6 = 14") == ["2x + 6", "14"]


def test_split_ignores_equals_inside_braces():
    assert split_top_level_equals("\\frac{a=b}{c}") == ["\\frac{a=b}{c}"]


def test_split_detects_chained_equals():
    assert len(split_top_level_equals("a = b = c")) == 3


def test_bare_symbol_detection():
    assert looks_like_bare_symbol("v")
    assert looks_like_bare_symbol("v_0")
    assert looks_like_bare_symbol("\\theta")
    assert not looks_like_bare_symbol("2x")
    assert not looks_like_bare_symbol("a + b")


def test_plain_pi_becomes_latex_pi():
    assert normalize_constants("2 * pi").strip() == "2 * \\pi"
    assert normalize_constants("2pi r").replace(" ", "") == "2\\pir"
    assert normalize_constants("\\pi") == "\\pi"       # already LaTeX: untouched
    assert normalize_constants("pix") == "pix"         # part of a longer word: untouched
    assert normalize_constants("\\epsilon") == "\\epsilon"


def test_pi_counts_as_a_bare_symbol():
    assert looks_like_bare_symbol("pi")
    assert looks_like_bare_symbol("\\pi")


def test_tidy_output_uses_caret_for_powers():
    assert tidy_output("x**2 + 3 * x") == "x^2 + 3*x"


# --------------------------------------------------------------- SymPy-backed
def solver(**math_overrides) -> MathSolver:
    pytest.importorskip("sympy", reason="sympy not installed")
    pytest.importorskip("sympy.parsing.latex", reason="LaTeX parser backend missing")
    return MathSolver({"math": {**DEFAULTS["math"], **math_overrides}})


def test_evaluates_arithmetic():
    out = solver().solve_latex("3 \\times 47 + 18 =")
    assert out.ok and out.output == "159" and out.kind == "evaluate"


def test_fractions_are_shown_as_decimals_by_default():
    out = solver().solve_latex("\\frac{1}{3} + \\frac{1}{3} =")
    assert out.ok and out.output == "0.666667"


def test_division_that_does_not_come_out_even_is_a_decimal():
    out = solver().solve_latex("1520 \\div 3 =")
    assert out.ok and out.output == "506.667"


def test_whole_numbers_stay_whole():
    out = solver().solve_latex("\\frac{76,000}{152} =")
    assert out.ok and out.output == "500"


def test_exact_style_keeps_fractions():
    out = solver(answer_style="exact").solve_latex("\\frac{1}{3} + \\frac{1}{3} =")
    assert out.ok and out.output == "2/3"


def test_both_style_shows_fraction_and_decimal():
    out = solver(answer_style="both").solve_latex("1520 \\div 3 =")
    assert out.ok and out.output == "1520/3 ≈ 506.667"


def test_solutions_are_decimals_too():
    out = solver().solve_latex("2x = 5 =")
    assert out.ok and out.output == "x = 2.5"


def test_complex_roots_keep_their_exact_form():
    out = solver().solve_latex("x^2 + 1 = 0 =")
    assert out.ok and "I" in out.output


def test_assignment_is_stored_and_echoed():
    engine = solver()
    out = engine.solve_latex("v = 12 =")
    assert out.ok and out.kind == "assignment" and out.output == "12"
    assert engine.var_count == 1


def test_assignment_evaluates_its_right_hand_side():
    engine = solver()
    out = engine.solve_latex("a = 9.8 * 2 =")
    assert out.ok and out.output == "19.6"


def test_session_variable_is_substituted_later():
    engine = solver()
    engine.solve_latex("v = 12 =")
    out = engine.solve_latex("0.5 * 10 * v^2 =")
    assert out.ok and out.output == "720"


def test_reassignment_overwrites():
    engine = solver()
    engine.solve_latex("v = 12 =")
    engine.solve_latex("v = 5 =")
    out = engine.solve_latex("v + 1 =")
    assert out.ok and out.output == "6"
    assert engine.var_count == 1


def test_chained_variables_resolve():
    engine = solver()
    engine.solve_latex("a = 2 =")
    engine.solve_latex("b = a + 1 =")
    out = engine.solve_latex("a * b =")
    assert out.ok and out.output == "6"


def test_clear_variable_memory():
    engine = solver()
    engine.solve_latex("v = 12 =")
    assert engine.clear_session_vars() == 1
    assert engine.var_count == 0


def test_solves_for_single_unknown():
    out = solver().solve_latex("2x + 6 = 14 =")
    assert out.ok and out.kind == "solve" and out.output == "x = 4"


def test_solves_quadratic_with_two_roots():
    out = solver().solve_latex("x^2 - 5x + 6 = 0 =")
    assert out.ok and out.output == "x = 2, 3"


def test_solve_uses_session_variables_first():
    engine = solver()
    engine.solve_latex("k = 3 =")
    out = engine.solve_latex("k * x = 12 =")
    assert out.ok and out.output == "x = 4"


def test_equation_with_two_unknowns_is_refused():
    out = solver().solve_latex("x + y = 10 =")
    assert not out.ok and out.reason == "too_many_unknowns"


def test_pi_stays_a_constant():
    out = solver().solve_latex("2 * pi =")
    assert out.ok and out.output == "6.28319"            # 2 * 3.14159...
    exact = solver(answer_style="exact").solve_latex("2 * pi =")
    assert exact.ok and "pi" in exact.output.replace("*", "")


def test_pi_can_be_explicitly_assigned():
    engine = solver()
    engine.solve_latex("pi = 3 =")
    out = engine.solve_latex("2 * pi =")
    assert out.ok and out.output == "6"


def test_latex_pi_stays_a_constant():
    out = solver().solve_latex("2\\pi =")
    assert out.ok and out.output == "6.28319"


def test_pi_times_radius_squared():
    engine = solver()
    engine.solve_latex("r = 3 =")
    out = engine.solve_latex("pi r^2 =")
    assert out.ok and out.output == "28.2743"            # 9 * pi


def test_lookalike_capital_uses_stored_lowercase_variable():
    engine = solver()
    engine.solve_latex("v = 12 =")
    out = engine.solve_latex("0.5 \\cdot 10 \\cdot V^{2} =")
    assert out.ok and out.output == "720"


def test_explicitly_defined_capital_is_kept_separate():
    engine = solver()
    engine.solve_latex("v = 12 =")
    engine.solve_latex("V = 2 =")
    out = engine.solve_latex("v + V =")
    assert out.ok and out.output == "14"


def test_distinct_letters_are_not_case_folded():
    engine = solver()
    engine.solve_latex("a = 3 =")
    out = engine.solve_latex("A + 1 = 5 =")  # 'a' and 'A' look different: A is an unknown
    assert out.ok and out.output == "A = 4"


@pytest.mark.parametrize("latex, expected", [
    ("\\sin(30) =", "0.5"),                       # degrees, like a school calculator
    ("\\sin(30^{\\circ}) =", "0.5"),              # explicit degree sign
    ("\\tan(45^\\circ) =", "1"),
    ("\\sin(\\frac{\\pi}{6}) =", "0.5"),          # an angle with pi is radians
    ("\\sin^{-1}(0.5) =", "30"),                  # inverse trig answers in degrees
    ("\\sin(x) = 0.5 =", "x = 30, 150"),
    ("\\log(100) =", "2"),                        # log means base 10
    ("\\ln(e) =", "1"),                           # e is Euler's number
    ("e^{2} =", "7.38906"),
    ("15\\% \\times 80 =", "12"),
    ("\\lim_{x \\to 0} \\frac{\\sin x}{x} =", "1"),  # calculus stays in radians
    ("\\sin(90^{ \\circ})=", "1"),                # as the reader really wrote it
    ("\\sin(90e)=", "1"),                         # degree sign misread as e
    ("\\cos(60^{o}) =", "0.5"),                   # ... or as a small o
    ("\\sin\\left(30^{0}\\right) =", "0.5"),      # ... or as a zero
    ("2^{0} =", "1"),                             # outside trig, ^0 is still a power
])
def test_calculator_conventions(latex, expected):
    out = solver().solve_latex(latex)
    assert out.ok and out.output == expected


def test_radians_mode():
    out = solver(angle_unit="radians").solve_latex("\\sin(30) =")
    assert out.ok and out.output == "-0.988032"


def test_bare_letter_is_not_pasted_back():
    out = solver().solve_latex("\\Lambda =")
    assert not out.ok and out.reason == "unknown_symbols"
    assert not solver().solve_latex("x =").ok


def test_expression_with_undefined_variable_is_not_pasted():
    out = solver().solve_latex("0.5 \\cdot 10 \\cdot q^{2} =")
    assert not out.ok and out.reason == "unknown_symbols"


def test_missing_trailing_equals_is_refused():
    out = solver().solve_latex("2 + 2")
    assert not out.ok and out.reason == "no_trailing_equals"


def test_chained_equals_is_refused():
    out = solver().solve_latex("a = b = c =")
    assert not out.ok and out.reason == "chained_equals"


# ------------------------------------------------------------------- algebra
@pytest.mark.parametrize("latex, expected", [
    ("x^{2}-5x+6=", "(x - 2)(x - 3)"),           # factorised
    ("x^{2}-9=", "(x + 3)(x - 3)"),
    ("ab+ac=", "a(b + c)"),
    ("(x+1)^{2}=", "x^2 + 2x + 1"),              # expanded
    ("5x+5x=", "10x"),                           # simplified
    ("0.5 \\cdot 10 \\cdot q^{2}=", "5q^2"),
])
def test_expressions_without_values_are_rewritten(latex, expected):
    out = solver().rewrite_expression(latex)
    assert out.ok and out.output == expected


@pytest.mark.parametrize("latex", ["x=", "\\Lambda=", "x^{2}+1=", "x+y=10=",
                                   "-9 \\cdot \\ln kEq=",          # logs: not plain algebra
                                   "\\Delta x + \\Delta x=",       # Greek letters
                                   "\\sin x + \\sin x="])          # trig
def test_nothing_useful_to_rewrite_gives_no_answer(latex):
    assert not solver().rewrite_expression(latex).ok


def test_algebra_can_be_turned_off():
    assert not solver(algebra=False).rewrite_expression("x^{2}-5x+6=").ok


def test_numbers_still_come_first():
    # with a stored value the expression is evaluated, not rewritten
    engine = solver()
    engine.solve_latex("x = 4 =")
    assert engine.solve_latex("x^{2}-5x+6=").output == "2"


def test_latex_commands_are_not_variables():
    # a real misread: '\\vert' became a variable 'vert' and was "solved"
    out = solver().solve_latex("50 \\vert \\frac{1}{70}=70-50=")
    assert not out.ok and out.reason == "odd_symbols"


@pytest.mark.parametrize("latex, expected", [
    ("70-50=", "20"), ("v_{0}=3=", "3"), ("2\\theta=60=", "theta = 30")])
def test_real_variables_still_work(latex, expected):
    assert solver().solve_latex(latex).output == expected
