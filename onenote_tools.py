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

    def restore(self, name: str | None) -> bool:
        """Switch back to the tool called *name*, as if its button were pressed.

        Turning Select on deselects the pen, so the pen's button is pressed
        (Invoke) to bring it back - which also turns Select off. A pen that is
        already selected is left alone: pressing it again would deselect it.
        True when *name* is the selected tool afterwards.
        """
        if not name:
            return False
        try:
            _uia, t = self._client()
            scope = self._toolbar()
            if scope is None:
                return False
            for element, pattern in self._tools(scope):
                if element.CurrentName != name:
                    continue
                if not pattern.CurrentIsSelected:
                    raw = element.GetCurrentPattern(t.UIA_InvokePatternId)
                    if raw:
                        raw.QueryInterface(t.IUIAutomationInvokePattern).Invoke()
                    else:
                        pattern.Select()
                return bool(pattern.CurrentIsSelected)
        except Exception:
            log.debug("Could not restore OneNote tool %r", name, exc_info=True)
        return False
