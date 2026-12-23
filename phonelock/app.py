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
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QInputDialog,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .autostart import AutostartStatus, detect_autostart, set_autostart
from .config import (
    MAX_CUSTOM_ACTIONS,
    AppConfig,
    CustomAction,
    clean_custom_name,
    clean_custom_script,
    load_config,
    new_action_id,
    save_config,
)
from .constants import (
    APP_ID,
    APP_NAME,
    APP_NAME_ZH,
    COMMAND_TIMEOUT,
    CONTROL_PORT,
    KIND_PC,
    KIND_PHONE,
    LOCK_TIMEOUT,
    PAIR_TIMEOUT,
)
from .command import CommandOutcome, command_phone
from .discovery import DiscoveryService, Peer
from .errors import AutostartError, ConfigError, DiscoveryError
from .gesture import GestureOutcome, boss_toggle_phone, gesture_phone
from .input_hotkey import (
    Hotkey,
    HotkeyRecorder,
    InputHotkey,
    parse_qt_hotkey,
    validate_hotkey_safety,
)
from .lock import LockOutcome, lock_phone
from .logging_setup import setup_logging
from .messages import boss_message, command_message, gesture_message, lock_message, pair_message
from .pairing import (
    DeviceIdentity,
    PairPrompt,
    PairSuccess,
    pair_initiate,
)
from .paths import config_dir, instance_name, runtime_dir
from .platform_support import is_windows
from .server import PairingServer
from .storage import ensure_private_dir
from .trust import TrustedPeer, TrustStore
from .windows_hotkey import WindowsHotkeyManager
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
    if is_windows():
        return str(Path(sys.executable).with_name("phonelock-cli.exe"))
    candidate = Path.home() / ".local" / "bin" / "phonelock"
    return str(candidate)


def open_shortcut_settings() -> bool:
    """Open KDE's shortcut settings without blocking the UI."""
    if is_windows():
        return False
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


def popup_position(available, tray_geometry, width: int, height: int, margin: int = 10) -> tuple[int, int]:
    """Place the tray popup inside the available area of its screen.

    ``available`` and ``tray_geometry`` are QRect-like values with
    left/top/right/bottom/center/isValid members. Pure helper so multi-monitor
    and taskbar placement can be covered by unit tests.
    """

    max_x = max(available.left(), available.right() - width + 1)
    max_y = max(available.top(), available.bottom() - height + 1)
    x = max(available.left(), available.right() - width + 1 - margin)
    y = max(available.top(), available.bottom() - height + 1 - margin)
    if tray_geometry is not None and tray_geometry.isValid():
        x = tray_geometry.center().x() - width // 2
        above = tray_geometry.center().y() >= available.center().y()
        if above:
            y = tray_geometry.top() - height - margin
        else:
            y = tray_geometry.bottom() + 1 + margin
    x = min(max(int(x), available.left()), max_x)
    y = min(max(int(y), available.top()), max_y)
    return x, y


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


@dataclass(frozen=True)
class CommandReport:
    action_id: str
    action_name: str
    outcome: CommandOutcome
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
    bossStarted = Signal(str)
    bossFinished = Signal(object)
    customCommandStarted = Signal(str, str, str)
    customCommandFinished = Signal(object)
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
        self._boss_busy = False
        self._custom_busy: set[str] = set()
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

    @property
    def boss_busy(self) -> bool:
        with self._state_lock:
            return self._boss_busy

    def custom_command_busy(self, action_id: str) -> bool:
        with self._state_lock:
            return action_id in self._custom_busy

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

    # ------------------------------------------------------------------ boss
    def boss_toggle_active(self) -> None:
        with self._state_lock:
            if self._boss_busy:
                return
            self._boss_busy = True
        phone = self.trust.get(self.config.active_phone_id) if self.config.active_phone_id else None
        if phone is None:
            self._finish_boss_immediately("no_phone", "", "")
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
            self._finish_boss_immediately("offline", phone.device_id, phone.name)
            return

        self.bossStarted.emit(phone.name)
        self._spawn(self._boss_worker, phone, host, int(port))

    def _finish_boss_immediately(self, status: str, phone_id: str, phone_name: str) -> None:
        with self._state_lock:
            self._boss_busy = False
        self.bossFinished.emit(GestureReport(GestureOutcome(status, False), phone_id, phone_name))

    def _boss_worker(self, phone: TrustedPeer, host: str, port: int) -> None:
        started = time.monotonic()
        try:
            outcome = boss_toggle_phone(
                host,
                port,
                self.identity.device_id,
                phone.device_id,
                phone.pair_key,
                timeout=LOCK_TIMEOUT,
            )
        except Exception:
            log.exception("boss worker failed")
            outcome = GestureOutcome("unknown", False)
        if outcome.success:
            try:
                self.trust.set_last_address(phone.device_id, host, port)
            except ConfigError as exc:
                log.error("cannot persist address after boss key: %s", exc)
        log.info(
            "boss request to %s finished: status=%s verified=%s elapsed=%.0fms",
            phone.device_id,
            outcome.status,
            outcome.verified,
            (time.monotonic() - started) * 1000,
        )
        with self._state_lock:
            self._boss_busy = False
        self.bossFinished.emit(GestureReport(outcome, phone.device_id, phone.name))

    # --------------------------------------------------------- custom commands
    def custom_command_active(self, action_id: str) -> None:
        action = next(
            (item for item in self.config.custom_actions if item.action_id == action_id),
            None,
        )
        if action is None:
            return
        with self._state_lock:
            if action_id in self._custom_busy:
                self.customCommandFinished.emit(
                    CommandReport(
                        action_id,
                        action.name,
                        CommandOutcome("already_running", -1, False),
                        "",
                        "",
                    )
                )
                return
            self._custom_busy.add(action_id)

        phone = self.trust.get(self.config.active_phone_id) if self.config.active_phone_id else None
        if phone is None:
            self._finish_custom_immediately(action_id, action.name, "no_phone", "", "")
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
            self._finish_custom_immediately(
                action_id, action.name, "offline", phone.device_id, phone.name
            )
            return

        self.customCommandStarted.emit(action_id, action.name, phone.name)
        self._spawn(self._custom_command_worker, action_id, action.name, action.script, phone, host, int(port))

    def _finish_custom_immediately(
        self,
        action_id: str,
        action_name: str,
        status: str,
        phone_id: str,
        phone_name: str,
    ) -> None:
        with self._state_lock:
            self._custom_busy.discard(action_id)
        self.customCommandFinished.emit(
            CommandReport(
                action_id,
                action_name,
                CommandOutcome(status, -1, False),
                phone_id,
                phone_name,
            )
        )

    def _custom_command_worker(
        self,
        action_id: str,
        action_name: str,
        script: str,
        phone: TrustedPeer,
        host: str,
        port: int,
    ) -> None:
        started = time.monotonic()
        try:
            outcome = command_phone(
                host,
                port,
                self.identity.device_id,
                phone.device_id,
                phone.pair_key,
                script,
                timeout=COMMAND_TIMEOUT,
            )
        except Exception:
            log.exception("custom command worker failed")
            outcome = CommandOutcome("unknown", -1, False)
        if outcome.success:
            try:
                self.trust.set_last_address(phone.device_id, host, port)
            except ConfigError as exc:
                log.error("cannot persist address after custom command: %s", exc)
        # Never log the script: it may contain credentials or private commands.
        log.info(
            "custom command %s to %s finished: status=%s exit_code=%s verified=%s elapsed=%.0fms",
            action_id,
            phone.device_id,
            outcome.status,
            outcome.exit_code,
            outcome.verified,
            (time.monotonic() - started) * 1000,
        )
        with self._state_lock:
            self._custom_busy.discard(action_id)
        self.customCommandFinished.emit(
            CommandReport(action_id, action_name, outcome, phone.device_id, phone.name)
        )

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

        if is_windows():
            # Windows uses the Qt key-sequence editor as the primary recorder;
            # RegisterHotKey cannot distinguish left and right Shift anyway.
            self._use_fallback(
                current_display,
                "请点一下输入框后按下新的组合键。Ctrl/Alt/Shift 的左右键在 Windows 上不做区分。",
            )
            return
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
        if is_windows():
            self.hint.setText(
                f"当前快捷键：{current_display}。请在输入框里按下新的组合键，"
                "需要包含 Ctrl、Alt、Shift 或 Win 之一（例如 Ctrl+Alt+L）。"
            )
        else:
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


def _card(title: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(10, 8, 10, 8)
    layout.setSpacing(5)
    label = QLabel(title)
    label.setObjectName("cardTitle")
    layout.addWidget(label)
    return card, layout


def autostart_status_text(status: AutostartStatus) -> str:
    if status.state == "enabled":
        return "已开启：登录后会自动在托盘中运行。"
    if status.state == "disabled":
        return status.detail or "未开启：登录后需要手动启动，快捷键才能使用。"
    if status.state == "stale":
        return status.detail or "自启动项指向其他位置，勾选后会改用当前程序。"
    if status.state == "unavailable":
        return status.detail or "当前系统不支持设置登录自启动。"
    return status.detail or "无法检测登录自启动状态。"


class CustomCommandDialog(QDialog):
    """Collect the three user-facing fields for one custom command."""

    def __init__(
        self,
        action: CustomAction | None,
        *,
        pause_hotkeys,
        resume_hotkeys,
        validate_hotkey,
        validate_name,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pause_hotkeys = pause_hotkeys
        self._resume_hotkeys = resume_hotkeys
        self._validate_hotkey = validate_hotkey
        self._validate_name = validate_name
        self.setWindowTitle("编辑自定义命令" if action is not None else "添加自定义命令")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.result_name = ""
        self.result_hotkey = ""
        self.result_script = ""
        self._hotkey_text = action.hotkey if action is not None else ""

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        title = QLabel("名称")
        layout.addWidget(title)
        self.name_edit = QLineEdit(action.name if action is not None else "")
        self.name_edit.setPlaceholderText("例如：打开微信")
        self.name_edit.setMaxLength(32)
        layout.addWidget(self.name_edit)

        layout.addWidget(QLabel("全局快捷键"))
        hotkey_row = QHBoxLayout()
        self.hotkey_label = QLabel(self._hotkey_display())
        self.hotkey_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.record_button = QPushButton("录制快捷键…")
        self.record_button.clicked.connect(self._record_hotkey)
        hotkey_row.addWidget(self.hotkey_label, 1)
        hotkey_row.addWidget(self.record_button)
        layout.addLayout(hotkey_row)

        layout.addWidget(QLabel("sh 脚本（可多行）"))
        self.script_edit = QPlainTextEdit(action.script if action is not None else "")
        self.script_edit.setPlaceholderText("例如：\nam start -n com.example.app/.MainActivity\n")
        self.script_edit.setMinimumHeight(150)
        layout.addWidget(self.script_edit)
        warning = QLabel(
            "脚本会通过回环 ADB 以 shell 权限在手机上执行。仅填写可信内容；"
            "脚本以明文保存在这台电脑的用户配置中，不会写入日志。"
        )
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #8A5A00; font-size: 11px;")
        layout.addWidget(warning)

        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: #B42318; font-size: 11px;")
        layout.addWidget(self.message)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        save = QPushButton("保存")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def _hotkey_display(self) -> str:
        if not self._hotkey_text:
            return "尚未录制"
        parsed = parse_qt_hotkey(self._hotkey_text)
        return parsed.display if parsed is not None else self._hotkey_text

    def _record_hotkey(self) -> None:
        self._pause_hotkeys()
        try:
            dialog = HotkeyDialog(self._hotkey_text, self)
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
                self._hotkey_text = dialog.result_text
                self.hotkey_label.setText(self._hotkey_display())
                self.message.setText("")
        finally:
            self._resume_hotkeys()

    def _save(self) -> None:
        try:
            name = clean_custom_name(self.name_edit.text())
            script = clean_custom_script(self.script_edit.toPlainText())
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        name_error = self._validate_name(name)
        if name_error:
            self.message.setText(name_error)
            return
        if not self._hotkey_text:
            self.message.setText("请先录制一个全局快捷键。")
            return
        hotkey_error = self._validate_hotkey(self._hotkey_text)
        if hotkey_error:
            self.message.setText(hotkey_error)
            return
        self.result_name = name
        self.result_hotkey = self._hotkey_text
        self.result_script = script
        self.accept()


class DragHeader(QWidget):
    """Title area that lets a frameless popup move via the compositor or a fallback drag."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window
        self._drag_offset = None
        self.setCursor(Qt.CursorShape.SizeAllCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        title = QLabel(APP_NAME_ZH)
        title.setObjectName("appTitle")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        close_button = QPushButton("×")
        close_button.setObjectName("closeButton")
        close_button.setFixedSize(22, 22)
        close_button.setToolTip("收起")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.clicked.connect(window.hide)
        layout.addWidget(title)
        layout.addStretch(1)
        layout.addWidget(close_button)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._window.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self._window.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, controller: PhoneLockController, portal: PortalHotkey) -> None:
        super().__init__()
        self.controller = controller
        self.portal = portal
        self.windows_hotkeys = WindowsHotkeyManager(self) if is_windows() else None
        self._snapshot: UiSnapshot | None = None
        self._signatures: dict[str, object] = {}
        self._pair_dialog: PairDialog | None = None
        self._cleaned = False
        self._show_paired_card: bool | None = None
        self._last_hotkey_state = "starting"
        self._input_hotkey_active = False
        self._autostart_busy = False
        self._autostart_status = AutostartStatus("error", "正在检测登录自启动状态…", False)
        self._suppress_deactivate_until = 0.0
        self._hotkey_hint_timer = QTimer(self)
        self._hotkey_hint_timer.setSingleShot(True)
        self._hotkey_hint_timer.setInterval(HOTKEY_HINT_DELAY_MS)
        self._hotkey_hint_timer.timeout.connect(self._show_hotkey_hint)
        self.tray: QSystemTrayIcon | None = None
        self.input_hotkeys: InputHotkey | None = None
        self._custom_hotkey_status: dict[str, str] = {}
        self._hotkey_display = self._display_for(self.controller.config.hotkey_preferred)
        self._gesture_hotkey_display = self._display_for(
            self.controller.config.swipe_hotkey_preferred
        )
        self._boss_hotkey_display = self._display_for(
            self.controller.config.boss_hotkey_preferred
        )

        self.setWindowTitle(APP_NAME_ZH)
        self.setWindowIcon(app_icon())
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(400)
        self._build_ui()
        self._build_tray()
        self._connect_signals()

        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._refresh()

    # -------------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        outer = QWidget(self)
        outer.setObjectName("outer")
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(12, 12, 12, 12)
        outer_layout.setSpacing(0)

        panel = QFrame(outer)
        panel.setObjectName("panel")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 90))
        panel.setGraphicsEffect(shadow)
        outer_layout.addWidget(panel)

        root = QVBoxLayout(panel)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        root.addWidget(DragHeader(self))

        target_card, target_layout = _card("当前手机")
        self.target_name = QLabel("尚未选择手机")
        self.target_name.setObjectName("targetName")
        self.target_name.setTextFormat(Qt.TextFormat.PlainText)
        self.target_status = QLabel("先完成配对")
        self.target_status.setObjectName("mutedLabel")
        self.target_status.setTextFormat(Qt.TextFormat.PlainText)
        self.target_status.setWordWrap(True)
        self.lock_button = QPushButton("立即锁屏")
        self.lock_button.setObjectName("primaryButton")
        self.lock_button.setMinimumHeight(36)
        self.lock_button.clicked.connect(self.controller.lock_active)
        self.swipe_button = QPushButton("下滑短视频")
        self.swipe_button.setObjectName("secondaryButton")
        self.swipe_button.setMinimumHeight(36)
        self.swipe_button.clicked.connect(self.controller.gesture_active)
        self.boss_button = QPushButton("老板键")
        self.boss_button.setObjectName("secondaryButton")
        self.boss_button.setMinimumHeight(36)
        self.boss_button.setToolTip("按一次回桌面，再按一次返回上一个应用")
        self.boss_button.clicked.connect(self.controller.boss_toggle_active)
        target_layout.addWidget(self.target_name)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        status_row.addWidget(self.target_status, 1)
        self.unpair_active_button = QPushButton("解除")
        self.unpair_active_button.setObjectName("linkButton")
        self.unpair_active_button.setToolTip("解除当前配对")
        self.unpair_active_button.clicked.connect(self._unpair_active)
        status_row.addWidget(self.unpair_active_button)
        target_layout.addLayout(status_row)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(self.lock_button)
        actions.addWidget(self.swipe_button)
        actions.addWidget(self.boss_button)
        target_layout.addLayout(actions)
        root.addWidget(target_card)

        paired_card, paired_layout = _card("已配对")
        self.paired_card = paired_card
        self.paired_list = QListWidget()
        self.paired_list.setObjectName("compactList")
        self.paired_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.paired_list.setMinimumHeight(28)
        self.paired_list.setMaximumHeight(56)
        self.paired_list.itemSelectionChanged.connect(self._update_buttons)
        paired_layout.addWidget(self.paired_list)
        paired_buttons = QHBoxLayout()
        paired_buttons.setSpacing(6)
        self.set_active_button = QPushButton("设为当前")
        self.unpair_button = QPushButton("解除")
        self.set_active_button.clicked.connect(self._set_selected_active)
        self.unpair_button.clicked.connect(self._unpair_selected)
        paired_buttons.addWidget(self.set_active_button)
        paired_buttons.addWidget(self.unpair_button)
        paired_buttons.addStretch(1)
        paired_layout.addLayout(paired_buttons)
        root.addWidget(paired_card)

        nearby_card, nearby_layout = _card("附近")
        self.nearby_card = nearby_card
        self.nearby_list = QListWidget()
        self.nearby_list.setObjectName("compactList")
        self.nearby_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.nearby_list.setMinimumHeight(28)
        self.nearby_list.setMaximumHeight(56)
        self.nearby_list.itemSelectionChanged.connect(self._update_buttons)
        self.nearby_list.itemDoubleClicked.connect(lambda _item: self._pair_selected())
        nearby_layout.addWidget(self.nearby_list)
        nearby_buttons = QHBoxLayout()
        nearby_buttons.setSpacing(6)
        self.pair_button = QPushButton("配对")
        self.manual_button = QPushButton("手动 IP…")
        self.pair_button.clicked.connect(self._pair_selected)
        self.manual_button.clicked.connect(self._manual_pair)
        nearby_buttons.addWidget(self.pair_button)
        nearby_buttons.addWidget(self.manual_button)
        nearby_buttons.addStretch(1)
        nearby_layout.addLayout(nearby_buttons)
        root.addWidget(nearby_card)

        hotkey_card, hotkey_layout = _card("快捷键")
        self.hotkey_label = QLabel("正在注册锁屏快捷键…")
        self.hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.hotkey_label.setWordWrap(True)
        self.hotkey_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.edit_hotkey_button = QPushButton("修改")
        self.edit_hotkey_button.setToolTip("修改锁屏快捷键")
        self.edit_hotkey_button.clicked.connect(self.edit_hotkey)
        self.retry_hotkey_button = QPushButton("重试")
        self.retry_hotkey_button.setToolTip("重新注册快捷键")
        self.retry_hotkey_button.clicked.connect(self._retry_hotkey)
        self.shortcut_settings_button = QPushButton("KDE 设置")
        self.shortcut_settings_button.setToolTip("打开 KDE 快捷键设置")
        self.shortcut_settings_button.clicked.connect(self._open_shortcut_settings)
        lock_row = QHBoxLayout()
        lock_row.setSpacing(6)
        lock_row.addWidget(self.hotkey_label, 1)
        lock_row.addWidget(self.edit_hotkey_button)
        hotkey_layout.addLayout(lock_row)
        lock_aux = QHBoxLayout()
        lock_aux.setSpacing(6)
        lock_aux.addWidget(self.retry_hotkey_button)
        lock_aux.addWidget(self.shortcut_settings_button)
        lock_aux.addStretch(1)
        hotkey_layout.addLayout(lock_aux)
        self.gesture_hotkey_label = QLabel("正在注册下滑快捷键…")
        self.gesture_hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.gesture_hotkey_label.setWordWrap(True)
        self.gesture_hotkey_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.edit_gesture_hotkey_button = QPushButton("修改")
        self.edit_gesture_hotkey_button.setToolTip("修改下滑快捷键")
        self.edit_gesture_hotkey_button.clicked.connect(self.edit_gesture_hotkey)
        gesture_row = QHBoxLayout()
        gesture_row.setSpacing(6)
        gesture_row.addWidget(self.gesture_hotkey_label, 1)
        gesture_row.addWidget(self.edit_gesture_hotkey_button)
        hotkey_layout.addLayout(gesture_row)
        self.boss_hotkey_label = QLabel("正在注册老板键快捷键…")
        self.boss_hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.boss_hotkey_label.setWordWrap(True)
        self.boss_hotkey_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.edit_boss_hotkey_button = QPushButton("修改")
        self.edit_boss_hotkey_button.setToolTip("修改老板键快捷键")
        self.edit_boss_hotkey_button.clicked.connect(self.edit_boss_hotkey)
        boss_row = QHBoxLayout()
        boss_row.setSpacing(6)
        boss_row.addWidget(self.boss_hotkey_label, 1)
        boss_row.addWidget(self.edit_boss_hotkey_button)
        hotkey_layout.addLayout(boss_row)
        root.addWidget(hotkey_card)

        custom_card, custom_layout = _card("自定义命令")
        custom_hint = QLabel(
            "名称 + 快捷键 + sh 脚本。触发后经已配对的回环 ADB 在手机上执行。"
        )
        custom_hint.setObjectName("mutedLabel")
        custom_hint.setWordWrap(True)
        custom_layout.addWidget(custom_hint)
        self.custom_list = QListWidget()
        self.custom_list.setObjectName("compactList")
        self.custom_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.custom_list.setMinimumHeight(38)
        self.custom_list.setMaximumHeight(92)
        self.custom_list.itemSelectionChanged.connect(self._update_buttons)
        self.custom_list.itemDoubleClicked.connect(lambda _item: self._run_selected_custom())
        custom_layout.addWidget(self.custom_list)
        custom_buttons = QHBoxLayout()
        custom_buttons.setSpacing(6)
        self.add_custom_button = QPushButton("添加命令")
        self.run_custom_button = QPushButton("执行")
        self.edit_custom_button = QPushButton("编辑")
        self.delete_custom_button = QPushButton("删除")
        self.add_custom_button.clicked.connect(self._add_custom_command)
        self.run_custom_button.clicked.connect(self._run_selected_custom)
        self.edit_custom_button.clicked.connect(self._edit_selected_custom)
        self.delete_custom_button.clicked.connect(self._delete_selected_custom)
        custom_buttons.addWidget(self.add_custom_button)
        custom_buttons.addStretch(1)
        custom_buttons.addWidget(self.run_custom_button)
        custom_buttons.addWidget(self.edit_custom_button)
        custom_buttons.addWidget(self.delete_custom_button)
        custom_layout.addLayout(custom_buttons)
        root.addWidget(custom_card)

        autostart_card, autostart_layout = _card("开机启动")
        self.autostart_checkbox = QCheckBox("登录时自动启动 PhoneLock")
        self.autostart_checkbox.setEnabled(False)
        self.autostart_checkbox.clicked.connect(self._toggle_autostart)
        self.autostart_label = QLabel("正在检测登录自启动状态…")
        self.autostart_label.setObjectName("mutedLabel")
        self.autostart_label.setWordWrap(True)
        autostart_layout.addWidget(self.autostart_checkbox)
        autostart_layout.addWidget(self.autostart_label)
        root.addWidget(autostart_card)

        self.result_label = QLabel("")
        self.result_label.setObjectName("mutedLabel")
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.result_label)

        outer.setStyleSheet(
            """
            QWidget#outer { background: transparent; }
            QFrame#panel {
                background: #F6F7FB;
                border: 1px solid #DDE3EE;
                border-radius: 16px;
            }
            QFrame#card {
                background: #FFFFFF;
                border: 1px solid #E5EAF3;
                border-radius: 14px;
            }
            QLabel { color: #171C24; }
            QLabel#appTitle { color: #1F4B99; font-size: 18px; font-weight: 700; }
            QLabel#cardTitle { color: #171C24; font-size: 13px; font-weight: 600; }
            QLabel#targetName { color: #171C24; font-size: 15px; font-weight: 600; }
            QLabel#mutedLabel { color: #4A5567; font-size: 11px; }
            QPushButton {
                background: #FFFFFF;
                color: #1F4B99;
                border: 1px solid #C8D4EA;
                border-radius: 8px;
                padding: 5px 10px;
                font-size: 12px;
            }
            QPushButton:hover { background: #EEF3FF; }
            QPushButton:disabled {
                color: #9AA5B8;
                border-color: #E3E8F2;
                background: #F7F9FD;
            }
            QPushButton#primaryButton {
                background: #1F4B99;
                color: #FFFFFF;
                border: none;
                font-size: 13px;
                font-weight: 600;
                padding: 7px 12px;
            }
            QPushButton#primaryButton:hover { background: #2A5DB8; }
            QPushButton#primaryButton:disabled { background: #C9D4E8; color: #F7F9FD; }
            QPushButton#secondaryButton {
                background: #FFFFFF;
                color: #1F4B99;
                border: 1px solid #B8C6E3;
                font-size: 13px;
                font-weight: 600;
                padding: 7px 12px;
            }
            QPushButton#linkButton {
                background: transparent;
                border: none;
                color: #1F4B99;
                padding: 2px 4px;
                font-size: 11px;
            }
            QPushButton#linkButton:hover { background: #EEF3FF; }
            QPushButton#closeButton {
                background: transparent;
                border: none;
                color: #4A5567;
                font-size: 16px;
                padding: 0;
            }
            QListWidget#compactList {
                border: none;
                background: transparent;
                outline: none;
                font-size: 12px;
                color: #171C24;
            }
            QListWidget#compactList::item { padding: 4px 6px; border-radius: 6px; color: #171C24; }
            QListWidget#compactList::item:selected { background: #DCE6FF; color: #0A1F44; }
            QListWidget#compactList::item:disabled { color: #8B95A7; }
            QCheckBox { color: #171C24; font-size: 12px; spacing: 6px; }
            QCheckBox:disabled { color: #9AA5B8; }
            """
        )
        self.setCentralWidget(outer)

    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip(APP_NAME_ZH)
        menu = QMenu(self)
        lock_action = QAction("锁定当前手机", self)
        gesture_action = QAction("下滑短视频", self)
        boss_action = QAction("老板键（回桌面/返回）", self)
        target_menu = QMenu("切换目标手机", self)
        target_menu.aboutToShow.connect(self._populate_target_menu)
        show_action = QAction("打开面板…", self)
        quit_action = QAction("退出", self)
        lock_action.triggered.connect(self.controller.lock_active)
        gesture_action.triggered.connect(self.controller.gesture_active)
        boss_action.triggered.connect(self.controller.boss_toggle_active)
        show_action.triggered.connect(self.show_window)
        quit_action.triggered.connect(self._quit)
        menu.addAction(lock_action)
        menu.addAction(gesture_action)
        menu.addAction(boss_action)
        menu.addMenu(target_menu)
        menu.addSeparator()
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
        self.controller.bossStarted.connect(self._on_boss_started)
        self.controller.bossFinished.connect(self._on_boss_finished)
        self.controller.customCommandStarted.connect(self._on_custom_started)
        self.controller.customCommandFinished.connect(self._on_custom_finished)
        self.controller.warning.connect(self._on_warning)
        self.controller.stateChanged.connect(self._refresh)
        if self.windows_hotkeys is not None:
            self.windows_hotkeys.activated.connect(self._dispatch_hotkey)
            self.windows_hotkeys.statusChanged.connect(self._on_windows_hotkey_status)
        else:
            self.portal.statusChanged.connect(self._on_hotkey_status)
            self.portal.activated.connect(self.controller.lock_active)

    # -------------------------------------------------------------- utilities
    @staticmethod
    def _display_for(text: str) -> str:
        parsed = parse_qt_hotkey(text)
        return parsed.display if parsed is not None else text

    def _selected_custom_id(self) -> str | None:
        if not hasattr(self, "custom_list"):
            return None
        return self._selected_id(self.custom_list)

    def _custom_action(self, action_id: str) -> CustomAction | None:
        return next(
            (
                action
                for action in self.controller.config.custom_actions
                if action.action_id == action_id
            ),
            None,
        )

    def _dispatch_hotkey(self, action_id: str) -> None:
        if action_id == "lock":
            self.controller.lock_active()
        elif action_id == "swipe":
            self.controller.gesture_active()
        elif action_id == "boss":
            self.controller.boss_toggle_active()
        else:
            self.controller.custom_command_active(action_id)

    def _validate_name(
        self, name: str, editing_id: str | None = None
    ) -> str | None:
        folded = name.casefold()
        for action in self.controller.config.custom_actions:
            if action.action_id != editing_id and action.name.casefold() == folded:
                return f"已有同名的自定义命令：{action.name}"
        return None

    def _validate_hotkey_text(
        self,
        text: str,
        *,
        editing_id: str | None = None,
        editing_builtin: str | None = None,
    ) -> str | None:
        parsed = parse_qt_hotkey(text)
        if parsed is None:
            return "无法识别这个组合键，请换一个（例如 Ctrl+Alt+L）。"
        safety = validate_hotkey_safety(parsed)
        if safety is not None:
            return safety
        builtin = (
            ("lock", "锁屏", self.controller.config.hotkey_preferred),
            ("swipe", "下滑", self.controller.config.swipe_hotkey_preferred),
            ("boss", "老板键", self.controller.config.boss_hotkey_preferred),
        )
        for key, label, hotkey in builtin:
            if key == editing_builtin:
                continue
            other = parse_qt_hotkey(hotkey)
            if other is not None and other.key_label == parsed.key_label:
                return f"按键 {parsed.key_label} 已用于{label}快捷键，请换一个主键。"
        for action in self.controller.config.custom_actions:
            if action.action_id == editing_id:
                continue
            other = parse_qt_hotkey(action.hotkey)
            if other is not None and other.key_label == parsed.key_label:
                return f"按键 {parsed.key_label} 已用于自定义命令「{action.name}」。"
        return None

    def _pause_hotkeys(self) -> None:
        self._hotkey_hint_timer.stop()
        if self.windows_hotkeys is not None:
            self.windows_hotkeys.stop(join=True)
        else:
            if self.input_hotkeys is not None:
                self.input_hotkeys.stop()
            self.portal.stop(join=True)
        self._input_hotkey_active = False

    def show_window(self) -> None:
        self.adjustSize()
        self._position_popup()
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _position_popup(self) -> None:
        primary = QApplication.primaryScreen()
        if primary is None:
            return
        screen = primary
        tray_geometry = self.tray.geometry() if self.tray is not None else None
        if tray_geometry is not None and tray_geometry.isValid():
            target = QGuiApplication.screenAt(tray_geometry.center())
            if target is not None:
                screen = target
        else:
            target = QGuiApplication.screenAt(QCursor.pos())
            if target is not None:
                screen = target
        x, y = popup_position(screen.availableGeometry(), tray_geometry, self.width(), self.height())
        self.move(x, y)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.WindowDeactivate and self.isVisible():
            QTimer.singleShot(0, self._hide_if_inactive)
        return super().event(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._autostart_busy:
            self._refresh_autostart()

    def _hide_if_inactive(self) -> None:
        if time.monotonic() < self._suppress_deactivate_until:
            QTimer.singleShot(120, self._hide_if_inactive)
            return
        if (
            self.isVisible()
            and QApplication.activeModalWidget() is None
            and not self.isActiveWindow()
        ):
            self.hide()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            # Clicking the tray icon first deactivates the popup. Suppress the
            # hide-for-inactive check briefly so the click opens it reliably.
            self._suppress_deactivate_until = time.monotonic() + 0.45
            self.show_window()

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
                placeholder = QListWidgetItem("未发现手机")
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
                self.target_status.setText("先完成配对")
            else:
                view = snapshot.active
                self.target_name.setText(view.peer.name)
                if view.online and view.host and view.port:
                    self.target_status.setText(f"在线 · {view.host}:{view.port}")
                else:
                    self.target_status.setText("离线")
        show_paired_card = len(snapshot.paired) > 1
        if show_paired_card != self._show_paired_card:
            self._show_paired_card = show_paired_card
            self.paired_card.setVisible(show_paired_card)
            if self.isVisible():
                self.adjustSize()
        if self.tray is not None:
            active_name = snapshot.active.peer.name if snapshot.active is not None else "未选择手机"
            self.tray.setToolTip(
                f"{APP_NAME_ZH} · {active_name} · 锁屏 {self._hotkey_display}"
                f" / 下滑 {self._gesture_hotkey_display} / 老板键 {self._boss_hotkey_display}"
            )
        self._refresh_custom_list()
        self._update_buttons()

    def _refresh_custom_list(self) -> None:
        actions = self.controller.config.custom_actions
        signature = tuple(
            (
                action.action_id,
                action.name,
                action.hotkey,
                self._custom_hotkey_status.get(action.action_id, ""),
            )
            for action in actions
        )
        if self._signatures.get("custom") == signature:
            return
        self._signatures["custom"] = signature
        selected = self._selected_custom_id()
        self.custom_list.blockSignals(True)
        self.custom_list.clear()
        for action in actions:
            display = self._display_for(action.hotkey)
            status = self._custom_hotkey_status.get(action.action_id)
            suffix = ""
            if status in {"conflict", "unavailable"}:
                suffix = "  · 快捷键不可用"
            item = QListWidgetItem(f"{action.name}  ·  {display}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, action.action_id)
            self.custom_list.addItem(item)
        if not actions:
            placeholder = QListWidgetItem("还没有自定义命令")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.custom_list.addItem(placeholder)
        elif selected:
            self._reselect(self.custom_list, selected)
        self.custom_list.blockSignals(False)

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
        self.swipe_button.setEnabled(
            snapshot is not None and snapshot.active is not None and not self.controller.gesture_busy
        )
        self.boss_button.setEnabled(
            snapshot is not None and snapshot.active is not None and not self.controller.boss_busy
        )
        self.unpair_active_button.setEnabled(snapshot is not None and snapshot.active is not None)
        paired_selected = self._selected_id(self.paired_list) is not None
        self.set_active_button.setEnabled(paired_selected and not self.controller.pair_busy)
        self.unpair_button.setEnabled(paired_selected)
        nearby_selected = self._selected_nearby_peer() is not None
        self.pair_button.setEnabled(nearby_selected and not self.controller.pair_busy)
        self.manual_button.setEnabled(not self.controller.pair_busy)
        selected_custom = self._selected_custom_id()
        self.run_custom_button.setEnabled(selected_custom is not None)
        self.edit_custom_button.setEnabled(selected_custom is not None)
        self.delete_custom_button.setEnabled(selected_custom is not None)
        self.add_custom_button.setEnabled(
            len(self.controller.config.custom_actions) < MAX_CUSTOM_ACTIONS
        )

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

    def _unpair_active(self) -> None:
        phone_id = self.controller.config.active_phone_id
        if phone_id is None:
            return
        peer = self.controller.trust.get(phone_id)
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
        self.controller.unpair(phone_id)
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

    # ---------------------------------------------------------- custom actions
    def _add_custom_command(self) -> None:
        if len(self.controller.config.custom_actions) >= MAX_CUSTOM_ACTIONS:
            self.result_label.setText(f"自定义命令最多 {MAX_CUSTOM_ACTIONS} 条。")
            return
        self.show_window()
        dialog = CustomCommandDialog(
            None,
            pause_hotkeys=self._pause_hotkeys,
            resume_hotkeys=self.start_hotkeys,
            validate_hotkey=self._validate_hotkey_text,
            validate_name=self._validate_name,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        action = CustomAction(
            new_action_id(),
            dialog.result_name,
            dialog.result_hotkey,
            dialog.result_script,
        )
        previous = list(self.controller.config.custom_actions)
        self.controller.config.custom_actions.append(action)
        try:
            save_config(self.controller.config)
        except ConfigError as exc:
            self.controller.config.custom_actions = previous
            self.result_label.setText(f"保存自定义命令失败：{exc}")
            return
        self._custom_hotkey_status.pop(action.action_id, None)
        self._signatures.pop("custom", None)
        self.result_label.setText(f"已添加自定义命令「{action.name}」。")
        self._refresh_custom_list()
        self.start_hotkeys()

    def _edit_selected_custom(self) -> None:
        action_id = self._selected_custom_id()
        action = self._custom_action(action_id) if action_id else None
        if action is None:
            return
        self.show_window()
        dialog = CustomCommandDialog(
            action,
            pause_hotkeys=self._pause_hotkeys,
            resume_hotkeys=self.start_hotkeys,
            validate_hotkey=lambda text: self._validate_hotkey_text(
                text, editing_id=action.action_id
            ),
            validate_name=lambda name: self._validate_name(name, action.action_id),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        previous = list(self.controller.config.custom_actions)
        for item in self.controller.config.custom_actions:
            if item.action_id == action.action_id:
                item.name = dialog.result_name
                item.hotkey = dialog.result_hotkey
                item.script = dialog.result_script
                break
        try:
            save_config(self.controller.config)
        except ConfigError as exc:
            self.controller.config.custom_actions = previous
            self.result_label.setText(f"保存自定义命令失败：{exc}")
            return
        self._custom_hotkey_status.pop(action.action_id, None)
        self._signatures.pop("custom", None)
        self.result_label.setText(f"已更新自定义命令「{dialog.result_name}」。")
        self._refresh_custom_list()
        self.start_hotkeys()

    def _delete_selected_custom(self) -> None:
        action_id = self._selected_custom_id()
        action = self._custom_action(action_id) if action_id else None
        if action is None:
            return
        answer = QMessageBox.question(
            self,
            "删除自定义命令",
            f"删除自定义命令「{action.name}」及其脚本和快捷键？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        previous = list(self.controller.config.custom_actions)
        self.controller.config.custom_actions = [
            item for item in previous if item.action_id != action.action_id
        ]
        try:
            save_config(self.controller.config)
        except ConfigError as exc:
            self.controller.config.custom_actions = previous
            self.result_label.setText(f"删除自定义命令失败：{exc}")
            return
        self._custom_hotkey_status.pop(action.action_id, None)
        self._signatures.pop("custom", None)
        self.result_label.setText(f"已删除自定义命令「{action.name}」。")
        self._refresh_custom_list()
        self.start_hotkeys()

    def _run_selected_custom(self) -> None:
        action_id = self._selected_custom_id()
        if action_id:
            self.controller.custom_command_active(action_id)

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
        self._refresh()

    def _on_pair_failed(self, reason: str) -> None:
        message = pair_message(reason)
        self.result_label.setText(message)
        self._refresh()

    def _on_lock_started(self, name: str) -> None:
        self.result_label.setText(f"正在锁定「{name}」…")
        self._update_buttons()

    def _on_lock_finished(self, report: LockReport) -> None:
        success, message = lock_message(report.outcome)
        name = report.phone_name or "手机"
        if success:
            self.result_label.setText(f"{message}（{name}）")
        else:
            self.result_label.setText(f"{name}：{message}")
        self._refresh()

    def _on_gesture_started(self, name: str) -> None:
        self.result_label.setText(f"正在让「{name}」下滑到下一个短视频…")
        self._update_buttons()

    def _on_gesture_finished(self, report: GestureReport) -> None:
        success, message = gesture_message(report.outcome)
        name = report.phone_name or "手机"
        if success:
            self.result_label.setText(f"{message}（{name}）")
        else:
            self.result_label.setText(f"{name}：{message}")
        self._refresh()

    def _on_boss_started(self, name: str) -> None:
        self.result_label.setText(f"正在让「{name}」切换老板键…")
        self._update_buttons()

    def _on_boss_finished(self, report: GestureReport) -> None:
        success, message = boss_message(report.outcome)
        name = report.phone_name or "手机"
        if success:
            self.result_label.setText(f"{message}（{name}）")
        else:
            self.result_label.setText(f"{name}：{message}")
        self._refresh()

    def _on_custom_started(self, action_id: str, action_name: str, phone_name: str) -> None:
        self.result_label.setText(f"正在让「{phone_name}」执行「{action_name}」…")
        self._update_buttons()

    def _on_custom_finished(self, report: CommandReport) -> None:
        success, message = command_message(report.outcome)
        if report.phone_name:
            if success:
                self.result_label.setText(f"「{report.action_name}」{message}（{report.phone_name}）")
            else:
                self.result_label.setText(f"「{report.action_name}」：{report.phone_name}：{message}")
        else:
            self.result_label.setText(f"「{report.action_name}」：{message}")
        self._refresh()

    def _on_warning(self, message: str) -> None:
        self.result_label.setText(message)

    # -------------------------------------------------------------- autostart
    def _refresh_autostart(self) -> None:
        try:
            status = detect_autostart()
        except Exception as exc:
            log.exception("autostart detection failed")
            status = AutostartStatus("error", f"无法检测登录自启动状态：{exc}", False)
        self._apply_autostart_status(status)

    def _apply_autostart_status(self, status: AutostartStatus) -> None:
        self._autostart_status = status
        self.autostart_checkbox.blockSignals(True)
        self.autostart_checkbox.setChecked(status.state == "enabled")
        self.autostart_checkbox.setEnabled(status.editable and not self._autostart_busy)
        self.autostart_checkbox.blockSignals(False)
        self.autostart_label.setText(autostart_status_text(status))
        self.autostart_label.setToolTip(status.detail)

    def _toggle_autostart(self, checked: bool) -> None:
        if self._autostart_busy:
            return
        self._autostart_busy = True
        self.autostart_checkbox.setEnabled(False)
        note = ""
        try:
            status = set_autostart(checked)
        except AutostartError as exc:
            log.warning("could not change autostart: %s", exc)
            note = f"设置失败：{exc}"
            try:
                status = detect_autostart()
            except Exception as detect_exc:
                log.exception("autostart detection after failure failed")
                status = AutostartStatus("error", f"无法检测登录自启动状态：{detect_exc}", False)
        finally:
            self._autostart_busy = False
        self._apply_autostart_status(status)
        if note:
            self.autostart_label.setText(f"{note}\n{autostart_status_text(status)}")

    # ---------------------------------------------------------------- hotkey
    def _hotkey_bindings(self) -> dict[str, str]:
        config = self.controller.config
        bindings = {
            "lock": config.hotkey_preferred,
            "swipe": config.swipe_hotkey_preferred,
            "boss": config.boss_hotkey_preferred,
        }
        bindings.update(
            {action.action_id: action.hotkey for action in config.custom_actions}
        )
        return bindings

    def start_hotkeys(self) -> None:
        """Start Windows registered hotkeys, or evdev/portal on Linux."""
        if self.windows_hotkeys is not None:
            self._start_windows_hotkeys()
            return
        self._start_linux_hotkeys()

    def _start_windows_hotkeys(self) -> None:
        manager = self.windows_hotkeys
        if manager is None:
            return
        self.shortcut_settings_button.setVisible(False)
        self.edit_hotkey_button.setVisible(True)
        self.edit_gesture_hotkey_button.setVisible(True)
        self.edit_boss_hotkey_button.setVisible(True)
        self.retry_hotkey_button.setVisible(True)
        self.retry_hotkey_button.setEnabled(True)
        self._hotkey_hint_timer.stop()
        self.hotkey_label.setText("锁屏：正在注册…")
        self.hotkey_label.setToolTip("正在向 Windows 注册全局快捷键。")
        self.gesture_hotkey_label.setText("下滑：正在注册…")
        self.gesture_hotkey_label.setToolTip("正在向 Windows 注册全局快捷键。")
        self.boss_hotkey_label.setText("老板键：正在注册…")
        self.boss_hotkey_label.setToolTip("正在向 Windows 注册全局快捷键。")
        manager.start_bindings(self._hotkey_bindings())

    def _on_windows_hotkey_status(self, binding: str, state: str, detail: str) -> None:
        if binding not in {"lock", "swipe", "boss"}:
            self._custom_hotkey_status[binding] = state
            self._signatures.pop("custom", None)
            self._refresh_custom_list()
            return
        is_lock = binding == "lock"
        is_boss = binding == "boss"
        label = self.hotkey_label if is_lock else (self.boss_hotkey_label if is_boss else self.gesture_hotkey_label)
        prefix = "锁屏" if is_lock else ("老板键" if is_boss else "下滑")
        if state == "starting":
            label.setText(f"{prefix}：正在注册…")
            label.setToolTip("正在向 Windows 注册全局快捷键。")
            return
        if state == "registered":
            display = detail or prefix
            if is_lock:
                self._hotkey_display = display
                self._last_hotkey_state = "input"
            elif is_boss:
                self._boss_hotkey_display = display
            else:
                self._gesture_hotkey_display = display
            label.setText(f"{prefix}：{display}")
            label.setToolTip("Windows 全局快捷键，可在“修改”中更改")
            if is_lock:
                self.retry_hotkey_button.setEnabled(True)
            return
        if state == "conflict":
            label.setText(f"{prefix}：快捷键被占用")
            label.setToolTip(f"{prefix}快捷键被其他程序占用。可点“修改”换一个组合，或关闭占用它的程序后点“重试”。")
        else:
            label.setText(f"{prefix}：不可用")
            label.setToolTip(f"{prefix}快捷键注册失败：{detail}")
        if is_lock:
            self.retry_hotkey_button.setEnabled(True)

    def _start_linux_hotkeys(self) -> None:
        """Use one evdev reader for every configured chord, with portal fallback."""
        self.edit_hotkey_button.setVisible(True)
        self.retry_hotkey_button.setVisible(True)
        self.shortcut_settings_button.setVisible(False)
        if not self.controller.config.input_hotkey_enabled:
            message = "未启用系统键盘监听"
            ok = False
        else:
            old = self.input_hotkeys
            if old is not None:
                old.stop()
                old.deleteLater()
            self.input_hotkeys = InputHotkey(self._hotkey_bindings(), self)
            self.input_hotkeys.triggered.connect(self._dispatch_hotkey)
            ok, message = self.input_hotkeys.start()
        if not ok:
            log.info("evdev hotkeys unavailable: %s", message)
            self._input_hotkey_active = False
            for label in (self.hotkey_label, self.gesture_hotkey_label, self.boss_hotkey_label):
                label.setText("不可用")
                label.setToolTip(message)
            self.hotkey_label.setText("锁屏：不可用")
            self.gesture_hotkey_label.setText("下滑：不可用")
            self.boss_hotkey_label.setText("老板键：不可用")
            for action in self.controller.config.custom_actions:
                self._custom_hotkey_status[action.action_id] = "unavailable"
            self._signatures.pop("custom", None)
            self._refresh_custom_list()
            self.portal.start(self.controller.config.hotkey_preferred)
            return

        self.portal.stop(join=False)
        self._input_hotkey_active = True
        self._last_hotkey_state = "input"
        self._hotkey_hint_timer.stop()
        self.hotkey_label.setText(f"锁屏：{self._hotkey_display}")
        self.hotkey_label.setToolTip("系统键盘监听")
        self.gesture_hotkey_label.setText(f"下滑：{self._gesture_hotkey_display}")
        self.gesture_hotkey_label.setToolTip("系统键盘监听，上滑切到下一个短视频")
        self.boss_hotkey_label.setText(f"老板键：{self._boss_hotkey_display}")
        self.boss_hotkey_label.setToolTip("系统键盘监听，按一次回桌面，再按一次返回上一个应用")
        self.retry_hotkey_button.setVisible(False)
        for action in self.controller.config.custom_actions:
            self._custom_hotkey_status[action.action_id] = "registered"
        self._signatures.pop("custom", None)
        self._refresh_custom_list()
        log.info("global hotkeys use one evdev listener (%d chords)", len(self._hotkey_bindings()))

    def _on_hotkey_status(self, state: str, trigger: str, detail: str) -> None:
        self._last_hotkey_state = state
        self._hotkey_hint_timer.stop()
        if state == "starting":
            self.hotkey_label.setText("锁屏：正在注册…")
            self.hotkey_label.setToolTip("如果桌面弹出确认窗口，请点确认/允许。")
            self.retry_hotkey_button.setEnabled(False)
            self._hotkey_hint_timer.start()
        elif state == "bound":
            shown = trigger or "系统未分配键位"
            self._hotkey_display = shown
            self.hotkey_label.setText(f"锁屏：{shown}")
            self.hotkey_label.setToolTip("KDE 全局快捷键，可在系统设置中修改")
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
            self.hotkey_label.setText("锁屏：注册失败")
            self.hotkey_label.setToolTip(text)
            self.retry_hotkey_button.setEnabled(True)
        self._update_buttons()

    def _show_hotkey_hint(self) -> None:
        if self._last_hotkey_state != "starting":
            return
        fallback = _fallback_command()
        self.hotkey_label.setText("锁屏：等待 KDE 确认")
        self.hotkey_label.setToolTip(
            "暂时没有收到 KDE 的确认结果。如果桌面没有弹出确认窗口，可以直接手动绑定："
            "点击“打开快捷键设置”→“添加”→“命令或脚本”，命令填 "
            f"{fallback} lock，再绑定 {self._hotkey_display}。绑定好后即使这里仍显示等待/失败，快捷键也已经可用。"
        )

    def _open_shortcut_settings(self) -> None:
        if is_windows():
            return
        fallback = _fallback_command()
        if open_shortcut_settings():
            self.result_label.setText(
                f"已打开 KDE 快捷键设置；命令：{fallback} lock"
            )
        else:
            self.result_label.setText(f"请手动打开 KDE 快捷键设置；命令：{fallback} lock")

    def _retry_hotkey(self) -> None:
        self._pause_hotkeys()
        self.start_hotkeys()

    def edit_hotkey(self) -> None:
        """Open the recorder while the current global listener is paused."""
        self.show_window()
        old_text = self.controller.config.hotkey_preferred
        self._pause_hotkeys()
        self.hotkey_label.setText("正在修改锁屏快捷键…")

        dialog = HotkeyDialog(old_text, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
            new_text = dialog.result_text
            if new_text != old_text:
                error = self._validate_hotkey_text(new_text, editing_builtin="lock")
                if error:
                    self.result_label.setText(error)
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
                    new_hotkey = parse_qt_hotkey(new_text)
                    display = new_hotkey.display if new_hotkey is not None else new_text
                    self._hotkey_display = display
                    self.result_label.setText(f"锁屏快捷键已更新为 {display}。")
        self.start_hotkeys()

    def edit_gesture_hotkey(self) -> None:
        """Open the recorder for the optional swipe hotkey with both listeners paused."""
        self.show_window()
        old_text = self.controller.config.swipe_hotkey_preferred
        self._pause_hotkeys()
        self.gesture_hotkey_label.setText("正在修改下滑快捷键…")

        dialog = HotkeyDialog(old_text, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
            new_text = dialog.result_text
            if new_text != old_text:
                error = self._validate_hotkey_text(new_text, editing_builtin="swipe")
                if error:
                    self.result_label.setText(error)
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
                    new_hotkey = parse_qt_hotkey(new_text)
                    display = new_hotkey.display if new_hotkey is not None else new_text
                    self._gesture_hotkey_display = display
                    self.result_label.setText(f"下滑快捷键已更新为 {display}。")
        self.start_hotkeys()

    def edit_boss_hotkey(self) -> None:
        """Open the recorder for the boss-key toggle with all listeners paused."""
        self.show_window()
        old_text = self.controller.config.boss_hotkey_preferred
        self._pause_hotkeys()
        self.boss_hotkey_label.setText("正在修改老板键快捷键…")

        dialog = HotkeyDialog(old_text, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_text:
            new_text = dialog.result_text
            if new_text != old_text:
                error = self._validate_hotkey_text(new_text, editing_builtin="boss")
                if error:
                    self.result_label.setText(error)
                else:
                    old_config = self.controller.config.boss_hotkey_preferred
                    self.controller.config.boss_hotkey_preferred = new_text
                    try:
                        save_config(self.controller.config)
                    except ConfigError as exc:
                        self.controller.config.boss_hotkey_preferred = old_config
                        self.result_label.setText(f"保存老板键快捷键失败：{exc}")
                        self.start_hotkeys()
                        return
                    new_hotkey = parse_qt_hotkey(new_text)
                    display = new_hotkey.display if new_hotkey is not None else new_text
                    self._boss_hotkey_display = display
                    self.result_label.setText(f"老板键快捷键已更新为 {display}。")
        self.start_hotkeys()

    # ---------------------------------------------------------------- system
    def closeEvent(self, event) -> None:
        if self.tray is not None and not self._cleaned:
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)

    def _quit(self) -> None:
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
        if self.windows_hotkeys is not None:
            self.windows_hotkeys.stop(join=True)
        else:
            if self.input_hotkeys is not None:
                self.input_hotkeys.stop()
            self.portal.stop(join=True)
        self.controller.stop()
        if self.tray is not None:
            self.tray.hide()


def _install_single_instance(window: MainWindow) -> tuple[QLocalServer | None, bool]:
    """Return (server, already_running)."""
    if is_windows():
        # QLocalServer names map to named pipes on Windows; filesystem paths
        # are not accepted there.
        socket_path = instance_name()
    else:
        target = runtime_dir()
        try:
            ensure_private_dir(target)
        except OSError:
            log.warning("cannot create runtime directory for single-instance socket", exc_info=True)
            return None, False
        socket_path = instance_name()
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


def run_gui(*, show_window: bool = False, debug: bool = False, tray: bool = False) -> int:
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
            f"无法读取配置或配对记录：\n{exc}\n\n请修复或移走 {config_dir()} 下的文件后重试。",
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
    # with no paired phone yet) opens the main window so pairing is easy to
    # find; explicit `--show` always opens it.
    should_show = show_window or (not tray and (window.tray is None or not trust.peers()))
    if should_show:
        window.show_window()
    return app.exec()


__all__ = [
    "HotkeyDialog",
    "MainWindow",
    "PairDialog",
    "PhoneLockController",
    "PortalHotkey",
    "autostart_status_text",
    "parse_manual_address",
    "popup_position",
    "run_gui",
]
