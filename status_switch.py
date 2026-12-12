"""On/off switch: a small pill that floats over OneNote, and only over OneNote.

Green "ON", grey "OFF", amber while solving. Click to toggle, drag to move
(the position is remembered). It never takes focus away from OneNote, so the
pen keeps writing on the page after a click. Runs its own Tk loop in a
background thread and polls the shared AppState, so no other thread touches Tk.
"""

from __future__ import annotations

import ctypes
import json
import logging
import threading
from typing import Any, Callable

from state import APP_DIR

log = logging.getLogger(__name__)

POSITION_FILE = APP_DIR / ".switch_position.json"

#: (background, text) for each look
STYLES = {
    "on": ("#2ea043", "●  InkEquals ON"),
    "off": ("#6e7681", "○  InkEquals OFF"),
    "busy": ("#d29922", "…  solving"),
}

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080   # no taskbar button, no Alt+Tab entry
WS_EX_NOACTIVATE = 0x08000000   # clicking it does not take focus from OneNote


def style_for(enabled: bool, busy: bool) -> tuple[str, str]:
    """Colour and label for the current state."""
    if busy:
        return STYLES["busy"]
    return STYLES["on"] if enabled else STYLES["off"]


def load_position() -> tuple[int, int] | None:
    try:
        data = json.loads(POSITION_FILE.read_text(encoding="utf-8"))
        return int(data["x"]), int(data["y"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_position(x: int, y: int) -> None:
    try:
        POSITION_FILE.write_text(json.dumps({"x": x, "y": y}), encoding="utf-8")
    except OSError:  # pragma: no cover
        log.debug("Could not remember the switch position", exc_info=True)


class StatusSwitch:
    def __init__(self, state, on_toggle: Callable[[], Any], config: dict[str, Any],
                 visible_when: Callable[[], bool] | None = None) -> None:
        """*visible_when*: the switch shows only while this returns True
        (OneNote in front); default always visible."""
        self.state = state
        self.on_toggle = on_toggle
        self.cfg = config.get("status_switch", {})
        self.visible_when = visible_when or (lambda: True)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        if not self.cfg.get("enabled", True):
            return
        self._thread = threading.Thread(target=self._run, name="status-switch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ Tk loop
    def _run(self) -> None:
        try:
            import tkinter as tk
        except ImportError:  # pragma: no cover
            log.warning("tkinter is missing - no on-screen switch (use the tray icon or Ctrl+8)")
            return
        try:
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", float(self.cfg.get("opacity", 0.92)))
            except tk.TclError:  # pragma: no cover
                pass
            label = tk.Label(root, font=("Segoe UI", int(self.cfg.get("font_size", 11)), "bold"),
                             fg="white", padx=14, pady=6, cursor="hand2")
            label.pack()
            self._place(root)
            root.update_idletasks()
            self._make_unfocusable(root)

            drag = {"x": 0, "y": 0, "moved": False}

            def press(event):
                drag.update(x=event.x_root - root.winfo_x(), y=event.y_root - root.winfo_y(), moved=False)

            def motion(event):
                x, y = event.x_root - drag["x"], event.y_root - drag["y"]
                if abs(x - root.winfo_x()) + abs(y - root.winfo_y()) > 3:
                    drag["moved"] = True
                root.geometry(f"+{x}+{y}")

            def release(_event):
                if drag["moved"]:
                    save_position(root.winfo_x(), root.winfo_y())
                else:
                    threading.Thread(target=self.on_toggle, daemon=True).start()

            # Bind on the label only (it fills the window): a binding on the
            # toplevel would fire again for the same click and toggle twice.
            label.bind("<ButtonPress-1>", press)
            label.bind("<B1-Motion>", motion)
            label.bind("<ButtonRelease-1>", release)

            shown = {"key": None, "visible": True}

            def refresh():
                if self._stop.is_set():
                    root.destroy()
                    return
                key = style_for(self.state.is_enabled, self.state.is_busy)
                if key != shown["key"]:
                    shown["key"] = key
                    label.configure(bg=key[0], text=key[1])
                    root.configure(bg=key[0])
                try:
                    visible = bool(self.visible_when())
                except Exception:  # pragma: no cover - never lose the switch over a check
                    visible = True
                if visible != shown["visible"]:
                    shown["visible"] = visible
                    if visible:
                        root.deiconify()
                        self._make_unfocusable(root)
                    else:
                        root.withdraw()
                if visible:
                    root.attributes("-topmost", True)  # stay above OneNote even after it is clicked
                root.after(200, refresh)

            refresh()
            log.info("On-screen switch shown (click to toggle, drag to move)")
            root.mainloop()
        except Exception:  # pragma: no cover - a missing switch must never stop the app
            log.exception("On-screen switch failed; use the tray icon or Ctrl+8")

    def _place(self, root) -> None:
        saved = load_position()
        if saved is not None:
            root.geometry(f"+{saved[0]}+{saved[1]}")
            return
        root.update_idletasks()
        width = root.winfo_reqwidth()
        screen_w = root.winfo_screenwidth()
        margin = int(self.cfg.get("margin_px", 16))
        top = int(self.cfg.get("top_px", 140))  # below OneNote's title bar and ribbon
        root.geometry(f"+{screen_w - width - margin}+{top}")

    @staticmethod
    def _make_unfocusable(root) -> None:
        """Keep OneNote the active window when the switch is clicked."""
        if not hasattr(ctypes, "windll"):
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:  # pragma: no cover
            log.debug("Could not make the switch non-activating", exc_info=True)
