"""UDP multicast/broadcast discovery of nearby PhoneLock devices."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .constants import (
    ANNOUNCE_INTERVAL,
    DISCOVERY_PORT,
    KIND_PC,
    KIND_PHONE,
    MULTICAST_GROUP,
    PEER_TIMEOUT,
    PROTOCOL_VERSION,
)
from .errors import DiscoveryError
from .netif import InterfaceInfo, ipv4_interfaces, normalize_interfaces
from .pairing import DeviceIdentity
from .wire import valid_device_id, valid_kind, valid_name

log = logging.getLogger(__name__)

_MAX_ANNOUNCE_BYTES = 2048
INTERFACE_REFRESH_INTERVAL = 15.0


@dataclass(frozen=True)
class Peer:
    device_id: str
    name: str
    kind: str
    host: str
    port: int
    last_seen: float


def build_announce(identity: DeviceIdentity) -> bytes:
    identity = identity.validated()
    message = {
        "v": PROTOCOL_VERSION,
        "type": "announce",
        "device_id": identity.device_id,
        "name": identity.name,
        "kind": identity.kind,
        "port": identity.port,
    }
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_announce(data: bytes, host: str) -> Peer | None:
    """Parse one announcement. Untrusted input never raises."""
    if not data or len(data) > _MAX_ANNOUNCE_BYTES:
        return None
    try:
        message = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(message, dict):
        return None
    if message.get("v") != PROTOCOL_VERSION or message.get("type") != "announce":
        return None
    device_id = message.get("device_id")
    name = message.get("name")
    kind = message.get("kind")
    port = message.get("port")
    if not valid_device_id(device_id) or not valid_name(name) or not valid_kind(kind):
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None
    try:
        socket.inet_aton(host)
    except OSError:
        return None
    return Peer(str(device_id), str(name), str(kind), host, int(port), time.monotonic())


class DiscoveryService:
    """Announce this device and collect announcements from peers."""

    def __init__(
        self,
        identity: DeviceIdentity,
        *,
        port: int = DISCOVERY_PORT,
        group: str = MULTICAST_GROUP,
        announce_interval: float = ANNOUNCE_INTERVAL,
        peer_timeout: float = PEER_TIMEOUT,
        on_peer: Callable[[Peer], None] | None = None,
        interface_refresh: float = INTERFACE_REFRESH_INTERVAL,
    ) -> None:
        self.identity = identity.validated()
        self.port = int(port)
        self.group = group
        self.announce_interval = announce_interval
        self.peer_timeout = peer_timeout
        self.on_peer = on_peer
        self.interface_refresh = max(0.0, float(interface_refresh))
        self.bound_port = 0
        self._listener: socket.socket | None = None
        self._sender: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._peers: dict[str, Peer] = {}
        self._interfaces: list[InterfaceInfo] = []

    def start(self) -> None:
        if self._listener is not None:
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Windows and POSIX both benefit from sharing UDP discovery with the
        # short-lived CLI listener while the GUI is running.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            listener.bind(("", self.port))
            listener.settimeout(0.25)
        except OSError as exc:
            listener.close()
            raise DiscoveryError(f"cannot bind UDP {self.port}: {exc}") from exc
        self.bound_port = int(listener.getsockname()[1])
        self._listener = listener

        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        except OSError:
            pass
        self._sender = sender
        self._interfaces = normalize_interfaces(ipv4_interfaces())

        joined = self._join_multicast(self._interfaces)
        if joined == 0:
            try:
                mreq = socket.inet_aton(self.group) + socket.inet_aton("0.0.0.0")
                listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError as exc:
                listener.close()
                sender.close()
                self._listener = None
                self._sender = None
                raise DiscoveryError(f"cannot join multicast group: {exc}") from exc

        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="phonelock-discovery", daemon=True)
        self._thread.start()

    def _join_multicast(self, interfaces: list[InterfaceInfo]) -> int:
        listener = self._listener
        if listener is None:
            return 0
        joined = 0
        for _name, address, _broadcast in interfaces:
            try:
                mreq = socket.inet_aton(self.group) + socket.inet_aton(address)
                listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                joined += 1
            except OSError:
                continue
        return joined

    def _refresh_interfaces(self) -> None:
        fresh = normalize_interfaces(ipv4_interfaces())
        if fresh == self._interfaces:
            return
        log.debug("discovery interfaces changed: %s", fresh)
        self._interfaces = fresh
        if fresh:
            self._join_multicast(fresh)

    def _send_announcement(self) -> None:
        sender = self._sender
        if sender is None:
            return
        data = build_announce(self.identity)
        targets: set[tuple[str, int]] = {(self.group, self.port)}
        for _name, _address, broadcast in self._interfaces:
            if broadcast:
                targets.add((broadcast, self.port))
        for address, port in targets:
            try:
                if address == self.group:
                    for _ifname, ifaddr, _br in self._interfaces:
                        try:
                            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ifaddr))
                        except OSError:
                            continue
                        sender.sendto(data, (address, port))
                    if not self._interfaces:
                        sender.sendto(data, (address, port))
                else:
                    sender.sendto(data, (address, port))
            except OSError:
                continue
        # Explicit broadcast is a useful fallback when multicast is filtered.
        try:
            sender.sendto(data, ("255.255.255.255", self.port))
        except OSError:
            pass

    def _run(self) -> None:
        assert self._listener is not None
        next_announce = 0.0
        next_refresh = (
            time.monotonic() + self.interface_refresh if self.interface_refresh > 0 else float("inf")
        )
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_refresh:
                try:
                    self._refresh_interfaces()
                except Exception:
                    log.debug("discovery interface refresh failed", exc_info=True)
                next_refresh = time.monotonic() + self.interface_refresh
                now = time.monotonic()
            if now >= next_announce:
                self._send_announcement()
                next_announce = now + self.announce_interval
            try:
                data, address = self._listener.recvfrom(4096)
            except TimeoutError:
                self._prune(now)
                continue
            except OSError:
                break
            peer = parse_announce(data, address[0])
            if peer is None or peer.device_id == self.identity.device_id:
                continue
            with self._lock:
                self._peers[peer.device_id] = peer
            if self.on_peer is not None:
                try:
                    self.on_peer(peer)
                except Exception:
                    log.exception("discovery callback failed")
            self._prune(time.monotonic())

    def _prune(self, now: float) -> None:
        with self._lock:
            stale = [key for key, peer in self._peers.items() if now - peer.last_seen > self.peer_timeout]
            for key in stale:
                self._peers.pop(key, None)

    def snapshot(self) -> list[Peer]:
        now = time.monotonic()
        self._prune(now)
        with self._lock:
            peers = list(self._peers.values())
        return sorted(peers, key=lambda p: (p.kind, p.name.lower(), p.device_id))

    def stop(self) -> None:
        self._stop.set()
        for sock in (self._listener, self._sender):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._listener = None
        self._sender = None
        self._thread = None
        with self._lock:
            self._peers.clear()


def discover_once(identity: DeviceIdentity, wait: float = 1.5, *, port: int = DISCOVERY_PORT) -> list[Peer]:
    """Listen for a short period and return nearby peers (used by the CLI)."""
    service = DiscoveryService(identity, port=port)
    service.start()
    try:
        time.sleep(max(0.1, wait))
        return service.snapshot()
    finally:
        service.stop()


def peer_kind_label(kind: str) -> str:
    if kind == KIND_PHONE:
        return "手机"
    if kind == KIND_PC:
        return "电脑"
    return "设备"