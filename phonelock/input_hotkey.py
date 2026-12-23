"""Wayland-friendly global hotkey fallback using Linux evdev.

The desktop portal is the preferred path, but some KDE sessions never present a
confirmation dialog.  When the user can read /dev/input/event* (normally by
being in the ``input`` group), we can detect the configured key chord directly.
Only the chord configured in config.json is recognised; every other key event
is discarded immediately and never logged or stored.
"""

from __future__ import annotations

import logging
import os
import select
import struct
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from .platform_support import is_windows

log = logging.getLogger(__name__)

EV_KEY = 1
EVENT = struct.Struct("@llHHi")  # struct input_event: timeval, type, code, value
EVENT_SIZE = EVENT.size

_KEY_DEFS: dict[str, tuple[int, str]] = {
    "ESC": (1, "Esc"),
    "ESCAPE": (1, "Esc"),
    "TAB": (15, "Tab"),
    "ENTER": (28, "Enter"),
    "RETURN": (28, "Enter"),
    "SPACE": (57, "Space"),
    "BACKSPACE": (14, "Backspace"),
    "DELETE": (111, "Delete"),
    "DEL": (111, "Delete"),
    "INSERT": (110, "Insert"),
    "INS": (110, "Insert"),
    "PGUP": (104, "PgUp"),
    "PAGEUP": (104, "PgUp"),
    "PGDOWN": (109, "PgDown"),
    "PAGEDOWN": (109, "PgDown"),
    "UP": (103, "Up"),
    "DOWN": (108, "Down"),
    "LEFT": (105, "Left"),
    "RIGHT": (106, "Right"),
    "HOME": (102, "Home"),
    "END": (107, "End"),
    "0": (11, "0"), "1": (2, "1"), "2": (3, "2"), "3": (4, "3"), "4": (5, "4"),
    "5": (6, "5"), "6": (7, "6"), "7": (8, "7"), "8": (9, "8"), "9": (10, "9"),
    "Q": (16, "Q"), "W": (17, "W"), "E": (18, "E"), "R": (19, "R"), "T": (20, "T"),
    "Y": (21, "Y"), "U": (22, "U"), "I": (23, "I"), "O": (24, "O"), "P": (25, "P"),
    "A": (30, "A"), "S": (31, "S"), "D": (32, "D"), "F": (33, "F"), "G": (34, "G"),
    "H": (35, "H"), "J": (36, "J"), "K": (37, "K"), "L": (38, "L"),
    "Z": (44, "Z"), "X": (45, "X"), "C": (46, "C"), "V": (47, "V"), "B": (48, "B"),
    "N": (49, "N"), "M": (50, "M"),
    "F1": (59, "F1"), "F2": (60, "F2"), "F3": (61, "F3"), "F4": (62, "F4"),
    "F5": (63, "F5"), "F6": (64, "F6"), "F7": (65, "F7"), "F8": (66, "F8"),
    "F9": (67, "F9"), "F10": (68, "F10"), "F11": (87, "F11"), "F12": (88, "F12"),
}

_MODIFIERS: dict[str, tuple[str, frozenset[int], str, str]] = {
    "CTRL": ("ctrl", frozenset({29, 97}), "Ctrl", "CTRL"),
    "CONTROL": ("ctrl", frozenset({29, 97}), "Ctrl", "CTRL"),
    "LCTRL": ("ctrl", frozenset({29}), "Left Ctrl", "LCTRL"),
    "RCTRL": ("ctrl", frozenset({97}), "Right Ctrl", "RCTRL"),
    "ALT": ("alt", frozenset({56, 100}), "Alt", "ALT"),
    "LALT": ("alt", frozenset({56}), "Left Alt", "LALT"),
    "RALT": ("alt", frozenset({100}), "Right Alt", "RALT"),
    "SHIFT": ("shift", frozenset({42, 54}), "Shift", "SHIFT"),
    "LSHIFT": ("shift", frozenset({42}), "Left Shift", "LSHIFT"),
    "RSHIFT": ("shift", frozenset({54}), "Right Shift", "RSHIFT"),
    "META": ("meta", frozenset({125, 126}), "Meta", "META"),
    "LMETA": ("meta", frozenset({125}), "Left Meta", "LMETA"),
    "RMETA": ("meta", frozenset({126}), "Right Meta", "RMETA"),
    "SUPER": ("meta", frozenset({125, 126}), "Meta", "META"),
    "WIN": ("meta", frozenset({125, 126}), "Meta", "META"),
}

_MODIFIER_CODES: dict[int, tuple[str, str, str]] = {
    29: ("ctrl", "LCTRL", "Left Ctrl"),
    97: ("ctrl", "RCTRL", "Right Ctrl"),
    56: ("alt", "LALT", "Left Alt"),
    100: ("alt", "RALT", "Right Alt"),
    42: ("shift", "LSHIFT", "Left Shift"),
    54: ("shift", "RSHIFT", "Right Shift"),
    125: ("meta", "LMETA", "Left Meta"),
    126: ("meta", "RMETA", "Right Meta"),
}
_MODIFIER_FAMILY_ORDER = ("ctrl", "alt", "shift", "meta")
_KEY_CODE_INFO: dict[int, tuple[str, str]] = {}
for _code, _label in _KEY_DEFS.values():
    _KEY_CODE_INFO.setdefault(_code, (_label, _label.upper()))


@dataclass(frozen=True)
class Hotkey:
    key: int
    key_label: str
    key_token: str
    modifier_groups: tuple[frozenset[int], ...]
    modifier_labels: tuple[str, ...]
    modifier_tokens: tuple[str, ...]

    @property
    def display(self) -> str:
        return "+".join((*self.modifier_labels, self.key_label))

    @property
    def config_text(self) -> str:
        return "+".join((*self.modifier_tokens, self.key_token))


def parse_hotkey(text: str) -> Hotkey | None:
    tokens = [token.strip().upper() for token in (text or "").split("+") if token.strip()]
    if len(tokens) < 2:
        return None
    *modifier_tokens, key_token = tokens
    key_def = _KEY_DEFS.get(key_token)
    if key_def is None:
        return None
    key, key_label = key_def
    groups: list[frozenset[int]] = []
    labels: list[str] = []
    canonical_modifiers: list[str] = []
    seen: set[str] = set()
    for token in modifier_tokens:
        entry = _MODIFIERS.get(token)
        if entry is None:
            return None
        name, codes, label, canonical = entry
        if name in seen:
            return None
        seen.add(name)
        groups.append(codes)
        labels.append(label)
        canonical_modifiers.append(canonical)
    return Hotkey(
        key=key,
        key_label=key_label,
        key_token=key_label.upper(),
        modifier_groups=tuple(groups),
        modifier_labels=tuple(labels),
        modifier_tokens=tuple(canonical_modifiers),
    )


def parse_qt_hotkey(text: str) -> Hotkey | None:
    """Parse QKeySequence portable text (for example ``Ctrl+Alt+L``)."""
    aliases = {
        "CONTROL": "CTRL",
        "SUPER": "META",
        "WIN": "META",
        "RETURN": "ENTER",
        "DEL": "DELETE",
        "INS": "INSERT",
        "PAGEUP": "PGUP",
        "PAGEDOWN": "PGDOWN",
    }
    tokens: list[str] = []
    for raw in (text or "").split("+"):
        token = raw.strip().upper()
        if not token:
            return None
        tokens.append(aliases.get(token, token))
    return parse_hotkey("+".join(tokens))


_WINDOWS_RESERVED_META_KEYS = {"L", "D", "E", "R", "I", "X", "S", "A", "V", "P", "U", "TAB"}


def validate_hotkey_safety(hotkey: Hotkey) -> str | None:
    """Return a user-facing warning for chords that are unsafe as global hotkeys."""
    tokens = set(hotkey.modifier_tokens)
    strong_modifiers = {"CTRL", "LCTRL", "RCTRL", "ALT", "LALT", "RALT", "META", "LMETA", "RMETA"}
    shift_only = bool(tokens) and tokens <= {"SHIFT", "LSHIFT", "RSHIFT"}
    if shift_only:
        typing_keys = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") | {
            "Space", "Tab", "Enter", "Backspace", "Delete", "Insert",
            "Up", "Down", "Left", "Right", "Home", "End", "PgUp", "PgDown",
        }
        if hotkey.key_label in typing_keys:
            return "Shift 加字母、数字或编辑键会在正常打字时误触发，请换成 F1–F12 等非编辑键。"
    elif not tokens & strong_modifiers:
        return "快捷键至少需要包含 Ctrl、Alt、Shift 或 Win 之一，避免和正常输入冲突。"
    if is_windows():
        if "META" in tokens and hotkey.key_label in _WINDOWS_RESERVED_META_KEYS:
            if hotkey.key_label == "L" and tokens == {"META"}:
                return "Win+L 是 Windows 锁定电脑的系统快捷键，请换一个组合。"
            return "这个组合包含 Windows 系统保留的 Win 快捷键，请换一个组合。"
        if tokens == {"CTRL", "ALT"} and hotkey.key_label == "Delete":
            return "Ctrl+Alt+Del 是 Windows 系统保留组合，请换一个组合。"
        return None
    if tokens == {"META"} and hotkey.key_label == "L":
        return "Meta+L 是 KDE 锁定电脑的快捷键，请换一个组合。"
    if tokens == {"CTRL", "ALT"} and hotkey.key_label in {
        "Delete", "F1", "F2", "F3", "F4", "F5", "F6",
        "F7", "F8", "F9", "F10", "F11", "F12",
    }:
        return "这个组合是系统保留快捷键，请换一个组合。"
    return None


class ChordMatcher:
    """Per-device state machine. It only reports the configured chord."""

    def __init__(self, hotkey: Hotkey) -> None:
        self.hotkey = hotkey
        self._pressed: set[int] = set()
        self._fired = False

    def feed(self, code: int, value: int) -> bool:
        if value == 1:
            self._pressed.add(code)
            if code == self.hotkey.key and not self._fired and self._satisfied():
                self._fired = True
                return True
        elif value == 0:
            self._pressed.discard(code)
            if code == self.hotkey.key or not self._satisfied():
                self._fired = False
        # value == 2 is key repeat; never re-trigger while a key is held.
        return False

    def _satisfied(self) -> bool:
        if self.hotkey.key not in self._pressed:
            return False
        return all(not group.isdisjoint(self._pressed) for group in self.hotkey.modifier_groups)

    def reset(self) -> None:
        self._pressed.clear()
        self._fired = False


def hotkey_from_recorded_codes(modifier_codes: list[int], key_code: int) -> Hotkey | None:
    """Build a Hotkey from raw evdev codes captured by HotkeyRecorder.

    Ctrl/Alt/Meta are normalised to their generic token so either side works;
    Shift keeps its side because Right Shift is a supported global shortcut.
    """
    key_info = _KEY_CODE_INFO.get(key_code)
    if key_info is None or key_code in _MODIFIER_CODES:
        return None
    latest: dict[str, int] = {}
    for code in modifier_codes:
        info = _MODIFIER_CODES.get(code)
        if info is not None:
            latest[info[0]] = code
    if not latest:
        return None
    groups: list[frozenset[int]] = []
    labels: list[str] = []
    tokens: list[str] = []
    for family in _MODIFIER_FAMILY_ORDER:
        if family not in latest:
            continue
        code = latest[family]
        if family == "shift":
            _family, token, label = _MODIFIER_CODES[code]
            group = frozenset({code})
        else:
            generic = _MODIFIERS[family.upper()]
            _family, group, label, token = generic
        groups.append(group)
        labels.append(label)
        tokens.append(token)
    key_label, key_token = key_info
    return Hotkey(
        key=key_code,
        key_label=key_label,
        key_token=key_token,
        modifier_groups=tuple(groups),
        modifier_labels=tuple(labels),
        modifier_tokens=tuple(tokens),
    )


class HotkeyRecorder(QObject):
    """Capture the next chord directly from /dev/input/event*.

    Qt's QKeySequence cannot distinguish left from right Shift, so the dialog
    uses this recorder when the user can read the input devices. Keys without a
    modifier, and modifier-only presses, are rejected and never become a
    hotkey. No event is logged.
    """

    captured = Signal(object)
    rejected = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._fds: list[int] = []

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> tuple[bool, str]:
        if self.running:
            return True, ""
        self._stop.clear()
        fds: list[int] = []
        try:
            names = os.listdir("/dev/input") if os.path.isdir("/dev/input") else []
        except OSError:
            names = []
        for name in sorted(names):
            if not name.startswith("event"):
                continue
            try:
                fds.append(os.open(os.path.join("/dev/input", name), os.O_RDONLY | os.O_NONBLOCK))
            except OSError:
                continue
        if not fds:
            return False, "没有可读取的键盘设备（当前用户需要属于 input 组）"
        with self._lock:
            self._fds = fds
        self._thread = threading.Thread(target=self._run, args=(fds,), name="phonelock-hotkey-recorder", daemon=True)
        self._thread.start()
        return True, ""

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None

    def _run(self, fds: list[int]) -> None:
        modifiers: dict[int, list[int]] = {fd: [] for fd in fds}
        try:
            while not self._stop.is_set():
                try:
                    ready, _, _ = select.select(fds, [], [], 0.25)
                except (OSError, ValueError):
                    break
                for fd in ready:
                    try:
                        data = os.read(fd, EVENT_SIZE * 64)
                    except BlockingIOError:
                        continue
                    except OSError:
                        continue
                    if not data:
                        continue
                    for offset in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
                        _sec, _usec, event_type, code, value = EVENT.unpack_from(data, offset)
                        if event_type != EV_KEY:
                            continue
                        if code in _MODIFIER_CODES:
                            if value == 1 and code not in modifiers[fd]:
                                modifiers[fd].append(code)
                            elif value == 0 and code in modifiers[fd]:
                                modifiers[fd].remove(code)
                            continue
                        if value != 1 or code not in _KEY_CODE_INFO:
                            continue
                        if not modifiers[fd]:
                            self.rejected.emit("请先按住修饰键（例如右 Shift、Ctrl、Alt），再按一个主键。")
                            continue
                        hotkey = hotkey_from_recorded_codes(modifiers[fd], code)
                        if hotkey is None:
                            self.rejected.emit("这个按键组合暂不支持，请换一个。")
                            continue
                        self.captured.emit(hotkey)
                        return
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            with self._lock:
                self._fds = []


class InputHotkey(QObject):
    """Background reader for /dev/input/event*.

    QObject is thread-affine, so signals are emitted from the reader thread and
    delivered to the GUI thread by Qt's queued-connection mechanism.
    """

    activated = Signal()
    triggered = Signal(str)

    def __init__(
        self,
        hotkey_text: str | Mapping[str, str],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if isinstance(hotkey_text, str):
            self._texts = {"default": hotkey_text}
            parsed = parse_hotkey(hotkey_text)
            self.hotkey: Hotkey | None = parsed
            self.display = parsed.display if parsed else hotkey_text
        else:
            self._texts = dict(hotkey_text)
            self.hotkey = None
            self.display = ""
        self._chords = {
            action_id: chord
            for action_id, text in self._texts.items()
            if (chord := parse_hotkey(text)) is not None
        }
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._paths: dict[str, int] = {}
        self._devices: dict[int, dict[str, ChordMatcher]] = {}

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> tuple[bool, str]:
        if self.running:
            return True, ""
        if not self._chords:
            return False, "快捷键配置无法识别"
        self._stop.clear()
        with self._lock:
            self._scan_locked()
            if not self._devices:
                return False, "没有可读取的键盘设备（当前用户需要属于 input 组）"
        self._thread = threading.Thread(target=self._run, name="phonelock-input-hotkey", daemon=True)
        self._thread.start()
        return True, ""

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None

    def _scan_locked(self) -> None:
        current_paths = set()
        for path in sorted(os.listdir("/dev/input") if os.path.isdir("/dev/input") else []):
            if not path.startswith("event"):
                continue
            full = os.path.join("/dev/input", path)
            if full in self._paths:
                current_paths.add(full)
                continue
            try:
                fd = os.open(full, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            self._paths[full] = fd
            self._devices[fd] = {
                action_id: ChordMatcher(chord)
                for action_id, chord in self._chords.items()
            }
            current_paths.add(full)
            log.debug("listening for hotkey on %s", full)
        # Drop fds whose device node disappeared.
        for path, fd in list(self._paths.items()):
            if path not in current_paths:
                self._close_fd_locked(path, fd)

    def _rescan(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._scan_locked()

    def _close_fd_locked(self, path: str, fd: int) -> None:
        self._paths.pop(path, None)
        self._devices.pop(fd, None)
        try:
            os.close(fd)
        except OSError:
            pass

    def _drop_fd(self, path: str | None, fd: int) -> None:
        with self._lock:
            if path is not None and self._paths.get(path) == fd:
                self._close_fd_locked(path, fd)
                return
            self._devices.pop(fd, None)
            for candidate, candidate_fd in list(self._paths.items()):
                if candidate_fd == fd:
                    self._close_fd_locked(candidate, fd)
                    break
            else:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _run(self) -> None:
        next_scan = time.monotonic() + 5.0
        try:
            while not self._stop.is_set():
                with self._lock:
                    fds = list(self._devices)
                if not fds:
                    time.sleep(0.25)
                else:
                    try:
                        ready, _, _ = select.select(fds, [], [], 0.25)
                    except (OSError, ValueError):
                        ready = []
                        bad = [fd for fd in fds if not os.path.exists(f"/proc/self/fd/{fd}")]
                        for fd in bad:
                            self._drop_fd(None, fd)
                    for fd in ready:
                        try:
                            data = os.read(fd, EVENT_SIZE * 64)
                        except BlockingIOError:
                            continue
                        except OSError:
                            self._drop_fd(None, fd)
                            continue
                        if not data:
                            self._drop_fd(None, fd)
                            continue
                        for offset in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
                            _sec, _usec, event_type, code, value = EVENT.unpack_from(data, offset)
                            if event_type != EV_KEY:
                                continue
                            with self._lock:
                                matchers = self._devices.get(fd)
                            if matchers is None:
                                continue
                            for action_id, matcher in matchers.items():
                                if matcher.feed(code, value):
                                    self.triggered.emit(action_id)
                                    self.activated.emit()
                                    break
                if time.monotonic() >= next_scan:
                    self._rescan()
                    next_scan = time.monotonic() + 5.0
        finally:
            with self._lock:
                for path, fd in list(self._paths.items()):
                    self._close_fd_locked(path, fd)
                for fd in list(self._devices):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._devices.clear()
