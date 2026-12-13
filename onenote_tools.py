"""Switch OneNote's drawing tool through UI Automation, and switch it back.

To put the answer on the page, OneNote's cursor has to be placed next to the
'='. With a pen selected, a mouse click draws an ink dot; a touch tap shows a
touch-cursor handle and leaves OneNote on its Select tool. So instead:

1. remember which pen (or highlighter, eraser...) is selected,
2. turn on OneNote's "Select" tool, the same as pressing its toolbar button,
3. (the caller clicks and pastes - a click in Select mode just places the cursor),
4. select the remembered pen again.

UI Automation is the accessibility interface screen readers use; nothing is
clicked on screen for steps 1, 2 and 4. Finding the buttons takes ~80 ms.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

UIA_CLASS_NAME = 30012
UIA_NAME = 30005
UIA_CONTROL_TYPE = 30003
LIST_ITEM = 50031
SELECT_BUTTON_NAMES = ("Select", "Select Objects or Type Text", "Type")


class OneNoteTools:
    """Remembers and restores the selected drawing tool in OneNote's pen toolbar."""

    def __init__(self) -> None:
        self._uia = None
        self._types = None

    # ------------------------------------------------------------ plumbing
    def _client(self):
        if self._uia is None:
            import comtypes.client
            comtypes.client.GetModule("UIAutomationCore.dll")
            import comtypes.gen.UIAutomationClient as types
            self._types = types
            self._uia = comtypes.client.CreateObject(types.CUIAutomation, interface=types.IUIAutomation)
        return self._uia, self._types

    def _toolbar(self):
        """OneNote's pen toolbar, or the whole OneNote window if there is none."""
        uia, t = self._client()
        window = uia.GetRootElement().FindFirst(
            t.TreeScope_Children, uia.CreatePropertyCondition(UIA_CLASS_NAME, "Framework::CFrame"))
        if not window:
            return None
        toolbar = window.FindFirst(t.TreeScope_Descendants, uia.CreatePropertyCondition(UIA_NAME, "Pen Toolbar"))
        return toolbar or window

    def _tools(self, scope):
        """(element, SelectionItem pattern) for every selectable tool."""
        uia, t = self._client()
        items = scope.FindAll(t.TreeScope_Descendants, uia.CreatePropertyCondition(UIA_CONTROL_TYPE, LIST_ITEM))
        for i in range(items.Length):
            element = items.GetElement(i)
            raw = element.GetCurrentPattern(t.UIA_SelectionItemPatternId)
            if raw:
                yield element, raw.QueryInterface(t.IUIAutomationSelectionItemPattern)

    # ------------------------------------------------------------ public API
    def current_tool(self) -> str | None:
        """Name of the selected pen/highlighter/eraser, or None (e.g. already on Select)."""
        try:
            scope = self._toolbar()
            if scope is None:
                return None
            for element, pattern in self._tools(scope):
                if pattern.CurrentIsSelected:
                    return element.CurrentName
        except Exception:
            log.debug("Could not read OneNote's selected tool", exc_info=True)
        return None

    def select_mode(self) -> bool:
        """Turn on OneNote's Select tool. True when it is on afterwards."""
        try:
            uia, t = self._client()
            scope = self._toolbar()
            if scope is None:
                return False
            for name in SELECT_BUTTON_NAMES:
                button = scope.FindFirst(t.TreeScope_Descendants, uia.CreatePropertyCondition(UIA_NAME, name))
                if not button:
                    continue
                raw = button.GetCurrentPattern(t.UIA_TogglePatternId)
                if raw:
                    toggle = raw.QueryInterface(t.IUIAutomationTogglePattern)
                    if toggle.CurrentToggleState == 1:
                        return True
                    toggle.Toggle()
                    # OneNote updates the button a moment later; turning Select
                    # on also deselects the pen, which shows up sooner.
                    for _ in range(6):
                        time.sleep(0.03)
                        if toggle.CurrentToggleState == 1 or self.current_tool() is None:
                            return True
                    return False
                raw = button.GetCurrentPattern(t.UIA_InvokePatternId)
                if raw:
                    raw.QueryInterface(t.IUIAutomationInvokePattern).Invoke()
                    return True
        except Exception:
            log.debug("Could not switch OneNote to its Select tool", exc_info=True)
        return False

    def _select_is_on(self) -> bool | None:
        """Whether OneNote's Select tool is on (None if the button is not found)."""
        uia, t = self._client()
        scope = self._toolbar()
        if scope is None:
            return None
        for name in SELECT_BUTTON_NAMES:
            button = scope.FindFirst(t.TreeScope_Descendants, uia.CreatePropertyCondition(UIA_NAME, name))
            raw = button.GetCurrentPattern(t.UIA_TogglePatternId) if button else None
            if raw:
                return raw.QueryInterface(t.IUIAutomationTogglePattern).CurrentToggleState == 1
        return None

    def _press(self, element, pattern) -> None:
        _uia, t = self._client()
        raw = element.GetCurrentPattern(t.UIA_InvokePatternId)
        if raw:
            raw.QueryInterface(t.IUIAutomationInvokePattern).Invoke()
        else:
            pattern.Select()

    def restore(self, name: str | None, attempts: int = 4) -> bool:
        """Switch back to the tool called *name*, as if its button were pressed.

        Done only when the pen is selected AND Select is off - OneNote can
        report the pen as selected while Select is still on, right after a
        paste. Pressing an unselected pen brings it back; a pen that shows as
        selected while Select is on is pressed twice (off, then on). Retries,
        because OneNote finishes the paste asynchronously.
        """
        if not name:
            return False
        for attempt in range(attempts):
            try:
                scope = self._toolbar()
                if scope is None:
                    return False
                match = next(((e, p) for e, p in self._tools(scope) if e.CurrentName == name), None)
                if match is None:
                    return False
                element, pattern = match
                select_on = self._select_is_on()
                if pattern.CurrentIsSelected and not select_on:
                    return True
                if pattern.CurrentIsSelected:
                    self._press(element, pattern)      # deselect ...
                    time.sleep(0.08)
                self._press(element, pattern)          # ... and select again
            except Exception:
                log.debug("Restoring OneNote tool %r failed (attempt %d)", name, attempt + 1, exc_info=True)
            time.sleep(0.15)
        try:
            match = next(((e, p) for e, p in self._tools(self._toolbar()) if e.CurrentName == name), None)
            return bool(match and match[1].CurrentIsSelected and not self._select_is_on())
        except Exception:
            return False
