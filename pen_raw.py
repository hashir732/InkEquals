"""Read the pen straight from the digitiser (Windows Raw Input), not from mouse events.

OneNote handles the pen itself and does not turn pen strokes into mouse
events, so a mouse hook sees nothing while you write. Raw Input from the
digitiser still reports the pen tip's position and whether it touches the
screen, whatever the app in front does with it.

    python pen_raw.py 30     # print pen events for 30 s (diagnostics)

Positions come from the digitiser's own coordinates, mapped onto the primary
display (the built-in screen the pen writes on).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
RIM_TYPEHID = 2
RID_INPUT = 0x10000003
RIDI_PREPARSEDDATA = 0x20000005
RIDEV_INPUTSINK = 0x00000100
HIDP_INPUT = 0
HIDP_STATUS_SUCCESS = 0x00110000
PAGE_GENERIC, PAGE_DIGITIZER = 0x01, 0x0D
USAGE_X, USAGE_Y = 0x30, 0x31
USAGE_PEN, USAGE_TIP, USAGE_IN_RANGE = 0x02, 0x42, 0x32
HWND_MESSAGE = wt.HWND(-3)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT),
                ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD),
                ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [("UsagePage", wt.USHORT), ("ReportID", ctypes.c_ubyte), ("IsAlias", ctypes.c_ubyte),
                ("BitField", wt.USHORT), ("LinkCollection", wt.USHORT), ("LinkUsage", wt.USHORT),
                ("LinkUsagePage", wt.USHORT), ("IsRange", ctypes.c_ubyte), ("IsStringRange", ctypes.c_ubyte),
                ("IsDesignatorRange", ctypes.c_ubyte), ("IsAbsolute", ctypes.c_ubyte),
                ("HasNull", ctypes.c_ubyte), ("Reserved", ctypes.c_ubyte), ("BitSize", wt.USHORT),
                ("ReportCount", wt.USHORT), ("Reserved2", wt.USHORT * 5), ("UnitsExp", wt.ULONG),
                ("Units", wt.ULONG), ("LogicalMin", ctypes.c_long), ("LogicalMax", ctypes.c_long),
                ("PhysicalMin", ctypes.c_long), ("PhysicalMax", ctypes.c_long),
                ("Usage", wt.USHORT * 8)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


def scale(value: int, low: int, high: int, size: int, origin: int = 0) -> int:
    """Digitiser units -> screen pixels."""
    if high <= low:
        return origin
    return origin + round((value - low) * (size - 1) / (high - low))


class RawPen:
    """Calls on_down/on_move/on_up(x, y) in screen pixels for pen-tip contact."""

    def __init__(self, on_down: Callable[[int, int], None], on_move: Callable[[int, int], None],
                 on_up: Callable[[int, int], None]) -> None:
        self.on_down, self.on_move, self.on_up = on_down, on_move, on_up
        self.last_report = 0.0          # when a pen report last arrived (any state)
        self.reports = 0
        self._devices: dict[int, tuple] = {}
        self._touching = False
        self._last_xy = (0, 0)
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._proc = WNDPROC(self._wndproc)   # keep a reference: Windows calls it

    # ---------------------------------------------------------------- start
    def start(self) -> bool:
        """Start listening in a background thread. False if Raw Input is unavailable."""
        if not hasattr(ctypes, "windll"):
            return False
        ready = threading.Event()
        ok = []
        self._thread = threading.Thread(target=self._run, args=(ready, ok), name="raw-pen", daemon=True)
        self._thread.start()
        ready.wait(5)
        return bool(ok)

    def stop(self) -> None:
        if self._hwnd:
            ctypes.windll.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)

    def _run(self, ready: threading.Event, ok: list) -> None:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.restype = wt.HWND
        try:
            instance = kernel32.GetModuleHandleW(None)
            klass = WNDCLASSW(lpfnWndProc=self._proc, hInstance=instance, lpszClassName="InkEqualsRawPen")
            user32.RegisterClassW(ctypes.byref(klass))
            self._hwnd = user32.CreateWindowExW(0, "InkEqualsRawPen", "InkEquals raw pen", 0,
                                                0, 0, 0, 0, HWND_MESSAGE, None, instance, None)
            device = RAWINPUTDEVICE(PAGE_DIGITIZER, USAGE_PEN, RIDEV_INPUTSINK, self._hwnd)
            if not self._hwnd or not user32.RegisterRawInputDevices(ctypes.byref(device), 1,
                                                                    ctypes.sizeof(device)):
                log.warning("Raw pen input unavailable (error %d)", kernel32.GetLastError())
                ready.set()
                return
            ok.append(True)
            ready.set()
            log.info("Reading the pen directly from the digitiser (Raw Input)")
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:  # pragma: no cover
            log.exception("Raw pen listener failed")
            ready.set()

    # ------------------------------------------------------------- messages
    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_INPUT:
            try:
                self._handle(lparam)
            except Exception:  # pragma: no cover - never let a bad report kill the loop
                log.debug("Bad raw pen report", exc_info=True)
        elif msg == WM_CLOSE:
            ctypes.windll.user32.DestroyWindow(hwnd)
            ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _device(self, handle):
        """(preparsed data buffer, x range, y range) for a digitiser, cached."""
        if handle in self._devices:
            return self._devices[handle]
        user32, hid = ctypes.windll.user32, ctypes.windll.hid
        size = wt.UINT(0)
        user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, ctypes.byref(size))
        preparsed = ctypes.create_string_buffer(size.value)
        user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, preparsed, ctypes.byref(size))
        ranges = []
        for usage in (USAGE_X, USAGE_Y):
            caps = (HIDP_VALUE_CAPS * 4)()
            count = wt.USHORT(4)
            status = hid.HidP_GetSpecificValueCaps(HIDP_INPUT, PAGE_GENERIC, 0, usage, caps,
                                                   ctypes.byref(count), preparsed)
            if (status & 0xFFFFFFFF) != HIDP_STATUS_SUCCESS or count.value == 0:
                ranges.append(None)
            else:
                ranges.append((caps[0].LogicalMin, caps[0].LogicalMax))
        self._devices[handle] = (preparsed, ranges[0], ranges[1])
        return self._devices[handle]

    def _handle(self, lparam) -> None:
        user32, hid = ctypes.windll.user32, ctypes.windll.hid
        size = wt.UINT(0)
        header_size = ctypes.sizeof(RAWINPUTHEADER)
        user32.GetRawInputData(wt.HANDLE(lparam), RID_INPUT, None, ctypes.byref(size), header_size)
        buffer = ctypes.create_string_buffer(size.value)
        if user32.GetRawInputData(wt.HANDLE(lparam), RID_INPUT, buffer, ctypes.byref(size), header_size) <= 0:
            return
        header = RAWINPUTHEADER.from_buffer_copy(buffer)
        if header.dwType != RIM_TYPEHID:
            return
        report_size, count = ctypes.c_uint32.from_buffer_copy(buffer, header_size).value, \
            ctypes.c_uint32.from_buffer_copy(buffer, header_size + 4).value
        preparsed, x_range, y_range = self._device(header.hDevice)
        if x_range is None or y_range is None:
            return
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        for i in range(count):
            offset = header_size + 8 + i * report_size
            report = ctypes.create_string_buffer(buffer.raw[offset:offset + report_size], report_size)
            x, y = wt.ULONG(0), wt.ULONG(0)
            if (hid.HidP_GetUsageValue(HIDP_INPUT, PAGE_GENERIC, 0, USAGE_X, ctypes.byref(x), preparsed,
                                       report, report_size) & 0xFFFFFFFF) != HIDP_STATUS_SUCCESS:
                continue
            hid.HidP_GetUsageValue(HIDP_INPUT, PAGE_GENERIC, 0, USAGE_Y, ctypes.byref(y), preparsed,
                                   report, report_size)
            usages = (wt.USHORT * 16)()
            n = wt.ULONG(16)
            hid.HidP_GetUsages(HIDP_INPUT, PAGE_DIGITIZER, 0, usages, ctypes.byref(n), preparsed,
                               report, report_size)
            touching = USAGE_TIP in list(usages[:n.value])
            point = (scale(x.value, *x_range, screen_w), scale(y.value, *y_range, screen_h))
            self.last_report = time.monotonic()
            self.reports += 1
            if touching and not self._touching:
                self.on_down(*point)
            elif touching:
                self.on_move(*point)
            elif self._touching:
                self.on_up(*self._last_xy)
            self._touching = touching
            if touching:
                self._last_xy = point


if __name__ == "__main__":  # diagnostics: print what the pen reports
    import sys
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    out = open(sys.argv[2], "w", encoding="utf-8", buffering=1) if len(sys.argv) > 2 else sys.stdout
    started = time.monotonic()
    stroke = {}

    def down(x, y):
        stroke.update(start=time.monotonic(), x0=x, x1=x, y0=y, y1=y, n=1)

    def move(x, y):
        if stroke:
            stroke.update(x0=min(stroke["x0"], x), x1=max(stroke["x1"], x),
                          y0=min(stroke["y0"], y), y1=max(stroke["y1"], y), n=stroke["n"] + 1)

    def up(x, y):
        if stroke:
            out.write(f"{time.monotonic() - started:6.2f}s stroke {stroke['x1'] - stroke['x0']}x"
                      f"{stroke['y1'] - stroke['y0']} px at ({stroke['x0']},{stroke['y0']}) "
                      f"{stroke['n']} points {1000 * (time.monotonic() - stroke['start']):.0f} ms\n")
            stroke.clear()

    pen = RawPen(down, move, up)
    out.write(f"raw pen listener started: {pen.start()}\n")
    time.sleep(seconds)
    out.write(f"done: {pen.reports} pen reports received\n")
