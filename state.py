"""Configuration loading and thread-safe runtime state for InkEquals."""

from __future__ import annotations

import copy
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

#: Folder holding config.json, the log, the models and the switch position:
#: next to InkEquals.exe when packaged, next to the source otherwise.
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) \
    else Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
EXAMPLE_CONFIG_PATH = APP_DIR / "config.example.json"

#: Every key InkEquals understands, with the shipped default.
DEFAULTS: dict[str, Any] = {
    "start_enabled": False,
    "toggle_hotkey": "<ctrl>+8",
    "solve_hotkey": "<f9>",
    "trigger_mode": "auto_pen_up",          # "auto_pen_up" | "solve_hotkey"
    "output_mode": "text",                  # "text" | "ink_image"
    "cooldown_seconds": 2.0,
    "status_switch": {                      # floating ON/OFF pill: click to toggle, drag to move
        "enabled": True,
        "only_over_onenote": True,          # hide it whenever OneNote is not the window in front
        "opacity": 0.92,
        "font_size": 11,
        "top_px": 140,                      # first-run position: this far from the top, at the right edge
        "margin_px": 16,
    },
    "notifications": {
        "toast": True,
        "overlay": True,
        "overlay_ms": 1000,
        "corner": "bottom_right",
        "announce_results": True,
    },
    "window_guard": {
        "enabled": True,
        # Store app (OneNote for Windows 10) and the Microsoft 365 desktop app (ONENOTE.EXE)
        "class_names": ["ApplicationFrameWindow", "Windows.UI.Core.CoreWindow", "Framework::CFrame"],
        "title_contains": ["OneNote"],
        "process_names": ["onenote.exe"],   # any window of these programs counts (e.g. the Pen Toolbar)
    },
    "detector": {
        "stroke_window_ms": 2000,           # both "=" strokes must land inside this (measured: ~1.5-1.7 s)
        "debounce_ms": 350,                 # quiet time after the 2nd stroke before solving
        "min_stroke_px": 8,
        "max_stroke_px": 170,
        "max_stroke_height_px": 26,
        "max_aspect_ratio": 0.45,           # height / width of one bar
        "min_vertical_gap_px": 3,
        "max_vertical_gap_px": 70,
        "max_horizontal_offset_px": 55,     # centre-to-centre x drift
        "max_stroke_duration_ms": 700,
    },
    "capture": {
        "pad_left": 750,
        "pad_right": 0,
        "pad_vertical": 120,
        "debug_dir": "captures",            # only used by the explicit --capture-test command
        "look_above_px": 700,               # how far up to look for definitions such as v = 12
        "look_above_left_px": 1000,
        "look_above_right_px": 400,
    },
    "ocr": {
        "local": {
            "engines": ["texteller", "pix2text-mfr"],   # tried in order; later ones are fallbacks
            "min_confidence": 0.85,         # mean token probability needed (misreads scored 0.75-0.88)
            "restore_trailing_equals": True,  # re-add a final '=' the model dropped (maths-like readings only)
            "cleanup": True,                # dark mode, ruled lines, neighbouring lines -> one clean equation
            "max_tokens": 160,              # longest LaTeX read; hitting it counts as a misread
            "threads": 0,                   # onnxruntime CPU threads; 0 = automatic
            "models_dir": "models",
        },
    },
    "math": {
        "session_variables": True,          # remember v = 12 for later expressions
        "read_definitions_above": True,     # unknown letters? look for 'v = 12' higher up the page
        "algebra": True,                    # no value anywhere? factorise / expand / simplify instead
        "algebra_min_confidence": 0.95,     # only rewrite clearly read expressions (misreads score lower)
        "answer_style": "decimal",          # "decimal" 506.667 | "exact" 1520/3 | "both" 1520/3 ≈ 506.667
        "float_precision": 6,               # significant digits for decimal answers
        "max_solutions": 4,                 # roots pasted for a solved equation
        "protected_symbols": ["pi", "e", "E", "I"],  # constants unless you assign them
        "angle_unit": "degrees",            # "degrees": sin(30) = 0.5 | "radians"
        "latex_backend": "auto",            # "auto" | "antlr" | "lark"
    },
    "inserter": {
        "font_size_pt": "auto",             # "auto" = as tall as your handwriting, or a number of points
        "size_scale": 1.0,                  # multiply the auto size (1.2 = 20% bigger)
        "min_font_pt": 11,
        "max_font_pt": 48,
        "fallback_font_pt": 20,             # when the handwriting could not be measured
        "font_family": "Calibri",
        "page_zoom": 1.0,                   # OneNote zoom (1.5 = 150%) so sizes stay true when zoomed
        "gap_em": 0.35,                     # space between the '=' and the answer
        "caret_method": "select_tool",      # "select_tool": switch to Select, click, switch your pen back
                                            # | "touch": touch tap | "click": plain click (draws a dot)
        "dismiss_paste_options": True,      # press Esc after pasting to close the "(Ctrl)" box
        "match_pen_colour": True,           # paste the answer in the colour of the pen you wrote the '=' with
        "offset_x": 0,                      # extra nudge in pixels, after the automatic alignment
        "offset_y": 0,
        "click_to_place_caret": True,
        "pre_paste_delay_ms": 120,
        "post_click_delay_ms": 90,
        "restore_cursor": True,
        "ink_image": {
            "font_path": "C:/Windows/Fonts/segoesc.ttf",
            "font_size": 44,
            "color": [20, 20, 20, 255],
            "padding": 10,
        },
    },
    "logging": {
        "level": "INFO",
        "file": "inkequals.log",
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively overlay *override* on a copy of *base*."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path | str | None = None) -> dict[str, Any]:
    """Load config.json (falling back to config.example.json, then DEFAULTS)."""
    candidates = [Path(path)] if path else [CONFIG_PATH, EXAMPLE_CONFIG_PATH]
    for candidate in candidates:
        if candidate.is_file():
            try:
                user_cfg = json.loads(candidate.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("Could not read %s (%s); using defaults.", candidate, exc)
                continue
            log.info("Loaded configuration from %s", candidate.name)
            return _deep_merge(DEFAULTS, user_cfg)
    log.info("No config file found; using built-in defaults.")
    return copy.deepcopy(DEFAULTS)


class AppState:
    """Mutable runtime state shared by the hotkey, pointer, tray and solver threads.

    Everything that can be flipped at runtime lives here behind one lock so the
    pointer listener can short-circuit with a single cheap read.
    """

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._enabled = bool(config.get("start_enabled", False))
        self._output_mode = config.get("output_mode", "text")
        self._trigger_mode = config.get("trigger_mode", "auto_pen_up")
        self._last_solve_ts = 0.0
        self._busy = False
        self._listeners: list[Callable[[AppState], None]] = []

    # ---------------------------------------------------------------- enabled
    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> bool:
        with self._lock:
            changed = self._enabled != bool(value)
            self._enabled = bool(value)
        if changed:
            log.info("InkEquals is now %s", "ON (armed)" if value else "OFF (paused)")
            self._notify()
        return self._enabled

    def toggle_enabled(self) -> bool:
        with self._lock:
            new_value = not self._enabled
        return self.set_enabled(new_value)

    # ------------------------------------------------------------ output mode
    @property
    def output_mode(self) -> str:
        return self._output_mode

    def toggle_output_mode(self) -> str:
        with self._lock:
            self._output_mode = "ink_image" if self._output_mode == "text" else "text"
            mode = self._output_mode
        log.info("Output mode switched to %s", mode)
        self._notify()
        return mode

    # ----------------------------------------------------------- trigger mode
    @property
    def auto_mode(self) -> bool:
        return self._trigger_mode == "auto_pen_up"

    # ------------------------------------------------------- cooldown / busy
    def cooldown_remaining(self) -> float:
        cooldown = float(self.config.get("cooldown_seconds", 2.0))
        with self._lock:
            elapsed = time.monotonic() - self._last_solve_ts
        return max(0.0, cooldown - elapsed)

    def try_begin_solve(self) -> bool:
        """Claim the solve slot. Returns False if busy or still cooling down."""
        with self._lock:
            if self._busy:
                return False
            cooldown = float(self.config.get("cooldown_seconds", 2.0))
            if time.monotonic() - self._last_solve_ts < cooldown:
                return False
            self._busy = True
            return True

    def end_solve(self) -> None:
        with self._lock:
            self._busy = False
            self._last_solve_ts = time.monotonic()

    @property
    def is_busy(self) -> bool:
        return self._busy

    # ------------------------------------------------------------- observers
    def add_listener(self, callback: Callable[["AppState"], None]) -> None:
        """Register a state-change observer (tray icon, notifier, ...)."""
        self._listeners.append(callback)

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback(self)
            except Exception:  # pragma: no cover - an observer must never kill state
                log.exception("State listener failed")


def configure_logging(config: dict[str, Any]) -> None:
    """File logging next to the app, plus the console when there is one.

    The packaged app has no console (sys.stderr is None), so only the file is used.
    """
    log_cfg = config.get("logging", {})
    level = getattr(logging, str(log_cfg.get("level", "INFO")).upper(), logging.INFO)
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    log_file = log_cfg.get("file")
    if log_file:
        try:
            handlers.append(logging.FileHandler(APP_DIR / log_file, encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)-10s %(message)s",
        handlers=handlers or [logging.NullHandler()],
        force=True,
    )
