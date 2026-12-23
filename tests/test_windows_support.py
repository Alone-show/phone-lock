from __future__ import annotations

import ctypes
import json
import socket
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest

from phonelock import netif, paths, platform_support, storage
from phonelock import server as server_module
from phonelock.input_hotkey import parse_qt_hotkey, validate_hotkey_safety
from phonelock.pairing import DeviceIdentity
from phonelock.server import PairingServer
from phonelock.windows_hotkey import (
    ERROR_HOTKEY_ALREADY_REGISTERED,
    HOTKEY_ID_BOSS,
    HOTKEY_ID_LOCK,
    HOTKEY_ID_SWIPE,
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    WindowsHotkeyManager,
    parse_windows_binding,
)


def test_windows_paths_use_local_app_data(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(paths, "is_windows", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "PhoneLock"
    assert paths.config_dir() == root
    assert paths.config_file() == root / "config.json"
    assert paths.trust_file() == root / "trust.json"
    assert paths.state_dir() == root
    assert paths.log_file() == root / "logs" / "desktop.log"
    assert paths.instance_name().startswith("phonelock-")
    assert "/" not in paths.instance_name() and "\\" not in paths.instance_name()
    assert platform_support.platform_label() in {"windows", "linux", "win32", "darwin"} or platform_support.is_windows()


def test_linux_paths_keep_xdg(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(paths, "is_windows", lambda: False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert paths.config_dir() == tmp_path / "cfg" / "phonelock"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert paths.log_file() == tmp_path / "state" / "phonelock" / "desktop.log"


def test_atomic_write_without_posix_permission_calls(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(storage, "_posix", lambda: False)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("POSIX permission call used on Windows path")

    monkeypatch.setattr(storage.os, "fchmod", forbidden, raising=False)
    monkeypatch.setattr(storage.os, "chmod", forbidden)
    target = tmp_path / "nested" / "config.json"
    storage.atomic_write_json(target, {"设备": "手机", "ok": True})
    assert json.loads(target.read_text("utf-8")) == {"设备": "手机", "ok": True}
    assert not list(target.parent.glob("*.tmp"))


def test_atomic_write_retries_transient_replace_failure(tmp_path, monkeypatch) -> None:
    real_replace = storage.os.replace
    calls = {"count": 0}

    def flaky(source, target):
        calls["count"] += 1
        if calls["count"] < 3:
            raise PermissionError("sharing violation")
        return real_replace(source, target)

    monkeypatch.setattr(storage.os, "replace", flaky)
    monkeypatch.setattr(storage.time, "sleep", lambda _seconds: None)
    target = tmp_path / "config.json"
    storage.atomic_write_json(target, {"a": 1})
    assert calls["count"] == 3
    assert json.loads(target.read_text("utf-8")) == {"a": 1}


def test_atomic_write_cleans_temp_file_after_failure(tmp_path, monkeypatch) -> None:
    def always_fail(_source, _target):
        raise PermissionError("locked")

    monkeypatch.setattr(storage.os, "replace", always_fail)
    monkeypatch.setattr(storage.time, "sleep", lambda _seconds: None)
    with pytest.raises(PermissionError):
        storage.atomic_write_json(tmp_path / "config.json", {"a": 1})
    assert list(tmp_path.iterdir()) == []


def test_windows_hotkey_binding_maps_to_virtual_keys() -> None:
    lock = parse_windows_binding("CTRL+ALT+L")
    assert lock is not None
    assert lock.vk == 0x4C
    assert lock.modifiers == MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
    assert lock.display == "Ctrl+Alt+L"
    assert lock.config_text == "CTRL+ALT+L"

    swipe = parse_windows_binding("CTRL+ALT+N")
    assert swipe is not None and swipe.vk == 0x4E

    right_shift = parse_windows_binding("RSHIFT+F12")
    assert right_shift is not None
    assert right_shift.vk == 0x7B
    assert right_shift.modifiers == MOD_SHIFT | MOD_NOREPEAT
    assert right_shift.display == "Shift+F12"

    pagedown = parse_windows_binding("Ctrl+PgDown")
    assert pagedown is not None and pagedown.vk == 0x22
    meta = parse_windows_binding("Win+Shift+K")
    assert meta is not None and meta.modifiers == MOD_SHIFT | MOD_WIN | MOD_NOREPEAT
    assert parse_windows_binding("CTRL+ALT+Num+1") is None
    assert parse_windows_binding("CTRL+ALT+UNKNOWN") is None


def test_windows_safety_rules(monkeypatch) -> None:
    from phonelock import input_hotkey

    monkeypatch.setattr(input_hotkey, "is_windows", lambda: True)
    win_l = parse_qt_hotkey("Meta+L")
    assert win_l is not None and "Win+L" in (validate_hotkey_safety(win_l) or "")
    ctrl_alt_del = parse_qt_hotkey("Ctrl+Alt+Delete")
    assert ctrl_alt_del is not None and validate_hotkey_safety(ctrl_alt_del) is not None
    assert validate_hotkey_safety(parse_qt_hotkey("Ctrl+Alt+F5")) is None
    assert validate_hotkey_safety(parse_qt_hotkey("Ctrl+Alt+L")) is None
    assert validate_hotkey_safety(parse_qt_hotkey("Shift+L")) is not None

    monkeypatch.setattr(input_hotkey, "is_windows", lambda: False)
    kde_meta_l = parse_qt_hotkey("Meta+L")
    assert kde_meta_l is not None and "KDE" in (validate_hotkey_safety(kde_meta_l) or "")
    assert validate_hotkey_safety(parse_qt_hotkey("Ctrl+Alt+F5")) is not None


class FakeWin32Api:
    def __init__(self, busy: set[int] | None = None, error_code: int = 0) -> None:
        self.busy = set(busy or set())
        self.error_code = error_code
        self.registered: dict[int, tuple[int, int]] = {}
        self.unregistered: list[int] = []
        self._messages: deque[tuple[str, int]] = deque()
        self._condition = threading.Condition()
        self._last_error = 0

    def prepare_thread_queue(self) -> None:
        return

    def current_thread_id(self) -> int:
        return 4242

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        with self._condition:
            if hotkey_id in self.busy:
                self._last_error = ERROR_HOTKEY_ALREADY_REGISTERED
                return False
            if self.error_code:
                self._last_error = self.error_code
                return False
            self.registered[hotkey_id] = (modifiers, vk)
            self._last_error = 0
            return True

    def unregister_hotkey(self, hotkey_id: int) -> None:
        with self._condition:
            self.registered.pop(hotkey_id, None)
            self.unregistered.append(hotkey_id)

    def last_error(self) -> int:
        return self._last_error

    def post_quit(self, thread_id: int) -> bool:
        with self._condition:
            self._messages.append(("quit", thread_id))
            self._condition.notify_all()
        return True

    def press(self, hotkey_id: int) -> None:
        with self._condition:
            self._messages.append(("hotkey", hotkey_id))
            self._condition.notify_all()

    def next_message(self) -> tuple[bool, int]:
        with self._condition:
            while not self._messages:
                self._condition.wait(0.2)
            kind, value = self._messages.popleft()
        return (True, 0) if kind == "quit" else (False, value)


def _qapp():
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.instance() or QCoreApplication([])


def _wait_for(app, predicate, timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


def test_windows_hotkeys_register_activate_and_unregister() -> None:
    app = _qapp()
    fake = FakeWin32Api()
    manager = WindowsHotkeyManager(api=fake)
    statuses: list[tuple[str, str, str]] = []
    locks: list[int] = []
    swipes: list[int] = []
    bosses: list[int] = []
    manager.statusChanged.connect(lambda name, state, detail: statuses.append((name, state, detail)))
    manager.lockActivated.connect(lambda: locks.append(1))
    manager.swipeActivated.connect(lambda: swipes.append(1))
    manager.bossActivated.connect(lambda: bosses.append(1))
    manager.start("CTRL+ALT+L", "CTRL+ALT+N", "CTRL+ALT+B")
    try:
        _wait_for(app, lambda: len([s for s in statuses if s[1] == "registered"]) == 3)
        assert ("lock", "registered", "Ctrl+Alt+L") in statuses
        assert ("swipe", "registered", "Ctrl+Alt+N") in statuses
        assert ("boss", "registered", "Ctrl+Alt+B") in statuses
        fake.press(HOTKEY_ID_LOCK)
        fake.press(HOTKEY_ID_SWIPE)
        fake.press(HOTKEY_ID_BOSS)
        _wait_for(app, lambda: len(locks) == 1 and len(swipes) == 1 and len(bosses) == 1)
        assert fake.registered == {
            HOTKEY_ID_LOCK: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x4C),
            HOTKEY_ID_SWIPE: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x4E),
            HOTKEY_ID_BOSS: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x42),
        }
    finally:
        manager.stop(join=True)
    assert fake.unregistered == [HOTKEY_ID_LOCK, HOTKEY_ID_SWIPE, HOTKEY_ID_BOSS]
    assert fake.registered == {}


def test_windows_hotkey_single_conflict_keeps_other_binding() -> None:
    app = _qapp()
    fake = FakeWin32Api(busy={HOTKEY_ID_LOCK})
    manager = WindowsHotkeyManager(api=fake)
    statuses: list[tuple[str, str, str]] = []
    swipes: list[int] = []
    manager.statusChanged.connect(lambda name, state, detail: statuses.append((name, state, detail)))
    manager.swipeActivated.connect(lambda: swipes.append(1))
    manager.start("CTRL+ALT+L", "CTRL+ALT+N", "CTRL+ALT+B")
    try:
        _wait_for(app, lambda: any(s[1] == "registered" for s in statuses) and any(s[0] == "lock" for s in statuses))
        lock_status = next(s for s in statuses if s[0] == "lock" and s[1] != "starting")
        assert lock_status[1] == "conflict"
        assert "占用" in lock_status[2]
        assert HOTKEY_ID_SWIPE in fake.registered and HOTKEY_ID_LOCK not in fake.registered
        fake.press(HOTKEY_ID_SWIPE)
        _wait_for(app, lambda: len(swipes) == 1)
    finally:
        manager.stop(join=True)
    assert fake.unregistered == [HOTKEY_ID_SWIPE, HOTKEY_ID_BOSS]


def test_windows_hotkey_invalid_configuration_is_reported() -> None:
    app = _qapp()
    fake = FakeWin32Api()
    manager = WindowsHotkeyManager(api=fake)
    statuses: list[tuple[str, str, str]] = []
    manager.statusChanged.connect(lambda name, state, detail: statuses.append((name, state, detail)))
    manager.start("CTRL+NOTAKEY", "CTRL+ALT+N", "CTRL+ALT+B")
    try:
        _wait_for(
            app,
            lambda: any(s[0] == "lock" and s[1] != "starting" for s in statuses)
            and any(s[0] == "swipe" and s[1] == "registered" for s in statuses),
        )
        invalid = next(s for s in statuses if s[0] == "lock" and s[1] != "starting")
        assert invalid[1] == "unavailable"
        assert HOTKEY_ID_SWIPE in fake.registered
    finally:
        manager.stop(join=True)
    assert fake.registered == {}


def test_windows_hotkey_rebind_replaces_registrations() -> None:
    app = _qapp()
    fake = FakeWin32Api()
    manager = WindowsHotkeyManager(api=fake)
    statuses: list[tuple[str, str, str]] = []
    manager.statusChanged.connect(lambda name, state, detail: statuses.append((name, state, detail)))
    manager.start("CTRL+ALT+L", "CTRL+ALT+N", "CTRL+ALT+B")
    try:
        _wait_for(app, lambda: len([s for s in statuses if s[1] == "registered"]) == 3)
        manager.start("CTRL+ALT+K", "CTRL+ALT+N", "CTRL+ALT+B")
        _wait_for(app, lambda: len([s for s in statuses if s[1] == "registered"]) == 6)
        assert fake.registered[HOTKEY_ID_LOCK][1] == 0x4B
    finally:
        manager.stop(join=True)
    assert fake.registered == {}


def test_windows_custom_hotkey_uses_dynamic_action_id() -> None:
    app = _qapp()
    fake = FakeWin32Api()
    manager = WindowsHotkeyManager(api=fake)
    activated: list[str] = []
    manager.activated.connect(activated.append)
    manager.start(
        "CTRL+ALT+L",
        "CTRL+ALT+N",
        "CTRL+ALT+B",
        custom_bindings={"cmd-1": "CTRL+ALT+W"},
    )
    try:
        _wait_for(app, lambda: len(fake.registered) == 4)
        assert fake.registered[100][1] == 0x57
        fake.press(100)
        _wait_for(app, lambda: activated == ["cmd-1"])
    finally:
        manager.stop(join=True)
    assert fake.registered == {}


def test_broadcast_address_helper() -> None:
    assert netif.broadcast_for("192.168.1.23", 24) == "192.168.1.255"
    assert netif.broadcast_for("192.168.1.23", 23) == "192.168.1.255"
    assert netif.broadcast_for("10.0.0.5", 30) == "10.0.0.7"
    assert netif.broadcast_for("10.0.0.5", 31) is None
    assert netif.broadcast_for("10.0.0.5", 32) is None
    assert netif.broadcast_for("not-an-ip", 24) is None
    assert netif.normalize_interfaces([
        ("eth", "192.168.1.2", "192.168.1.255"),
        ("eth", "192.168.1.2", "192.168.1.255"),
        ("wifi", "10.0.0.3", None),
    ]) == [("eth", "192.168.1.2", "192.168.1.255"), ("wifi", "10.0.0.3", None)]


def _fake_ptr(value):
    class _Pointer:
        def __init__(self, item):
            self.contents = item

        def __bool__(self):
            return self.contents is not None

    return _Pointer(value)


def _fake_unicast(address: str, prefix: int):
    sockaddr = netif._SockaddrIn()
    sockaddr.sin_family = socket.AF_INET
    for index, byte in enumerate(socket.inet_aton(address)):
        sockaddr.sin_addr[index] = byte
    info = SimpleNamespace(lpSockaddr=ctypes.addressof(sockaddr), iSockaddrLength=ctypes.sizeof(sockaddr))
    return SimpleNamespace(
        Address=info,
        OnLinkPrefixLength=prefix,
        Next=_fake_ptr(None),
    ), sockaddr


def test_windows_adapter_records_are_filtered_and_converted() -> None:
    first, _keep1 = _fake_unicast("192.168.1.23", 24)
    second, _keep2 = _fake_unicast("10.0.0.5", 30)
    first.Next = _fake_ptr(second)
    ethernet = SimpleNamespace(
        OperStatus=1,
        IfType=6,
        FriendlyName="Ethernet",
        IfIndex=1,
        FirstUnicastAddress=_fake_ptr(first),
    )
    loopback = SimpleNamespace(
        OperStatus=1,
        IfType=24,
        FriendlyName="Loopback",
        IfIndex=2,
        FirstUnicastAddress=_fake_ptr(first),
    )
    down = SimpleNamespace(
        OperStatus=2,
        IfType=6,
        FriendlyName="Disconnected",
        IfIndex=3,
        FirstUnicastAddress=_fake_ptr(first),
    )
    interfaces = netif._adapters_from_pointer(lambda: [ethernet, loopback, down])
    assert interfaces == [
        ("Ethernet", "192.168.1.23", "192.168.1.255"),
        ("Ethernet", "10.0.0.5", "10.0.0.7"),
    ]


def test_windows_pairing_listener_does_not_set_reuseaddr(monkeypatch) -> None:
    real_socket = socket.socket
    seen_options: list[int] = []

    class RecordingSocket(real_socket):
        def setsockopt(self, level, option, value, *args):
            if level == socket.SOL_SOCKET:
                seen_options.append(option)
            return super().setsockopt(level, option, value, *args)

    fake_socket_module = SimpleNamespace(
        AF_INET=socket.AF_INET,
        SOCK_STREAM=socket.SOCK_STREAM,
        SOL_SOCKET=socket.SOL_SOCKET,
        SO_REUSEADDR=socket.SO_REUSEADDR,
        SHUT_RDWR=socket.SHUT_RDWR,
        socket=RecordingSocket,
    )
    monkeypatch.setattr(server_module, "is_windows", lambda: True)
    monkeypatch.setattr(server_module, "socket", fake_socket_module)
    identity = DeviceIdentity("pc-1", "PC", "pc", 53320)
    server = PairingServer(identity, lambda _prompt: False, lambda _success: None, host="127.0.0.1", port=0)
    server.start()
    try:
        assert server.port > 0
        assert socket.SO_REUSEADDR not in seen_options
    finally:
        server.stop()

def test_popup_position_fits_available_screen_area() -> None:
    from PySide6.QtCore import QRect

    from phonelock.app import popup_position

    wide = QRect(0, 0, 1920, 1040)
    bottom_tray = QRect(1800, 1044, 32, 32)
    x, y = popup_position(wide, bottom_tray, 400, 500)
    assert (x, y) == (1520, 534)
    assert x >= wide.left() and x + 400 - 1 <= wide.right()
    assert y >= wide.top() and y + 500 - 1 <= wide.bottom()

    top = QRect(0, 40, 1920, 1040)
    top_tray = QRect(1800, 4, 32, 32)
    x, y = popup_position(top, top_tray, 400, 500)
    assert x == 1520 and y == 46
    assert y >= top.top() and y + 500 - 1 <= top.bottom()

    left = QRect(60, 0, 1860, 1080)
    left_tray = QRect(5, 500, 40, 40)
    x, y = popup_position(left, left_tray, 400, 500)
    assert x == 60
    assert x + 400 - 1 <= left.right() and y + 500 - 1 <= left.bottom()

    x, y = popup_position(wide, None, 400, 500)
    assert (x, y) == (1510, 530)


def test_discovery_refresh_updates_multicast_memberships(monkeypatch) -> None:
    from phonelock import discovery as discovery_module

    sequence = iter([
        [("eth", "192.168.1.10", "192.168.1.255")],
        [("wifi", "10.0.0.8", "10.0.0.255")],
    ])
    monkeypatch.setattr(discovery_module, "ipv4_interfaces", lambda: next(sequence))
    service = discovery_module.DiscoveryService(DeviceIdentity("pc-1", "PC", "pc", 53320))
    calls: list[tuple[int, int, bytes]] = []

    class FakeListener:
        def setsockopt(self, level, option, value):
            calls.append((level, option, value))

    service._listener = FakeListener()  # type: ignore[assignment]
    service._refresh_interfaces()
    assert service._interfaces == [("eth", "192.168.1.10", "192.168.1.255")]
    service._refresh_interfaces()
    assert service._interfaces == [("wifi", "10.0.0.8", "10.0.0.255")]
    assert [c[1] for c in calls] == [socket.IP_ADD_MEMBERSHIP, socket.IP_ADD_MEMBERSHIP]
    assert calls[0][2] == socket.inet_aton(discovery_module.MULTICAST_GROUP) + socket.inet_aton("192.168.1.10")
    assert calls[1][2] == socket.inet_aton(discovery_module.MULTICAST_GROUP) + socket.inet_aton("10.0.0.8")
