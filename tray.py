"""System tray presence, status icon colours and safety controls."""

from __future__ import annotations

import logging
from typing import Any, Callable

log = logging.getLogger(__name__)

try:  # pragma: no cover - optional until requirements are installed
    import pystray
    from pystray import Menu, MenuItem
except ImportError:  # pragma: no cover
    pystray = None  # type: ignore[assignment]
    Menu = MenuItem = None  # type: ignore[assignment]

try:  # pragma: no cover
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = ImageDraw = None  # type: ignore[assignment]

GREEN = (46, 160, 67, 255)     # ON / armed
GRAY = (110, 118, 129, 255)    # OFF / paused
RED_RING = (218, 54, 51, 255)  # OFF accent


def make_icon_image(enabled: bool, size: int = 64):
    """Round status badge carrying an '=' glyph; green when armed."""
    if Image is None or ImageDraw is None:  # pragma: no cover
        return None
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    fill = GREEN if enabled else GRAY
    outline = GREEN if enabled else RED_RING
    draw.ellipse((2, 2, size - 3, size - 3), fill=fill, outline=outline, width=3)
    bar_w, bar_h = int(size * 0.46), max(3, int(size * 0.075))
    x0 = (size - bar_w) // 2
    for y_center in (size * 0.42, size * 0.60):
        y0 = int(y_center - bar_h / 2)
        draw.rounded_rectangle((x0, y0, x0 + bar_w, y0 + bar_h), radius=bar_h // 2,
                               fill=(255, 255, 255, 235))
    return image


class Tray:
    """Thin wrapper over pystray that mirrors AppState into the tray icon."""

    def __init__(
        self,
        state,
        on_toggle: Callable[[], Any],
        on_solve_now: Callable[[], Any],
        on_switch_output: Callable[[], Any],
        on_quit: Callable[[], Any],
        on_clear_vars: Callable[[], Any] | None = None,
        var_count: Callable[[], int] | None = None,
    ) -> None:
        self.state = state
        self.on_toggle = on_toggle
        self.on_solve_now = on_solve_now
        self.on_switch_output = on_switch_output
        self.on_clear_vars = on_clear_vars
        self.var_count = var_count or (lambda: 0)
        self.on_quit = on_quit
        self.icon = None
        if pystray is None:
            log.warning("pystray is not installed - running without a tray icon.")
            return
        self.icon = pystray.Icon(
            "InkEquals",
            icon=make_icon_image(state.is_enabled),
            title=self._tooltip(),
            menu=self._build_menu(),
        )
        state.add_listener(lambda _state: self.refresh())

    # ------------------------------------------------------------------ menu
    def _build_menu(self):
        toggle_hotkey = self.state.config.get("toggle_hotkey", "<ctrl>+8")
        pretty_hotkey = toggle_hotkey.replace("<", "").replace(">", "").title()
        return Menu(
            MenuItem(
                lambda item: f"Status: {'ON' if self.state.is_enabled else 'OFF'} ({pretty_hotkey})",
                lambda icon, item: self.on_toggle(),
                default=True,
                checked=lambda item: self.state.is_enabled,
            ),
            Menu.SEPARATOR,
            MenuItem("Trigger Solve Now", lambda icon, item: self.on_solve_now()),
            MenuItem(
                lambda item: f"Switch Output (now: {'Ink-Image' if self.state.output_mode == 'ink_image' else 'Text'})",
                lambda icon, item: self.on_switch_output(),
            ),
            MenuItem(
                lambda item: f"Clear Variable Memory ({self._safe_var_count()} vars)",
                lambda icon, item: self.on_clear_vars() if self.on_clear_vars else None,
                enabled=lambda item: self.on_clear_vars is not None and self._safe_var_count() > 0,
            ),
            Menu.SEPARATOR,
            MenuItem("Quit", lambda icon, item: self._quit(icon)),
        )

    def _safe_var_count(self) -> int:
        """Session variable count; a failure here must never break the menu."""
        try:
            return int(self.var_count())
        except Exception:  # pragma: no cover
            return 0

    def _tooltip(self) -> str:
        status = "ON (armed)" if self.state.is_enabled else "OFF (paused)"
        mode = "ink-image" if self.state.output_mode == "ink_image" else "text"
        trigger = "auto '='" if self.state.auto_mode else "hotkey"
        variables = self._safe_var_count()
        suffix = f" | {variables} var{'s' if variables != 1 else ''}" if variables else ""
        return f"InkEquals - {status} | {trigger} | output: {mode}{suffix}"

    # --------------------------------------------------------------- updates
    def refresh(self) -> None:
        """Repaint the badge and tooltip after any state change."""
        if self.icon is None:
            return
        try:
            self.icon.icon = make_icon_image(self.state.is_enabled)
            self.icon.title = self._tooltip()
            if getattr(self.icon, "update_menu", None):
                self.icon.update_menu()
        except Exception:  # pragma: no cover
            log.debug("Tray refresh failed", exc_info=True)

    def run(self) -> None:
        """Blocking tray loop (must own the main thread on Windows)."""
        if self.icon is None:
            import threading
            threading.Event().wait()  # no tray: idle until Ctrl+C
            return
        self.icon.run()

    def _quit(self, icon) -> None:
        try:
            self.on_quit()
        finally:
            icon.stop()

    def stop(self) -> None:
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:  # pragma: no cover
                pass
