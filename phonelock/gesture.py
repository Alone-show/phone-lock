"""Computer-side short-video swipe request (challenge-response over TCP)."""

from __future__ import annotations

import socket
import time
from dataclasses import dataclass

from .codec import recv_frame, send_frame
from .constants import LOCK_CONNECT_TIMEOUT, LOCK_TIMEOUT, NONCE_BYTES
from .crypto import gesture_result_tag, gesture_tag, random_bytes, signature_matches
from .errors import ProtocolError
from .wire import b64d, b64e, valid_device_id

SWIPE_UP = "swipe_up"
BOSS_TOGGLE = "boss_toggle"
SUPPORTED_ACTIONS = frozenset({SWIPE_UP, BOSS_TOGGLE})
VERIFIED_RESULT_STATUSES = frozenset(
    {
        "swiped",
        "went_home",
        "resumed",
        "no_previous_app",
        "launch_failed",
        "action_failed",
        "accessibility_required",
        "gesture_failed",
    }
)
SUCCESS_STATUSES = frozenset({"swiped", "went_home", "resumed"})


@dataclass(frozen=True)
class GestureOutcome:
    status: str
    verified: bool

    @property
    def success(self) -> bool:
        return self.verified and self.status in SUCCESS_STATUSES


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("gesture request timed out")
    return remaining


def gesture_phone(
    host: str,
    port: int,
    pc_id: str,
    phone_id: str,
    pair_key: bytes,
    *,
    gesture: str = SWIPE_UP,
    timeout: float = LOCK_TIMEOUT,
    connect_timeout: float = LOCK_CONNECT_TIMEOUT,
) -> GestureOutcome:
    """Ask a paired phone to perform one authenticated device action."""
    if not valid_device_id(pc_id) or not valid_device_id(phone_id):
        return GestureOutcome("invalid_arguments", False)
    if len(pair_key) != 32 or gesture not in SUPPORTED_ACTIONS:
        return GestureOutcome("invalid_arguments", False)

    deadline = time.monotonic() + timeout
    try:
        sock = socket.create_connection((host, int(port)), timeout=min(connect_timeout, timeout))
    except TimeoutError:
        return GestureOutcome("offline", False)
    except OSError:
        return GestureOutcome("offline", False)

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
                    "type": "gesture_begin",
                    "pc_id": pc_id,
                    "phone_id": phone_id,
                    "request_id": b64e(request_id),
                    "gesture": gesture,
                },
            )

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "gesture_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return GestureOutcome(reason, False)
            if message.get("type") != "gesture_challenge":
                return GestureOutcome("malformed", False)
            seen_id = b64d(message.get("request_id"), field="request_id")
            challenge = b64d(message.get("nonce"), field="nonce")
            if seen_id != request_id or len(challenge) != NONCE_BYTES:
                return GestureOutcome("malformed", False)

            tag = gesture_tag(pair_key, pc_id, phone_id, request_id, challenge, gesture)
            sock.settimeout(_remaining(deadline))
            send_frame(
                sock,
                {
                    "v": 1,
                    "type": "gesture_commit",
                    "request_id": b64e(request_id),
                    "tag": b64e(tag),
                },
            )
            commit_sent = True

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "gesture_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return GestureOutcome(reason, False)
            if message.get("type") != "gesture_result":
                return GestureOutcome("malformed", False)
            if b64d(message.get("request_id"), field="request_id") != request_id:
                return GestureOutcome("malformed", False)
            if message.get("gesture") != gesture:
                return GestureOutcome("malformed", False)
            status = message.get("status")
            if not isinstance(status, str) or status not in VERIFIED_RESULT_STATUSES:
                return GestureOutcome("malformed", False)
            received_tag = b64d(message.get("tag"), field="tag")
            expected_tag = gesture_result_tag(
                pair_key,
                pc_id,
                phone_id,
                request_id,
                challenge,
                gesture,
                status,
            )
            if not signature_matches(expected_tag, received_tag):
                return GestureOutcome("unconfirmed", False)
            return GestureOutcome(status, True)
        except ProtocolError:
            return GestureOutcome("malformed", False)
        except ValueError:
            return GestureOutcome("malformed", False)
        except TimeoutError:
            return GestureOutcome("unconfirmed" if commit_sent else "offline", False)
        except OSError:
            return GestureOutcome("unconfirmed" if commit_sent else "offline", False)
        except Exception:  # noqa: BLE001 - a malformed peer must never crash the worker
            return GestureOutcome("unconfirmed" if commit_sent else "malformed", False)


def boss_toggle_phone(
    host: str,
    port: int,
    pc_id: str,
    phone_id: str,
    pair_key: bytes,
    *,
    timeout: float = LOCK_TIMEOUT,
    connect_timeout: float = LOCK_CONNECT_TIMEOUT,
) -> GestureOutcome:
    return gesture_phone(
        host,
        port,
        pc_id,
        phone_id,
        pair_key,
        gesture=BOSS_TOGGLE,
        timeout=timeout,
        connect_timeout=connect_timeout,
    )
