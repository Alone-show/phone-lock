"""Command-line entry point: GUI by default, tiny fallback commands for hotkeys."""

from __future__ import annotations

import argparse
import logging
import sys

from . import __version__
from .config import AppConfig, load_config
from .constants import CONTROL_PORT, KIND_PC
from .discovery import Peer, discover_once
from .errors import ConfigError, DiscoveryError
from .gesture import GestureOutcome, boss_toggle_phone, gesture_phone
from .lock import LockOutcome, lock_phone
from .messages import boss_message, gesture_message, lock_message
from .pairing import DeviceIdentity
from .trust import TrustedPeer, TrustStore
from .wire import clip_utf8

log = logging.getLogger(__name__)

_EXIT_OK = 0
_EXIT_CONFIG = 2
_EXIT_OFFLINE = 3
_EXIT_FAILED = 4


def _load_runtime() -> tuple[AppConfig, TrustStore]:
    config = load_config(create=False)
    return config, TrustStore()


def _identity(config: AppConfig) -> DeviceIdentity:
    return DeviceIdentity(config.device_id, clip_utf8(config.device_name), KIND_PC, CONTROL_PORT)


def _target(config: AppConfig, trust: TrustStore) -> TrustedPeer | None:
    if not config.active_phone_id:
        return None
    return trust.get(config.active_phone_id)


def _attempt(identity: DeviceIdentity, peer: TrustedPeer, host: str, port: int) -> LockOutcome:
    return lock_phone(host, port, identity.device_id, peer.device_id, peer.pair_key)


def _report(peer: TrustedPeer, outcome: LockOutcome) -> int:
    success, message = lock_message(outcome)
    if success:
        print(f"已锁定「{peer.name}」。")
        return _EXIT_OK
    print(f"{peer.name}：{message}", file=sys.stderr)
    if outcome.status == "offline":
        return _EXIT_OFFLINE
    return _EXIT_FAILED


def _swipe_attempt(
    identity: DeviceIdentity, peer: TrustedPeer, host: str, port: int
) -> GestureOutcome:
    return gesture_phone(host, port, identity.device_id, peer.device_id, peer.pair_key)


def _report_gesture(peer: TrustedPeer, outcome: GestureOutcome) -> int:
    success, message = gesture_message(outcome)
    if success:
        print(f"已切换到下一个短视频「{peer.name}」。")
        return _EXIT_OK
    print(f"{peer.name}：{message}", file=sys.stderr)
    if outcome.status == "offline":
        return _EXIT_OFFLINE
    return _EXIT_FAILED


def _boss_attempt(
    identity: DeviceIdentity, peer: TrustedPeer, host: str, port: int
) -> GestureOutcome:
    return boss_toggle_phone(host, port, identity.device_id, peer.device_id, peer.pair_key)


def _report_boss(peer: TrustedPeer, outcome: GestureOutcome) -> int:
    success, message = boss_message(outcome)
    if success:
        print(f"{message}（{peer.name}）")
        return _EXIT_OK
    print(f"{peer.name}：{message}", file=sys.stderr)
    if outcome.status == "offline":
        return _EXIT_OFFLINE
    return _EXIT_FAILED


def cmd_lock() -> int:
    try:
        config, trust = _load_runtime()
    except ConfigError as exc:
        print(f"无法读取配置：{exc}", file=sys.stderr)
        return _EXIT_CONFIG
    peer = _target(config, trust)
    if peer is None:
        print("还没有当前目标手机。请先在电脑端应用里完成配对。", file=sys.stderr)
        return _EXIT_CONFIG

    identity = _identity(config)
    first: LockOutcome | None = None
    attempted: set[tuple[str, int]] = set()
    if peer.last_host and peer.last_port:
        attempted.add((peer.last_host, int(peer.last_port)))
        first = _attempt(identity, peer, peer.last_host, int(peer.last_port))
        if first.status not in {"offline", "unknown_peer"}:
            return _report(peer, first)

    # The saved address may be stale after a DHCP/Wi-Fi change. Listen briefly
    # for the phone's unauthenticated discovery announcement and retry once.
    found: Peer | None = None
    try:
        peers = discover_once(identity, wait=2.6)
        found = next((item for item in peers if item.kind == "phone" and item.device_id == peer.device_id), None)
    except (DiscoveryError, OSError) as exc:
        log.debug("discovery during CLI lock failed: %s", exc)
    if found is not None and (found.host, found.port) not in attempted:
        second = _attempt(identity, peer, found.host, found.port)
        if first is None or second.success or second.verified:
            return _report(peer, second)
        return _report(peer, first)
    if first is not None:
        return _report(peer, first)
    print(f"{peer.name}：手机不在线，未能找到它的局域网地址。", file=sys.stderr)
    return _EXIT_OFFLINE


def cmd_status() -> int:
    try:
        config, trust = _load_runtime()
    except ConfigError as exc:
        print(f"无法读取配置：{exc}", file=sys.stderr)
        return _EXIT_CONFIG
    peers = trust.peers()
    print(f"电脑：{config.device_name}（{config.device_id}）")
    print(f"已配对手机：{len(peers)} 台")
    online: dict[str, Peer] = {}
    discovery_note = ""
    try:
        for peer in discover_once(_identity(config), wait=2.6):
            if peer.kind == "phone":
                online[peer.device_id] = peer
    except (DiscoveryError, OSError) as exc:
        discovery_note = f"（局域网发现不可用：{exc}）"
    for peer in peers:
        live = online.get(peer.device_id)
        mark = "★ " if peer.device_id == config.active_phone_id else "  "
        state = f"在线 {live.host}:{live.port}" if live else "离线（或未收到发现公告）"
        print(f"{mark}{peer.name}  {state}  [{peer.device_id}]")
    if config.active_phone_id is None:
        print("当前目标：未选择")
    else:
        active = trust.get(config.active_phone_id)
        print(f"当前目标：{active.name if active else config.active_phone_id}")
    if discovery_note:
        print(discovery_note)
    return _EXIT_OK


def cmd_swipe() -> int:
    try:
        config, trust = _load_runtime()
    except ConfigError as exc:
        print(f"无法读取配置：{exc}", file=sys.stderr)
        return _EXIT_CONFIG
    peer = _target(config, trust)
    if peer is None:
        print("还没有当前目标手机。请先在电脑端应用里完成配对。", file=sys.stderr)
        return _EXIT_CONFIG

    identity = _identity(config)
    first: GestureOutcome | None = None
    attempted: set[tuple[str, int]] = set()
    if peer.last_host and peer.last_port:
        attempted.add((peer.last_host, int(peer.last_port)))
        first = _swipe_attempt(identity, peer, peer.last_host, int(peer.last_port))
        if first.status not in {"offline", "unknown_peer"}:
            return _report_gesture(peer, first)

    found: Peer | None = None
    try:
        peers = discover_once(identity, wait=2.6)
        found = next((item for item in peers if item.kind == "phone" and item.device_id == peer.device_id), None)
    except (DiscoveryError, OSError) as exc:
        log.debug("discovery during CLI swipe failed: %s", exc)
    if found is not None and (found.host, found.port) not in attempted:
        second = _swipe_attempt(identity, peer, found.host, found.port)
        if first is None or second.success or second.verified:
            return _report_gesture(peer, second)
        return _report_gesture(peer, first)
    if first is not None:
        return _report_gesture(peer, first)
    print(f"{peer.name}：手机不在线，未能找到它的局域网地址。", file=sys.stderr)
    return _EXIT_OFFLINE


def cmd_boss() -> int:
    try:
        config, trust = _load_runtime()
    except ConfigError as exc:
        print(f"无法读取配置：{exc}", file=sys.stderr)
        return _EXIT_CONFIG
    peer = _target(config, trust)
    if peer is None:
        print("还没有当前目标手机。请先在电脑端应用里完成配对。", file=sys.stderr)
        return _EXIT_CONFIG

    identity = _identity(config)
    first: GestureOutcome | None = None
    attempted: set[tuple[str, int]] = set()
    if peer.last_host and peer.last_port:
        attempted.add((peer.last_host, int(peer.last_port)))
        first = _boss_attempt(identity, peer, peer.last_host, int(peer.last_port))
        if first.status not in {"offline", "unknown_peer"}:
            return _report_boss(peer, first)

    found: Peer | None = None
    try:
        peers = discover_once(identity, wait=2.6)
        found = next((item for item in peers if item.kind == "phone" and item.device_id == peer.device_id), None)
    except (DiscoveryError, OSError) as exc:
        log.debug("discovery during CLI boss failed: %s", exc)
    if found is not None and (found.host, found.port) not in attempted:
        second = _boss_attempt(identity, peer, found.host, found.port)
        if first is None or second.success or second.verified:
            return _report_boss(peer, second)
        return _report_boss(peer, first)
    if first is not None:
        return _report_boss(peer, first)
    print(f"{peer.name}：手机不在线，未能找到它的局域网地址。", file=sys.stderr)
    return _EXIT_OFFLINE


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phonelock",
        description="在局域网内用电脑锁定已配对的安卓手机。不带子命令时启动托盘应用。",
    )
    parser.add_argument("--tray", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--show", action="store_true", help="启动时打开托盘面板（默认只显示托盘图标）")
    parser.add_argument("--debug", action="store_true", help="把调试日志写到 stderr")
    parser.add_argument("--version", action="version", version=f"PhoneLock {__version__}")
    subcommands = parser.add_subparsers(dest="command")
    subcommands.add_parser("lock", help="立即锁定当前目标手机（可用于手动绑定快捷键）")
    subcommands.add_parser("swipe", help="让当前目标手机下滑一次（下一个短视频）")
    subcommands.add_parser("boss", help="老板键：回桌面；在桌面时返回上一个应用")
    subcommands.add_parser("status", help="显示已配对手机、当前目标和在线情况")
    return parser


def _ensure_utf8_streams() -> None:
    """Keep Chinese CLI output printable when stdout/stderr are redirected."""

    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        encoding = (getattr(stream, "encoding", "") or "").replace("-", "").lower()
        if encoding == "utf8":
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "lock":
        return cmd_lock()
    if args.command == "swipe":
        return cmd_swipe()
    if args.command == "boss":
        return cmd_boss()
    if args.command == "status":
        return cmd_status()
    from .app import run_gui

    return run_gui(show_window=bool(args.show), debug=bool(args.debug), tray=bool(args.tray))


if __name__ == "__main__":
    raise SystemExit(main())
