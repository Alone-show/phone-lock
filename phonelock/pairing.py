"""Pairing handshake (both initiator and responder sides)."""

from __future__ import annotations

import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric import ec

from .codec import recv_frame, send_frame
from .constants import (
    CONTROL_PORT,
    KIND_PC,
    NONCE_BYTES,
    PAIR_CONNECT_TIMEOUT,
    PAIR_TIMEOUT,
)
from .crypto import (
    build_pair_transcript,
    confirm_mac,
    derive_pair_material,
    ecdh,
    load_peer_public_key,
    new_ephemeral_key,
    public_key_der,
    random_bytes,
    signature_matches,
)
from .errors import FrameError, PairError, ProtocolError
from .wire import b64d, b64e, clip_utf8, valid_device_id, valid_kind, valid_name

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeviceIdentity:
    device_id: str
    name: str
    kind: str = KIND_PC
    port: int = CONTROL_PORT

    def validated(self) -> DeviceIdentity:
        if not valid_device_id(self.device_id):
            raise ValueError("invalid local device_id")
        if not valid_kind(self.kind):
            raise ValueError("invalid local device kind")
        if not valid_name(clip_utf8(self.name)):
            raise ValueError("invalid local device name")
        if not 1 <= int(self.port) <= 65535:
            raise ValueError("invalid local control port")
        return DeviceIdentity(self.device_id, clip_utf8(self.name), self.kind, int(self.port))


@dataclass(frozen=True)
class PeerInfo:
    device_id: str
    name: str
    kind: str


@dataclass(frozen=True)
class PairPrompt:
    peer: PeerInfo
    sas: str
    direction: str  # "initiated" (this device started pairing) or "incoming"


@dataclass(frozen=True)
class PairSuccess:
    peer: PeerInfo
    pair_key: bytes
    sas: str
    direction: str
    host: str | None = None
    port: int | None = None


@dataclass(frozen=True)
class PairOutcome:
    ok: bool
    success: PairSuccess | None = None
    error: str | None = None


ConfirmFn = Callable[[PairPrompt], bool]


@dataclass(frozen=True)
class _ParsedHello:
    peer: PeerInfo
    eph_pub: bytes
    nonce: bytes

    def fields(self) -> tuple[str, str, str, bytes, bytes]:
        return (self.peer.device_id, self.peer.name, self.peer.kind, self.eph_pub, self.nonce)


def _new_hello(identity: DeviceIdentity) -> tuple[ec.EllipticCurvePrivateKey, dict[str, object], _ParsedHello]:
    key = new_ephemeral_key()
    pub = public_key_der(key)
    nonce = random_bytes()
    parsed = _ParsedHello(PeerInfo(identity.device_id, identity.name, identity.kind), pub, nonce)
    message: dict[str, object] = {
        "v": 1,
        "type": "pair_hello",
        "device_id": identity.device_id,
        "name": identity.name,
        "kind": identity.kind,
        "eph_pub": b64e(pub),
        "nonce": b64e(nonce),
    }
    return key, message, parsed


def _parse_hello(message: dict[str, object], own_id: str) -> _ParsedHello:
    if message.get("type") != "pair_hello":
        raise PairError("protocol_error")
    device_id = message.get("device_id")
    name = message.get("name")
    kind = message.get("kind")
    if not valid_device_id(device_id) or not valid_name(name) or not valid_kind(kind):
        raise PairError("protocol_error")
    if device_id == own_id:
        raise PairError("self_pair")
    try:
        eph_pub = b64d(message.get("eph_pub"), field="eph_pub")
        nonce = b64d(message.get("nonce"), field="nonce")
    except ValueError as exc:
        raise PairError("protocol_error") from exc
    if len(nonce) != NONCE_BYTES or not 1 <= len(eph_pub) <= 512:
        raise PairError("protocol_error")
    load_peer_public_key(eph_pub)
    return _ParsedHello(PeerInfo(str(device_id), str(name), str(kind)), eph_pub, nonce)


def _set_remaining_timeout(sock: socket.socket, deadline: float, cap: float | None = None) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("pairing session timed out")
    sock.settimeout(min(remaining, cap) if cap is not None else remaining)


def _safe_send(sock: socket.socket, message: dict[str, object]) -> None:
    try:
        send_frame(sock, message)
    except OSError:
        pass


def _drain_before_close(sock: socket.socket) -> None:
    """Half-close and briefly drain so Windows does not reset a rejection.

    Winsock sends RST when a socket is closed with unread data in its receive
    buffer. Without draining, the peer can lose the final pair_reject frame and
    report "closed" instead of "peer_declined".
    """

    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        return
    try:
        original_timeout = sock.gettimeout()
    except OSError:
        original_timeout = None
    deadline = time.monotonic() + 0.25
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(0.05, max(0.01, remaining)))
            try:
                data = sock.recv(4096)
            except (OSError, TimeoutError):
                break
            if not data:
                break
    finally:
        try:
            sock.settimeout(original_timeout)
        except OSError:
            pass


def _reject(sock: socket.socket, reason: str) -> None:
    _safe_send(sock, {"v": 1, "type": "pair_reject", "reason": reason[:32] or "declined"})
    _drain_before_close(sock)


def _peer_reject_reason(message: dict[str, object]) -> str:
    reason = message.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "declined"
    reason = reason[:32]
    return "peer_declined" if reason == "declined" else reason


def _call_confirm(confirm: ConfirmFn, prompt: PairPrompt) -> bool:
    try:
        return bool(confirm(prompt))
    except Exception:
        log.exception("pairing confirmation callback failed")
        return False


def _make_material(
    private_key: ec.EllipticCurvePrivateKey,
    own: _ParsedHello,
    peer: _ParsedHello,
    initiator_is_self: bool,
) -> tuple[bytes, str, bytes]:
    shared = ecdh(private_key, peer.eph_pub)
    if initiator_is_self:
        transcript = build_pair_transcript(own.fields(), peer.fields())
        nonce_i, nonce_r = own.nonce, peer.nonce
    else:
        transcript = build_pair_transcript(peer.fields(), own.fields())
        nonce_i, nonce_r = peer.nonce, own.nonce
    material = derive_pair_material(shared, nonce_i, nonce_r, transcript)
    return material.pair_key, material.sas, material.transcript_hash


def pair_initiate(
    host: str,
    port: int,
    identity: DeviceIdentity,
    confirm: ConfirmFn,
    *,
    timeout: float = PAIR_TIMEOUT,
    connect_timeout: float = PAIR_CONNECT_TIMEOUT,
) -> PairOutcome:
    """Open a TCP connection and act as the pairing initiator."""
    identity = identity.validated()
    deadline = time.monotonic() + timeout
    try:
        sock = socket.create_connection((host, int(port)), timeout=min(connect_timeout, timeout))
    except TimeoutError:
        return PairOutcome(False, error="timeout")
    except OSError:
        return PairOutcome(False, error="unreachable")

    with sock:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            private_key, own_message, own = _new_hello(identity)
            _set_remaining_timeout(sock, deadline, 10.0)
            send_frame(sock, own_message)

            _set_remaining_timeout(sock, deadline, 15.0)
            message = recv_frame(sock)
            if message.get("type") == "pair_reject":
                return PairOutcome(False, error=_peer_reject_reason(message))
            peer = _parse_hello(message, identity.device_id)

            pair_key, sas, transcript_hash = _make_material(private_key, own, peer, True)
            prompt = PairPrompt(peer.peer, sas, "initiated")
            if not _call_confirm(confirm, prompt):
                _reject(sock, "declined")
                return PairOutcome(False, error="declined")
            if time.monotonic() >= deadline:
                _reject(sock, "timeout")
                return PairOutcome(False, error="timeout")

            _set_remaining_timeout(sock, deadline)
            send_frame(
                sock,
                {"v": 1, "type": "pair_confirm", "mac": b64e(confirm_mac(pair_key, transcript_hash))},
            )
            _set_remaining_timeout(sock, deadline)
            reply = recv_frame(sock)
            if reply.get("type") == "pair_reject":
                return PairOutcome(False, error=_peer_reject_reason(reply))
            if reply.get("type") != "pair_confirm":
                _reject(sock, "protocol_error")
                return PairOutcome(False, error="protocol_error")
            try:
                received = b64d(reply.get("mac"), field="mac")
            except ValueError:
                _reject(sock, "protocol_error")
                return PairOutcome(False, error="protocol_error")
            if not signature_matches(confirm_mac(pair_key, transcript_hash), received):
                _reject(sock, "auth_failed")
                return PairOutcome(False, error="auth_failed")
            return PairOutcome(
                True,
                success=PairSuccess(peer.peer, pair_key, sas, "initiated", host, int(port)),
            )
        except TimeoutError:
            return PairOutcome(False, error="timeout")
        except (FrameError, ProtocolError):
            _reject(sock, "protocol_error")
            return PairOutcome(False, error="protocol_error")
        except PairError as exc:
            _reject(sock, exc.reason)
            return PairOutcome(False, error=exc.reason)
        except (ConnectionError, OSError):
            return PairOutcome(False, error="closed")


def pair_respond(
    conn: socket.socket,
    identity: DeviceIdentity,
    confirm: ConfirmFn,
    *,
    available: bool = True,
    timeout: float = PAIR_TIMEOUT,
) -> PairOutcome:
    """Run the responder side over an already accepted connection."""
    identity = identity.validated()
    deadline = time.monotonic() + timeout
    with conn:
        try:
            try:
                peer_host = str(conn.getpeername()[0])
            except OSError:
                peer_host = ""
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _set_remaining_timeout(conn, deadline, 15.0)
            first = recv_frame(conn)
            if first.get("type") != "pair_hello":
                _reject(conn, "protocol_error")
                return PairOutcome(False, error="protocol_error")
            if not available:
                _reject(conn, "not_available")
                return PairOutcome(False, error="not_available")
            peer = _parse_hello(first, identity.device_id)

            private_key, own_message, own = _new_hello(identity)
            _set_remaining_timeout(conn, deadline, 10.0)
            send_frame(conn, own_message)

            pair_key, sas, transcript_hash = _make_material(private_key, own, peer, False)
            prompt = PairPrompt(peer.peer, sas, "incoming")
            if not _call_confirm(confirm, prompt):
                _reject(conn, "declined")
                return PairOutcome(False, error="declined")
            if time.monotonic() >= deadline:
                _reject(conn, "timeout")
                return PairOutcome(False, error="timeout")

            _set_remaining_timeout(conn, deadline)
            send_frame(
                conn,
                {"v": 1, "type": "pair_confirm", "mac": b64e(confirm_mac(pair_key, transcript_hash))},
            )
            _set_remaining_timeout(conn, deadline)
            reply = recv_frame(conn)
            if reply.get("type") == "pair_reject":
                return PairOutcome(False, error=_peer_reject_reason(reply))
            if reply.get("type") != "pair_confirm":
                _reject(conn, "protocol_error")
                return PairOutcome(False, error="protocol_error")
            try:
                received = b64d(reply.get("mac"), field="mac")
            except ValueError:
                _reject(conn, "protocol_error")
                return PairOutcome(False, error="protocol_error")
            if not signature_matches(confirm_mac(pair_key, transcript_hash), received):
                _reject(conn, "auth_failed")
                return PairOutcome(False, error="auth_failed")
            return PairOutcome(
                True,
                success=PairSuccess(
                    peer.peer,
                    pair_key,
                    sas,
                    "incoming",
                    peer_host or None,
                    CONTROL_PORT,
                ),
            )
        except TimeoutError:
            return PairOutcome(False, error="timeout")
        except (FrameError, ProtocolError):
            _reject(conn, "protocol_error")
            return PairOutcome(False, error="protocol_error")
        except PairError as exc:
            _reject(conn, exc.reason)
            return PairOutcome(False, error=exc.reason)
        except (ConnectionError, OSError):
            return PairOutcome(False, error="closed")
