"""Pipeline orchestrator: cropped PNG -> offline OCR -> local SymPy solve.

`main.py` only ever talks to this module, so the two steps can be tested
independently. Nothing here touches the screen, the clipboard or the disk.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from math_solver import MathSolver
from ocr_local import LocalOcrClient, OcrConfigError

log = logging.getLogger(__name__)


class SolverError(RuntimeError):
    """The pipeline cannot run at all (missing package or model files)."""


@dataclass
class SolveResult:
    """Combined OCR + solve outcome, in the shape main.py pastes from."""

    valid: bool
    equation: str = ""        # LaTeX as the OCR read it (trailing '=' included)
    answer: str = ""          # formatted text to paste
    kind: str = ""            # "evaluate" | "assignment" | "solve"
    confidence: float = 0.0
    detail: str = ""
    reason: str = ""          # why it stopped, when it stopped
    error: str | None = None
    silent: bool = False      # True -> abort without any user-facing noise
    unknowns: tuple[str, ...] = ()  # letters without a value (unknown_symbols / too_many_unknowns)
    learned: tuple[str, ...] = ()   # definitions read from the page, e.g. "v = 12"

    @property
    def ok(self) -> bool:
        return self.valid and bool(self.answer) and self.error is None


#: Outcomes that mean "the user was probably not writing an equation": these
#: never raise a toast, because they happen during ordinary note-taking.
SILENT_REASONS = frozenset({
    "low_confidence", "no_trailing_equals", "no_math",
    "parse_failed", "nothing_to_solve", "chained_equals", "unknown_symbols",
    "too_many_unknowns", "garbled", "odd_symbols",
})


class Solver:
    """Offline OCR followed by local evaluation/solving."""

    def __init__(self, config: dict[str, Any]) -> None:
        try:
            self.ocr = LocalOcrClient(config)
        except OcrConfigError as exc:
            raise SolverError(str(exc)) from exc
        self.math = MathSolver(config)
        self.algebra_min_confidence = float(config.get("math", {}).get("algebra_min_confidence", 0.95))
        if not self.math.available:
            raise SolverError(
                "SymPy is not installed (pip install sympy antlr4-python3-runtime)."
            )

    # ------------------------------------------------------------ session vars
    @property
    def var_count(self) -> int:
        return self.math.var_count

    def clear_session_vars(self) -> int:
        return self.math.clear_session_vars()

    def describe_vars(self) -> str:
        return self.math.describe_vars()

    def warm_up(self) -> None:
        """Load the OCR model and the LaTeX parser ahead of the first solve, so
        the first equation is as quick as the rest (~0.5 s saved)."""
        self.ocr.warm_up()
        try:
            self.math.solve_latex("1+1=")
        except Exception:  # pragma: no cover - only a warm-up
            log.debug("Maths warm-up failed", exc_info=True)

    # ------------------------------------------------------------------ solve
    def solve_png(self, png_bytes: bytes, focus: tuple[int, int] | None = None) -> SolveResult:
        """*focus*: pointer position inside the crop (used by the offline OCR)."""
        ocr = self.ocr.recognize(png_bytes, focus=focus)
        if not ocr.ok:
            return SolveResult(
                valid=False, equation=ocr.latex, confidence=ocr.confidence,
                reason=ocr.reason, error=ocr.error, silent=ocr.silent,
                detail=f"OCR stopped: {ocr.reason}",
            )

        return self._solve_latex(ocr.latex, ocr.confidence)

    def _solve_latex(self, latex: str, confidence: float, learned: tuple[str, ...] = ()) -> SolveResult:
        outcome = self.math.solve_latex(latex)
        if not outcome.ok:
            log.info("Solver stopped (%s): %s", outcome.reason, outcome.detail or outcome.error or "")
            return SolveResult(
                valid=False, equation=latex, confidence=confidence,
                reason=outcome.reason, error=outcome.error, unknowns=outcome.unknowns,
                detail=outcome.detail, silent=outcome.reason in SILENT_REASONS, learned=learned,
            )

        log.info("%s -> %s (%s)", latex, outcome.output, outcome.detail)
        return SolveResult(
            valid=True, equation=latex, answer=outcome.output, kind=outcome.kind,
            confidence=confidence, detail=outcome.detail, learned=learned,
        )

    def try_algebra(self, result: SolveResult) -> SolveResult:
        """Factorise/expand/simplify an expression whose letters have no value."""
        if result.ok or result.reason != "unknown_symbols" or not result.equation:
            return result
        if result.confidence < self.algebra_min_confidence:
            log.info("Not rewriting %r: reading confidence %.2f is below %.2f",
                     result.equation, result.confidence, self.algebra_min_confidence)
            return result
        outcome = self.math.rewrite_expression(result.equation)
        if not outcome.ok:
            return result
        log.info("%s -> %s (%s)", result.equation, outcome.output, outcome.kind)
        return SolveResult(valid=True, equation=result.equation, answer=outcome.output,
                           kind=outcome.kind, confidence=result.confidence,
                           detail=outcome.detail, learned=result.learned)

    # ------------------------------------------------------- page definitions
    def fill_from_page(self, result: SolveResult, png_above: bytes, max_pieces: int = 4,
                       writing_px: float | None = None) -> SolveResult:
        """Look for ``v = 12`` style definitions in the writing above, then retry.

        Reads only short pieces of writing (definitions are short; long lines of
        working are skipped), nearest first, at most *max_pieces*, and stops as
        soon as every unknown letter has a value.
        """
        if not result.unknowns:
            return result
        import io

        import numpy as np
        from PIL import Image

        from ocr_local import tidy_latex
        from page_context import writing_pieces

        with Image.open(io.BytesIO(png_above)) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        engine = self.ocr.engines[0]
        missing = set(result.unknowns)
        learned: list[str] = []
        # 'v = 12.5' is about 8 characters, each roughly as wide as it is tall.
        max_width = int(12 * (writing_px or 30))
        for piece in writing_pieces(rgb, max_pieces, max_width=max_width):
            raw, confidence, truncated = engine.read(piece)
            latex = tidy_latex(raw)
            log.debug("Page above: read %r (confidence %.2f)", latex, confidence)
            if truncated or confidence < self.ocr.min_confidence:
                continue
            found = self.math.learn_definition(latex, wanted=missing)
            if found:
                missing.discard(found[0])
                learned.append(f"{found[0]} = {found[1]}")
                if not missing:
                    break
        if not learned:
            log.info("No definitions for %s found above the equation", ", ".join(sorted(result.unknowns)))
            return result
        return self._solve_latex(result.equation, result.confidence, tuple(learned))
