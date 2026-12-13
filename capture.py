"""Windows screen/window plumbing: DPI awareness, OneNote guard, cursor crop.

All of the Win32 work InkEquals needs lives here so the rest of the app stays
import-safe on non-Windows machines (handy for linting and unit tests).
"""

from __future__ import annotations

import ctypes
import io
import logging
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

IS_WINDOWS = hasattr(ctypes, "windll")

try:  # pragma: no cover - Windows-only imports
    import win32api
    import win32con
    import win32gui
except ImportError:  # pragma: no cover
    win32api = win32con = win32gui = None  # type: ignore[assignment]

try:  # pragma: no cover
    import mss
except ImportError:  # pragma: no cover
    mss = None  # type: ignore[assignment]

try:  # pragma: no cover
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]


# --------------------------------------------------------------------- DPI
def enable_dpi_awareness() -> str:
    """Opt into Per-Monitor-V2 DPI awareness *before* any capture or cursor read.

    Without this, Windows virtualises coordinates for the process: GetCursorPos
    returns scaled logical pixels while mss hands back real physical pixels, so
    every crop lands in the wrong place on a 150%/200% Surface display.
    """
    if not IS_WINDOWS:
        return "skipped (not Windows)"
    # Windows 10 1703+: PER_MONITOR_AWARE_V2 context.
    try:
        awareness_context = ctypes.c_void_p(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(awareness_context):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    # Windows 8.1+: PROCESS_PER_MONITOR_DPI_AWARE == 2
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor (shcore)"
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system-dpi-aware (legacy)"
    except (AttributeError, OSError):
        return "unavailable"


# ------------------------------------------------------------------ cursor
def get_cursor_pos() -> tuple[int, int]:
    """Physical-pixel cursor position (stylus tip position while inking)."""
    if win32api is not None:
        return win32api.GetCursorPos()
    if IS_WINDOWS:
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        point = POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
        return int(point.x), int(point.y)
    raise RuntimeError("Cursor position requires Windows")


# ------------------------------------------------------------ window guard
def foreground_window_info() -> dict[str, Any]:
    """Class name, title and handle of the current foreground window."""
    if win32gui is None:
        return {"hwnd": 0, "class_name": "", "title": ""}
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return {"hwnd": 0, "class_name": "", "title": ""}
    try:
        return {
            "hwnd": hwnd,
            "class_name": win32gui.GetClassName(hwnd) or "",
            "title": win32gui.GetWindowText(hwnd) or "",
        }
    except Exception:  # pragma: no cover - window died mid-query
        return {"hwnd": hwnd, "class_name": "", "title": ""}


def window_process_name(hwnd: int) -> str:
    """File name of the program that owns *hwnd* (e.g. 'onenote.exe'), or ''."""
    if not hwnd or not IS_WINDOWS:
        return ""
    try:
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(512)
            buffer = ctypes.create_unicode_buffer(size.value)
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value.rsplit("\\", 1)[-1].lower()
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except (AttributeError, OSError):  # pragma: no cover
        pass
    return ""


def is_target_window_active(guard_cfg: dict[str, Any]) -> bool:
    """True when OneNote owns the foreground window (or the guard is disabled).

    Any window of the OneNote program counts - including its floating Pen
    Toolbar, which can be the active window while you write. For OneNote for
    Windows 10 (a Store app hosted in ApplicationFrameWindow) the window class
    and a title containing "OneNote" are matched instead.
    """
    if not guard_cfg.get("enabled", True):
        return True
    info = foreground_window_info()
    programs = [p.lower() for p in guard_cfg.get("process_names", ["onenote.exe"])]
    if programs and window_process_name(info["hwnd"]) in programs:
        return True
    classes = [c.lower() for c in guard_cfg.get("class_names", [])]
    titles = [t.lower() for t in guard_cfg.get("title_contains", [])]
    class_ok = not classes or info["class_name"].lower() in classes
    title_ok = not titles or any(t in info["title"].lower() for t in titles)
    return class_ok and title_ok


# ----------------------------------------------------------------- monitor
def monitor_bounds_at(x: int, y: int) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the monitor containing the point."""
    if win32api is not None and win32con is not None:
        try:
            handle = win32api.MonitorFromPoint((x, y), win32con.MONITOR_DEFAULTTONEAREST)
            return tuple(win32api.GetMonitorInfo(handle)["Monitor"])  # type: ignore[return-value]
        except Exception:  # pragma: no cover
            log.debug("MonitorFromPoint failed; falling back to mss bounds", exc_info=True)
    if mss is not None:
        with mss.mss() as sct:
            for mon in sct.monitors[1:]:
                if mon["left"] <= x < mon["left"] + mon["width"] and \
                   mon["top"] <= y < mon["top"] + mon["height"]:
                    return (mon["left"], mon["top"],
                            mon["left"] + mon["width"], mon["top"] + mon["height"])
            virtual = sct.monitors[0]
            return (virtual["left"], virtual["top"],
                    virtual["left"] + virtual["width"], virtual["top"] + virtual["height"])
    raise RuntimeError("No way to determine monitor bounds (install mss or pywin32)")


def compute_crop_box(
    cursor: tuple[int, int],
    capture_cfg: dict[str, Any],
) -> tuple[int, int, int, int]:
    """Horizontal strip reaching left of the cursor, clamped to one monitor."""
    cx, cy = cursor
    pad_left = int(capture_cfg.get("pad_left", 750))
    pad_right = int(capture_cfg.get("pad_right", 0))
    pad_vertical = int(capture_cfg.get("pad_vertical", 120))
    mon_left, mon_top, mon_right, mon_bottom = monitor_bounds_at(cx, cy)

    left = max(mon_left, cx - pad_left)
    right = min(mon_right, cx + pad_right if pad_right else cx)
    top = max(mon_top, cy - pad_vertical)
    bottom = min(mon_bottom, cy + pad_vertical)

    # Never hand mss a degenerate rectangle.
    if right - left < 40:
        right = min(mon_right, left + 40)
    if bottom - top < 20:
        bottom = min(mon_bottom, top + 20)
    return left, top, right, bottom


# ----------------------------------------------------------------- capture
def grab_png(box: tuple[int, int, int, int]) -> bytes:
    """Screenshot the box and return PNG bytes."""
    if mss is None or Image is None:
        raise RuntimeError("Screen capture needs both 'mss' and 'Pillow' installed")
    left, top, right, bottom = box
    region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
    with mss.mss() as sct:
        shot = sct.grab(region)
    image = Image.frombytes("RGB", shot.size, shot.rgb)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


_warned_legacy_save = False


def capture_left_of_cursor(
    capture_cfg: dict[str, Any],
    point: tuple[int, int] | None = None,
) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
    """Capture the equation strip left of *point* (default: the pointer) - in memory only.

    Pass the position of the '=' that was drawn: the pointer has usually moved
    on by the time a solve runs. Returns ``(png_bytes, crop_box, point)``. The solve pipeline never
    writes the screenshot to disk; once the caller drops the bytes it is gone.
    The old ``save_debug_captures`` setting is ignored on purpose.
    """
    global _warned_legacy_save
    if capture_cfg.get("save_debug_captures") and not _warned_legacy_save:
        _warned_legacy_save = True
        log.warning("capture.save_debug_captures is no longer supported and is ignored: "
                    "screenshots are never saved during solving. Use --capture-test instead.")
    cursor = point if point is not None else get_cursor_pos()
    box = compute_crop_box(cursor, capture_cfg)
    png = grab_png(box)
    log.debug("Captured %s bytes from %s (cursor %s)", len(png), box, cursor)
    return png, box, cursor


def capture_above(
    point: tuple[int, int],
    capture_cfg: dict[str, Any],
    line_px: float | None = None,
) -> tuple[bytes, tuple[int, int, int, int]]:
    """Capture the page above the equation ending at *point* - in memory only.

    Used to find definitions such as ``v = 12`` written a few lines higher.
    The equation's own line (about *line_px* tall) is left out.
    """
    x, y = point
    mon_left, mon_top, mon_right, mon_bottom = monitor_bounds_at(x, y)
    above = int(capture_cfg.get("look_above_px", 700))
    skip = int(max(40, 1.4 * (line_px or 30)))
    box = (
        max(mon_left, x - int(capture_cfg.get("look_above_left_px", 1000))),
        max(mon_top, y - skip - above),
        min(mon_right, x + int(capture_cfg.get("look_above_right_px", 400))),
        max(mon_top + 20, y - skip),
    )
    if box[3] - box[1] < 20 or box[2] - box[0] < 40:
        raise ValueError("no room above the equation")
    return grab_png(box), box


def save_capture_for_inspection(png: bytes, capture_cfg: dict[str, Any]) -> Path:
    """Write one crop to disk. Only the explicit ``--capture-test`` command calls this."""
    from state import APP_DIR
    folder = APP_DIR / capture_cfg.get("debug_dir", "captures")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"capture-{time.strftime('%Y%m%d-%H%M%S')}.png"
    path.write_bytes(png)
    log.info("Saved test capture to %s", path)
    return path


def window_dpi(hwnd: int | None = None) -> int:
    """DPI of a window (default: the foreground one): 96 at 100%, 144 at 150%."""
    if not IS_WINDOWS:
        return 96
    user32 = ctypes.windll.user32
    try:
        hwnd = hwnd or user32.GetForegroundWindow()
        dpi = user32.GetDpiForWindow(hwnd) if hwnd else 0
        return int(dpi or user32.GetDpiForSystem() or 96)
    except (AttributeError, OSError):  # pragma: no cover - Windows < 10 1607
        return 96


def try_focus_window(hwnd: int) -> bool:
    """Best-effort: bring a remembered window back to the foreground.

    Used by the tray's "Trigger Solve Now", because clicking the tray takes
    focus away from OneNote.
    """
    if not hwnd or win32gui is None:
        return False
    try:
        if win32con is not None and win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
        return True
    except Exception:  # pragma: no cover - Windows refuses focus steals sometimes
        log.debug("Could not refocus window %s", hwnd, exc_info=True)
        return False
