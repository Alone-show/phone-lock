from __future__ import annotations

from phonelock.input_hotkey import (
    ChordMatcher,
    hotkey_from_recorded_codes,
    parse_hotkey,
    parse_qt_hotkey,
    validate_hotkey_safety,
)

KEY_LEFTCTRL = 29
KEY_RIGHTCTRL = 97
KEY_LEFTALT = 56
KEY_L = 38
KEY_A = 30


def test_parse_hotkey_accepts_common_spellings() -> None:
    hotkey = parse_hotkey("CTRL+ALT+L")
    assert hotkey is not None
    assert hotkey.key == KEY_L
    assert len(hotkey.modifier_groups) == 2
    assert hotkey.display == "Ctrl+Alt+L"
    assert hotkey.config_text == "CTRL+ALT+L"
    assert parse_hotkey("ctrl + alt + l") == hotkey
    assert parse_hotkey("Meta+Shift+A").key == KEY_A

    assert parse_hotkey("") is None
    assert parse_hotkey("CTRL+L+ALT") is None
    assert parse_hotkey("CTRL+CTRL+L") is None
    assert parse_hotkey("CTRL+UNKNOWN") is None
    assert parse_hotkey("L") is None


def test_parse_qt_sequence_text_and_safety() -> None:
    hotkey = parse_qt_hotkey("Ctrl+Alt+Return")
    assert hotkey is not None
    assert hotkey.key_label == "Enter"
    assert hotkey.config_text == "CTRL+ALT+ENTER"
    assert validate_hotkey_safety(hotkey) is None

    delete = parse_qt_hotkey("Ctrl+Alt+Del")
    assert delete is not None and validate_hotkey_safety(delete) is not None
    meta_l = parse_qt_hotkey("Meta+L")
    assert meta_l is not None and validate_hotkey_safety(meta_l) is not None
    shift_only = parse_qt_hotkey("Shift+L")
    assert shift_only is not None and validate_hotkey_safety(shift_only) is not None
    assert parse_qt_hotkey("Ctrl+Alt+Num+1") is None


def test_right_shift_and_generic_modifiers() -> None:
    right_shift = parse_hotkey("RSHIFT+F12")
    assert right_shift is not None
    assert right_shift.key_label == "F12"
    assert right_shift.display == "Right Shift+F12"
    assert right_shift.config_text == "RSHIFT+F12"
    assert validate_hotkey_safety(right_shift) is None

    shift_letter = parse_hotkey("RSHIFT+L")
    assert shift_letter is not None
    assert validate_hotkey_safety(shift_letter) is not None
    shift_space = parse_hotkey("SHIFT+SPACE")
    assert shift_space is not None and validate_hotkey_safety(shift_space) is not None

    recorded = hotkey_from_recorded_codes([54], 88)
    assert recorded is not None and recorded.config_text == "RSHIFT+F12"
    generic = hotkey_from_recorded_codes([29, 56], 37)
    assert generic is not None
    assert generic.config_text == "CTRL+ALT+K"
    assert generic.modifier_groups == (frozenset({29, 97}), frozenset({56, 100}))
    assert hotkey_from_recorded_codes([54], 54) is None
    assert hotkey_from_recorded_codes([], 88) is None


def test_chord_matcher_fires_once_per_press() -> None:
    hotkey = parse_hotkey("CTRL+ALT+L")
    assert hotkey is not None
    matcher = ChordMatcher(hotkey)
    assert not matcher.feed(KEY_LEFTCTRL, 1)
    assert not matcher.feed(KEY_LEFTALT, 1)
    assert matcher.feed(KEY_L, 1)
    assert not matcher.feed(KEY_L, 2)  # key repeat
    assert not matcher.feed(KEY_L, 2)
    assert not matcher.feed(KEY_L, 0)
    assert matcher.feed(KEY_L, 1)  # fresh press after release


def test_chord_matcher_accepts_right_ctrl_and_requires_trigger_last() -> None:
    hotkey = parse_hotkey("CTRL+ALT+L")
    assert hotkey is not None
    matcher = ChordMatcher(hotkey)
    assert not matcher.feed(KEY_L, 1)  # trigger key before the modifiers
    assert not matcher.feed(KEY_LEFTALT, 1)
    assert not matcher.feed(KEY_LEFTCTRL, 1)
    matcher = ChordMatcher(hotkey)
    assert not matcher.feed(KEY_RIGHTCTRL, 1)
    assert not matcher.feed(KEY_LEFTALT, 1)
    assert matcher.feed(KEY_L, 1)
