"""Put the answer back on the OneNote page next to the '=' sign.

OneNote for Windows 10 exposes no local API, so insertion is done the way a
human would do it: place the caret with a click, then paste.
"""

from __future__ import annotations

import ctypes
import html
import io
import logging
import time
from typing import Any

log = logging.getLogger(__name__)

try:  # pragma: no cover - Windows-only
    import win32api
    import win32clipboard
    import win32con
except ImportError:  # pragma: no cover
    win32api = win32clipboard = win32con = None  # type: ignore[assignment]

try:  # pragma: no cover
    import pyperclip
except ImportError:  # pragma: no cover
    pyperclip = None  # type: ignore[assignment]

try:  # pragma: no cover
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

try:  # pragma: no cover
    from pynput.keyboard import Controller as KeyboardController, Key
    from pynput.mouse import Button, Controller as MouseController
except ImportError:  # pragma: no cover
    KeyboardController = MouseController = None  # type: ignore[assignment]
    Button = Key = None  # type: ignore[assignment]


#: Pasted Calibri in OneNote, as fractions of the font size (em). Measured on a
#: real paste (29.5 pt at 144 DPI: the '9' was 30 px tall, its top 27 px below
#: the click), not taken from the font's design metrics.
DIGIT_HEIGHT_EM = 0.52     # height of a digit
DIGIT_TOP_EM = 0.29        # from the top of the text line down to the top of a digit
#: Where OneNote puts pasted text relative to the click, in 96-DPI pixels:
#: the text box starts 6.4 px below and the first glyph about 4 px left of the
#: click point.
BOX_TOP_PX = 6.4
BOX_LEFT_PX = 4.0


def html_clipboard(fragment: str) -> bytes:
    """Wrap an HTML fragment in the Windows "HTML Format" clipboard header."""
    header = ("Version:0.9\r\nStartHTML:{0:010d}\r\nEndHTML:{1:010d}\r\n"
              "StartFragment:{2:010d}\r\nEndFragment:{3:010d}\r\n")
    prefix = "<html><body><!--StartFragment-->"
    suffix = "<!--EndFragment--></body></html>"
    start_html = len(header.format(0, 0, 0, 0).encode("utf-8"))
    start_fragment = start_html + len(prefix.encode("utf-8"))
    end_fragment = start_fragment + len(fragment.encode("utf-8"))
    end_html = end_fragment + len(suffix.encode("utf-8"))
    return (header.format(start_html, end_html, start_fragment, end_fragment)
            + prefix + fragment + suffix).encode("utf-8")


def absolute_coordinates(point: tuple[int, int], virtual: tuple[int, int, int, int]) -> tuple[int, int]:
    """Screen pixel -> SendInput's 0..65535 range over the whole virtual desktop.

    *virtual* is (left, top, width, height) of the virtual screen.
    """
    left, top, width, height = virtual
    x = round((point[0] - left) * 65535 / max(1, width - 1))
    y = round((point[1] - top) * 65535 / max(1, height - 1))
    return min(65535, max(0, x)), min(65535, max(0, y))


def _send_absolute_click(point: tuple[int, int]) -> bool:
    """Left click at *point* via one SendInput batch. False if unavailable."""
    if not hasattr(ctypes, "windll"):
        return False
    user32 = ctypes.windll.user32
    virtual = tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))  # SM_*VIRTUALSCREEN
    x, y = absolute_coordinates(point, virtual)

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", _U)]

    move, down, up, absolute, virtual_desk = 0x0001, 0x0002, 0x0004, 0x8000, 0x4000
    events = (INPUT * 3)()
    for event, flags in zip(events, (move, down, up)):
        event.type = 0  # INPUT_MOUSE
        event.mi = MOUSEINPUT(x, y, 0, flags | move | absolute | virtual_desk, 0, 0)
    sent = user32.SendInput(3, ctypes.byref(events), ctypes.sizeof(INPUT))
    return sent == 3


def grab_patch(box: tuple[int, int, int, int]):
    """Small screen region as an RGB array (in memory only), or None if unavailable."""
    try:
        import mss
        import numpy as np
        left, top, right, bottom = box
        with (getattr(mss, "MSS", None) or mss.mss)() as sct:
            shot = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
        return np.frombuffer(shot.rgb, dtype=np.uint8).reshape(shot.height, shot.width, 3)
    except Exception:  # pragma: no cover - checking is optional
        return None


def answer_box(before, after, threshold: int = 60,
               max_height: float | None = None) -> tuple[int, int, int, int] | None:
    """Bounding box (left, top, right, bottom) of the pasted answer's main glyphs.

    Compares the same screen region before and after pasting. Thin vertical
    marks (the blinking text cursor), thin lines and anything taller than
    *max_height* (OneNote's text-box frame), and small pieces (commas, '.', '=')
    are ignored; the box covers the tallest glyphs, i.e. the digits.
    """
    try:
        import numpy as np
        from scipy import ndimage
    except ImportError:  # pragma: no cover
        return None
    changed = np.abs(before.astype(np.int16) - after.astype(np.int16)).max(axis=2) > threshold
    labels, _ = ndimage.label(changed, structure=np.ones((3, 3), dtype=bool))
    pieces = []
    for box in ndimage.find_objects(labels):
        if box is None:
            continue
        height, width = box[0].stop - box[0].start, box[1].stop - box[1].start
        if width <= 3 or height <= 3 or height * width < 12:   # text cursor, frame lines, specks
            continue
        if max_height is not None and height > max_height:      # the text box, not a glyph
            continue
        pieces.append((box[1].start, box[0].start, box[1].stop, box[0].stop))
    if not pieces:
        return None
    tallest = max(p[3] - p[1] for p in pieces)
    main = [p for p in pieces if p[3] - p[1] >= 0.6 * tallest]
    return (min(p[0] for p in main), min(p[1] for p in main),
            max(p[2] for p in main), max(p[3] for p in main))


def invert_lightness(colour: tuple[int, int, int]) -> tuple[int, int, int]:
    """Same hue and saturation, lightness flipped (HSL L -> 1 - L).

    OneNote's dark mode shows text colours this way: pink #ff66e3 (70% light)
    appears as #99007d (30% light). Applying it once more undoes it, so the
    answer's colour is sent pre-flipped to appear exactly in the pen's colour.
    """
    import colorsys
    r, g, b = (c / 255.0 for c in colour)
    h, lightness, sat = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb(h, 1.0 - lightness, sat)
    return tuple(int(round(c * 255)) for c in (r, g, b))


def answer_colour(after, box: tuple[int, int, int, int]) -> tuple[int, int, int] | None:
    """Colour the pasted answer shows on screen: the solid middle of its glyphs."""
    import numpy as np
    left, top, right, bottom = box
    patch = after[top:bottom, left:right].reshape(-1, 3).astype(np.int16)
    if patch.size == 0:
        return None
    page = np.median(after.reshape(-1, 3), axis=0)
    distance = np.abs(patch - page).max(axis=1)
    if distance.max() < 60:
        return None
    core = patch[distance >= np.percentile(distance[distance >= 60], 50)]
    return tuple(int(round(c)) for c in np.median(core, axis=0))


def _calibration_file():
    from state import APP_DIR
    return APP_DIR / ".paste_calibration.json"


def load_calibration() -> dict[str, tuple[float, float]]:
    """Learned paste corrections per placement method, in font-size units."""
    import json
    try:
        data = json.loads(_calibration_file().read_text(encoding="utf-8"))
        return {k: (float(v[0]), float(v[1])) for k, v in data.items()}
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return {}


def save_calibration(method: str, value: tuple[float, float]) -> None:
    import json
    data = load_calibration()
    data[method] = (round(value[0], 4), round(value[1], 4))
    try:
        _calibration_file().write_text(json.dumps(data), encoding="utf-8")
    except OSError:  # pragma: no cover
        log.debug("Could not save the paste calibration", exc_info=True)


_touch_ready = False


def _inject_touch_tap(point: tuple[int, int]) -> bool:
    """A finger tap at *point* via InjectTouchInput. False if unavailable."""
    global _touch_ready
    if not hasattr(ctypes, "windll"):
        return False
    user32 = ctypes.windll.user32
    try:
        if not _touch_ready:
            if not user32.InitializeTouchInjection(1, 0x3):  # one contact, no visual feedback
                return False
            _touch_ready = True

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class POINTER_INFO(ctypes.Structure):
            _fields_ = [("pointerType", ctypes.c_uint32), ("pointerId", ctypes.c_uint32),
                        ("frameId", ctypes.c_uint32), ("pointerFlags", ctypes.c_uint32),
                        ("sourceDevice", ctypes.c_void_p), ("hwndTarget", ctypes.c_void_p),
                        ("ptPixelLocation", POINT), ("ptHimetricLocation", POINT),
                        ("ptPixelLocationRaw", POINT), ("ptHimetricLocationRaw", POINT),
                        ("dwTime", ctypes.c_uint32), ("historyCount", ctypes.c_uint32),
                        ("InputData", ctypes.c_int32), ("dwKeyStates", ctypes.c_uint32),
                        ("PerformanceCount", ctypes.c_uint64), ("ButtonChangeType", ctypes.c_int)]

        class POINTER_TOUCH_INFO(ctypes.Structure):
            _fields_ = [("pointerInfo", POINTER_INFO), ("touchFlags", ctypes.c_uint32),
                        ("touchMask", ctypes.c_uint32), ("rcContact", RECT),
                        ("rcContactRaw", RECT), ("orientation", ctypes.c_uint32),
                        ("pressure", ctypes.c_uint32)]

        x, y = point
        contact = POINTER_TOUCH_INFO()
        contact.pointerInfo.pointerType = 2               # PT_TOUCH
        contact.pointerInfo.pointerId = 0
        contact.pointerInfo.ptPixelLocation = POINT(x, y)
        contact.touchMask = 0x1 | 0x2 | 0x4               # contact area, orientation, pressure
        contact.rcContact = RECT(x - 2, y - 2, x + 2, y + 2)
        contact.orientation = 90
        contact.pressure = 32000
        in_range, in_contact, down, up = 0x2, 0x4, 0x10000, 0x40000
        contact.pointerInfo.pointerFlags = down | in_range | in_contact
        if not user32.InjectTouchInput(1, ctypes.byref(contact)):
            return False
        time.sleep(0.03)
        contact.pointerInfo.pointerFlags = up
        return bool(user32.InjectTouchInput(1, ctypes.byref(contact)))
    except Exception:  # pragma: no cover - fall back to a mouse click
        log.debug("Touch injection failed", exc_info=True)
        return False


class Inserter:
    def __init__(self, config: dict[str, Any]) -> None:
        self.cfg = config.get("inserter", {})
        self._keyboard = KeyboardController() if KeyboardController else None
        self._mouse = MouseController() if MouseController else None

    # ------------------------------------------------------------------ layout
    def font_size_pt(self, writing_px: float | None, dpi: int) -> float:
        """Font size that makes the answer's digits as tall as the handwriting."""
        size = self.cfg.get("font_size_pt", "auto")
        low = float(self.cfg.get("min_font_pt", 11))
        high = float(self.cfg.get("max_font_pt", 48))
        if size != "auto":
            return float(size)
        if not writing_px:
            return float(self.cfg.get("fallback_font_pt", 20))
        zoom = float(self.cfg.get("page_zoom", 1.0)) or 1.0
        em_px = writing_px / DIGIT_HEIGHT_EM * float(self.cfg.get("size_scale", 1.0))
        points = em_px * 72.0 / dpi / zoom
        return round(min(high, max(low, points)) * 2) / 2  # nearest half point

    def click_point(self, anchor: tuple[int, int], points: float, dpi: int,
                    method: str = "touch") -> tuple[int, int]:
        """Where to place the cursor so the answer starts a small gap right of the
        '=' and its digits are centred on *anchor*'s height (the middle of the '=').

        Starts from measured text metrics and adds the correction learned from
        earlier pastes made the same way (see _learn_alignment).
        """
        scale = dpi / 96.0
        zoom = float(self.cfg.get("page_zoom", 1.0)) or 1.0
        em_px = points * dpi / 72.0 * zoom
        learned_dx, learned_dy = load_calibration().get(method, (0.0, 0.0))
        x = anchor[0] + float(self.cfg.get("gap_em", 0.35)) * em_px + BOX_LEFT_PX * scale
        y = anchor[1] - (BOX_TOP_PX * scale + (DIGIT_TOP_EM + DIGIT_HEIGHT_EM / 2) * em_px)
        x -= learned_dx * em_px
        y -= learned_dy * em_px
        return (round(x + int(self.cfg.get("offset_x", 0))),
                round(y + int(self.cfg.get("offset_y", 0))))

    def _learn_alignment(self, how: str, before, after, area, anchor, points: float, dpi: int,
                         colour: tuple[int, int, int] | None = None) -> None:
        """Measure where the answer really landed and remember the error.

        The error is stored per placement method, in font-size units, and
        blended in gradually; implausible measurements are ignored.
        """
        em_guess = points * dpi / 72.0 * (float(self.cfg.get("page_zoom", 1.0)) or 1.0)
        box = answer_box(before, after, max_height=1.3 * em_guess)
        if box is None:
            log.warning("Could not see the pasted answer near the '=' (it may have landed elsewhere)")
            return
        em = points * dpi / 72.0 * (float(self.cfg.get("page_zoom", 1.0)) or 1.0)
        left, top, right, bottom = box
        digit_h = bottom - top
        if not 0.3 * em <= digit_h <= 1.2 * em:
            log.info("Pasted answer measured %d px tall at %.1f pt - not used for alignment", digit_h, points)
            return
        want_left = anchor[0] + float(self.cfg.get("gap_em", 0.35)) * em
        error_x = (area[0] + left) - want_left
        error_y = (area[1] + (top + bottom) / 2) - anchor[1]
        log.info("Answer landed %+.0f px right and %+.0f px below where it should be", error_x, error_y)
        shown = answer_colour(after, box)
        if colour and shown:
            log.info("Answer colour on screen #%02x%02x%02x (pen #%02x%02x%02x)", *shown, *colour)
        if how not in ("touch", "click"):
            return
        old_dx, old_dy = load_calibration().get(how, (0.0, 0.0))
        rate = 0.7  # mostly trust the newest measurement
        new = (old_dx + rate * error_x / em, old_dy + rate * error_y / em)
        new = tuple(max(-2.0, min(2.0, v)) for v in new)
        save_calibration(how, new)

    def _press_escape(self) -> None:
        if self._keyboard is not None and Key is not None:
            self._keyboard.press(Key.esc)
            self._keyboard.release(Key.esc)

    # ------------------------------------------------------------- public API
    def insert(self, answer: str, anchor: tuple[int, int], output_mode: str = "text",
               restore_to: tuple[int, int] | None = None,
               writing_px: float | None = None, dpi: int = 96,
               colour: tuple[int, int, int] | None = None, dark_page: bool = False) -> bool:
        """Paste *answer* just right of *anchor* (the middle of the '='). Returns success.

        *writing_px* is the measured handwriting height, used to size the answer;
        *dpi* is the OneNote window's DPI. *restore_to* is where the pointer goes
        back to afterwards (default: *anchor*). *colour* is the pen's colour as
        shown on screen; the answer is pasted in it.
        """
        points = self.font_size_pt(writing_px, dpi)
        if not self.cfg.get("match_pen_colour", True):
            colour = None
        # what OneNote stores; in dark mode it displays text with lightness flipped
        stored = invert_lightness(colour) if colour and dark_page else colour
        method = str(self.cfg.get("caret_method", "select_tool")).lower()
        # Switch OneNote to its Select tool first (remembering the pen in use),
        # so placing the cursor leaves no dot and no touch handle.
        tools, previous_tool, select_on = None, None, False
        if method == "select_tool" and self.cfg.get("click_to_place_caret", True):
            try:
                from onenote_tools import OneNoteTools
                tools = OneNoteTools()
                previous_tool = tools.current_tool()
                select_on = tools.select_mode()
            except Exception:
                log.debug("OneNote tool switching unavailable", exc_info=True)
        how_planned = "click" if select_on or method == "click" else "touch"
        target = self.click_point(anchor, points, dpi, how_planned)
        log.info("Pasting %r at %.1f pt, %s at %s (writing %s px, %d DPI%s)",
                 answer, points, how_planned, target, f"{writing_px:.0f}" if writing_px else "?", dpi,
                 f", pen {previous_tool!r}" if previous_tool else "")
        original_cursor = restore_to if restore_to is not None else anchor
        try:
            how = self._place_caret(target, select_on) if self.cfg.get("click_to_place_caret", True) else "none"

            if output_mode == "ink_image":
                image = self._render_ink_image(answer, size_px=round(points * dpi / 72.0), colour=stored)
                if image is None:
                    log.warning("Ink-image rendering unavailable; pasting as text instead.")
                    self._copy_text(answer, points, stored)
                else:
                    self._copy_image(image)
            else:
                self._copy_text(answer, points, stored)

            area = self._answer_area(target, points, dpi)
            before_paste = grab_patch(area)
            time.sleep(int(self.cfg.get("pre_paste_delay_ms", 120)) / 1000.0)
            self._paste()
            time.sleep(0.2)
            if self.cfg.get("dismiss_paste_options", True):
                self._press_escape()  # closes OneNote's "(Ctrl)" paste-options box
                time.sleep(0.1)
            after_paste = grab_patch(area)
            if before_paste is not None and after_paste is not None:
                self._learn_alignment(how, before_paste, after_paste, area, anchor, points, dpi, colour)
            return True
        except Exception:
            log.exception("Insertion failed")
            return False
        finally:
            if tools is not None and previous_tool:
                # Leave the text box first: OneNote ignores the pen button while
                # the answer's text box is still being edited.
                self._press_escape()
                time.sleep(0.15)
                if tools.restore(previous_tool):
                    log.info("Switched OneNote back to %r", previous_tool)
                else:
                    log.warning("Could not switch OneNote back to %r", previous_tool)
            if self.cfg.get("restore_cursor", True):
                try:
                    self._move(original_cursor)
                except Exception:  # pragma: no cover
                    pass

    # ----------------------------------------------------------------- caret
    def _place_caret(self, target: tuple[int, int], select_mode_on: bool = False) -> str:
        """Put OneNote's cursor at *target* without leaving a mark.

        With OneNote's Select tool on (see onenote_tools), a plain mouse click
        just places the cursor. Otherwise a mouse click under a pen draws a dot,
        so a touch tap is used instead (it shows a touch handle until the paste).
        InkEquals never presses undo: it cannot tell its own mark from the
        user's last stroke reliably. Returns how the cursor was placed.
        """
        method = str(self.cfg.get("caret_method", "select_tool")).lower()
        if select_mode_on or method == "click":
            self._click(target)
            how = "click"
        elif _inject_touch_tap(target):
            how = "touch"
        else:
            self._click(target)
            how = "click"
        time.sleep(int(self.cfg.get("post_click_delay_ms", 90)) / 1000.0)
        return how

    def _answer_area(self, target: tuple[int, int], points: float, dpi: int) -> tuple[int, int, int, int]:
        """A generous box around where the pasted answer can show up."""
        em = points * dpi / 72.0
        return (round(target[0] - em), round(target[1] - em),
                round(target[0] + em * 4), round(target[1] + em * 3))

    # --------------------------------------------------------------- pointer
    def _move(self, point: tuple[int, int]) -> None:
        if win32api is not None:
            win32api.SetCursorPos(point)
        elif self._mouse is not None:
            self._mouse.position = point
        else:
            raise RuntimeError("No pointer backend (install pywin32 or pynput)")

    def _click(self, point: tuple[int, int]) -> None:
        """Click exactly at *point*, even while a pen hovers over the screen.

        Moving the pointer and then pressing the button is not enough: a
        hovering pen moves the pointer in between, and the click lands under
        the pen. The press and release are sent as one SendInput batch that
        carries the absolute position in every event.
        """
        if _send_absolute_click(point):
            log.debug("Placed caret at %s", point)
            return
        self._move(point)  # fallback: not Windows, or SendInput refused
        time.sleep(0.02)
        if self._mouse is not None and Button is not None:
            self._mouse.click(Button.left)
        else:
            raise RuntimeError("No click backend (install pynput)")
        log.debug("Placed caret at %s (fallback click)", point)

    # ------------------------------------------------------------- clipboard
    def _copy_text(self, text: str, points: float | None = None,
                   colour: tuple[int, int, int] | None = None) -> None:
        """Clipboard text; with *points*, also as HTML so OneNote keeps the size."""
        if win32clipboard is None:
            if pyperclip is None:
                raise RuntimeError("No clipboard backend (install pyperclip or pywin32)")
            pyperclip.copy(text)  # plain text only: OneNote's default size
            return
        html_format = win32clipboard.RegisterClipboardFormat("HTML Format")
        family = html.escape(str(self.cfg.get("font_family", "Calibri")), quote=True)
        css_colour = f";color:#{colour[0]:02x}{colour[1]:02x}{colour[2]:02x}" if colour else ""
        fragment = (f'<span style="font-family:{family};font-size:{points:g}pt{css_colour}">'
                    f"{html.escape(text)}</span>") if points else None

        def _write() -> None:
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
            if fragment is not None:
                win32clipboard.SetClipboardData(html_format, html_clipboard(fragment))

        self._with_clipboard(_write)

    def _copy_image(self, image) -> None:
        """Place the rendered answer on the clipboard as PNG (+ DIB fallback)."""
        if win32clipboard is None:
            raise RuntimeError("Image pasting requires pywin32")
        png_buffer = io.BytesIO()
        image.save(png_buffer, format="PNG")
        png_data = png_buffer.getvalue()

        # CF_DIB cannot carry alpha, so flatten a white copy for apps that
        # only understand the legacy bitmap format.
        flattened = Image.new("RGB", image.size, (255, 255, 255))
        flattened.paste(image, mask=image.split()[-1] if image.mode == "RGBA" else None)
        dib_buffer = io.BytesIO()
        flattened.convert("RGB").save(dib_buffer, format="BMP")
        dib_data = dib_buffer.getvalue()[14:]  # strip BITMAPFILEHEADER

        png_format = win32clipboard.RegisterClipboardFormat("PNG")

        def _write() -> None:
            win32clipboard.SetClipboardData(png_format, png_data)
            win32clipboard.SetClipboardData(win32con.CF_DIB, dib_data)

        self._with_clipboard(_write)

    @staticmethod
    def _with_clipboard(action) -> None:
        last_error: Exception | None = None
        for _ in range(5):  # the clipboard is often briefly owned by another app
            try:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    action()
                finally:
                    win32clipboard.CloseClipboard()
                return
            except Exception as exc:  # pragma: no cover
                last_error = exc
                time.sleep(0.05)
        raise RuntimeError(f"Could not write to clipboard: {last_error}")

    # ----------------------------------------------------------------- paste
    def _paste(self) -> None:
        if self._keyboard is not None and Key is not None:
            with self._keyboard.pressed(Key.ctrl):
                self._keyboard.press("v")
                self._keyboard.release("v")
            return
        if win32api is not None and win32con is not None:  # pragma: no cover
            win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
            win32api.keybd_event(ord("V"), 0, 0, 0)
            win32api.keybd_event(ord("V"), 0, win32con.KEYEVENTF_KEYUP, 0)
            win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
            return
        raise RuntimeError("No keyboard backend (install pynput or pywin32)")

    # ------------------------------------------------------------ ink image
    def _render_ink_image(self, text: str, size_px: int | None = None,
                          colour: tuple[int, int, int] | None = None):
        """Draw the answer in a handwriting font on a transparent canvas."""
        if Image is None or ImageDraw is None:
            return None
        ink_cfg = self.cfg.get("ink_image", {})
        size = int(size_px or ink_cfg.get("font_size", 44))
        padding = int(ink_cfg.get("padding", 10))
        color = (*colour, 255) if colour else tuple(ink_cfg.get("color", [20, 20, 20, 255]))
        font = None
        for candidate in (ink_cfg.get("font_path"), "C:/Windows/Fonts/segoesc.ttf",
                          "C:/Windows/Fonts/ink free.ttf", "C:/Windows/Fonts/comic.ttf"):
            if not candidate:
                continue
            try:
                font = ImageFont.truetype(candidate, size)
                break
            except OSError:
                continue
        if font is None:
            try:
                font = ImageFont.load_default(size)
            except Exception:  # pragma: no cover
                font = ImageFont.load_default()

        probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        left, top, right, bottom = probe.textbbox((0, 0), text, font=font)
        image = Image.new("RGBA", (right - left + padding * 2, bottom - top + padding * 2), (0, 0, 0, 0))
        ImageDraw.Draw(image).text((padding - left, padding - top), text, font=font, fill=color)
        return image
