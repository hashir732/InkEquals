"""InkEquals - solve handwritten equations in OneNote for Windows 10 (UWP).

OneNote UWP has no local ink API, so InkEquals works purely at OS level:
window detection -> stylus stroke detection -> in-memory screen capture ->
free offline OCR -> local SymPy evaluation -> clipboard paste. Ctrl+8 arms or
pauses the whole pipeline. Screenshots are never saved; nothing goes online.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time

import capture
import state as state_module
from detector import EqualsAnchor, EqualsDetector, PointerListener
from inserter import Inserter
from notify import Notifier
from solver import Solver, SolverError
from status_switch import StatusSwitch
from tray import Tray

log = logging.getLogger("inkequals")

try:  # pragma: no cover - optional until requirements are installed
    from pynput import keyboard
except ImportError:  # pragma: no cover
    keyboard = None  # type: ignore[assignment]


def measure_layout(png: bytes, focus: tuple[int, int], wide: bool = False):
    """From the screenshot: the handwriting height (to size the answer), where
    the '=' is actually drawn, as (right, middle) inside the crop (to place it),
    and the colour of the pen it was drawn with (to colour the answer)."""
    try:
        import io

        import numpy as np
        from PIL import Image

        from ink_cleanup import background_colour, equals_ink_colour, locate_equals, measure_writing_height
        with Image.open(io.BytesIO(png)) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        # F9 uses wherever the pen hovers, so look further for the "=" it meant
        located = locate_equals(rgb, focus, (400, 110) if wide else (90, 70))
        # measure around the real '=' when it was found: the band is narrow
        page = background_colour(rgb)
        dark = (0.299 * page[0] + 0.587 * page[1] + 0.114 * page[2]) < 128
        return (measure_writing_height(rgb, located or focus), located,
                equals_ink_colour(rgb, located or focus), dark)
    except Exception:  # layout is cosmetic: never let it block the paste
        log.debug("Could not measure the handwriting", exc_info=True)
        return None, None, None, False


class WindowGate:
    """Cached OneNote-foreground check, so pointer moves stay cheap."""

    def __init__(self, guard_cfg: dict, ttl: float = 0.25) -> None:
        self.guard_cfg = guard_cfg
        self.ttl = ttl
        self._checked_at = 0.0
        self._result = False
        self.last_target_hwnd = 0

    def is_open(self) -> bool:
        now = time.monotonic()
        if now - self._checked_at < self.ttl:
            return self._result
        self._checked_at = now
        self._result = capture.is_target_window_active(self.guard_cfg)
        if self._result:
            self.last_target_hwnd = capture.foreground_window_info().get("hwnd", 0)
        return self._result


class InkEquals:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.state = state_module.AppState(config)
        self.gate = WindowGate(config.get("window_guard", {}))
        self.inserter = Inserter(config)
        self.notifier = Notifier(config)
        self.solver: Solver | None = None
        self.solver_error: str | None = None
        try:
            self.solver = Solver(config)
            threading.Thread(target=self.solver.warm_up, name="ocr-warm-up", daemon=True).start()
        except SolverError as exc:
            self.solver_error = str(exc)
            log.error("Solver unavailable: %s", exc)

        self.detector = EqualsDetector(
            config.get("detector", {}),
            on_equals=lambda first, second: self.solve_async(
                "auto '=' detection", anchor=EqualsAnchor.from_strokes(first, second)),
            gate=self.pipeline_armed,
        )
        self.pointer = PointerListener(self.detector, gate=self.pipeline_armed,
                                       cursor=capture.get_cursor_pos,
                                       on_blocked=self.stroke_ignored)
        self.hotkeys = None
        self.tray = Tray(
            self.state,
            on_toggle=self.toggle,
            on_solve_now=lambda: self.solve_async("tray: Trigger Solve Now", manual=True),
            on_switch_output=self.switch_output,
            on_clear_vars=self.clear_vars,
            var_count=lambda: self.solver.var_count if self.solver else 0,
            on_quit=self.shutdown,
        )
        self.notifier.tray = self.tray.icon
        onenote_only = {**config.get("window_guard", {}), "enabled": True}
        self.switch = StatusSwitch(
            self.state, on_toggle=self.toggle, config=config,
            visible_when=(lambda: capture.is_target_window_active(onenote_only))
            if config.get("status_switch", {}).get("only_over_onenote", True) else None,
        )
        self.state.add_listener(self._on_state_change)
        self._stopping = threading.Event()

    # ------------------------------------------------------------------ gates
    def pipeline_armed(self) -> bool:
        """The single cheap check every stylus event passes through."""
        return self.state.is_enabled and self.gate.is_open()

    _last_ignored_log = 0.0

    def stroke_ignored(self) -> None:
        """A pen-down was ignored while InkEquals is ON: say which window was in front.

        Rate-limited, so writing elsewhere does not flood the log.
        """
        if not self.state.is_enabled or time.monotonic() - self._last_ignored_log < 10:
            return
        self._last_ignored_log = time.monotonic()
        info = capture.foreground_window_info()
        log.info("Pen stroke ignored: the window in front is not OneNote (class=%r title=%r program=%r)",
                 info["class_name"], info["title"], capture.window_process_name(info["hwnd"]))

    # ---------------------------------------------------------------- actions
    def toggle(self) -> None:
        enabled = self.state.toggle_enabled()
        self.detector.reset()
        self.notifier.notify("InkEquals: ON" if enabled else "InkEquals: OFF",
                             "Armed - write '=' to solve" if enabled else "Paused")

    def switch_output(self) -> None:
        mode = self.state.toggle_output_mode()
        self.notifier.notify("InkEquals output",
                             "Ink-image (PNG)" if mode == "ink_image" else "Typed text")

    def clear_vars(self) -> None:
        """Forget every session variable (tray menu)."""
        if self.solver is None:
            self.notifier.notify("InkEquals", "Solver not configured")
            return
        count = self.solver.clear_session_vars()
        self.tray.refresh()
        self.notifier.notify(
            "InkEquals: variable memory cleared",
            f"{count} variable{'s' if count != 1 else ''} forgotten" if count else "Nothing was stored",
        )

    def _on_state_change(self, _state) -> None:
        self.tray.refresh()

    def solve_async(self, reason: str, manual: bool = False, anchor: EqualsAnchor | None = None) -> None:
        threading.Thread(target=self.solve, args=(reason, manual, anchor), daemon=True).start()

    def solve(self, reason: str, manual: bool = False, anchor: EqualsAnchor | None = None) -> None:
        """*anchor*: where the '=' was drawn (auto detection). Without it (F9 or
        the tray), the pointer position is used, so the pen should sit after the '='."""
        announce = self.config.get("notifications", {}).get("announce_results", True)
        if not manual and not self.state.is_enabled:
            return
        if self.solver is None:
            self.notifier.notify("InkEquals: not configured", self.solver_error or "")
            return
        if manual and capture.foreground_window_info().get("class_name", "") not in \
                self.config.get("window_guard", {}).get("class_names", []):
            # The tray click stole focus - hand it back to OneNote first.
            if capture.try_focus_window(self.gate.last_target_hwnd):
                time.sleep(0.35)
        if not self.state.try_begin_solve():
            log.info("Ignoring trigger (%s): busy or cooling down (%.1fs left)",
                     reason, self.state.cooldown_remaining())
            return
        try:
            log.info("Solving - trigger: %s", reason)
            pointer = capture.get_cursor_pos()
            if anchor is not None:
                log.info("Anchoring on the '=' at %s (pointer has moved to %s)", anchor.capture_point, pointer)
            point = anchor.capture_point if anchor is not None else pointer
            png, box, point = capture.capture_left_of_cursor(self.config.get("capture", {}), point)
            focus = (point[0] - box[0], point[1] - box[1])  # the '=' inside the crop
            result = self.solver.solve_png(png, focus)
            writing_px, located, pen_colour, dark_page = measure_layout(png, focus, wide=anchor is None)
            del png  # the screenshot lived in memory only; drop it as soon as it is read
            drawn_equals = None
            if located is not None:
                # The pen can report positions tens of pixels away from the ink
                # OneNote draws; align the answer to the ink in the screenshot.
                drawn_equals = (box[0] + located[0], box[1] + located[1])
                expected = anchor.paste_point if anchor is not None else point
                log.info("'=' drawn at %s (pen reported %s, off by %+d, %+d px)", drawn_equals, expected,
                         expected[0] - drawn_equals[0], expected[1] - drawn_equals[1])
            if (not result.ok and result.unknowns
                    and self.config.get("math", {}).get("read_definitions_above", True)):
                # '1/2 m v^2 =' with m and v written further up the page
                log.info("Unknown %s: looking for definitions above", ", ".join(result.unknowns))
                try:
                    above, _ = capture.capture_above(point, self.config.get("capture", {}), writing_px)
                    result = self.solver.fill_from_page(result, above, writing_px=writing_px)
                    del above
                except ValueError:
                    pass
                if result.learned:
                    self.tray.refresh()
                    if announce:
                        self.notifier.notify("InkEquals: using values from above",
                                             ", ".join(result.learned)[:120])
            # 'x^2 - 5x + 6 =' with no value for x anywhere: answer with the algebra
            result = self.solver.try_algebra(result)
            if not result.ok:
                if result.silent:
                    # Low OCR confidence, no trailing '=', unparseable scribble:
                    # the user was probably just taking notes. Say nothing.
                    log.info("Aborting quietly (%s): %s | crop %s",
                             result.reason, result.detail or result.equation, box)
                    return
                message = result.error or result.detail or result.reason or "unknown failure"
                log.warning("Solve failed (%s): %s", result.reason, message)
                if announce:
                    self.notifier.notify("InkEquals: solve failed", str(message)[:120])
                return
            log.info("Read %r -> %r (%s)", result.equation, result.answer, result.kind)
            paste_at = drawn_equals or (anchor.paste_point if anchor is not None else point)
            inserted = self.inserter.insert(result.answer, paste_at, self.state.output_mode,
                                            restore_to=pointer, writing_px=writing_px,
                                            dpi=capture.window_dpi(), colour=pen_colour,
                                            dark_page=dark_page)
            if not inserted and announce:
                self.notifier.notify("InkEquals", "Could not paste the answer")
                return
            if result.kind == "assignment" and announce:
                self.notifier.notify("InkEquals: variable stored", result.detail[:120])
            self.tray.refresh()
        except Exception as exc:
            log.exception("Unexpected failure during solve")
            if announce:
                self.notifier.notify("InkEquals: error", str(exc)[:120])
        finally:
            self.state.end_solve()

    # ---------------------------------------------------------------- startup
    def start_hotkeys(self) -> None:
        if keyboard is None:
            log.error("pynput is not installed - no global hotkeys available.")
            return
        toggle_hotkey = self.config.get("toggle_hotkey", "<ctrl>+8")
        solve_hotkey = self.config.get("solve_hotkey", "<f9>")
        bindings = {toggle_hotkey: self.toggle}
        if solve_hotkey:
            bindings[solve_hotkey] = lambda: self.solve_async(f"hotkey {solve_hotkey}")
        try:
            self.hotkeys = keyboard.GlobalHotKeys(bindings)
        except ValueError as exc:
            log.error("Bad hotkey in config (%s); falling back to %s only.", exc, "<ctrl>+8")
            self.hotkeys = keyboard.GlobalHotKeys({"<ctrl>+8": self.toggle})
        self.hotkeys.daemon = True
        self.hotkeys.start()
        log.info("Global hotkeys active: %s = toggle, %s = solve now", toggle_hotkey, solve_hotkey)

    def run(self) -> None:
        self.start_hotkeys()
        self.switch.start()
        if self.state.auto_mode:
            try:
                self.pointer.start()
            except RuntimeError as exc:
                log.error("%s", exc)
        else:
            log.info("Trigger mode 'solve_hotkey': stroke detection is off.")
        self.notifier.notify(
            "InkEquals running",
            f"{'ON' if self.state.is_enabled else 'OFF'} - press "
            f"{self.config.get('toggle_hotkey', '<ctrl>+8')} to toggle",
        )
        try:
            self.tray.run()
        except KeyboardInterrupt:  # pragma: no cover
            pass
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        log.info("Shutting down InkEquals")
        self.switch.stop()
        self.detector.reset()
        self.pointer.stop()
        if self.hotkeys is not None:
            try:
                self.hotkeys.stop()
            except Exception:  # pragma: no cover
                pass


# ----------------------------------------------------------------- diagnostics
def diagnose(config: dict) -> int:
    """Print the environment facts that usually explain a misaligned crop."""
    mode = capture.enable_dpi_awareness()
    print(f"DPI awareness        : {mode}")
    print(f"Platform             : {sys.platform}")
    try:
        cursor = capture.get_cursor_pos()
        print(f"Cursor (physical px) : {cursor}")
        print(f"Monitor bounds       : {capture.monitor_bounds_at(*cursor)}")
        box = capture.compute_crop_box(cursor, config.get("capture", {}))
        print(f"Crop box would be    : {box}  (w={box[2]-box[0]}, h={box[3]-box[1]})")
    except Exception as exc:
        print(f"Cursor/monitor probe failed: {exc}")
    info = capture.foreground_window_info()
    print(f"Foreground window    : class={info['class_name']!r} title={info['title']!r}")
    print(f"Window guard passes  : {capture.is_target_window_active(config.get('window_guard', {}))}")
    local_cfg = config.get("ocr", {}).get("local", {})
    models_dir = state_module.APP_DIR / local_cfg.get("models_dir", "models")
    for name in local_cfg.get("engines", []):
        folder = models_dir / name
        files = ("encoder_model.onnx", "decoder_model.onnx", "tokenizer.json")
        ok = all((folder / f).is_file() for f in files)
        fast = (folder / "decoder_model_merged.onnx").is_file()
        status = ("ready" + (" (fast decoder)" if fast else "")) if ok else \
            "MISSING - run: python download_models.py"
        print(f"  model {name:<14}: {status}")
    print(f"Min OCR confidence   : {local_cfg.get('min_confidence', 0.7)}")
    print("Screenshots saved    : never (only --capture-test writes one, on request)")
    modules = ["pynput", "pystray", "mss", "PIL", "win32api", "pyperclip", "sympy", "antlr4",
               "numpy", "scipy", "onnxruntime", "tokenizers"]
    for module in modules:
        try:
            __import__(module)
            print(f"  [ok]      {module}")
        except ImportError as exc:
            print(f"  [missing] {module} ({exc})")
    try:
        from sympy.parsing.latex import parse_latex
        parsed = parse_latex("2x + 6")
        print(f"LaTeX parser         : working (parsed '2x + 6' as {parsed})")
    except Exception as exc:
        print(f"LaTeX parser         : NOT WORKING ({exc})")
        print("                       Fix: pip install 'antlr4-python3-runtime==4.11.*'")
    return 0


def capture_test(config: dict) -> int:
    """Grab the strip left of the cursor right now and save it as a PNG.

    This explicit command is the only thing in InkEquals that writes a
    screenshot to disk. Delete the file once you have checked the crop.
    """
    capture.enable_dpi_awareness()
    cfg = config.get("capture", {})
    png, box, cursor = capture.capture_left_of_cursor(cfg)
    path = capture.save_capture_for_inspection(png, cfg)
    print(f"Captured {len(png)} bytes from {box} (cursor at {cursor}).")
    print(f"Saved to {path} - the equation should sit against the right edge.")
    print("Delete it when you are done; normal solving never saves screenshots.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="InkEquals",
        description="Solve handwritten equations in OneNote for Windows 10 with a stylus.",
    )
    parser.add_argument("--config", help="Path to a config file (default: config.json)")
    parser.add_argument("--diagnose", action="store_true",
                        help="Print DPI, window, monitor and dependency diagnostics, then exit")
    parser.add_argument("--capture-test", action="store_true",
                        help="Save one test crop of the area left of the cursor, then exit")
    parser.add_argument("--enabled", action="store_true",
                        help="Start armed (overrides start_enabled)")
    parser.add_argument("--self-test", action="store_true",
                        help="Read and solve a built-in test equation, log the result, then exit")
    args = parser.parse_args(argv)

    config = state_module.load_config(args.config)
    state_module.configure_logging(config)
    if args.enabled:
        config["start_enabled"] = True

    if args.diagnose:
        return diagnose(config)
    if args.capture_test:
        return capture_test(config)
    if args.self_test:
        return self_test(config)

    if sys.platform != "win32":
        log.error("InkEquals targets Windows (OneNote UWP). Current platform: %s", sys.platform)
        return 2
    if not claim_single_instance():
        log.info("InkEquals is already running; this copy exits.")
        return 0

    log.info("DPI awareness: %s", capture.enable_dpi_awareness())
    app = InkEquals(config)
    app.run()
    return 0


_instance_mutex = None


def claim_single_instance() -> bool:
    """False when another InkEquals is already running (two would fight over the pen)."""
    global _instance_mutex
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        _instance_mutex = kernel32.CreateMutexW(None, False, "Local\\InkEqualsSingleInstance")
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:  # pragma: no cover - never block startup over this check
        return True


def self_test(config: dict) -> int:
    """Draw '2x + 6 = 14 =' in memory, read and solve it, and log the answer.

    Proves a packaged build has working OCR and maths without a screen or pen.
    Returns 0 when the answer is 'x = 4'.
    """
    import io

    from PIL import Image, ImageDraw, ImageFont

    started = time.monotonic()
    image = Image.new("RGB", (750, 240), "white")
    draw = ImageDraw.Draw(image)
    text = "2x + 6 = 14 ="
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/segoesc.ttf", 44)
    except OSError:
        font = ImageFont.load_default(44)
    draw.text((740 - draw.textlength(text, font=font), 100), text, fill=(20, 20, 20), font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    try:
        result = Solver(config).solve_png(buffer.getvalue())
    except SolverError as exc:
        log.error("Self-test failed: %s", exc)
        print(f"SELF-TEST FAILED: {exc}")
        return 1
    passed = result.ok and result.answer == "x = 4"
    message = (f"SELF-TEST {'PASSED' if passed else 'FAILED'}: read {result.equation!r}, "
               f"answer {result.answer!r} in {time.monotonic() - started:.1f}s")
    (log.info if passed else log.error)(message)
    print(message)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
