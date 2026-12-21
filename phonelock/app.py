"""Qt desktop application for PhoneLock.

The network protocol lives in the sibling modules; this file only wires it to a
small Qt window, a tray icon, and the KDE Global Shortcuts portal.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QPalette
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QKeySequenceEdit,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .config import AppConfig, load_config, save_config
from .constants import (
    APP_ID,
    APP_NAME,
    APP_NAME_ZH,
    CONTROL_PORT,
    KIND_PC,
    KIND_PHONE,
    LOCK_TIMEOUT,
    PAIR_TIMEOUT,
)
from .discovery import DiscoveryService, Peer
from .errors import ConfigError, DiscoveryError
from .gesture import GestureOutcome, gesture_phone
from .input_hotkey import (
    Hotkey,
    HotkeyRecorder,
    InputHotkey,
    parse_qt_hotkey,
    validate_hotkey_safety,
)
from .lock import LockOutcome, lock_phone
from .logging_setup import setup_logging
from .messages import gesture_message, lock_message, pair_message
from .pairing import (
    DeviceIdentity,
    PairPrompt,
    PairSuccess,
    pair_initiate,
)
from .paths import runtime_dir
from .server import PairingServer
from .storage import ensure_private_dir
from .trust import TrustedPeer, TrustStore
from .wire import clip_utf8

log = logging.getLogger(__name__)

SHORTCUT_ID = "lock-phone"
HOTKEY_DESCRIPTION = "锁定已配对的手机"
PORTAL_CONFIRM_TIMEOUT = 45.0
HOTKEY_HINT_DELAY_MS = 6000


def _asset(name: str) -> Path:
    return Path(__file__).resolve().parent / "assets" / name


def app_icon() -> QIcon:
    icon = QIcon(str(_asset("icon.svg")))
    if icon.isNull():
        icon = QIcon.fromTheme("system-lock-screen")
    if icon.isNull():
        icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
    return icon


def parse_manual_address(text: str) -> tuple[str, int] | None:
    text = (text or "").strip()
    if not text:
        return None
    if ":" in text:
        host, _, port_text = text.rpartition(":")
        try:
            port = int(port_text)
        except ValueError:
            return None
        if not 1 <= port <= 65535:
            return None
    else:
        host, port = text, CONTROL_PORT
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return None
    return host, port


def _fallback_command() -> str:
    found = shutil.which("phonelock")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "phonelock"
    return str(candidate)


def open_shortcut_settings() -> bool:
    """Open KDE's shortcut settings without blocking the UI."""
    for program in ("systemsettings", "kcmshell6", "kcmshell5"):
        if shutil.which(program) is None:
            continue
        try:
            subprocess.Popen(
                [program, "kcm_keys"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            continue
    return False


@dataclass(frozen=True)
class PairedPhoneView:
    peer: TrustedPeer
    online: bool
    host: str | None
    port: int | None
    active: bool


@dataclass
class UiSnapshot:
    paired: list[PairedPhoneView]
    nearby: list[Peer]
    active: PairedPhoneView | None


@dataclass(frozen=True)
class LockReport:
    outcome: LockOutcome
    phone_id: str
    phone_name: str


@dataclass(frozen=True)
class GestureReport:
    outcome: GestureOutcome
    phone_id: str
    phone_name: str


class PairPromptHandle:
    """A blocking hand-off between a network worker and the Qt dialog."""

    def __init__(self, prompt: PairPrompt) -> None:
        self.prompt = prompt
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._answered = False
        self._result = False

    @property
    def answered(self) -> bool:
        with self._lock:
            return self._answered

    def respond(self, accepted: bool) -> None:
        with self._lock:
            if self._answered:
                return
            self._answered = True
            self._result = bool(accepted)
            self._event.set()

    def wait(self, timeout: float) -> bool:
        if self._event.wait(max(0.0, timeout)):
            with self._lock:
                return self._result
        with self._lock:
            if self._answered:
                return self._result
            self._answered = True
            self._result = False
        return False


class PhoneLockController(QObject):
    """Owns trust/config state plus the background network activity."""

    promptRequested = Signal(object)
    promptClosed = Signal(object)
    pairSucceeded = Signal(object)
    pairFailed = Signal(str)
    lockStarted = Signal(str)
    lockFinished = Signal(object)
    gestureStarted = Signal(str)
    gestureFinished = Signal(object)
    warning = Signal(str)
    stateChanged = Signal()

    def __init__(self, config: AppConfig, trust: TrustStore, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.trust = trust
        self.identity = DeviceIdentity(
            config.device_id,
            clip_utf8(config.device_name),
            KIND_PC,
            CONTROL_PORT,
        )
        self.discovery: DiscoveryService | None = None
        self.server: PairingServer | None = None
        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self._prompt_lock = threading.Lock()
        self._pair_busy = False
        self._lock_busy = False
        self._gesture_busy = False
        self._threads: set[threading.Thread] = set()
        self._repair_active()

    # ------------------------------------------------------------------ state
    @property
    def pair_busy(self) -> bool:
        with self._state_lock:
            return self._pair_busy

    @property
    def lock_busy(self) -> bool:
        with self._state_lock:
            return self._lock_busy

    @property
    def gesture_busy(self) -> bool:
        with self._state_lock:
            return self._gesture_busy

    def _repair_active(self) -> None:
        peers = self.trust.peers()
        ids = {peer.device_id for peer in peers}
        wanted = self.config.active_phone_id if self.config.active_phone_id in ids else None
        if wanted is None and peers:
            wanted = peers[0].device_id
        if wanted != self.config.active_phone_id:
            self.config.active_phone_id = wanted
            try:
                save_config(self.config)
            except ConfigError as exc:
                log.error("cannot persist repaired active phone: %s", exc)

    def start_services(self) -> None:
        try:
            discovery = DiscoveryService(self.identity)
            discovery.start()
            self.discovery = discovery
        except (DiscoveryError, OSError) as exc:
            log.warning("discovery unavailable: %s", exc)
            self.warning.emit("局域网发现启动失败；仍可手动输入手机 IP 配对。")

        try:
            server = PairingServer(
                self.identity,
                self._confirm_pair,
                self._incoming_success,
                self._incoming_error,
            )
            server.start()
            self.server = server
        except OSError as exc:
            log.warning("pairing listener unavailable: %s", exc)
            self.warning.emit("电脑端配对监听端口不可用；手机可能无法主动发起配对。")

    def stop(self) -> None:
        self._stop_event.set()
        server, self.server = self.server, None
        if server is not None:
            try:
                server.stop()
            except Exception:
                log.exception("failed to stop pairing server")
        discovery, self.discovery = self.discovery, None
        if discovery is not None:
            try:
                discovery.stop()
            except Exception:
                log.exception("failed to stop discovery")

    def snapshot(self) -> UiSnapshot:
        peers: list[Peer] = self.discovery.snapshot() if self.discovery is not None else []
        phones = [peer for peer in peers if peer.kind == KIND_PHONE]
        online = {peer.device_id: peer for peer in phones}
        paired_views: list[PairedPhoneView] = []
        for peer in self.trust.peers():
            live = online.get(peer.device_id)
            if live is not None:
                try:
                    self.trust.set_last_address(peer.device_id, live.host, live.port)
                except ConfigError as exc:
                    log.error("cannot persist last address: %s", exc)
            host = live.host if live is not None else peer.last_host
            port = live.port if live is not None else peer.last_port
            paired_views.append(
                PairedPhoneView(
                    peer=peer,
                    online=live is not None,
                    host=host,
                    port=port,
                    active=(peer.device_id == self.config.active_phone_id),
                )
            )
        paired_ids = {view.peer.device_id for view in paired_views}
        nearby = sorted(
            [peer for peer in phones if peer.device_id not in paired_ids],
            key=lambda peer: (peer.name.lower(), peer.device_id),
        )
        active = next((view for view in paired_views if view.active), None)
        return UiSnapshot(paired=paired_views, nearby=nearby, active=active)

    def set_active(self, device_id: str) -> bool:
        if self.trust.get(device_id) is None:
            return False
        old = self.config.active_phone_id
        self.config.active_phone_id = device_id
        try:
            save_config(self.config)
        except ConfigError as exc:
            self.config.active_phone_id = old
            self.warning.emit(f"保存配置失败：{exc}")
            return False
        self.stateChanged.emit()
        return True

    def unpair(self, device_id: str) -> None:
        try:
            removed = self.trust.remove(device_id)
        except ConfigError as exc:
            self.warning.emit(f"无法修改信任记录：{exc}")
            return
        if not removed:
            return
        if self.config.active_phone_id == device_id:
            remaining = self.trust.peers()
            self.config.active_phone_id = remaining[0].device_id if remaining else None
            try:
                save_config(self.config)
            except ConfigError as exc:
                self.warning.emit(f"保存配置失败：{exc}")
        self.stateChanged.emit()

    # ---------------------------------------------------------------- pairing
    def _confirm_pair(self, prompt: PairPrompt) -> bool:
        if self._stop_event.is_set():
            return False
        if not self._prompt_lock.acquire(blocking=False):
            log.warning("a pairing confirmation is already active")
            return False
        try:
            handle = PairPromptHandle(prompt)
            self.promptRequested.emit(handle)
            accepted = handle.wait(max(1.0, PAIR_TIMEOUT - 5.0))
            if not accepted:
                self.promptClosed.emit(handle)
            return accepted
        finally:
            self._prompt_lock.release()

    def start_pairing(self, host: str, port: int = CONTROL_PORT) -> None:
        with self._state_lock:
            if self._pair_busy:
                self.pairFailed.emit("busy")
                return
            self._pair_busy = True
        self._spawn(self._pair_worker, host, int(port))

    def _pair_worker(self, host: str, port: int) -> None:
        try:
            outcome = pair_initiate(host, port, self.identity, self._confirm_pair)
            if outcome.ok and outcome.success is not None:
                self._record_pair_success(outcome.success)
            else:
                self.pairFailed.emit(outcome.error or "unknown")
        except Exception:
            log.exception("pairing worker failed")
            self.pairFailed.emit("unknown")
        finally:
            with self._state_lock:
                self._pair_busy = False

    def _record_pair_success(self, success: PairSuccess) -> None:
        with self._state_lock:
            try:
                peer = self.trust.upsert(success)
                self.config.active_phone_id = peer.device_id
                save_config(self.config)
            except (ConfigError, ValueError, OSError):
                log.exception("could not save pairing")
                self.pairFailed.emit("storage_error")
                return
        self.pairSucceeded.emit(success)

    def _incoming_success(self, success: PairSuccess) -> None:
        self._record_pair_success(success)

    def _incoming_error(self, reason: str) -> None:
        log.info("incoming pairing failed: %s", reason)
        if reason in {"declined", "peer_declined", "not_available", "busy", "closed", "timeout", "self_pair"}:
            return
        self.pairFailed.emit(reason)

    # ------------------------------------------------------------------- lock
    def lock_active(self) -> None:
        with self._state_lock:
            if self._lock_busy:
                return
            self._lock_busy = True
        phone = self.trust.get(self.config.active_phone_id) if self.config.active_phone_id else None
        if phone is None:
            self._finish_lock_immediately("no_phone", "", "")
            return

        live = None
        if self.discovery is not None:
            live = next(
                (
                    peer
                    for peer in self.discovery.snapshot()
                    if peer.kind == KIND_PHONE and peer.device_id == phone.device_id
                ),
                None,
            )
        if live is not None:
            host, port = live.host, live.port
        elif phone.last_host and phone.last_port:
            host, port = phone.last_host, phone.last_port
        else:
            self._finish_lock_immediately("offline", phone.device_id, phone.name)
            return

        self.lockStarted.emit(phone.name)
        self._spawn(self._lock_worker, phone, host, int(port))

    def _finish_lock_immediately(self, status: str, phone_id: str, phone_name: str) -> None:
        with self._state_lock:
            self._lock_busy = False
        self.lockFinished.emit(LockReport(LockOutcome(status, False), phone_id, phone_name))

    def _lock_worker(self, phone: TrustedPeer, host: str, port: int) -> None:
        started = time.monotonic()
        try:
            outcome = lock_phone(
                host,
                port,
                self.identity.device_id,
                phone.device_id,
                phone.pair_key,
                timeout=LOCK_TIMEOUT,
            )
        except Exception:
            log.exception("lock worker failed")
            outcome = LockOutcome("unknown", False)
        if outcome.success:
            try:
                self.trust.set_last_address(phone.device_id, host, port)
            except ConfigError as exc:
                log.error("cannot persist address after lock: %s", exc)
        log.info(
            "lock request to %s finished: status=%s verified=%s elapsed=%.0fms",
            phone.device_id,
            outcome.status,
            outcome.verified,
            (time.monotonic() - started) * 1000,
        )
        with self._state_lock:
            self._lock_busy = False
        self.lockFinished.emit(LockReport(outcome, phone.device_id, phone.name))

    # ---------------------------------------------------------------- gesture
    def gesture_active(self) -> None:
        with self._state_lock:
            if self._gesture_busy:
                return
            self._gesture_busy = True
        phone = self.trust.get(self.config.active_phone_id) if self.config.active_phone_id else None
        if phone is None:
            self._finish_gesture_immediately("no_phone", "", "")
            return

        live = None
        if self.discovery is not None:
            live = next(
                (
                    peer
                    for peer in self.discovery.snapshot()
                    if peer.kind == KIND_PHONE and peer.device_id == phone.device_id
                ),
                None,
            )
        if live is not None:
            host, port = live.host, live.port
        elif phone.last_host and phone.last_port:
            host, port = phone.last_host, phone.last_port
        else:
            self._finish_gesture_immediately("offline", phone.device_id, phone.name)
            return

        self.gestureStarted.emit(phone.name)
        self._spawn(self._gesture_worker, phone, host, int(port))

    def _finish_gesture_immediately(self, status: str, phone_id: str, phone_name: str) -> None:
        with self._state_lock:
            self._gesture_busy = False
        self.gestureFinished.emit(GestureReport(GestureOutcome(status, False), phone_id, phone_name))

    def _gesture_worker(self, phone: TrustedPeer, host: str, port: int) -> None:
        started = time.monotonic()
        try:
            outcome = gesture_phone(
                host,
                port,
                self.identity.device_id,
                phone.device_id,
                phone.pair_key,
                timeout=LOCK_TIMEOUT,
            )
        except Exception:
            log.exception("gesture worker failed")
            outcome = GestureOutcome("unknown", False)
        if outcome.success:
            try:
                self.trust.set_last_address(phone.device_id, host, port)
            except ConfigError as exc:
                log.error("cannot persist address after gesture: %s", exc)
        log.info(
            "gesture request to %s finished: status=%s verified=%s elapsed=%.0fms",
            phone.device_id,
            outcome.status,
            outcome.verified,
            (time.monotonic() - started) * 1000,
        )
        with self._state_lock:
            self._gesture_busy = False
        self.gestureFinished.emit(GestureReport(outcome, phone.device_id, phone.name))

    # --------------------------------------------------------------- threads
    def _spawn(self, target, *args) -> None:
        def runner() -> None:
            current = threading.current_thread()
            try:
                target(*args)
            finally:
                with self._state_lock:
                    self._threads.discard(current)

        thread = threading.Thread(target=runner, name="phonelock-worker", daemon=True)
        with self._state_lock:
            self._threads.add(thread)
        thread.start()


class PairDialog(QDialog):
    """Modal confirmation dialog for a pairing code."""

    def __init__(self, handle: PairPromptHandle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.handle = handle
        prompt = handle.prompt
        self._seconds = 60
        self.setWindowTitle("配对确认")
        self.setModal(True)
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel(f"与「{prompt.peer.name}」配对")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title_font = title.font()
        title_font.setPointSize(14)
        title_font.setBold(True)
        title.setFont(title_font)
        layout.addWidget(title)

        if prompt.direction == "initiated":
            description = "你从电脑发起了这次配对。请确认手机上显示同样的 6 位码，并在两端都点确认。"
        else:
            description = "这台电脑收到了配对请求。请确认手机上显示同样的 6 位码，并在两端都点确认。"
        desc = QLabel(description)
        desc.setTextFormat(Qt.TextFormat.PlainText)
        desc.setWordWrap(True)
        desc.setStyleSheet("color: palette(mid);")
        layout.addWidget(desc)

        code = QLabel(prompt.sas)
        code.setTextFormat(Qt.TextFormat.PlainText)
        code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        code_font = code.font()
        code_font.setPointSize(36)
        code_font.setBold(True)
        try:
            code_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 8)
        except Exception:  # noqa: BLE001 - cosmetic only
            pass
        code.setFont(code_font)
        layout.addSpacing(4)
        layout.addWidget(code)
        layout.addSpacing(4)

        warning = QLabel("只有在你刚才对另一台设备发起了配对、且两台设备显示相同的码时，才点“确认配对”。不认识对方请取消。")
        warning.setTextFormat(Qt.TextFormat.PlainText)
        warning.setWordWrap(True)
        layout.addWidget(warning)

        self.timer_label = QLabel(f"请在 {self._seconds} 秒内完成确认")
        self.timer_label.setStyleSheet("color: palette(mid);")
        self.timer_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.timer_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = QPushButton("取消")
        confirm_button = QPushButton("确认配对")
        confirm_button.setDefault(True)
        cancel_button.clicked.connect(self.reject)
        confirm_button.clicked.connect(self.accept)
        buttons.addWidget(cancel_button)
        buttons.addWidget(confirm_button)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        self._seconds -= 1
        self.timer_label.setText(f"请在 {max(0, self._seconds)} 秒内完成确认")
        if self._seconds <= 0:
            self.reject()

    def accept(self) -> None:
        self.handle.respond(True)
        self._timer.stop()
        super().accept()

    def reject(self) -> None:
        self.handle.respond(False)
        self._timer.stop()
        super().reject()

    def closeEvent(self, event) -> None:
        self.handle.respond(False)
        self._timer.stop()
        super().closeEvent(event)


class _PortalCallback:
    def __init__(self, owner: PortalHotkey) -> None:
        self.owner = owner

    def on_activated(self, event) -> None:
        if getattr(event, "shortcut_id", None) == SHORTCUT_ID:
            self.owner.activated.emit()

    def on_deactivated(self, event) -> None:
        return

    def on_shortcuts_changed(self, session, shortcuts) -> None:
        for shortcut in shortcuts or []:
            if getattr(shortcut, "id", None) == SHORTCUT_ID:
                self.owner.statusChanged.emit("bound", getattr(shortcut, "trigger_description", "") or "", "")
                break

    def on_error(self, error) -> None:
        log.warning("global shortcut portal error: %s", error)


class PortalHotkey(QObject):
    """Register and receive the KDE Wayland global shortcut in a worker thread."""

    statusChanged = Signal(str, str, str)  # state, trigger, detail
    activated = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._async_stop: asyncio.Event | None = None
        self._stop_requested = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, preferred_trigger: str) -> None:
        if self.running:
            return
        self._stop_requested.clear()
        self.statusChanged.emit("starting", "", "")
        self._thread = threading.Thread(
            target=self._thread_main,
            args=(preferred_trigger,),
            name="phonelock-hotkey",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, join: bool = True) -> None:
        self._stop_requested.set()
        loop, stop_event = self._loop, self._async_stop
        if loop is not None and stop_event is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass
        thread = self._thread
        if join and thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _thread_main(self, preferred_trigger: str) -> None:
        try:
            asyncio.run(self._async_main(preferred_trigger))
        except Exception:
            log.exception("hotkey thread crashed")
            self.statusChanged.emit("error", "", "快捷键线程异常")

    async def _async_main(self, preferred_trigger: str) -> None:
        from dbus_next import Message, Variant
        from global_shortcut_portal import (
            GlobalShortcutsSession,
            Shortcut,
        )
        from global_shortcut_portal.exceptions import (
            PortalCallError,
            PortalResponseError,
        )
        from global_shortcut_portal.portal import REQUEST_IFACE, Portal

        class _PortalWithLongTimeout(Portal):
            """KDE's dialog needs an explicit user click; give it more than 30s."""

            async def _await_response(self, request_path: str) -> dict:
                if not self._bus:
                    raise PortalCallError("Not connected to D-Bus")
                response_code = 0
                results: dict = {}
                event = asyncio.Event()

                def handler(msg: Message) -> None:
                    nonlocal response_code, results
                    if (
                        msg.path == request_path
                        and msg.interface == REQUEST_IFACE
                        and msg.member == "Response"
                    ):
                        response_code = msg.body[0]
                        raw = msg.body[1]
                        results = (
                            {key: value.value if isinstance(value, Variant) else value for key, value in raw.items()}
                            if raw
                            else {}
                        )
                        event.set()

                self._bus.add_message_handler(handler)
                try:
                    await asyncio.wait_for(event.wait(), timeout=PORTAL_CONFIRM_TIMEOUT)
                except TimeoutError:
                    raise PortalCallError("等待 KDE 确认快捷键超时") from None
                finally:
                    if self._bus:
                        self._bus.remove_message_handler(handler)
                if response_code != 0:
                    raise PortalResponseError(response_code)
                return results

        loop = asyncio.get_running_loop()
        self._loop = loop
        stop_event = asyncio.Event()
        self._async_stop = stop_event
        portal = None
        session = None
        try:
            if self._stop_requested.is_set():
                return
            portal = _PortalWithLongTimeout()
            await portal.connect()
            session = GlobalShortcutsSession(portal, app_id=APP_ID, callback=_PortalCallback(self))
            await session.connect()
            bound = await session.bind(
                [Shortcut(id=SHORTCUT_ID, description=HOTKEY_DESCRIPTION, preferred_trigger=preferred_trigger)]
            )
            if self._stop_requested.is_set():
                return
            actual = next((item.trigger_description for item in bound if item.id == SHORTCUT_ID), "")
            self.statusChanged.emit("bound", actual or "", "")
            await stop_event.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - D-Bus/portal failures are not fatal
            log.warning("global shortcut unavailable: %s: %s", type(exc).__name__, exc)
            detail = f"{type(exc).__name__}: {exc}"
            if len(detail) > 180:
                detail = detail[:177] + "..."
            self.statusChanged.emit("error", "", detail)
        finally:
            if session is not None:
                try:
                    await session.close()
                except Exception:  # noqa: BLE001
                    pass
            if portal is not None:
                try:
                    await portal.close()
                except Exception:  # noqa: BLE001
                    pass
            self._async_stop = None
            self._loop = None


class HotkeyDialog(QDialog):
    """Modal recorder for a single global-hotkey chord."""

    def __init__(self, current: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("修改快捷键")
        self.setModal(True)
        self.setMinimumWidth(430)
        self.result_text: str | None = None
        self._recorder = HotkeyRecorder(self)
        self._use_recorder = False
        self._captured: Hotkey | None = None
        current_hotkey = parse_qt_hotkey(current)
        current_display = current_hotkey.display if current_hotkey is not None else current
        self._current_display = current_display

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(10)

        title = QLabel("设置全局快捷键")
        title_font = title.font()
        title_font.setPointSize(13)
        title_font.setBold(True)
        title.setFont(title_font)
        layout.addWidget(title)

        self.hint = QLabel("")
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        self.capture_label = QLabel("请按下新的组合键…")
        self.capture_label.setTextFormat(Qt.TextFormat.PlainText)
        self.capture_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_label.setWordWrap(True)
        self.capture_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        capture_font = self.capture_label.font()
        capture_font.setPointSize(16)
        capture_font.setBold(True)
        self.capture_label.setFont(capture_font)
        layout.addSpacing(4)
        layout.addWidget(self.capture_label)
        layout.addSpacing(4)

        self.edit = QKeySequenceEdit()
        try:
            self.edit.setMaximumSequenceLength(1)
        except AttributeError:
            pass
        self.edit.setMinimumWidth(280)
        layout.addWidget(self.edit)

        self.message = QLabel("")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: palette(mid);")
        layout.addWidget(self.message)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.record_button = QPushButton("重新录制")
        self.cancel_button = QPushButton("取消")
        self.save_button = QPushButton("保存")
        for button in (self.record_button, self.cancel_button, self.save_button):
            button.setAutoDefault(False)
            button.setDefault(False)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.record_button.clicked.connect(self._restart_recording)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button.clicked.connect(self.accept)
        buttons.addWidget(self.record_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

        ok, _reason = self._recorder.start()
        self._use_recorder = ok
        if ok:
            self._recorder.captured.connect(self._on_captured)
            self._recorder.rejected.connect(self._on_rejected)
            self.hint.setText(
                f"当前快捷键：{current_display}。请直接按下新的组合键。"
                "右 Shift 会被单独识别；使用 Shift 时请搭配 F12 这类非字母键，"
                "避免打字时误触锁屏。"
            )
            self.edit.hide()
            self.record_button.show()
            self.save_button.setEnabled(False)
            self.message.setText("正在等待按键：请按住修饰键，再按一个主键。按 Esc 取消。")
            self.setFocus()
        else:
            self._use_fallback(current_display, "无法直接读取系统键盘，改用按键序列输入。")

    def _use_fallback(self, current_display: str, note: str) -> None:
        self._use_recorder = False
        self._captured = None
        self.hint.setText(
            f"当前快捷键：{current_display}。请在输入框里按下新的组合键，"
            "需要包含 Ctrl、Alt 或 Meta（例如 Ctrl+Alt+L）。"
        )
        self.capture_label.hide()
        self.record_button.hide()
        self.edit.setKeySequence(QKeySequence(current_display))
        self.edit.show()
        self.save_button.setEnabled(True)
        self.message.setText(note)
        self.edit.setFocus()

    def _restart_recording(self) -> None:
        if not self._use_recorder:
            return
        self._captured = None
        self.capture_label.setText("请按下新的组合键…")
        self.save_button.setEnabled(False)
        self.message.setText("正在等待按键：请按住修饰键，再按一个主键。按 Esc 取消。")
        ok, reason = self._recorder.start()
        if not ok:
            self._use_fallback(self._current_display, reason)
            return
        self.setFocus()

    def _on_captured(self, hotkey: Hotkey) -> None:
        self._recorder.stop()
        self._captured = hotkey
        self.capture_label.setText(hotkey.display)
        error = validate_hotkey_safety(hotkey)
        if error is not None:
            self.message.setText(error)
            self.save_button.setEnabled(False)
        else:
            self.message.setText("按“保存”应用这个快捷键，或点“重新录制”。")
            self.save_button.setEnabled(True)

    def _on_rejected(self, message: str) -> None:
        self.message.setText(message)

    def _validated(self) -> tuple[str | None, str | None]:
        sequence = self.edit.keySequence()
        if sequence.count() != 1:
            return None, "请按下一个由修饰键加一个主键组成的组合键。"
        text = sequence.toString(QKeySequence.SequenceFormat.PortableText)
        hotkey = parse_qt_hotkey(text)
        if hotkey is None:
            return None, "无法识别这个组合键，请换一个（例如 Ctrl+Alt+L）。"
        error = validate_hotkey_safety(hotkey)
        if error is not None:
            return None, error
        return hotkey.config_text, None

    def accept(self) -> None:
        if self._use_recorder:
            if self._captured is None:
                return
            error = validate_hotkey_safety(self._captured)
            if error is not None:
                self.message.setText(error)
                return
            self.result_text = self._captured.config_text
            super().accept()
            return
        text, error = self._validated()
        if error is not None:
            self.message.setText(error)
            return
        self.result_text = text
        super().accept()

    def reject(self) -> None:
        self._recorder.stop()
        super().reject()

    def done(self, result: int) -> None:
        self._recorder.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._recorder.stop()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if self._use_recorder:
            if event.key() == Qt.Key.Key_Escape:
                self.reject()
            else:
                event.accept()
            return
        super().keyPressEvent(event)


class TrayPopup(QWidget):
    """Compact, frameless panel shown when the tray icon is activated."""

    lock_requested = Signal()
    edit_hotkey_requested = Signal()
    edit_gesture_hotkey_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle(APP_NAME_ZH)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.last_hidden_at = 0.0

        palette = self.palette()
        window_color = palette.color(QPalette.ColorRole.Window).name()
        mid_color = palette.color(QPalette.ColorRole.Mid).name()
        self._muted_color = mid_color
        accent = palette.color(QPalette.ColorRole.Highlight)
        accent_text = palette.color(QPalette.ColorRole.HighlightedText)
        disabled_color = palette.color(QPalette.ColorRole.Mid).name()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        self.card = QFrame(self)
        self.card.setObjectName("trayCard")
        self.card.setStyleSheet(
            f"QFrame#trayCard {{ background-color: {window_color}; "
            f"border: 1px solid {mid_color}; border-radius: 12px; }}"
        )
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 110))
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel(APP_NAME_ZH)
        title_font = title.font()
        title_font.setPointSize(13)
        title_font.setBold(True)
        title.setFont(title_font)
        self.connection_label = QLabel("● 未连接")
        self.close_button = QPushButton("×")
        self.close_button.setFlat(True)
        self.close_button.setFixedSize(22, 22)
        self.close_button.setToolTip("收起")
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setStyleSheet("QPushButton { border: none; padding: 0px; }")
        self.close_button.clicked.connect(self.hide)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.connection_label)
        header.addWidget(self.close_button)
        layout.addLayout(header)

        self.target_label = QLabel("尚未选择手机")
        target_font = self.target_label.font()
        target_font.setPointSize(15)
        target_font.setBold(True)
        self.target_label.setFont(target_font)
        self.target_label.setTextFormat(Qt.TextFormat.PlainText)
        self.target_label.setWordWrap(True)
        layout.addWidget(self.target_label)

        self.detail_label = QLabel("还没有配对手机")
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(f"color: {mid_color};")
        layout.addWidget(self.detail_label)

        self.lock_button = QPushButton("立即锁定手机")
        self.lock_button.setMinimumHeight(40)
        self.lock_button.setAutoDefault(False)
        self.lock_button.setDefault(False)
        self.lock_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lock_button.setStyleSheet(
            f"QPushButton {{ background-color: {accent.name()}; color: {accent_text.name()}; "
            "border: none; border-radius: 6px; padding: 9px 12px; font-weight: 600; }"
            f"QPushButton:hover {{ background-color: {accent.lighter(110).name()}; }}"
            f"QPushButton:disabled {{ background-color: {disabled_color}; color: {mid_color}; }}"
        )
        self.lock_button.clicked.connect(self.lock_requested.emit)
        layout.addWidget(self.lock_button)

        hotkey_row = QHBoxLayout()
        hotkey_row.setSpacing(6)
        self.hotkey_label = QLabel("锁屏：…")
        self.hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.edit_button = QPushButton("修改")
        self.edit_button.setFlat(True)
        self.edit_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_button.clicked.connect(self.edit_hotkey_requested.emit)
        hotkey_row.addWidget(self.hotkey_label, 1)
        hotkey_row.addWidget(self.edit_button)
        layout.addLayout(hotkey_row)

        gesture_row = QHBoxLayout()
        gesture_row.setSpacing(6)
        self.gesture_hotkey_label = QLabel("下滑：…")
        self.gesture_hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.edit_gesture_button = QPushButton("修改")
        self.edit_gesture_button.setFlat(True)
        self.edit_gesture_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_gesture_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_gesture_button.clicked.connect(self.edit_gesture_hotkey_requested.emit)
        gesture_row.addWidget(self.gesture_hotkey_label, 1)
        gesture_row.addWidget(self.edit_gesture_button)
        layout.addLayout(gesture_row)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.settings_button = QPushButton("更多设置…")
        self.settings_button.setFlat(True)
        self.settings_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.settings_requested.emit)
        self.quit_button = QPushButton("退出")
        self.quit_button.setFlat(True)
        self.quit_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.quit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quit_button.clicked.connect(self.quit_requested.emit)
        footer.addWidget(self.settings_button)
        footer.addStretch(1)
        footer.addWidget(self.quit_button)
        layout.addLayout(footer)

        self.setFixedWidth(344)

    def update_state(
        self,
        *,
        target_name: str | None,
        detail: str,
        online: bool,
        hotkey_display: str,
        gesture_hotkey_display: str,
        can_lock: bool,
        busy: bool,
    ) -> None:
        self.hotkey_label.setText(f"锁屏：{hotkey_display}")
        self.gesture_hotkey_label.setText(f"下滑：{gesture_hotkey_display}")
        if target_name:
            self.target_label.setText(target_name)
            self.connection_label.setText("● 在线" if online else "● 离线")
            self.connection_label.setStyleSheet(
                f"color: {'#2e9e5b' if online else self._muted_color};"
            )
            self.detail_label.setText(detail)
            self.lock_button.setEnabled(can_lock)
            self.lock_button.setText("正在锁定…" if busy else "立即锁定手机")
        else:
            self.target_label.setText("尚未选择手机")
            self.connection_label.setText("● 未连接")
            self.connection_label.setStyleSheet(f"color: {self._muted_color};")
            self.detail_label.setText(detail or "还没有配对手机")
            self.lock_button.setEnabled(False)
            self.lock_button.setText("立即锁定手机")

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.WindowDeactivate and self.isVisible():
            QTimer.singleShot(0, self.hide)
        return super().event(event)

    def hideEvent(self, event) -> None:
        self.last_hidden_at = time.monotonic()
        super().hideEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, controller: PhoneLockController, portal: PortalHotkey) -> None:
        super().__init__()
        self.controller = controller
        self.portal = portal
        self._snapshot: UiSnapshot | None = None
        self._signatures: dict[str, object] = {}
        self._pair_dialog: PairDialog | None = None
        self._notified_hidden = False
        self._cleaned = False
        self._last_hotkey_state = "starting"
        self._input_hotkey_active = False
        self._gesture_hotkey_active = False
        self._hotkey_hint_timer = QTimer(self)
        self._hotkey_hint_timer.setSingleShot(True)
        self._hotkey_hint_timer.setInterval(HOTKEY_HINT_DELAY_MS)
        self._hotkey_hint_timer.timeout.connect(self._show_hotkey_hint)
        self.tray: QSystemTrayIcon | None = None
        self.input_hotkey = InputHotkey(self.controller.config.hotkey_preferred, self)
        self.gesture_hotkey = InputHotkey(self.controller.config.swipe_hotkey_preferred, self)
        self._hotkey_display = self.input_hotkey.display
        self._gesture_hotkey_display = self.gesture_hotkey.display

        self.setWindowTitle(f"{APP_NAME_ZH} · 设置")
        self.setWindowIcon(app_icon())
        self.resize(580, 900)
        self.setMinimumSize(520, 720)
        self._build_ui()
        self._build_tray()
        self._build_tray_popup()
        self._connect_signals()

        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._refresh()

    # -------------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        title = QLabel(APP_NAME_ZH)
        font = title.font()
        font.setPointSize(20)
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)
        subtitle = QLabel("同一局域网内，按电脑快捷键即可锁定手机")
        subtitle.setStyleSheet("color: palette(mid);")
        root.addWidget(subtitle)

        target_frame = QFrame()
        target_frame.setFrameShape(QFrame.Shape.StyledPanel)
        target_layout = QVBoxLayout(target_frame)
        target_layout.setContentsMargins(16, 14, 16, 14)
        target_layout.setSpacing(6)
        self.target_name = QLabel("尚未选择手机")
        self.target_name.setTextFormat(Qt.TextFormat.PlainText)
        target_font = self.target_name.font()
        target_font.setPointSize(14)
        target_font.setBold(True)
        self.target_name.setFont(target_font)
        self.target_status = QLabel("先让手机和电脑完成配对。")
        self.target_status.setTextFormat(Qt.TextFormat.PlainText)
        self.target_status.setStyleSheet("color: palette(mid);")
        self.target_status.setWordWrap(True)
        self.lock_button = QPushButton("立即锁定手机")
        self.lock_button.setObjectName("lockButton")
        self.lock_button.setMinimumHeight(48)
        self.lock_button.setStyleSheet("QPushButton#lockButton { font-size: 15px; font-weight: 600; padding: 8px 16px; }")
        self.lock_button.clicked.connect(self.controller.lock_active)
        target_layout.addWidget(self.target_name)
        target_layout.addWidget(self.target_status)
        target_layout.addSpacing(4)
        target_layout.addWidget(self.lock_button)
        root.addWidget(target_frame)

        paired_group = QGroupBox("已配对手机")
        paired_layout = QVBoxLayout(paired_group)
        paired_layout.setSpacing(8)
        self.paired_list = QListWidget()
        self.paired_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.paired_list.setMinimumHeight(80)
        self.paired_list.setMaximumHeight(120)
        self.paired_list.itemSelectionChanged.connect(self._update_buttons)
        paired_layout.addWidget(self.paired_list)
        paired_buttons = QHBoxLayout()
        self.set_active_button = QPushButton("设为当前目标")
        self.unpair_button = QPushButton("解除配对")
        self.set_active_button.clicked.connect(self._set_selected_active)
        self.unpair_button.clicked.connect(self._unpair_selected)
        paired_buttons.addWidget(self.set_active_button)
        paired_buttons.addWidget(self.unpair_button)
        paired_buttons.addStretch(1)
        paired_layout.addLayout(paired_buttons)
        root.addWidget(paired_group)

        nearby_group = QGroupBox("附近的手机")
        nearby_layout = QVBoxLayout(nearby_group)
        nearby_layout.setSpacing(8)
        self.nearby_list = QListWidget()
        self.nearby_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.nearby_list.setMinimumHeight(80)
        self.nearby_list.setMaximumHeight(120)
        self.nearby_list.itemSelectionChanged.connect(self._update_buttons)
        self.nearby_list.itemDoubleClicked.connect(lambda _item: self._pair_selected())
        nearby_layout.addWidget(self.nearby_list)
        nearby_buttons = QHBoxLayout()
        self.pair_button = QPushButton("配对选中的手机")
        self.manual_button = QPushButton("手动输入 IP…")
        self.pair_button.clicked.connect(self._pair_selected)
        self.manual_button.clicked.connect(self._manual_pair)
        nearby_buttons.addWidget(self.pair_button)
        nearby_buttons.addWidget(self.manual_button)
        nearby_buttons.addStretch(1)
        nearby_layout.addLayout(nearby_buttons)
        root.addWidget(nearby_group)

        hotkey_group = QGroupBox("全局快捷键")
        hotkey_layout = QVBoxLayout(hotkey_group)
        hotkey_layout.setSpacing(6)
        self.hotkey_label = QLabel("正在准备全局快捷键…")
        self.hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.hotkey_label.setWordWrap(True)
        self.hotkey_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.edit_hotkey_button = QPushButton("修改快捷键…")
        self.edit_hotkey_button.clicked.connect(self.edit_hotkey)
        self.retry_hotkey_button = QPushButton("重新注册")
        self.retry_hotkey_button.clicked.connect(self._retry_hotkey)
        self.shortcut_settings_button = QPushButton("打开快捷键设置")
        self.shortcut_settings_button.clicked.connect(self._open_shortcut_settings)
        hotkey_layout.addWidget(self.hotkey_label)
        hotkey_buttons = QHBoxLayout()
        hotkey_buttons.setSpacing(8)
        hotkey_buttons.addWidget(self.edit_hotkey_button)
        hotkey_buttons.addWidget(self.retry_hotkey_button)
        hotkey_buttons.addWidget(self.shortcut_settings_button)
        hotkey_buttons.addStretch(1)
        hotkey_layout.addLayout(hotkey_buttons)
        self.gesture_hotkey_label = QLabel("正在准备下滑快捷键…")
        self.gesture_hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.gesture_hotkey_label.setWordWrap(True)
        self.gesture_hotkey_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.edit_gesture_hotkey_button = QPushButton("修改下滑快捷键…")
        self.edit_gesture_hotkey_button.clicked.connect(self.edit_gesture_hotkey)
        hotkey_layout.addWidget(self.gesture_hotkey_label)
        gesture_buttons = QHBoxLayout()
        gesture_buttons.setSpacing(8)
        gesture_buttons.addWidget(self.edit_gesture_hotkey_button)
        gesture_buttons.addStretch(1)
        hotkey_layout.addLayout(gesture_buttons)
        root.addWidget(hotkey_group)

        self.result_label = QLabel("")
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.result_label)

        hint = QLabel("关闭窗口后应用仍在托盘运行，快捷键保持有效；从托盘菜单选择“退出”才会完全结束。")
        hint.setStyleSheet("color: palette(mid);")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addStretch(1)

    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip(APP_NAME_ZH)
        menu = QMenu(self)
        lock_action = QAction("锁定当前手机", self)
        gesture_action = QAction("下滑短视频", self)
        target_menu = QMenu("切换目标手机", self)
        target_menu.aboutToShow.connect(self._populate_target_menu)
        edit_hotkey_action = QAction("修改快捷键…", self)
        edit_gesture_action = QAction("修改下滑快捷键…", self)
        show_action = QAction("打开设置…", self)
        quit_action = QAction("退出", self)
        lock_action.triggered.connect(self.controller.lock_active)
        gesture_action.triggered.connect(self.controller.gesture_active)
        edit_hotkey_action.triggered.connect(self.edit_hotkey)
        edit_gesture_action.triggered.connect(self.edit_gesture_hotkey)
        show_action.triggered.connect(self.show_window)
        quit_action.triggered.connect(self._quit)
        menu.addAction(lock_action)
        menu.addAction(gesture_action)
        menu.addMenu(target_menu)
        menu.addSeparator()
        menu.addAction(edit_hotkey_action)
        menu.addAction(edit_gesture_action)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.target_menu = target_menu
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self.tray = tray
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)

    def _build_tray_popup(self) -> None:
        self.tray_popup = TrayPopup()
        self.tray_popup.lock_requested.connect(self._tray_popup_lock)
        self.tray_popup.edit_hotkey_requested.connect(self._tray_popup_edit_hotkey)
        self.tray_popup.edit_gesture_hotkey_requested.connect(
            self._tray_popup_edit_gesture_hotkey
        )
        self.tray_popup.settings_requested.connect(self._tray_popup_open_settings)
        self.tray_popup.quit_requested.connect(self._tray_popup_quit)

    def _tray_popup_lock(self) -> None:
        self.tray_popup.hide()
        self.controller.lock_active()

    def _tray_popup_edit_hotkey(self) -> None:
        self.tray_popup.hide()
        self.edit_hotkey()

    def _tray_popup_edit_gesture_hotkey(self) -> None:
        self.tray_popup.hide()
        self.edit_gesture_hotkey()

    def _tray_popup_open_settings(self) -> None:
        self.tray_popup.hide()
        self.show_window()

    def _tray_popup_quit(self) -> None:
        self.tray_popup.hide()
        self._quit()

    def _populate_target_menu(self) -> None:
        self.target_menu.clear()
        peers = self.controller.trust.peers()
        if not peers:
            empty = self.target_menu.addAction("没有已配对手机")
            empty.setEnabled(False)
            return
        for peer in peers:
            action = self.target_menu.addAction(peer.name)
            action.setCheckable(True)
            action.setChecked(peer.device_id == self.controller.config.active_phone_id)
            action.triggered.connect(
                lambda _checked=False, device_id=peer.device_id: self._select_target_from_tray(device_id)
            )

    def _select_target_from_tray(self, device_id: str) -> None:
        if self.controller.set_active(device_id):
            peer = self.controller.trust.get(device_id)
            self.result_label.setText(f"当前目标手机：{peer.name if peer else device_id}。")
            self._refresh()

    def _connect_signals(self) -> None:
        self.controller.promptRequested.connect(self._on_prompt_requested)
        self.controller.promptClosed.connect(self._on_prompt_closed)
        self.controller.pairSucceeded.connect(self._on_pair_succeeded)
        self.controller.pairFailed.connect(self._on_pair_failed)
        self.controller.lockStarted.connect(self._on_lock_started)
        self.controller.lockFinished.connect(self._on_lock_finished)
        self.controller.gestureStarted.connect(self._on_gesture_started)
        self.controller.gestureFinished.connect(self._on_gesture_finished)
        self.controller.warning.connect(self._on_warning)
        self.controller.stateChanged.connect(self._refresh)
        self.portal.statusChanged.connect(self._on_hotkey_status)
        self.portal.activated.connect(self.controller.lock_active)
        self.input_hotkey.activated.connect(self.controller.lock_active)
        self.gesture_hotkey.activated.connect(self.controller.gesture_active)

    # -------------------------------------------------------------- utilities
    def show_window(self) -> None:
        self.tray_popup.hide()
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_tray_panel()

    def show_tray_panel(self) -> None:
        if self.tray is None:
            self.show_window()
            return
        if self.tray_popup.isVisible():
            self.tray_popup.hide()
            return
        if time.monotonic() - self.tray_popup.last_hidden_at < 0.25:
            return
        self._refresh()
        self._position_tray_popup()
        self.tray_popup.show()
        self.tray_popup.raise_()
        self.tray_popup.activateWindow()
        self.tray_popup.setFocus()

    def _position_tray_popup(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        self.tray_popup.adjustSize()
        available = screen.availableGeometry()
        margin = 10
        x = available.x() + available.width() - self.tray_popup.width() - margin
        y = available.y() + available.height() - self.tray_popup.height() - margin
        self.tray_popup.move(x, y)

    def _notify(self, title: str, message: str, *, warning: bool = False) -> None:
        if self.tray is not None:
            icon = QSystemTrayIcon.MessageIcon.Warning if warning else QSystemTrayIcon.MessageIcon.Information
            self.tray.showMessage(title, message, icon, 4500 if warning else 3000)

    def _selected_id(self, widget: QListWidget) -> str | None:
        item = widget.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def _selected_nearby_peer(self) -> Peer | None:
        selected = self._selected_id(self.nearby_list)
        if self._snapshot is None or selected is None:
            return None
        return next((peer for peer in self._snapshot.nearby if peer.device_id == selected), None)

    # --------------------------------------------------------------- refresh
    def _refresh(self) -> None:
        snapshot = self.controller.snapshot()
        self._snapshot = snapshot
        paired_sig = tuple(
            (view.peer.device_id, view.peer.name, view.online, view.host, view.port, view.active)
            for view in snapshot.paired
        )
        if self._signatures.get("paired") != paired_sig:
            self._signatures["paired"] = paired_sig
            selected = self._selected_id(self.paired_list)
            self.paired_list.blockSignals(True)
            self.paired_list.clear()
            for view in snapshot.paired:
                state = f"在线 · {view.host}:{view.port}" if view.online and view.host and view.port else "离线"
                prefix = "★ " if view.active else ""
                item = QListWidgetItem(f"{prefix}{view.peer.name} · {state}")
                item.setData(Qt.ItemDataRole.UserRole, view.peer.device_id)
                if view.active:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.paired_list.addItem(item)
            if not snapshot.paired:
                placeholder = QListWidgetItem("还没有配对手机")
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                self.paired_list.addItem(placeholder)
            elif selected:
                self._reselect(self.paired_list, selected)
            self.paired_list.blockSignals(False)

        nearby_sig = tuple((peer.device_id, peer.name, peer.host, peer.port) for peer in snapshot.nearby)
        if self._signatures.get("nearby") != nearby_sig:
            self._signatures["nearby"] = nearby_sig
            selected = self._selected_id(self.nearby_list)
            self.nearby_list.blockSignals(True)
            self.nearby_list.clear()
            for peer in snapshot.nearby:
                item = QListWidgetItem(f"{peer.name} · {peer.host}")
                item.setData(Qt.ItemDataRole.UserRole, peer.device_id)
                self.nearby_list.addItem(item)
            if not snapshot.nearby:
                placeholder = QListWidgetItem("未发现手机（请确认手机 App 已打开并开启“允许局域网控制”）")
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                self.nearby_list.addItem(placeholder)
            elif selected:
                self._reselect(self.nearby_list, selected)
            self.nearby_list.blockSignals(False)

        target_sig = (
            snapshot.active.peer.device_id if snapshot.active else None,
            snapshot.active.peer.name if snapshot.active else None,
            snapshot.active.online if snapshot.active else None,
        )
        if self._signatures.get("target") != target_sig:
            self._signatures["target"] = target_sig
            if snapshot.active is None:
                self.target_name.setText("尚未选择手机")
                self.target_status.setText("先让手机和电脑完成配对。")
            else:
                view = snapshot.active
                self.target_name.setText(view.peer.name)
                if view.online and view.host and view.port:
                    self.target_status.setText(f"在线 · {view.host}:{view.port} · 按快捷键或按钮即可锁屏")
                else:
                    self.target_status.setText("当前离线；打开手机 App 并保持同一 Wi-Fi 后会自动恢复。")
        self._update_tray_popup(snapshot)
        if self.tray is not None:
            active_name = snapshot.active.peer.name if snapshot.active is not None else "未选择手机"
            self.tray.setToolTip(
                f"{APP_NAME_ZH} · {active_name} · 锁屏 {self._hotkey_display}"
                f" / 下滑 {self._gesture_hotkey_display}"
            )
        self._update_buttons()

    def _update_tray_popup(self, snapshot: UiSnapshot) -> None:
        if snapshot.active is None:
            self.tray_popup.update_state(
                target_name=None,
                detail="还没有配对手机",
                online=False,
                hotkey_display=self._hotkey_display,
                gesture_hotkey_display=self._gesture_hotkey_display,
                can_lock=False,
                busy=self.controller.lock_busy,
            )
            return
        view = snapshot.active
        online = bool(view.online)
        if online and view.host and view.port:
            detail = f"{view.host}:{view.port}"
        elif online:
            detail = "在线"
        else:
            detail = "离线；打开手机 App 后自动恢复"
        self.tray_popup.update_state(
            target_name=view.peer.name,
            detail=detail,
            online=online,
            hotkey_display=self._hotkey_display,
            gesture_hotkey_display=self._gesture_hotkey_display,
            can_lock=not self.controller.lock_busy,
            busy=self.controller.lock_busy,
        )

    @staticmethod
    def _reselect(widget: QListWidget, device_id: str) -> None:
        for index in range(widget.count()):
            item = widget.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == device_id:
                widget.setCurrentItem(item)
                return

    def _update_buttons(self) -> None:
        if not hasattr(self, "lock_button"):
            return
        snapshot = self._snapshot
        self.lock_button.setEnabled(snapshot is not None and snapshot.active is not None and not self.controller.lock_busy)
        paired_selected = self._selected_id(self.paired_list) is not None
        self.set_active_button.setEnabled(paired_selected and not self.controller.pair_busy)
        self.unpair_button.setEnabled(paired_selected)
        nearby_selected = self._selected_nearby_peer() is not None
        self.pair_button.setEnabled(nearby_selected and not self.controller.pair_busy)
        self.manual_button.setEnabled(not self.controller.pair_busy)

    # --------------------------------------------------------------- actions
    def _set_selected_active(self) -> None:
        device_id = self._selected_id(self.paired_list)
        if device_id is None:
            return
        if self.controller.set_active(device_id):
            self.result_label.setText("已切换当前目标手机。")
            self._refresh()

    def _unpair_selected(self) -> None:
        device_id = self._selected_id(self.paired_list)
        if device_id is None:
            return
        peer = self.controller.trust.get(device_id)
        if peer is None:
            return
        answer = QMessageBox.question(
            self,
            "解除配对",
            f"解除与「{peer.name}」的配对？\n删除后需要重新配对才能用它锁屏。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.controller.unpair(device_id)
        self.result_label.setText(f"已解除与「{peer.name}」的配对。")
        self._refresh()

    def _pair_selected(self) -> None:
        peer = self._selected_nearby_peer()
        if peer is None:
            return
        self.result_label.setText(f"正在与「{peer.name}」建立配对…")
        self.controller.start_pairing(peer.host, peer.port)
        self._update_buttons()

    def _manual_pair(self) -> None:
        text, accepted = QInputDialog.getText(
            self,
            "手动输入地址",
            "输入手机 App 上显示的 IPv4 地址（可带端口，默认 53320）：",
        )
        if not accepted:
            return
        parsed = parse_manual_address(text)
        if parsed is None:
            QMessageBox.warning(self, "地址无效", "请输入形如 192.168.1.23 或 192.168.1.23:53320 的地址。")
            return
        host, port = parsed
        self.result_label.setText(f"正在连接 {host}:{port}…")
        self.controller.start_pairing(host, port)
        self._update_buttons()

    def _on_prompt_requested(self, handle: PairPromptHandle) -> None:
        if handle.answered:
            return
        self.show_window()
        dialog = PairDialog(handle, self)
        self._pair_dialog = dialog
        dialog.exec()
        if self._pair_dialog is dialog:
            self._pair_dialog = None
        self._refresh()

    def _on_prompt_closed(self, handle: PairPromptHandle) -> None:
        dialog = self._pair_dialog
        if dialog is not None and dialog.handle is handle:
            dialog.reject()

    def _on_pair_succeeded(self, success: PairSuccess) -> None:
        message = f"已与「{success.peer.name}」配对，当前目标手机已切换为它。"
        self.result_label.setText(message)
        self._notify("配对成功", message)
        self._refresh()

    def _on_pair_failed(self, reason: str) -> None:
        message = pair_message(reason)
        self.result_label.setText(message)
        if reason not in {"declined", "peer_declined"}:
            self._notify("配对未完成", message, warning=True)
        self._refresh()

    def _on_lock_started(self, name: str) -> None:
        self.result_label.setText(f"正在锁定「{name}」…")
        self._update_buttons()

    def _on_lock_finished(self, report: LockReport) -> None:
        success, message = lock_message(report.outcome)
        name = report.phone_name or "手机"
        if success:
            self.result_label.setText(f"{message}（{name}）")
            if self.controller.config.notify_on_success:
                self._notify("手机已锁定", message)
        else:
            self.result_label.setText(f"{name}：{message}")
            self._notify("锁屏未完成", message, warning=True)
        self._refresh()

    def _on_gesture_started(self, name: str) -> None:
        self.result_label.setText(f"正在让「{name}」下滑到下一个短视频…")
        self._update_buttons()

    def _on_gesture_finished(self, report: GestureReport) -> None:
        success, message = gesture_message(report.outcome)
        name = report.phone_name or "手机"
        if success:
            self.result_label.setText(f"{message}（{name}）")
            if self.controller.config.notify_on_success:
                self._notify("短视频已切换", message)
        else:
            self.result_label.setText(f"{name}：{message}")
            self._notify("下滑未完成", message, warning=True)
        self._refresh()

    def _on_warning(self, message: str) -> None:
        self.result_label.setText(message)

    # ---------------------------------------------------------------- hotkey
    def start_hotkeys(self) -> None:
        """Prefer direct evdev detection; fall back to KDE's portal."""
        lock_ok = self._try_start_input_hotkey()
        self._try_start_gesture_hotkey()
        if lock_ok:
            return
        self.edit_hotkey_button.setVisible(True)
        self.retry_hotkey_button.setVisible(True)
        self.shortcut_settings_button.setVisible(True)
        self.portal.start(self.controller.config.hotkey_preferred)

    def _try_start_input_hotkey(self) -> bool:
        if not self.controller.config.input_hotkey_enabled:
            return False
        ok, message = self.input_hotkey.start()
        if not ok:
            log.info("evdev hotkey unavailable: %s", message)
            return False
        self.portal.stop(join=False)
        self._input_hotkey_active = True
        self._last_hotkey_state = "input"
        self._hotkey_display = self.input_hotkey.display
        self._hotkey_hint_timer.stop()
        log.info("global hotkey uses evdev listener (%s)", self.input_hotkey.display)
        self.hotkey_label.setText(
            f"锁屏快捷键：{self.input_hotkey.display}（系统键盘监听，无需 KDE 配置）。"
        )
        self.edit_hotkey_button.setVisible(True)
        self.retry_hotkey_button.setVisible(False)
        self.shortcut_settings_button.setVisible(False)
        return True

    def _try_start_gesture_hotkey(self) -> bool:
        if not self.controller.config.input_hotkey_enabled:
            self._gesture_hotkey_active = False
            self.gesture_hotkey_label.setText("下滑快捷键：不可用（未启用系统键盘监听）。")
            return False
        ok, message = self.gesture_hotkey.start()
        if not ok:
            self._gesture_hotkey_active = False
            log.info("evdev swipe hotkey unavailable: %s", message)
            self.gesture_hotkey_label.setText(f"下滑快捷键：不可用（{message}）。")
            return False
        self._gesture_hotkey_active = True
        self._gesture_hotkey_display = self.gesture_hotkey.display
        log.info("swipe hotkey uses evdev listener (%s)", self.gesture_hotkey.display)
        self.gesture_hotkey_label.setText(
            f"下滑快捷键：{self.gesture_hotkey.display}（系统键盘监听，手指上滑切到下一个短视频）。"
        )
        return True

    def _on_hotkey_status(self, state: str, trigger: str, detail: str) -> None:
        if self._input_hotkey_active:
            if state != "bound":
                return
            self.input_hotkey.stop()
            self._input_hotkey_active = False
            self.edit_hotkey_button.setVisible(True)
            self.retry_hotkey_button.setVisible(True)
            self.shortcut_settings_button.setVisible(True)
        self._last_hotkey_state = state
        self._hotkey_hint_timer.stop()
        if state == "starting":
            self.hotkey_label.setText(
                "正在向 KDE 请求锁屏快捷键…如果桌面弹出确认窗口，请点确认/允许。"
            )
            self.retry_hotkey_button.setEnabled(False)
            self._hotkey_hint_timer.start()
        elif state == "bound":
            shown = trigger or "系统未分配键位"
            self._hotkey_display = shown
            self.hotkey_label.setText(f"锁屏快捷键：{shown}。可在 KDE“系统设置 → 键盘 → 快捷键”里修改。")
            self.retry_hotkey_button.setEnabled(True)
        else:
            fallback = _fallback_command()
            text = (
                "KDE 全局快捷键注册失败，系统没有接受快捷键绑定。"
                "可手动设置：系统设置 → 键盘 → 快捷键 → 添加 → 命令或脚本，"
                f"命令填 {fallback} lock，再绑定 {self._hotkey_display}。"
            )
            if detail:
                text += f"\n（{detail}）"
            text += "\n如果你已经通过“打开快捷键设置”手动绑定了命令快捷键，这里可以忽略。"
            self.hotkey_label.setText(text)
            self.retry_hotkey_button.setEnabled(True)
        self._update_buttons()

    def _show_hotkey_hint(self) -> None:
        if self._last_hotkey_state != "starting":
            return
        fallback = _fallback_command()
        self.hotkey_label.setText(
            "暂时没有收到 KDE 的确认结果。如果桌面没有弹出确认窗口，可以直接手动绑定："
            "点击“打开快捷键设置”→“添加”→“命令或脚本”，命令填 "
            f"{fallback} lock，再绑定 {self._hotkey_display}。绑定好后即使这里仍显示等待/失败，快捷键也已经可用。"
        )

    def _open_shortcut_settings(self) -> None:
        fallback = _fallback_command()
        if open_shortcut_settings():
            self.result_label.setText(
                f"已打开 KDE 快捷键设置。请添加“命令或脚本”：{fallback} lock，并绑定 {self._hotkey_display}。"
            )
        else:
            self.result_label.setText(
                "没能自动打开系统设置，请手动打开“系统设置 → 键盘 → 快捷键”，"
                f"添加命令或脚本：{fallback} lock。"
            )

    def _retry_hotkey(self) -> None:
        lock_ok = self._try_start_input_hotkey()
        self._try_start_gesture_hotkey()
        if lock_ok:
            return
        self.portal.start(self.controller.config.hotkey_preferred)

    def _replace_input_hotkey(self, text: str) -> None:
        old = self.input_hotkey
        old.stop()
        old.deleteLater()
        self.input_hotkey = InputHotkey(text, self)
        self.input_hotkey.activated.connect(self.controller.lock_active)

    def _replace_gesture_hotkey(self, text: str) -> None:
        old = self.gesture_hotkey
        old.stop()
        old.deleteLater()
        self.gesture_hotkey = InputHotkey(text, self)
        self.gesture_hotkey.activated.connect(self.controller.gesture_active)

    def edit_hotkey(self) -> None:
        """Open the recorder while the current global listener is paused."""
        self.show_window()
        old_text = self.controller.config.hotkey_preferred
        self.input_hotkey.stop()
        self._input_hotkey_active = False
        self.gesture_hotkey.stop()
        self._gesture_hotkey_active = False
        self.portal.stop(join=True)
        self._hotkey_hint_timer.stop()
        self.hotkey_label.setText(f"正在修改锁屏快捷键（当前 {self._hotkey_display}）…")

        dialog = HotkeyDialog(old_text, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
            new_text = dialog.result_text
            if new_text != old_text:
                if new_text == self.controller.config.swipe_hotkey_preferred:
                    self.result_label.setText("锁屏快捷键不能和下滑快捷键相同。")
                else:
                    old_config = self.controller.config.hotkey_preferred
                    self.controller.config.hotkey_preferred = new_text
                    try:
                        save_config(self.controller.config)
                    except ConfigError as exc:
                        self.controller.config.hotkey_preferred = old_config
                        self.result_label.setText(f"保存快捷键失败：{exc}")
                        self.start_hotkeys()
                        return
                    self._replace_input_hotkey(new_text)
                    new_hotkey = parse_qt_hotkey(new_text)
                    display = new_hotkey.display if new_hotkey is not None else new_text
                    self._hotkey_display = display
                    self.result_label.setText(f"锁屏快捷键已更新为 {display}。")
        self.start_hotkeys()

    def edit_gesture_hotkey(self) -> None:
        """Open the recorder for the optional swipe hotkey with both listeners paused."""
        self.show_window()
        old_text = self.controller.config.swipe_hotkey_preferred
        self.input_hotkey.stop()
        self._input_hotkey_active = False
        self.gesture_hotkey.stop()
        self._gesture_hotkey_active = False
        self.portal.stop(join=True)
        self._hotkey_hint_timer.stop()
        self.gesture_hotkey_label.setText(
            f"正在修改下滑快捷键（当前 {self._gesture_hotkey_display}）…"
        )

        dialog = HotkeyDialog(old_text, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
            new_text = dialog.result_text
            if new_text != old_text:
                if new_text == self.controller.config.hotkey_preferred:
                    self.result_label.setText("下滑快捷键不能和锁屏快捷键相同。")
                else:
                    old_config = self.controller.config.swipe_hotkey_preferred
                    self.controller.config.swipe_hotkey_preferred = new_text
                    try:
                        save_config(self.controller.config)
                    except ConfigError as exc:
                        self.controller.config.swipe_hotkey_preferred = old_config
                        self.result_label.setText(f"保存下滑快捷键失败：{exc}")
                        self.start_hotkeys()
                        return
                    self._replace_gesture_hotkey(new_text)
                    new_hotkey = parse_qt_hotkey(new_text)
                    display = new_hotkey.display if new_hotkey is not None else new_text
                    self._gesture_hotkey_display = display
                    self.result_label.setText(f"下滑快捷键已更新为 {display}。")
        self.start_hotkeys()

    # ---------------------------------------------------------------- system
    def closeEvent(self, event) -> None:
        if self.tray is not None and not self._cleaned:
            event.ignore()
            self.hide()
            if not self._notified_hidden:
                self._notified_hidden = True
                self._notify("快捷锁屏仍在运行", "窗口已隐藏到托盘；全局快捷键继续有效。")
            return
        super().closeEvent(event)

    def _quit(self) -> None:
        self.tray_popup.hide()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        self._timer.stop()
        dialog, self._pair_dialog = self._pair_dialog, None
        if dialog is not None:
            try:
                dialog.reject()
            except Exception:  # noqa: BLE001
                pass
        self.input_hotkey.stop()
        self.gesture_hotkey.stop()
        self.portal.stop(join=True)
        self.controller.stop()
        if self.tray is not None:
            self.tray.hide()
        self.tray_popup.hide()


def _install_single_instance(window: MainWindow) -> tuple[QLocalServer | None, bool]:
    """Return (server, already_running)."""
    target = runtime_dir()
    try:
        ensure_private_dir(target)
    except OSError:
        log.warning("cannot create runtime directory for single-instance socket", exc_info=True)
        return None, False
    socket_path = str(target / "app.sock")
    probe = QLocalSocket()
    probe.connectToServer(socket_path)
    if probe.waitForConnected(200):
        probe.write(b"show\n")
        probe.flush()
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        return None, True
    QLocalServer.removeServer(socket_path)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(socket_path):
        log.warning("single-instance socket unavailable: %s", server.errorString())
        return None, False

    def on_new_connection() -> None:
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if connection is None:
                continue
            connection.readAll()
            window.show_window()
            connection.disconnectFromServer()

    server.newConnection.connect(on_new_connection)
    return server, False


def run_gui(*, show_window: bool = False, debug: bool = False) -> int:
    setup_logging(debug)
    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME_ZH)
    app.setOrganizationDomain("io.github.phonelock")
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(app_icon())

    config = None
    try:
        config = load_config()
        trust = TrustStore()
    except ConfigError as exc:
        QMessageBox.critical(
            None,
            APP_NAME_ZH,
            f"无法读取配置或配对记录：\n{exc}\n\n请修复或移走 ~/.config/phonelock/ 下的文件后重试。",
        )
        return 1

    controller = PhoneLockController(config, trust)
    portal = PortalHotkey()
    window = MainWindow(controller, portal)

    local_server, already_running = _install_single_instance(window)
    if already_running:
        return 0
    # Keep both objects alive for the lifetime of the event loop.
    window._local_server = local_server  # type: ignore[attr-defined]

    controller.start_services()
    app.aboutToQuit.connect(window.cleanup)
    window.start_hotkeys()
    # A tray application normally starts silently. The first run (or a state
    # with no paired phone yet) opens the settings window so pairing is easy to
    # find; explicit `--show` always opens it.
    should_show = show_window or window.tray is None or not trust.peers()
    if should_show:
        window.show_window()
    else:
        def announce_tray() -> None:
            if not window.isVisible():
                window._notify(
                    "快捷锁屏正在托盘运行",
                    f"按 {window._hotkey_display} 锁屏；按 {window._gesture_hotkey_display} 下滑短视频；"
                    "左键托盘图标打开面板，右键打开菜单。",
                )

        QTimer.singleShot(800, announce_tray)
    return app.exec()


__all__ = [
    "HotkeyDialog",
    "MainWindow",
    "PairDialog",
    "PhoneLockController",
    "PortalHotkey",
    "parse_manual_address",
    "run_gui",
]
