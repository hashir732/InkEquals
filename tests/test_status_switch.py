"""The on-screen switch's look and remembered position (no window is opened)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import status_switch  # noqa: E402
from status_switch import STYLES, style_for  # noqa: E402


def test_on_off_and_busy_looks():
    assert style_for(enabled=True, busy=False) == STYLES["on"]
    assert style_for(enabled=False, busy=False) == STYLES["off"]
    assert style_for(enabled=True, busy=True) == STYLES["busy"]
    assert "ON" in STYLES["on"][1] and "OFF" in STYLES["off"][1]


def test_position_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(status_switch, "POSITION_FILE", tmp_path / "pos.json")
    assert status_switch.load_position() is None
    status_switch.save_position(1700, 220)
    assert status_switch.load_position() == (1700, 220)


def test_corrupt_position_file_is_ignored(tmp_path, monkeypatch):
    bad = tmp_path / "pos.json"
    bad.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(status_switch, "POSITION_FILE", bad)
    assert status_switch.load_position() is None


def test_visibility_follows_the_check():
    shown = {"onenote": False}
    switch = status_switch.StatusSwitch(state=None, on_toggle=lambda: None, config={},
                                        visible_when=lambda: shown["onenote"])
    assert switch.visible_when() is False
    shown["onenote"] = True
    assert switch.visible_when() is True


def test_switch_is_visible_everywhere_without_a_check():
    switch = status_switch.StatusSwitch(state=None, on_toggle=lambda: None, config={})
    assert switch.visible_when() is True


def test_switch_can_be_turned_off_in_config():
    switch = status_switch.StatusSwitch(state=None, on_toggle=lambda: None,
                                        config={"status_switch": {"enabled": False}})
    switch.start()
    assert switch._thread is None
