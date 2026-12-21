"""UDP multicast/broadcast discovery of nearby PhoneLock devices."""

from __future__ import annotations

import json
import logging
import socket
import struct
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
from .pairing import DeviceIdentity
from .wire import valid_device_id, valid_kind, valid_name

log = logging.getLogger(__name__)

_MAX_ANNOUNCE_BYTES = 2048
_SIOCGIFADDR = 0x8915
_SIOCGIFBRDADDR = 0x8919
_SIOCGIFFLAGS = 0x8913
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8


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


def _ifreq(name: str) -> bytes:
    return struct.pack("256s", name.encode("utf-8")[:15])


def ipv4_interfaces() -> list[tuple[str, str, str | None]]:
    """Best-effort Linux IPv4 interface list: (name, address, broadcast)."""
    result: list[tuple[str, str, str | None]] = []
    try:
        import fcntl

        probes: list[tuple[str, socket.socket]] = []
        try:
            for _index, name in socket.if_nameindex():
                if not name or name == "lo":
                    continue
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probes.append((name, probe))
            for name, probe in probes:
                try:
                    flags = struct.unpack_from("H", fcntl.ioctl(probe.fileno(), _SIOCGIFFLAGS, _ifreq(name)), 16)[0]
                    if not flags & _IFF_UP or flags & _IFF_LOOPBACK:
                        continue
                    address = socket.inet_ntoa(
                        fcntl.ioctl(probe.fileno(), _SIOCGIFADDR, _ifreq(name))[20:24]
                    )
                    broadcast: str | None
                    try:
                        broadcast = socket.inet_ntoa(
                            fcntl.ioctl(probe.fileno(), _SIOCGIFBRDADDR, _ifreq(name))[20:24]
                        )
                    except OSError:
                        broadcast = None
                    result.append((name, address, broadcast))
                except OSError:
                    continue
        finally:
            for _name, probe in probes:
                probe.close()
    except (ImportError, OSError):
        pass
    return result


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
    ) -> None:
        self.identity = identity.validated()
        self.port = int(port)
        self.group = group
        self.announce_interval = announce_interval
        self.peer_timeout = peer_timeout
        self.on_peer = on_peer
        self.bound_port = 0
        self._listener: socket.socket | None = None
        self._sender: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._peers: dict[str, Peer] = {}
        self._interfaces: list[tuple[str, str, str | None]] = []

    def start(self) -> None:
        if self._listener is not None:
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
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
        self._interfaces = ipv4_interfaces()

        joined = 0
        for _name, address, _broadcast in self._interfaces:
            try:
                mreq = socket.inet_aton(self.group) + socket.inet_aton(address)
                listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                joined += 1
            except OSError:
                continue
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
        while not self._stop.is_set():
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
