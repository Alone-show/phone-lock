"""Computer-side lock request (challenge-response over TCP)."""

from __future__ import annotations

import socket
import time
from dataclasses import dataclass

from .codec import recv_frame, send_frame
from .constants import LOCK_CONNECT_TIMEOUT, LOCK_TIMEOUT, NONCE_BYTES
from .crypto import lock_tag, random_bytes, result_tag, signature_matches
from .errors import FrameError, ProtocolError
from .wire import b64d, b64e, valid_device_id

VERIFIED_RESULT_STATUSES = frozenset({"locked", "admin_required", "insecure_lock", "system_denied"})


@dataclass(frozen=True)
class LockOutcome:
    status: str
    verified: bool

    @property
    def success(self) -> bool:
        return self.verified and self.status == "locked"


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("lock request timed out")
    return remaining


def lock_phone(
    host: str,
    port: int,
    pc_id: str,
    phone_id: str,
    pair_key: bytes,
    *,
    timeout: float = LOCK_TIMEOUT,
    connect_timeout: float = LOCK_CONNECT_TIMEOUT,
) -> LockOutcome:
    """Ask a paired phone to lock.

    ``verified`` is True only when a cryptographically authenticated reply was
    received.  Calls that may have reached the phone but lacked a verified reply
    return ``unconfirmed`` and must not be shown as a success.
    """
    if not valid_device_id(pc_id) or not valid_device_id(phone_id):
        return LockOutcome("invalid_arguments", False)
    if len(pair_key) != 32:
        return LockOutcome("invalid_arguments", False)

    deadline = time.monotonic() + timeout
    try:
        sock = socket.create_connection((host, int(port)), timeout=min(connect_timeout, timeout))
    except TimeoutError:
        return LockOutcome("offline", False)
    except OSError:
        return LockOutcome("offline", False)

    commit_sent = False
    with sock:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            request_id = random_bytes()
            sock.settimeout(_remaining(deadline))
            send_frame(
                sock,
                {
                    "v": 1,
                    "type": "lock_begin",
                    "pc_id": pc_id,
                    "phone_id": phone_id,
                    "request_id": b64e(request_id),
                },
            )

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "lock_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return LockOutcome(reason, False)
            if message.get("type") != "lock_challenge":
                return LockOutcome("malformed", False)
            seen_id = b64d(message.get("request_id"), field="request_id")
            challenge = b64d(message.get("nonce"), field="nonce")
            if seen_id != request_id or len(challenge) != NONCE_BYTES:
                return LockOutcome("malformed", False)

            tag = lock_tag(pair_key, pc_id, phone_id, request_id, challenge)
            sock.settimeout(_remaining(deadline))
            send_frame(
                sock,
                {"v": 1, "type": "lock_commit", "request_id": b64e(request_id), "tag": b64e(tag)},
            )
            commit_sent = True

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "lock_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return LockOutcome(reason, False)
            if message.get("type") != "lock_result":
                return LockOutcome("malformed", False)
            if b64d(message.get("request_id"), field="request_id") != request_id:
                return LockOutcome("malformed", False)
            status = message.get("status")
            if not isinstance(status, str) or status not in VERIFIED_RESULT_STATUSES:
                return LockOutcome("malformed", False)
            received_tag = b64d(message.get("tag"), field="tag")
            expected = result_tag(pair_key, pc_id, phone_id, request_id, challenge, status)
            if not signature_matches(expected, received_tag):
                return LockOutcome("auth_failed", False)
            return LockOutcome(status, True)
        except TimeoutError:
            return LockOutcome("unconfirmed" if commit_sent else "offline", False)
        except (FrameError, ProtocolError, ValueError):
            return LockOutcome("unconfirmed" if commit_sent else "malformed", False)
        except (ConnectionError, OSError):
            return LockOutcome("unconfirmed" if commit_sent else "offline", False)
