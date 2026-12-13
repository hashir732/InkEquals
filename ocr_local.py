"""Free, offline math OCR: cropped PNG -> LaTeX, no network and no API key.

Runs ONNX exports of two open handwriting-capable formula recognisers with
onnxruntime on the CPU (no PyTorch needed):

* ``texteller``     - TexTeller (OleehyO), ViT encoder + TrOCR decoder, trained
                       with handwritten formulas. Most accurate; ~300 MB int8.
* ``pix2text-mfr``  - Pix2Text MFR 1.5 (breezedeus, MIT). Smaller and faster.

Fetch the models once with ``python download_models.py``. The engines are tried
in the configured order and the first acceptable reading wins, so the second
one acts as a fallback when the first is unsure.

Screenshots are only ever held in memory here: nothing is written to disk.
The models report no confidence score, so the confidence used for the gate is
the geometric mean of the probabilities of the chosen tokens.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from state import APP_DIR

log = logging.getLogger(__name__)

#: Reasons the pipeline aborts without pasting anything.
REASON_LOW_CONFIDENCE = "low_confidence"
REASON_NO_TRAILING_EQUALS = "no_trailing_equals"
REASON_NO_MATH = "no_math"
REASON_OCR_ERROR = "ocr_error"
REASON_GARBLED = "garbled"

#: Math-mode delimiters and spacing macros around the recognised formula.
_TRAILING_NOISE = re.compile(r"(?:\s|\\[,;:!]|\\quad|\\qquad|\\ |\\\\|\$|\\\)|\\\]|~)+$")
_LEADING_NOISE = re.compile(r"^(?:\s|\$\$|\$|\\\(|\\\[)+")


@dataclass
class OcrResult:
    """Outcome of reading one crop."""

    ok: bool
    latex: str = ""                 # cleaned LaTeX, trailing '=' intact
    confidence: float = 0.0
    reason: str = ""                # one of the REASON_* constants when not ok
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def silent(self) -> bool:
        """True when this outcome should abort quietly (no toast, no paste)."""
        return self.reason in (REASON_LOW_CONFIDENCE, REASON_NO_TRAILING_EQUALS, REASON_NO_MATH,
                               REASON_GARBLED)


class OcrConfigError(RuntimeError):
    """Raised when OCR cannot run at all (missing package or model files)."""


def clean_latex(latex: str) -> str:
    """Strip math-mode delimiters and trailing spacing macros."""
    text = (latex or "").strip()
    text = _LEADING_NOISE.sub("", text)
    text = _TRAILING_NOISE.sub("", text)
    return text.strip()

try:  # pragma: no cover - optional until requirements are installed
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:  # pragma: no cover
    import onnxruntime as ort
except ImportError:  # pragma: no cover
    ort = None  # type: ignore[assignment]

try:  # pragma: no cover
    from tokenizers import Tokenizer
except ImportError:  # pragma: no cover
    Tokenizer = None  # type: ignore[assignment]

try:  # pragma: no cover
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

DEFAULT_MODELS_DIR = APP_DIR / "models"
ENGINE_NAMES = ("texteller", "pix2text-mfr")

#: Formatting macros the solver does not need: \mathbf{x} -> x
_STYLE_RE = re.compile(
    r"\\(?:bm|boldsymbol|mathbf|textbf|textit|textsc|textrm|mathit|mathrm|mathsf)\s*\{\s*([^{}]*?)\s*\}"
)
#: A space between two parts of one number ("4 7", "0 . 5"). Pix2Text emits
#: one token per digit, and SymPy would read "4 7" as 4*7.
_SPLIT_NUMBER_RE = re.compile(r"(?<=[\d.])\s+(?=[\d.])")
#: Evidence that a reading is maths rather than prose: a digit, an operator or a command.
_MATHY_RE = re.compile(r"\d|[+\-*/^=]|\\(?:times|cdot|div|frac|sqrt|pi|sum|int)")


def looks_garbled(latex: str) -> bool:
    """A reading that cannot be one handwritten equation: several lines
    (matrix/array, line breaks), or an '=' inside braces (e.g. inside a fraction)."""
    text = latex or ""
    if "\\begin{" in text or "\\\\" in text:
        return True
    depth = 0
    for i, char in enumerate(text):
        if char == "{" and (i == 0 or text[i - 1] != "\\"):
            depth += 1
        elif char == "}" and (i == 0 or text[i - 1] != "\\"):
            depth = max(0, depth - 1)
        elif char == "=" and depth > 0:
            return True
    return False


def looks_like_math(latex: str) -> bool:
    return bool(_MATHY_RE.search(latex or ""))


# ------------------------------------------------------------- pure helpers
def trim_white_border(rgb, threshold: int = 15):
    """Crop an RGB uint8 array to the ink, using the most common corner as background.

    Same rule TexTeller uses at inference time. Returns the input unchanged when
    the image is blank.
    """
    corners = [tuple(rgb[0, 0]), tuple(rgb[0, -1]), tuple(rgb[-1, 0]), tuple(rgb[-1, -1])]
    background = max(set(corners), key=corners.count)
    diff = np.abs(rgb.astype(np.int16) - np.array(background, dtype=np.int16)).max(axis=2)
    ys, xs = np.nonzero(diff > threshold)
    if ys.size == 0:
        return rgb
    return rgb[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def is_blank(rgb, threshold: int = 15) -> bool:
    corners = [tuple(rgb[0, 0]), tuple(rgb[0, -1]), tuple(rgb[-1, 0]), tuple(rgb[-1, -1])]
    background = max(set(corners), key=corners.count)
    diff = np.abs(rgb.astype(np.int16) - np.array(background, dtype=np.int16)).max(axis=2)
    return not bool((diff > threshold).any())


def strip_styles(latex: str) -> str:
    """Remove bold/italic/roman wrappers (repeatedly, innermost first)."""
    previous = None
    text = latex
    while previous != text:
        previous = text
        text = _STYLE_RE.sub(r"\1", text)
    return text


def tidy_latex(latex: str) -> str:
    """Model output -> clean LaTeX for the solver."""
    text = strip_styles(latex or "")
    text = re.sub(r"\s+", " ", text).strip()
    text = _SPLIT_NUMBER_RE.sub("", text)
    return clean_latex(text)


def geometric_mean(probabilities: list[float]) -> float:
    if not probabilities:
        return 0.0
    return math.exp(sum(math.log(max(p, 1e-12)) for p in probabilities) / len(probabilities))


# ------------------------------------------------------------------ engines
class OnnxFormulaEngine:
    """Greedy encoder-decoder inference over two ONNX files and a tokenizer.json."""

    name = "base"
    bos_id = 0
    eos_id = 2

    def __init__(self, folder: Path, threads: int = 0, max_tokens: int = 160) -> None:
        if np is None or ort is None or Tokenizer is None or Image is None:
            raise OcrConfigError(
                "Local OCR needs numpy, onnxruntime, tokenizers and Pillow "
                "(pip install -r requirements.txt)."
            )
        self.folder = Path(folder)
        missing = [f for f in ("encoder_model.onnx", "tokenizer.json") if not (self.folder / f).is_file()]
        if not any((self.folder / f).is_file() for f in ("decoder_model_merged.onnx", "decoder_model.onnx")):
            missing.append("decoder_model.onnx")
        if missing:
            raise OcrConfigError(
                f"{self.name} model files missing in {self.folder} ({', '.join(missing)}). "
                "Run: python download_models.py"
            )
        self.threads = int(threads)
        self.max_tokens = int(max_tokens)
        self._encoder = None
        self._decoder = None
        self._past_inputs: list = []
        self._tokenizer = None
        self._load_lock = threading.Lock()

    # ------------------------------------------------------------- loading
    def load(self) -> None:
        """Open the ONNX sessions (a few seconds); safe to call repeatedly."""
        with self._load_lock:
            if self._decoder is not None:
                return
            started = time.monotonic()
            options = ort.SessionOptions()
            if self.threads > 0:
                options.intra_op_num_threads = self.threads
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            providers = ["CPUExecutionProvider"]
            self._encoder = ort.InferenceSession(str(self.folder / "encoder_model.onnx"),
                                                 options, providers=providers)
            # A decoder with a key/value cache (made by download_models.py) skips
            # re-reading the whole image summary at every token: ~3x faster.
            merged = self.folder / "decoder_model_merged.onnx"
            decoder_path = merged if merged.is_file() else self.folder / "decoder_model.onnx"
            self._decoder = ort.InferenceSession(str(decoder_path), options, providers=providers)
            self._past_inputs = [i for i in self._decoder.get_inputs()
                                 if i.name.startswith("past_key_values.")]
            self._tokenizer = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
            log.info("Loaded %s OCR model (%s) in %.1fs", self.name,
                     "cached decoder" if self._past_inputs else "plain decoder",
                     time.monotonic() - started)

    # --------------------------------------------------------- preprocessing
    def preprocess(self, rgb):  # pragma: no cover - overridden
        raise NotImplementedError

    # ------------------------------------------------------------ inference
    def read(self, rgb) -> tuple[str, float, bool]:
        """Recognise one RGB uint8 array. Returns (latex, confidence, truncated)."""
        self.load()
        pixel_values = self.preprocess(rgb)
        hidden = self._encoder.run(None, {"pixel_values": pixel_values})[0]
        step = self._cached_steps(hidden) if self._past_inputs else self._plain_steps(hidden)
        ids = [self.bos_id]
        probabilities: list[float] = []
        truncated = True
        for _ in range(self.max_tokens):
            logits = step(ids).astype(np.float64)
            logits -= logits.max()
            probs = np.exp(logits)
            probs /= probs.sum()
            token = int(probs.argmax())
            probabilities.append(float(probs[token]))
            if token == self.eos_id:
                truncated = False
                break
            ids.append(token)
        text = self._tokenizer.decode(ids[1:], skip_special_tokens=True)
        return text, geometric_mean(probabilities), truncated

    def _plain_steps(self, hidden):
        """Next-token logits by re-running the decoder over the whole prefix."""
        def step(ids: list[int]):
            return self._decoder.run(None, {
                "input_ids": np.array([ids], dtype=np.int64),
                "encoder_hidden_states": hidden,
            })[0][0, -1]
        return step

    def _cached_steps(self, hidden):
        """Next-token logits feeding only the newest token plus the key/value cache."""
        batch = hidden.shape[0]
        past = {i.name: np.zeros((batch, i.shape[1], 0, i.shape[3]), dtype=np.float32)
                for i in self._past_inputs}
        output_names = [o.name for o in self._decoder.get_outputs()]
        first = [True]

        def step(ids: list[int]):
            feed = {
                "input_ids": np.array([ids[-1:]], dtype=np.int64),
                "encoder_hidden_states": hidden,
                "use_cache_branch": np.array([not first[0]], dtype=bool),
                **past,
            }
            results = self._decoder.run(None, feed)
            for name, value in zip(output_names[1:], results[1:]):
                # The image (".encoder.") keys/values are computed once, on the
                # first step; later steps return empty placeholders for them.
                if first[0] or ".decoder." in name:
                    past[name.replace("present.", "past_key_values.", 1)] = value
            first[0] = False
            return results[0][0, -1]
        return step


class TexTellerEngine(OnnxFormulaEngine):
    """TexTeller: grayscale, trimmed, longest side 448, normalised, zero-padded to 448x448."""

    name = "texteller"
    bos_id, eos_id = 0, 2
    size = 448
    mean = 0.9545467
    std = 0.15394445

    def preprocess(self, rgb):
        trimmed = trim_white_border(rgb)
        image = Image.fromarray(trimmed).convert("L")
        width, height = image.size
        # torchvision Resize(size=447, max_size=448): shorter side -> 447 unless
        # that pushes the longer side past 448.
        scale = (self.size - 1) / min(width, height)
        if max(width, height) * scale > self.size:
            scale = self.size / max(width, height)
        new_size = (max(1, min(self.size, round(width * scale))),
                    max(1, min(self.size, round(height * scale))))
        image = image.resize(new_size, Image.BICUBIC)
        array = (np.asarray(image, dtype=np.float32) / 255.0 - self.mean) / self.std
        canvas = np.zeros((self.size, self.size), dtype=np.float32)  # pad after normalising, like TexTeller
        canvas[:array.shape[0], :array.shape[1]] = array
        return canvas[None, None, :, :]


class Pix2TextMfrEngine(OnnxFormulaEngine):
    """Pix2Text MFR: RGB, trimmed with a small margin, stretched to 384x384, (x-0.5)/0.5."""

    name = "pix2text-mfr"
    bos_id, eos_id = 1, 2
    size = 384
    margin = 8

    def __init__(self, folder: Path, threads: int = 0, max_tokens: int = 160) -> None:
        super().__init__(folder, threads, max_tokens)
        config_path = self.folder / "preprocessor_config.json"
        if config_path.is_file():
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            self.size = int(cfg.get("size", {}).get("height", self.size))

    def preprocess(self, rgb):
        trimmed = trim_white_border(rgb)
        height, width = trimmed.shape[:2]
        background = tuple(int(v) for v in rgb[0, 0])
        framed = Image.new("RGB", (width + 2 * self.margin, height + 2 * self.margin), background)
        framed.paste(Image.fromarray(trimmed), (self.margin, self.margin))
        image = framed.resize((self.size, self.size), Image.BICUBIC)
        array = (np.asarray(image, dtype=np.float32) / 255.0 - 0.5) / 0.5
        return array.transpose(2, 0, 1)[None, :, :, :]


ENGINE_CLASSES = {"texteller": TexTellerEngine, "pix2text-mfr": Pix2TextMfrEngine}


# ------------------------------------------------------------------- client
class LocalOcrClient:
    """Reads a crop with the configured engines: recognize() -> OcrResult."""

    def __init__(self, config: dict[str, Any]) -> None:
        ocr_cfg = config.get("ocr", {})
        local_cfg = ocr_cfg.get("local", {})
        self.min_confidence = float(local_cfg.get("min_confidence", 0.85))
        self.restore_trailing_equals = bool(local_cfg.get("restore_trailing_equals", True))
        self.cleanup = bool(local_cfg.get("cleanup", True))
        models_dir = Path(local_cfg.get("models_dir") or DEFAULT_MODELS_DIR)
        if not models_dir.is_absolute():
            models_dir = APP_DIR / models_dir
        names = list(local_cfg.get("engines", list(ENGINE_NAMES)))
        threads = int(local_cfg.get("threads", 0))
        max_tokens = int(local_cfg.get("max_tokens", 160))

        self.engines: list[OnnxFormulaEngine] = []
        problems: list[str] = []
        for name in names:
            cls = ENGINE_CLASSES.get(name)
            if cls is None:
                problems.append(f"unknown engine {name!r} (choose from {', '.join(ENGINE_CLASSES)})")
                continue
            try:
                self.engines.append(cls(models_dir / name, threads=threads, max_tokens=max_tokens))
            except OcrConfigError as exc:
                problems.append(str(exc))
        for problem in problems:
            log.warning("Local OCR: %s", problem)
        if not self.engines:
            raise OcrConfigError("No local OCR engine is usable: " + "; ".join(problems))

    def warm_up(self) -> None:
        """Load the first engine now so the first solve is not slowed by it."""
        try:
            self.engines[0].load()
        except Exception:  # pragma: no cover - reported again on first use
            log.exception("Could not load %s", self.engines[0].name)

    # ------------------------------------------------------------------ call
    def recognize(self, png_bytes: bytes, focus: tuple[int, int] | None = None) -> OcrResult:
        """Read the PNG (in memory only) with each engine until one is acceptable.

        *focus* is the pointer position inside the crop; the cleanup step uses
        it to keep only the equation that ends there.
        """
        try:
            with Image.open(io.BytesIO(png_bytes)) as image:
                rgb = np.asarray(image.convert("RGB"), dtype=np.uint8).copy()
        except Exception as exc:
            return OcrResult(ok=False, reason=REASON_OCR_ERROR, error=f"Unreadable image: {exc}")
        if self.cleanup:
            from ink_cleanup import clean_crop
            started = time.monotonic()
            rgb = clean_crop(rgb, focus)
            log.debug("Cleaned crop to %sx%s in %.0f ms", rgb.shape[1], rgb.shape[0],
                      (time.monotonic() - started) * 1000)
        if is_blank(rgb):
            log.info("Crop is blank; aborting quietly.")
            return OcrResult(ok=False, reason=REASON_NO_MATH)

        best: OcrResult | None = None
        for engine in self.engines:
            started = time.monotonic()
            try:
                raw, confidence, truncated = engine.read(rgb)
            except Exception as exc:
                log.warning("%s failed: %s", engine.name, exc, exc_info=True)
                result = OcrResult(ok=False, reason=REASON_OCR_ERROR, error=f"{engine.name}: {exc}")
            else:
                result = self.interpret(raw, confidence, truncated, engine.name)
                log.info("%s read %r (confidence %.3f) in %.2fs",
                         engine.name, result.latex, confidence, time.monotonic() - started)
            if result.ok:
                return result
            if best is None or (result.reason != REASON_OCR_ERROR and result.confidence >= best.confidence):
                best = result
        return best  # type: ignore[return-value]

    # ------------------------------------------------------------- gatekeeping
    def interpret(self, raw: str, confidence: float, truncated: bool = False,
                  engine: str = "local") -> OcrResult:
        """Accept only non-empty, confident readings that end in '='."""
        latex = tidy_latex(raw)
        meta = {"engine": engine, "raw": raw, "truncated": truncated}
        if not latex:
            return OcrResult(ok=False, reason=REASON_NO_MATH, confidence=confidence, raw=meta)
        if truncated:  # ran out of tokens: almost always a repetition loop on noise
            return OcrResult(ok=False, latex=latex, confidence=0.0,
                             reason=REASON_LOW_CONFIDENCE, raw=meta)
        if confidence < self.min_confidence:
            return OcrResult(ok=False, latex=latex, confidence=confidence,
                             reason=REASON_LOW_CONFIDENCE, raw=meta)
        if looks_garbled(latex):
            return OcrResult(ok=False, latex=latex, confidence=confidence,
                             reason=REASON_GARBLED, raw=meta)
        if not latex.endswith("=") and self.restore_trailing_equals and looks_like_math(latex):
            # Formula models often drop a final '=' (it is rare in their training
            # data). A solve only fires after the '=' stroke or the solve hotkey,
            # so the '=' is known to be there: put it back for maths-like readings.
            log.debug("%s dropped the trailing '='; restoring it on %r", engine, latex)
            meta["restored_equals"] = True
            latex = latex + "="
        if not latex.endswith("="):
            return OcrResult(ok=False, latex=latex, confidence=confidence,
                             reason=REASON_NO_TRAILING_EQUALS, raw=meta)
        return OcrResult(ok=True, latex=latex, confidence=confidence, raw=meta)
