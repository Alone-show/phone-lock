from __future__ import annotations

import socket
import time

from phonelock.discovery import (
    DiscoveryService,
    Peer,
    build_announce,
    parse_announce,
)
from phonelock.pairing import DeviceIdentity


def test_announce_roundtrip_and_validation() -> None:
    identity = DeviceIdentity("pc-1", "电脑 A", "pc", 53320)
    data = build_announce(identity)
    peer = parse_announce(data, "192.168.1.5")
    assert peer is not None
    assert peer.device_id == "pc-1"
    assert peer.name == "电脑 A"
    assert peer.kind == "pc"
    assert peer.host == "192.168.1.5"
    assert peer.port == 53320

    assert parse_announce(b"not json", "192.168.1.5") is None
    assert parse_announce(data, "not-an-ip") is None
    assert parse_announce(b'{"v":1,"type":"announce","device_id":"x","name":"n","kind":"pc","port":0}', "1.2.3.4") is None
    assert parse_announce(b'{"v":2,"type":"announce","device_id":"x","name":"n","kind":"pc","port":53320}', "1.2.3.4") is None


def _free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def test_two_services_discover_each_other() -> None:
    port = _free_udp_port()
    a = DiscoveryService(
        DeviceIdentity("pc-a", "Computer A", "pc", 53320),
        port=port,
        announce_interval=0.15,
        peer_timeout=2.0,
    )
    b = DiscoveryService(
        DeviceIdentity("phone-b", "Phone B", "phone", 53320),
        port=port,
        announce_interval=0.15,
        peer_timeout=2.0,
    )
    a.start()
    b.start()
    try:
        deadline = time.monotonic() + 4.0
        found_a: list[Peer] = []
        found_b: list[Peer] = []
        while time.monotonic() < deadline:
            found_a = a.snapshot()
            found_b = b.snapshot()
            if any(p.device_id == "phone-b" for p in found_a) and any(p.device_id == "pc-a" for p in found_b):
                break
            time.sleep(0.05)
        assert any(p.device_id == "phone-b" for p in found_a), found_a
        assert any(p.device_id == "pc-a" for p in found_b), found_b
        assert all(p.device_id != "pc-a" for p in found_a)
    finally:
        a.stop()
        b.stop()
