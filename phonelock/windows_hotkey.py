"""Global hotkeys for Windows using the Win32 RegisterHotKey API.

The backend owns a dedicated thread with a Win32 message queue. Hotkeys work
regardless of which application has focus and never require administrator
rights. Only the configured chords are registered; no keyboard hook or key
logging is involved.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from .input_hotkey import parse_qt_hotkey

log = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

HOTKEY_ID_LOCK = 1
HOTKEY_ID_SWIPE = 2
HOTKEY_ID_BOSS = 3
HOTKEY_ID_CUSTOM_BASE = 100

_VK_BY_LABEL: dict[str, int] = {
    "Esc": 0x1B,
    "Tab": 0x09,
    "Enter": 0x0D,
    "Space": 0x20,
    "Backspace": 0x08,
    "Delete": 0x2E,
    "Insert": 0x2D,
    "PgUp": 0x21,
    "PgDown": 0x22,
    "Up": 0x26,
    "Down": 0x28,
    "Left": 0x25,
    "Right": 0x27,
    "Home": 0x24,
    "End": 0x23,
}
_VK_BY_LABEL.update({letter: ord(letter) for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"})
_VK_BY_LABEL.update({digit: ord(digit) for digit in "0123456789"})
_VK_BY_LABEL.update({f"F{index}": 0x70 + index - 1 for index in range(1, 13)})

_MODIFIER_BITS: dict[str, int] = {
    "CTRL": MOD_CONTROL,
    "LCTRL": MOD_CONTROL,
    "RCTRL": MOD_CONTROL,
    "ALT": MOD_ALT,
    "LALT": MOD_ALT,
    "RALT": MOD_ALT,
    "SHIFT": MOD_SHIFT,
    "LSHIFT": MOD_SHIFT,
    "RSHIFT": MOD_SHIFT,
    "META": MOD_WIN,
    "LMETA": MOD_WIN,
    "RMETA": MOD_WIN,
}


@dataclass(frozen=True)
class WindowsBinding:
    """A configured chord translated to Windows virtual-key constants."""

    config_text: str
    display: str
    modifiers: int
    vk: int
    key_label: str


def parse_windows_binding(text: str) -> WindowsBinding | None:
    parsed = parse_qt_hotkey(text)
    if parsed is None:
        return None
    vk = _VK_BY_LABEL.get(parsed.key_label)
    if vk is None:
        return None
    modifiers = 0
    labels: list[str] = []
    for token in parsed.modifier_tokens:
        bit = _MODIFIER_BITS.get(token)
        if bit is None:
            return None
        modifiers |= bit
        label = {MOD_CONTROL: "Ctrl", MOD_ALT: "Alt", MOD_SHIFT: "Shift", MOD_WIN: "Win"}[bit]
        if label not in labels:
            labels.append(label)
    if not modifiers:
        return None
    order = {"Ctrl": 0, "Alt": 1, "Shift": 2, "Win": 3}
    labels.sort(key=order.__getitem__)
    display = "+".join((*labels, parsed.key_label))
    return WindowsBinding(parsed.config_text, display, modifiers | MOD_NOREPEAT, vk, parsed.key_label)


def describe_register_error(code: int) -> str:
    if code == ERROR_HOTKEY_ALREADY_REGISTERED:
        return "快捷键已被其他程序占用。"
    return f"系统拒绝注册快捷键（错误码 {code or '未知'}）。"


class _WinPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _WinMsg(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt", _WinPoint),
        ("lPrivate", ctypes.c_uint),
    ]


class _Win32Api:
    """Thin wrapper around the two Win32 calls needed by the backend."""

    def __init__(self) -> None:
        from ctypes import wintypes

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._user32.GetMessageW.argtypes = [
            ctypes.POINTER(_WinMsg),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.GetMessageW.restype = ctypes.c_int
        self._user32.PeekMessageW.argtypes = [
            ctypes.POINTER(_WinMsg),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.PeekMessageW.restype = wintypes.BOOL
        self._user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        self._user32.PostThreadMessageW.restype = wintypes.BOOL
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def prepare_thread_queue(self) -> None:
        msg = _WinMsg()
        self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

    def current_thread_id(self) -> int:
        return int(self._kernel32.GetCurrentThreadId())

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        ctypes.set_last_error(0)
        return bool(self._user32.RegisterHotKey(None, hotkey_id, modifiers, vk))

    def unregister_hotkey(self, hotkey_id: int) -> None:
        self._user32.UnregisterHotKey(None, hotkey_id)

    def last_error(self) -> int:
        return int(ctypes.get_last_error())

    def post_quit(self, thread_id: int) -> bool:
        return bool(self._user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0))

    def next_message(self) -> tuple[bool, int]:
        """Block until a hotkey or WM_QUIT; return (is_quit, hotkey_id)."""

        msg = _WinMsg()
        result = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if result <= 0:
            return True, 0
        if msg.message == WM_HOTKEY:
            return False, int(msg.wParam)
        return False, 0


class WindowsHotkeyManager(QObject):
    """Register configured chords and report their state from a worker thread.

    Custom actions reuse the same Win32 hotkey thread.  Their action IDs are
    mapped to stable numeric Win32 hotkey IDs only for the lifetime of a run.
    """

    lockActivated = Signal()
    swipeActivated = Signal()
    bossActivated = Signal()
    activated = Signal(str)  # action id ("lock"/"swipe"/"boss"/custom id)
    statusChanged = Signal(str, str, str)  # action id, state, detail

    def __init__(self, parent: QObject | None = None, *, api: object | None = None) -> None:
        super().__init__(parent)
        self._api = api
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread_id: int | None = None
        self._bindings: dict[str, str] = {}

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(
        self,
        lock_text: str,
        swipe_text: str,
        boss_text: str,
        custom_bindings: dict[str, str] | None = None,
    ) -> None:
        bindings = {
            "lock": lock_text,
            "swipe": swipe_text,
            "boss": boss_text,
        }
        if custom_bindings:
            bindings.update(custom_bindings)
        self.start_bindings(bindings)

    def start_bindings(self, bindings: dict[str, str]) -> None:
        if self.running:
            self.stop(join=True)
        self._stop.clear()
        self._bindings = dict(bindings)
        for action_id in self._bindings:
            self.statusChanged.emit(action_id, "starting", "")
        self._thread = threading.Thread(
            target=self._run,
            args=(dict(self._bindings),),
            name="phonelock-win-hotkeys",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, join: bool = True) -> None:
        self._stop.set()
        with self._lock:
            thread_id = self._thread_id
        if thread_id is not None:
            try:
                if self._api is not None:
                    self._api.post_quit(thread_id)
            except Exception:
                log.debug("failed to post WM_QUIT to hotkey thread", exc_info=True)
        thread = self._thread
        if join and thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.5)
        if thread is None or not thread.is_alive():
            self._thread = None

    def _run(self, bindings: dict[str, str]) -> None:
        api = self._api
        if api is None:
            try:
                from .platform_support import is_windows

                if not is_windows():
                    raise OSError("Win32 hotkeys are only available on Windows")
                api = _Win32Api()
            except Exception as exc:  # noqa: BLE001
                log.warning("Windows hotkey API unavailable: %s", exc)
                for action_id in bindings:
                    self.statusChanged.emit(
                        action_id, "unavailable", "无法访问 Windows 全局快捷键接口。"
                    )
                return
            self._api = api
        try:
            api.prepare_thread_queue()
            thread_id = int(api.current_thread_id())
            with self._lock:
                self._thread_id = thread_id
            if self._stop.is_set():
                return
            fixed_ids = {
                "lock": HOTKEY_ID_LOCK,
                "swipe": HOTKEY_ID_SWIPE,
                "boss": HOTKEY_ID_BOSS,
            }
            registered: dict[int, str] = {}
            custom_index = 0
            for name, text in bindings.items():
                hotkey_id = fixed_ids.get(name)
                if hotkey_id is None:
                    hotkey_id = HOTKEY_ID_CUSTOM_BASE + custom_index
                    custom_index += 1
                if self._stop.is_set():
                    break
                binding = parse_windows_binding(text)
                if binding is None:
                    self.statusChanged.emit(name, "unavailable", "快捷键配置无法识别。")
                    continue
                try:
                    ok = bool(api.register_hotkey(hotkey_id, binding.modifiers, binding.vk))
                    error = 0 if ok else int(api.last_error())
                except Exception:
                    log.exception("registering Windows hotkey failed")
                    ok = False
                    error = 0
                if ok:
                    registered[hotkey_id] = name
                    self.statusChanged.emit(name, "registered", binding.display)
                else:
                    state = "conflict" if error == ERROR_HOTKEY_ALREADY_REGISTERED else "unavailable"
                    self.statusChanged.emit(name, state, describe_register_error(error))
            while registered and not self._stop.is_set():
                is_quit, hotkey_id = api.next_message()
                if is_quit:
                    break
                action_id = registered.get(hotkey_id)
                if action_id is None:
                    continue
                self.activated.emit(action_id)
                if action_id == "lock":
                    self.lockActivated.emit()
                elif action_id == "swipe":
                    self.swipeActivated.emit()
                elif action_id == "boss":
                    self.bossActivated.emit()
            for hotkey_id in list(registered):
                try:
                    api.unregister_hotkey(hotkey_id)
                except Exception:
                    log.debug("unregister hotkey %s failed", hotkey_id, exc_info=True)
                registered.pop(hotkey_id, None)
        except Exception:
            log.exception("Windows hotkey worker failed")
            for action_id in bindings:
                self.statusChanged.emit(action_id, "unavailable", "快捷键线程异常。")
        finally:
            with self._lock:
                self._thread_id = None
