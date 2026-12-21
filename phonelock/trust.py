"""Storage of paired peers and their pairwise keys."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError
from .pairing import PairSuccess
from .paths import trust_file
from .storage import atomic_write_json, read_json
from .wire import b64d, b64e, valid_device_id, valid_kind, valid_name


@dataclass(frozen=True)
class TrustedPeer:
    device_id: str
    name: str
    kind: str
    pair_key: bytes
    paired_at: float
    last_host: str | None = None
    last_port: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "kind": self.kind,
            "pair_key": b64e(self.pair_key),
            "paired_at": self.paired_at,
            "last_host": self.last_host,
            "last_port": self.last_port,
        }

    def with_address(self, host: str, port: int) -> TrustedPeer:
        return TrustedPeer(
            self.device_id,
            self.name,
            self.kind,
            self.pair_key,
            self.paired_at,
            host,
            int(port),
        )


def _parse_peer(raw: object) -> TrustedPeer:
    if not isinstance(raw, dict):
        raise ConfigError("trust.json 中的记录不是对象")
    device_id = raw.get("device_id")
    name = raw.get("name")
    kind = raw.get("kind")
    paired_at = raw.get("paired_at")
    last_host = raw.get("last_host")
    last_port = raw.get("last_port")
    if not valid_device_id(device_id) or not valid_name(name) or not valid_kind(kind):
        raise ConfigError("trust.json 中的设备信息无效")
    try:
        pair_key = b64d(raw.get("pair_key"), field="pair_key")
    except ValueError as exc:
        raise ConfigError("trust.json 中的配对密钥编码无效") from exc
    if len(pair_key) != 32:
        raise ConfigError("trust.json 中的配对密钥长度无效")
    if not isinstance(paired_at, (int, float)) or isinstance(paired_at, bool):
        paired_at = time.time()
    if last_host is not None and not isinstance(last_host, str):
        last_host = None
    if not isinstance(last_port, int) or isinstance(last_port, bool) or not 1 <= last_port <= 65535:
        last_port = None
    if last_host is None:
        last_port = None
    return TrustedPeer(
        device_id=str(device_id),
        name=str(name),
        kind=str(kind),
        pair_key=pair_key,
        paired_at=float(paired_at),
        last_host=last_host,
        last_port=last_port,
    )


class TrustStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or trust_file()
        self._lock = threading.RLock()
        self._peers: dict[str, TrustedPeer] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = read_json(self.path)
        except (OSError, ValueError) as exc:
            raise ConfigError(f"无法读取 {self.path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ConfigError(f"{self.path} 的版本无效")
        entries = data.get("peers")
        if not isinstance(entries, list):
            raise ConfigError(f"{self.path} 的 peers 无效")
        peers = [_parse_peer(entry) for entry in entries]
        self._peers = {peer.device_id: peer for peer in peers}

    def _write(self, peers: dict[str, TrustedPeer]) -> None:
        payload = {"version": 1, "peers": [peers[key].to_dict() for key in sorted(peers)]}
        try:
            atomic_write_json(self.path, payload, mode=0o600)
        except OSError as exc:
            raise ConfigError(f"无法写入 {self.path}: {exc}") from exc

    def peers(self) -> list[TrustedPeer]:
        with self._lock:
            return sorted(self._peers.values(), key=lambda p: (p.name.lower(), p.device_id))

    def get(self, device_id: str) -> TrustedPeer | None:
        with self._lock:
            return self._peers.get(device_id)

    def upsert(self, success: PairSuccess) -> TrustedPeer:
        if success.peer.kind != "phone":
            raise ValueError("desktop trust store only accepts phones")
        if len(success.pair_key) != 32:
            raise ValueError("invalid pair key")
        with self._lock:
            old = self._peers.get(success.peer.device_id)
            peer = TrustedPeer(
                device_id=success.peer.device_id,
                name=success.peer.name,
                kind=success.peer.kind,
                pair_key=success.pair_key,
                paired_at=time.time(),
                last_host=success.host or (old.last_host if old else None),
                last_port=success.port or (old.last_port if old else None),
            )
            updated = dict(self._peers)
            updated[peer.device_id] = peer
            self._write(updated)
            self._peers = updated
            return peer

    def remove(self, device_id: str) -> bool:
        with self._lock:
            if device_id not in self._peers:
                return False
            updated = dict(self._peers)
            del updated[device_id]
            self._write(updated)
            self._peers = updated
            return True

    def set_last_address(self, device_id: str, host: str, port: int) -> bool:
        with self._lock:
            peer = self._peers.get(device_id)
            if peer is None or not 1 <= int(port) <= 65535:
                return False
            if peer.last_host == host and peer.last_port == int(port):
                return False
            updated_peer = peer.with_address(host, int(port))
            updated = dict(self._peers)
            updated[device_id] = updated_peer
            self._write(updated)
            self._peers = updated
            return True
