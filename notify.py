"""Non-intrusive state feedback: Windows toast, with a corner overlay fallback."""

from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

try:  # pragma: no cover - optional dependency
    from winotify import Notification as _WinotifyNotification  # type: ignore
except ImportError:  # pragma: no cover
    _WinotifyNotification = None


class Notifier:
    """Shows a toast if a backend is available, otherwise a 1s corner overlay.

    The overlay is a borderless always-on-top Tk window drawn in its own
    thread, so OneNote never loses focus and the pen keeps working.
    """

    def __init__(self, config: dict[str, Any], tray=None) -> None:
        self.cfg = config.get("notifications", {})
        self.tray = tray  # optional pystray icon for icon.notify()

    def notify(self, title: str, message: str = "") -> None:
        if self.cfg.get("toast", True) and self._toast(title, message):
            return
        if self.cfg.get("overlay", True):
            self._overlay(f"{title} {message}".strip())

    # ----------------------------------------------------------------- toast
    def _toast(self, title: str, message: str) -> bool:
        try:
            if _WinotifyNotification is not None:
                notification = _WinotifyNotification(
                    app_id="InkEquals", title=title, msg=message, duration="short"
                )
                notification.show()
                return True
            if self.tray is not None and getattr(self.tray, "HAS_NOTIFICATION", False):
                self.tray.notify(message or title, title)
                return True
        except Exception:  # pragma: no cover - never let feedback break a solve
            log.debug("Toast failed; falling back to overlay", exc_info=True)
        return False

    # --------------------------------------------------------------- overlay
    def _overlay(self, text: str) -> None:
        duration_ms = int(self.cfg.get("overlay_ms", 1000))
        corner = str(self.cfg.get("corner", "bottom_right"))
        threading.Thread(
            target=_show_overlay, args=(text, duration_ms, corner), daemon=True
        ).start()


def _show_overlay(text: str, duration_ms: int, corner: str) -> None:
    try:
        import tkinter as tk
    except ImportError:  # pragma: no cover
        log.info("%s", text)
        return
    try:
        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.92)
        except tk.TclError:  # pragma: no cover
            pass
        label = tk.Label(
            root, text=text, font=("Segoe UI", 13, "bold"),
            bg="#1f1f1f", fg="#f5f5f5", padx=18, pady=10,
        )
        label.pack()
        root.update_idletasks()
        width, height = root.winfo_width(), root.winfo_height()
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        margin = 28
        positions = {
            "bottom_right": (screen_w - width - margin, screen_h - height - margin * 2),
            "bottom_left": (margin, screen_h - height - margin * 2),
            "top_right": (screen_w - width - margin, margin),
            "top_left": (margin, margin),
        }
        x, y = positions.get(corner, positions["bottom_right"])
        root.geometry(f"+{int(x)}+{int(y)}")
        root.after(max(200, duration_ms), root.destroy)
        root.mainloop()
    except Exception:  # pragma: no cover
        log.debug("Overlay failed", exc_info=True)
        log.info("%s", text)
