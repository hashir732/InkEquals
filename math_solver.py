"""Local SymPy solver with session variable memory.

Step 2 of the pipeline. Takes the LaTeX that the OCR read (still carrying its
trailing '='), and decides between three jobs:

* ``3 \\times 47 + 18 =``        -> evaluate            -> "159"
* ``v = 12 =``                   -> assign + evaluate   -> "12"   (remembers v)
* ``2x + 6 = 14 =``              -> solve for x         -> "x = 4"

Everything that only touches LaTeX strings lives in module-level functions so
it can be tested without SymPy installed.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

try:  # pragma: no cover - optional until requirements are installed
    import sympy
    from sympy import Eq, Symbol
except ImportError:  # pragma: no cover
    sympy = None  # type: ignore[assignment]
    Eq = Symbol = None  # type: ignore[assignment]

#: Reasons for a silent abort (no paste).
REASON_NO_TRAILING_EQUALS = "no_trailing_equals"
REASON_CHAINED_EQUALS = "chained_equals"
REASON_PARSE_FAILED = "parse_failed"
REASON_NOTHING_TO_SOLVE = "nothing_to_solve"
REASON_TOO_MANY_UNKNOWNS = "too_many_unknowns"
REASON_NO_SOLUTION = "no_solution"
REASON_UNAVAILABLE = "solver_unavailable"
REASON_UNKNOWN_SYMBOLS = "unknown_symbols"
REASON_ODD_SYMBOLS = "odd_symbols"

#: Variable names a handwritten equation can contain: one letter (optionally
#: subscripted, v_0) or a Greek letter. Anything longer (e.g. "vert" from
#: LaTeX \\vert) comes from a misread, not from the page.
_VARIABLE_RE = re.compile(r"^[A-Za-z](_\{?[A-Za-z0-9]+\}?)?$")
_GREEK = frozenset("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
                   "omicron pi rho sigma tau upsilon phi chi psi omega".split())

#: Constants that stay constants unless the user explicitly assigns them.
#: Both "e" and "E" are Euler's number (handwritten e is usually lower case).
PROTECTED_NAMES = ("pi", "e", "E", "I")
_CONSTANT_VALUES = {"pi": "pi", "e": "E", "E": "E", "I": "I"}

#: A degree sign: 30^{\circ}, 30^\circ, 30°
_DEGREE_RE = re.compile(r"\^\s*\{\s*\\circ\s*\}|\^\s*\\circ|°")
#: \log with no base: base 10, as on a calculator (\ln stays natural).
_PLAIN_LOG_RE = re.compile(r"\\log(?![a-zA-Z_])(?!\s*_)")
#: A percent sign: 12\% -> 12/100
_PERCENT_RE = re.compile(r"\\%|%")
#: A trig function's bracketed angle: \sin(90e), \cos\left(30^{o}\right)
_TRIG_ARG_RE = re.compile(r"(\\(?:sin|cos|tan|sec|csc|cot)\s*(?:\\left)?\()([^()]*?)((?:\\right)?\))")
#: A handwritten degree sign misread at the end of an angle: 90e, 90^{o}, 90^0
_MISREAD_DEGREE_RE = re.compile(r"(\d)\s*(?:e|\^\s*\{?\s*[oO0]\s*\}?)\s*$")


def _fix_degree_signs(latex: str) -> str:
    """Inside sin/cos/tan, a small circle after the number is a degree sign."""
    return _TRIG_ARG_RE.sub(
        lambda m: m.group(1) + _MISREAD_DEGREE_RE.sub(r"\1^{\\circ}", m.group(2)) + m.group(3),
        latex,
    )

#: Letters whose handwritten upper and lower case look alike, so OCR mixes them
#: up. A stored ``v`` also answers to ``V`` unless ``V`` was defined itself.
CASE_AMBIGUOUS_LETTERS = frozenset("ckopsuvwxz")

#: LaTeX that is a bare symbol: a, x, v_0, \alpha, \theta_{1}, pi, \pi
_SYMBOL_RE = re.compile(
    r"^\s*(?:\\(?:alpha|beta|gamma|delta|epsilon|theta|lambda|mu|nu|pi|rho|sigma|tau|phi|omega)"
    r"|pi|[A-Za-z])"
    r"(?:_\{?[A-Za-z0-9]+\}?)?\s*$"
)

#: A standalone plain-text "pi" (not "\pi", not part of a longer word such as "pix").
#: The LaTeX parser would otherwise read it as p*i.
_BARE_PI_RE = re.compile(r"(?<![\\A-Za-z])pi(?![A-Za-z])")


def normalize_constants(latex: str) -> str:
    """Rewrite a plain-text ``pi`` as ``\\pi`` so it parses as one symbol."""
    return _BARE_PI_RE.sub(r"\\pi ", latex or "")


def normalize_notation(latex: str) -> str:
    """Calculator conventions the LaTeX parser does not know.

    ``30°`` -> 30·π/180, ``\\log`` (no base) -> base 10, ``12%`` -> 12/100.
    """
    text = normalize_constants(latex)
    text = _fix_degree_signs(text)
    text = _DEGREE_RE.sub(r"\\cdot\\frac{\\pi}{180}", text)
    text = _PLAIN_LOG_RE.sub(r"\\log_{10}", text)
    text = _PERCENT_RE.sub(r"/100", text)
    return text


class ParseFailure(RuntimeError):
    """The LaTeX could not be turned into a SymPy expression."""


@dataclass
class MathOutcome:
    """What the solver decided, ready for the inserter."""

    ok: bool
    output: str = ""          # exactly what gets pasted next to '='
    kind: str = ""            # "evaluate" | "assignment" | "solve"
    expression: str = ""      # the LaTeX body, trailing '=' removed
    detail: str = ""          # human-readable note for the log
    reason: str = ""          # REASON_* when not ok
    error: str | None = None
    unknowns: tuple[str, ...] = ()  # letters without a value, when that is why it stopped


# --------------------------------------------------------------- LaTeX string
def strip_trailing_equals(latex: str) -> str | None:
    """Remove ONLY the final trailing '='. None when there isn't one."""
    text = (latex or "").strip()
    if not text.endswith("="):
        return None
    return text[:-1].strip()


def split_top_level_equals(body: str) -> list[str]:
    """Split on '=' signs that are not nested inside braces or \\left(...\\right).

    ``\\frac{a=b}{c}`` is one part; ``2x + 6 = 14`` is two.
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    index = 0
    length = len(body)
    while index < length:
        char = body[index]
        if char == "\\" and index + 1 < length:
            current.append(body[index:index + 2])  # keep escapes atomic
            index += 2
            continue
        if char in "{[(":
            depth += 1
        elif char in "}])":
            depth = max(0, depth - 1)
        if char == "=" and depth == 0:
            parts.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    parts.append("".join(current).strip())
    return [p for p in parts if p != ""] or [""]


def looks_like_bare_symbol(latex: str) -> bool:
    """Cheap pre-check for 'the left side is a single standalone symbol'."""
    return bool(_SYMBOL_RE.match(latex or ""))


def tidy_output(text: str) -> str:
    """Make SymPy's text fit for a handwritten page: ** -> ^, tighter spacing."""
    out = (text or "").replace("**", "^")
    out = re.sub(r"\s*\*\s*", "*", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def format_algebra(expr) -> str:
    """An algebraic answer the way it is handwritten: (x - 2)(x - 3), x^2 + 2x + 1."""
    if sympy is not None and isinstance(expr, sympy.Mul):
        number, factors = expr.as_coeff_mul()
        pieces = sorted((format_algebra(f) for f in factors), key=lambda t: (not t.startswith("("), t))
        text = "".join(f"({p})" if not p.startswith("(") and any(op in p for op in " +-") else p
                       for p in pieces)
        if number == -1:
            return "-" + text
        return (format_algebra(number) if number != 1 else "") + text
    if sympy is not None and isinstance(expr, sympy.Pow) and isinstance(expr.base, sympy.Add):
        return f"({format_algebra(expr.base)})^{format_algebra(expr.exp)}"
    text = sympy.sstr(expr, order="lex", full_prec=False) if sympy is not None else str(expr)
    text = tidy_output(text)
    text = re.sub(r"(?<![\w.])(\d+)\.0(?!\d)", r"\1", text)       # 5.0 -> 5
    text = re.sub(r"(\d)\*(?=[A-Za-z(])", r"\1", text)             # 2*x -> 2x
    text = re.sub(r"\)\*\(", ")(", text)                          # )*( -> )(
    return text


# ------------------------------------------------------------------- solver
class MathSolver:
    """Evaluates, assigns and solves - and remembers variables for the session."""

    def __init__(self, config: dict[str, Any]) -> None:
        math_cfg = config.get("math", {})
        self.precision = int(math_cfg.get("float_precision", 6))
        #: "decimal" (506.667), "exact" (1520/3) or "both" (1520/3 ≈ 506.667)
        self.answer_style = str(math_cfg.get("answer_style", "decimal")).lower()
        #: "degrees": sin(30) = 0.5, as on a school calculator; "radians": sin(30) = -0.988
        self.angle_unit = str(math_cfg.get("angle_unit", "degrees")).lower()
        #: An expression whose letters have no value is factorised, expanded or
        #: simplified instead of being left unanswered.
        self.algebra = bool(math_cfg.get("algebra", True))
        self.max_solutions = int(math_cfg.get("max_solutions", 4))
        self.use_session_vars = bool(math_cfg.get("session_variables", True))
        self.protected = tuple(math_cfg.get("protected_symbols", PROTECTED_NAMES))
        self.backend = str(math_cfg.get("latex_backend", "auto"))
        self.session_vars: dict[Any, Any] = {}
        self._lock = threading.RLock()
        self.available = sympy is not None

    # ------------------------------------------------------- session memory
    @property
    def var_count(self) -> int:
        with self._lock:
            return len(self.session_vars)

    def describe_vars(self) -> str:
        with self._lock:
            if not self.session_vars:
                return "no variables stored"
            return ", ".join(f"{name} = {self.format_value(value)}"
                             for name, value in sorted(self.session_vars.items(), key=lambda kv: str(kv[0])))

    def clear_session_vars(self) -> int:
        """Forget every user-defined variable. Returns how many were dropped."""
        with self._lock:
            count = len(self.session_vars)
            self.session_vars.clear()
        log.info("Cleared %d session variable(s)", count)
        return count

    # ----------------------------------------------------------- entry point
    def solve_latex(self, latex: str) -> MathOutcome:
        if not self.available:
            return MathOutcome(ok=False, reason=REASON_UNAVAILABLE,
                               error="SymPy is not installed (pip install sympy antlr4-python3-runtime).")
        body = strip_trailing_equals(latex)
        if body is None:
            return MathOutcome(ok=False, reason=REASON_NO_TRAILING_EQUALS,
                               detail=f"{latex!r} does not end in '='")
        if not body:
            return MathOutcome(ok=False, reason=REASON_PARSE_FAILED,
                               detail="nothing before the '='")

        parts = split_top_level_equals(body)
        try:
            if len(parts) == 1:
                return self._evaluate_expression(parts[0], body)
            if len(parts) == 2:
                return self._handle_equation(parts[0], parts[1], body)
            return MathOutcome(ok=False, reason=REASON_CHAINED_EQUALS, expression=body,
                               detail=f"{len(parts)} '=' signs found; chained equations are not supported")
        except ParseFailure as exc:
            return MathOutcome(ok=False, reason=REASON_PARSE_FAILED, expression=body,
                               error=str(exc), detail=f"could not parse {body!r}")
        except Exception as exc:  # SymPy can raise almost anything on odd input
            log.debug("Solver failure for %r", body, exc_info=True)
            return MathOutcome(ok=False, reason=REASON_PARSE_FAILED, expression=body,
                               error=str(exc))

    # ------------------------------------------------------------- branches
    def _odd_symbols(self, *exprs) -> list[str]:
        """Names that cannot be a handwritten variable (a sign of a misread)."""
        names = set()
        for expr in exprs:
            names |= {str(s) for s in getattr(expr, "free_symbols", set())}
        return sorted(n for n in names
                      if not _VARIABLE_RE.match(n) and n.lower() not in _GREEK and n not in self.protected)

    def _evaluate_expression(self, text: str, body: str) -> MathOutcome:
        parsed = self.parse(text)
        odd = self._odd_symbols(parsed)
        if odd:
            return MathOutcome(ok=False, reason=REASON_ODD_SYMBOLS, expression=body,
                               detail=f"not a handwritten variable: {', '.join(odd)}")
        expr = self._substitute(parsed)
        value = self._evaluate(expr)
        unknown = sorted(str(s) for s in getattr(value, "free_symbols", set()))
        if unknown:
            # 'x =' or a misread letter: there is no number to paste, and pasting
            # the letters back would only add clutter to the page.
            return MathOutcome(ok=False, reason=REASON_UNKNOWN_SYMBOLS, expression=body,
                               detail=f"result still contains unknowns ({', '.join(unknown)})",
                               unknowns=tuple(unknown))
        return MathOutcome(ok=True, output=self.format_value(value), kind="evaluate",
                           expression=body, detail=f"evaluated {text!r}")

    def _handle_equation(self, lhs_text: str, rhs_text: str, body: str) -> MathOutcome:
        lhs = self.parse(lhs_text)
        rhs = self.parse(rhs_text)
        odd = self._odd_symbols(lhs, rhs)
        if odd:
            return MathOutcome(ok=False, reason=REASON_ODD_SYMBOLS, expression=body,
                               detail=f"not a handwritten variable: {', '.join(odd)}")

        if self._is_assignment(lhs, rhs, lhs_text):
            return self._assign(lhs, rhs, body)

        lhs_s = self._substitute(lhs)
        rhs_s = self._substitute(rhs)
        difference = lhs_s - rhs_s
        unknowns = sorted(getattr(difference, "free_symbols", set()), key=str)

        if not unknowns:
            return MathOutcome(ok=False, reason=REASON_NOTHING_TO_SOLVE, expression=body,
                               detail="no unknown left to solve for")
        if len(unknowns) > 1:
            names = ", ".join(str(u) for u in unknowns)
            return MathOutcome(ok=False, reason=REASON_TOO_MANY_UNKNOWNS, expression=body,
                               detail=f"{len(unknowns)} unknowns ({names}); assign some first",
                               unknowns=tuple(str(u) for u in unknowns))

        unknown = unknowns[0]
        solutions = sympy.solve(Eq(lhs_s, rhs_s), unknown, dict=False)
        if isinstance(solutions, dict):  # solve() occasionally returns a mapping
            solutions = [solutions.get(unknown)]
        solutions = [s for s in (solutions or []) if s is not None]
        if not solutions:
            return MathOutcome(ok=False, reason=REASON_NO_SOLUTION, expression=body,
                               detail=f"no solution for {unknown}")
        solutions = self._order_solutions(solutions)[:self.max_solutions]
        rendered = ", ".join(self.format_value(self._evaluate(s)) for s in solutions)
        return MathOutcome(ok=True, output=f"{unknown} = {rendered}", kind="solve",
                           expression=body,
                           detail=f"solved for {unknown} ({len(solutions)} root(s))")

    def _assign(self, symbol, rhs, body: str) -> MathOutcome:
        value = self._evaluate(self._substitute(rhs))
        with self._lock:
            previous = self.session_vars.get(symbol)
            self.session_vars[symbol] = value
        rendered = self.format_value(value)
        note = f"{symbol} = {rendered}"
        if previous is not None:
            note += f" (was {self.format_value(previous)})"
        if str(symbol) in self.protected:
            log.warning("Overriding protected constant %s by explicit assignment", symbol)
        log.info("Stored session variable %s", note)
        return MathOutcome(ok=True, output=rendered, kind="assignment",
                           expression=body, detail=f"assigned {note}")

    def rewrite_expression(self, latex: str) -> MathOutcome:
        """'x^2 - 5x + 6 =' -> '(x - 2)(x - 3)': algebra for an expression whose
        letters have no value.

        Prefers a factorised form when factorising changes something, then the
        simplified form, then the expanded form. A lone letter or anything that
        cannot be rewritten gives no answer (nothing useful to paste).
        """
        body = strip_trailing_equals(latex)
        fail = MathOutcome(ok=False, reason=REASON_UNKNOWN_SYMBOLS, expression=body or "")
        if not self.algebra or not body:
            return fail
        parts = split_top_level_equals(body)
        if len(parts) != 1:
            return fail
        try:
            written = self._substitute(self.parse(parts[0]))
            simplified = self._evaluate(written)
            letters = getattr(simplified, "free_symbols", None)
            if not letters:
                return fail
            # Only ordinary algebra in plain letters: a misread page tends to
            # produce Greek letters, symbols, logs, limits or trig.
            if any(not re.fullmatch(r"[A-Za-z]", str(letter)) for letter in letters):
                return fail
            if not written.is_rational_function(*letters):
                return fail
            factored = sympy.factor(simplified)
            expanded = sympy.expand(simplified)
        except Exception:
            return fail
        same = lambda a, b: sympy.srepr(a) == sympy.srepr(b)
        if isinstance(factored, sympy.Mul) and not same(factored, sympy.expand(written)) \
                and any(isinstance(a, (sympy.Add, sympy.Pow)) for a in factored.args):
            kind, result = "factorised", factored
        elif not same(simplified, written):
            kind, result = "simplified", simplified
        elif not same(expanded, written):
            kind, result = "expanded", expanded
        else:
            return fail
        return MathOutcome(ok=True, output=format_algebra(result), kind=kind,
                           expression=body, detail=f"{kind} {parts[0]!r}")

    def learn_definition(self, latex: str, wanted: set[str] | None = None) -> tuple[str, str] | None:
        """Store ``v = 12`` read from elsewhere on the page. Returns (name, value) or None.

        Accepts the line with or without a trailing '=' (``v = 12``, ``v = 12 =``,
        ``v = 12 = 12``). Only a single letter set to a number counts, and with
        *wanted* only those letters (upper/lower case of look-alike letters match).
        """
        if not self.available or not latex:
            return None
        body = strip_trailing_equals(latex)
        parts = split_top_level_equals(body if body is not None else latex.strip())
        if len(parts) < 2 or not looks_like_bare_symbol(parts[0]):
            return None
        try:
            symbol = self.parse(parts[0])
            value = self._evaluate(self._substitute(self.parse(parts[1])))
        except Exception:
            return None
        if Symbol is None or not isinstance(symbol, Symbol) or not getattr(value, "is_number", False):
            return None
        name = str(symbol)
        if wanted is not None:
            matches = {name} | ({name.swapcase()} if name.lower() in CASE_AMBIGUOUS_LETTERS else set())
            hit = matches & wanted
            if not hit:
                return None
            symbol = Symbol(hit.pop())  # store it under the letter the equation uses
        with self._lock:
            self.session_vars[symbol] = value
        log.info("Learned %s = %s from the page", symbol, self.format_value(value))
        return str(symbol), self.format_value(value)

    # ------------------------------------------------------------- internals
    def _is_assignment(self, lhs, rhs, lhs_text: str) -> bool:
        """A single standalone symbol on the left that is absent on the right."""
        if Symbol is None or not isinstance(lhs, Symbol):
            return False
        if not looks_like_bare_symbol(lhs_text):
            return False
        return lhs not in getattr(rhs, "free_symbols", set())

    def parse(self, latex: str):
        """parse_latex with an ANTLR -> Lark fallback and a readable failure."""
        if sympy is None:  # pragma: no cover
            raise ParseFailure("SymPy is not installed")
        from sympy.parsing.latex import parse_latex  # imported late: pulls in antlr4

        text = normalize_notation(latex).strip()
        if not text:
            raise ParseFailure("empty expression")
        backends: list[str | None]
        if self.backend == "antlr":
            backends = [None]
        elif self.backend == "lark":
            backends = ["lark"]
        else:
            backends = [None, "lark"]
        errors: list[str] = []
        for backend in backends:
            try:
                if backend is None:
                    return parse_latex(text)
                return parse_latex(text, backend=backend)
            except Exception as exc:
                errors.append(f"{backend or 'antlr'}: {exc}")
                continue
        raise ParseFailure(
            f"could not parse {text!r} ({'; '.join(errors)}). "
            "If this mentions antlr4, the installed antlr4-python3-runtime does not "
            "match SymPy's expected version - see the README."
        )

    def _substitute(self, expr):
        """Apply session variables (and constant protection) to a fixed point."""
        if expr is None or not hasattr(expr, "free_symbols"):
            return expr
        result = expr
        with self._lock:
            variables = dict(self.session_vars)
        for name in self.protected:
            if sympy is None:
                break
            symbol = Symbol(name)
            if symbol in variables:
                continue  # the user explicitly assigned it; honour that
            constant = _CONSTANT_VALUES.get(name)
            if constant is not None:
                result = result.subs(symbol, getattr(sympy, constant))
        result = self._apply_angle_unit(result)
        if not self.use_session_vars or not variables:
            return result
        variables = self._with_case_aliases(variables)
        for _ in range(10):  # resolve chains such as a = 2, b = a + 1
            substituted = result.subs(variables)
            if substituted == result:
                break
            result = substituted
        return result

    def _apply_angle_unit(self, expr):
        """In degrees mode, sin(30) means 30 degrees and asin(0.5) answers 30.

        An angle that already contains pi (sin(pi/6), or 30° which became
        30·pi/180) is left alone, so radians written with pi still work.
        """
        if self.angle_unit != "degrees" or sympy is None or not hasattr(expr, "replace"):
            return expr
        if expr.has(sympy.Limit, sympy.Integral, sympy.Derivative):
            return expr  # calculus is done in radians
        forward = (sympy.sin, sympy.cos, sympy.tan, sympy.sec, sympy.csc, sympy.cot)
        inverse = (sympy.asin, sympy.acos, sympy.atan, sympy.asec, sympy.acsc, sympy.acot)
        expr = expr.replace(
            lambda f: isinstance(f, forward) and not f.args[0].has(sympy.pi),
            lambda f: f.func(f.args[0] * sympy.pi / 180),
        )
        return expr.replace(lambda f: isinstance(f, inverse), lambda f: f * 180 / sympy.pi)

    @staticmethod
    def _with_case_aliases(variables: dict) -> dict:
        """Let a stored v answer to V (and back) for look-alike letters."""
        aliased = dict(variables)
        names = {str(symbol) for symbol in variables}
        for symbol, value in variables.items():
            name = str(symbol)
            if len(name) == 1 and name.lower() in CASE_AMBIGUOUS_LETTERS:
                other = name.swapcase()
                if other not in names:
                    aliased[Symbol(other)] = value
        return aliased

    @staticmethod
    def _evaluate(expr):
        """Finish the arithmetic: run doit(), then simplify what remains."""
        if expr is None or sympy is None or not hasattr(expr, "free_symbols"):
            return expr
        result = expr
        try:
            result = result.doit()
        except Exception:  # pragma: no cover
            pass
        try:
            simplified = sympy.simplify(result)
            if simplified is not None:
                result = simplified
        except Exception:  # pragma: no cover
            pass
        return result

    @staticmethod
    def _order_solutions(solutions: list):
        """Real roots first, each group ascending - stable output for pasting."""
        def key(value):
            try:
                imaginary = complex(value).imag
                return (abs(imaginary) > 1e-12, complex(value).real, str(value))
            except Exception:
                return (True, 0.0, str(value))
        try:
            return sorted(solutions, key=key)
        except Exception:  # pragma: no cover
            return list(solutions)

    # ------------------------------------------------------------ formatting
    def format_value(self, expr) -> str:
        """Render a value the way it should look beside a handwritten '='.

        Whole numbers stay whole. Other numbers follow ``answer_style``:
        decimal (506.667), exact (1520/3) or both (1520/3 ≈ 506.667).
        """
        if expr is None:
            return ""
        if sympy is None or not hasattr(expr, "free_symbols"):
            return tidy_output(str(expr))
        exact = self._format_exact(expr)
        if self.answer_style == "exact":
            return exact
        decimal = self._format_decimal(expr)
        if decimal is None or decimal == exact:
            return exact
        if self.answer_style == "both":
            return f"{exact} ≈ {decimal}"
        return decimal

    def _format_decimal(self, expr) -> str | None:
        """A plain number as a decimal; None for anything that isn't one."""
        try:
            if not expr.is_number or expr.free_symbols:
                return None
            if expr.is_Integer:
                return str(int(expr))
            value = complex(sympy.N(expr, self.precision + 4))
        except (TypeError, ValueError, AttributeError):
            return None
        if abs(value.imag) > 1e-12 * max(1.0, abs(value.real)):
            return None  # complex roots keep their exact form
        return f"{value.real:.{self.precision}g}"

    def _format_exact(self, expr) -> str:
        try:
            if expr.is_Integer:
                return str(int(expr))
            if expr.is_Rational and not expr.is_Integer:
                return f"{expr.p}/{expr.q}"
            if expr.is_number and expr.has(sympy.Float):
                value = float(expr)
                text = f"{value:.{self.precision}g}"
                return text
            if expr.is_number and expr.is_real is True and expr.free_symbols == set():
                return tidy_output(sympy.sstr(expr))
        except (TypeError, ValueError, AttributeError):
            pass
        return tidy_output(sympy.sstr(expr))


