"""Offline OCR tests. Model-backed tests skip when the models are not downloaded."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ocr_local import OcrConfigError, clean_latex, strip_styles, tidy_latex  # noqa: E402
from state import DEFAULTS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
np = pytest.importorskip("numpy")


# ------------------------------------------------------------ text cleanup
def test_digit_tokens_are_joined_into_numbers():
    assert tidy_latex("3 \\times 4 7 + 1 8 =") == "3 \\times 47 + 18 ="
    assert tidy_latex("0 . 5 \\cdot 1 0 =") == "0.5 \\cdot 10 ="


def test_spaces_between_symbols_and_numbers_survive():
    assert tidy_latex("2 x + 6 = 1 4 =") == "2 x + 6 = 14 ="


def test_style_wrappers_are_removed():
    assert strip_styles("\\mathbf{v} + \\textsc { x }") == "v + x"
    assert strip_styles("\\boldsymbol{\\mathbf{a}}") == "a"


def test_math_delimiters_are_removed():
    assert tidy_latex("$$ 3+4= $$") == "3+4="
    assert clean_latex("\\( 2x + 6 = \\,\\)") == "2x + 6 ="


def test_trailing_spacing_after_equals_is_removed():
    assert clean_latex("3 + 4 = \\quad").endswith("=")


# --------------------------------------------------------------- gatekeeping
def client_without_models():
    """A LocalOcrClient whose gate can be tested without loading any model."""
    from ocr_local import LocalOcrClient
    client = LocalOcrClient.__new__(LocalOcrClient)
    client.min_confidence = 0.7
    client.restore_trailing_equals = True
    client.engines = []
    return client


def test_confident_equation_is_accepted():
    result = client_without_models().interpret("2x+6=14=", 0.95)
    assert result.ok and result.latex == "2x+6=14="


def test_low_confidence_is_rejected_silently():
    result = client_without_models().interpret("2x+6=14=", 0.4)
    assert not result.ok and result.reason == "low_confidence" and result.silent


def test_missing_trailing_equals_is_rejected_silently():
    result = client_without_models().interpret("shopping list", 0.99)
    assert not result.ok and result.reason == "no_trailing_equals" and result.silent


def test_dropped_trailing_equals_is_restored_for_maths():
    result = client_without_models().interpret("2x+6=14", 0.95)
    assert result.ok and result.latex == "2x+6=14=" and result.raw["restored_equals"]


def test_dropped_trailing_equals_is_not_restored_for_prose():
    result = client_without_models().interpret("shopping list", 0.99)
    assert not result.ok and "restored_equals" not in result.raw


def test_restoring_can_be_switched_off():
    client = client_without_models()
    client.restore_trailing_equals = False
    assert not client.interpret("2x+6=14", 0.95).ok


def test_runaway_output_is_rejected():
    result = client_without_models().interpret("1111111=", 0.99, truncated=True)
    assert not result.ok and result.reason == "low_confidence"


def test_missing_models_give_a_clear_error(tmp_path):
    pytest.importorskip("onnxruntime")
    from ocr_local import LocalOcrClient
    config = {"ocr": {"local": {**DEFAULTS["ocr"]["local"], "models_dir": str(tmp_path)}}}
    with pytest.raises(OcrConfigError, match="download_models.py"):
        LocalOcrClient(config)


@pytest.mark.parametrize("decoder", ["decoder_model.onnx", "decoder_model_merged.onnx"])
def test_either_decoder_file_is_accepted(tmp_path, decoder):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    from ocr_local import TexTellerEngine
    for name in ("encoder_model.onnx", "tokenizer.json", decoder):
        (tmp_path / name).write_bytes(b"")
    TexTellerEngine(tmp_path)  # constructing checks files only; nothing is loaded


# -------------------------------------------------------------- preprocessing
def test_trim_white_border_finds_the_ink():
    from ocr_local import trim_white_border
    rgb = np.full((100, 200, 3), 255, dtype=np.uint8)
    rgb[40:50, 120:180] = 0
    assert trim_white_border(rgb).shape == (10, 60, 3)


def test_blank_crop_is_detected():
    from ocr_local import is_blank
    assert is_blank(np.full((50, 50, 3), 255, dtype=np.uint8))


def _engine(cls, folder):
    engine = cls.__new__(cls)
    engine.folder = folder
    return engine


def test_texteller_input_is_448_square_grayscale():
    pytest.importorskip("PIL")
    from ocr_local import TexTellerEngine
    rgb = np.full((240, 750, 3), 255, dtype=np.uint8)
    rgb[100:140, 300:700] = 0
    pixels = _engine(TexTellerEngine, ROOT).preprocess(rgb)
    assert pixels.shape == (1, 1, 448, 448) and pixels.dtype == np.float32


def test_pix2text_input_is_384_square_rgb():
    pytest.importorskip("PIL")
    from ocr_local import Pix2TextMfrEngine
    rgb = np.full((240, 750, 3), 255, dtype=np.uint8)
    rgb[100:140, 300:700] = 0
    engine = _engine(Pix2TextMfrEngine, ROOT)
    pixels = engine.preprocess(rgb)
    assert pixels.shape == (1, 3, 384, 384) and -1.0 <= pixels.min() and pixels.max() <= 1.0


def test_solver_reports_missing_models(tmp_path):
    pytest.importorskip("onnxruntime")
    from solver import Solver, SolverError
    config = {**DEFAULTS, "ocr": {"local": {**DEFAULTS["ocr"]["local"], "models_dir": str(tmp_path)}}}
    with pytest.raises(SolverError, match="download_models.py"):
        Solver(config)


# -------------------------------------------------- end to end (needs models)
FONT = Path("C:/Windows/Fonts/segoesc.ttf")


@pytest.mark.parametrize("engine", ["texteller", "pix2text-mfr"])
def test_rendered_equation_is_read_and_solved(engine):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("sympy")
    if not (ROOT / "models" / engine / "decoder_model.onnx").is_file():
        pytest.skip(f"{engine} model not downloaded")
    if not FONT.is_file():
        pytest.skip("Segoe Script font not available")
    from PIL import Image, ImageDraw, ImageFont
    from solver import Solver

    image = Image.new("RGB", (750, 240), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), 44)
    text = "2x + 6 = 14 ="
    draw.text((740 - draw.textlength(text, font=font), 100), text, fill=(20, 20, 20), font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    config = {**DEFAULTS, "ocr": {"local": {**DEFAULTS["ocr"]["local"], "engines": [engine]}}}
    result = Solver(config).solve_png(buffer.getvalue())
    assert result.ok, result
    assert result.answer == "x = 4"


def test_pipeline_rewrites_an_expression_with_no_values():
    pytest.importorskip("sympy")
    from solver import SolveResult, Solver
    engine = Solver.__new__(Solver)
    from math_solver import MathSolver
    engine.math = MathSolver({"math": DEFAULTS["math"]})
    engine.algebra_min_confidence = 0.95
    stopped = SolveResult(valid=False, equation="x^{2}-5x+6=", reason="unknown_symbols",
                          unknowns=("x",), confidence=1.0)
    result = engine.try_algebra(stopped)
    assert result.ok and result.answer == "(x - 2)(x - 3)" and result.kind == "factorised"


def test_unsure_readings_are_not_rewritten():
    pytest.importorskip("sympy")
    from math_solver import MathSolver
    from solver import SolveResult, Solver
    engine = Solver.__new__(Solver)
    engine.math = MathSolver({"math": DEFAULTS["math"]})
    engine.algebra_min_confidence = 0.95
    # a real misread from the log: F9 pressed away from any equation
    stopped = SolveResult(valid=False, equation="-9 \\cdot \\ln kEq=", reason="unknown_symbols",
                          unknowns=("k", "q"), confidence=0.876)
    assert not engine.try_algebra(stopped).ok


@pytest.mark.parametrize("raw", [
    "160-125=35 \\left| \\begin{matrix} a=1 \\\\ b=2 \\end{matrix} \\right.=",   # several lines
    "50 \\vert \\frac{f= \\pi c}{70}=70-50=",                                 # '=' inside a fraction
])
def test_garbled_readings_are_rejected(raw):
    result = client_without_models().interpret(raw, 0.99)
    assert not result.ok and result.reason == "garbled" and result.silent


def test_normal_fractions_are_not_garbled():
    assert client_without_models().interpret("\\frac{6}{2(2)-5}=", 0.99).ok
