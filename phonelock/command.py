"""Computer-side authenticated shell-script request."""

from __future__ import annotations

import socket
import time
from dataclasses import dataclass

from .codec import recv_frame, send_frame
from .constants import (
    COMMAND_CONNECT_TIMEOUT,
    COMMAND_MAX_SCRIPT_BYTES,
    COMMAND_TIMEOUT,
    NONCE_BYTES,
)
from .crypto import command_result_tag, command_tag, random_bytes, sha256, signature_matches
from .errors import ProtocolError
from .wire import b64d, b64e, valid_device_id

VERIFIED_RESULT_STATUSES = frozenset(
    {
        "ok",
        "failed",
        "commands_disabled",
        "adb_required",
        "busy",
        "timeout",
        "execution_error",
    }
)


@dataclass(frozen=True)
class CommandOutcome:
    status: str
    exit_code: int
    verified: bool

    @property
    def success(self) -> bool:
        return self.verified and self.status == "ok" and self.exit_code == 0


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("command request timed out")
    return remaining


def validate_script(script: object) -> bytes:
    if not isinstance(script, str):
        raise ValueError("script must be a string")
    raw = script.encode("utf-8")
    if not raw or len(raw) > COMMAND_MAX_SCRIPT_BYTES or not script.strip() or "\x00" in script:
        raise ValueError("script is invalid")
    return raw


def command_phone(
    host: str,
    port: int,
    pc_id: str,
    phone_id: str,
    pair_key: bytes,
    script: str,
    *,
    timeout: float = COMMAND_TIMEOUT,
    connect_timeout: float = COMMAND_CONNECT_TIMEOUT,
) -> CommandOutcome:
    """Ask a paired phone to execute one shell script through loopback ADB."""
    if not valid_device_id(pc_id) or not valid_device_id(phone_id):
        return CommandOutcome("invalid_arguments", -1, False)
    try:
        raw = validate_script(script)
    except (UnicodeError, ValueError):
        return CommandOutcome("invalid_arguments", -1, False)
    if len(pair_key) != 32:
        return CommandOutcome("invalid_arguments", -1, False)
    script_hash = sha256(raw)

    deadline = time.monotonic() + timeout
    try:
        sock = socket.create_connection((host, int(port)), timeout=min(connect_timeout, timeout))
    except (TimeoutError, OSError):
        return CommandOutcome("offline", -1, False)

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
                    "type": "command_begin",
                    "pc_id": pc_id,
                    "phone_id": phone_id,
                    "request_id": b64e(request_id),
                    "script": b64e(raw),
                },
            )

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "command_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return CommandOutcome(reason, -1, False)
            if message.get("type") != "command_challenge":
                return CommandOutcome("malformed", -1, False)
            if b64d(message.get("request_id"), field="request_id") != request_id:
                return CommandOutcome("malformed", -1, False)
            challenge = b64d(message.get("nonce"), field="nonce")
            if len(challenge) != NONCE_BYTES:
                return CommandOutcome("malformed", -1, False)

            tag = command_tag(pair_key, pc_id, phone_id, request_id, challenge, script_hash)
            sock.settimeout(_remaining(deadline))
            send_frame(
                sock,
                {
                    "v": 1,
                    "type": "command_commit",
                    "request_id": b64e(request_id),
                    "tag": b64e(tag),
                },
            )
            commit_sent = True

            sock.settimeout(_remaining(deadline))
            message = recv_frame(sock)
            if message.get("type") == "command_reject":
                reason = message.get("reason")
                reason = reason if isinstance(reason, str) and reason else "rejected"
                return CommandOutcome(reason, -1, False)
            if message.get("type") != "command_result":
                return CommandOutcome("malformed", -1, False)
            if b64d(message.get("request_id"), field="request_id") != request_id:
                return CommandOutcome("malformed", -1, False)
            status = message.get("status")
            exit_code = message.get("exit_code")
            if (
                not isinstance(status, str)
                or status not in VERIFIED_RESULT_STATUSES
                or not isinstance(exit_code, int)
                or isinstance(exit_code, bool)
                or not -1 <= exit_code <= 255
            ):
                return CommandOutcome("malformed", -1, False)
            if status == "ok" and exit_code != 0:
                return CommandOutcome("malformed", -1, False)
            if status == "failed" and exit_code == 0:
                return CommandOutcome("malformed", -1, False)
            if status not in {"ok", "failed"} and exit_code != -1:
                return CommandOutcome("malformed", -1, False)
            received_tag = b64d(message.get("tag"), field="tag")
            expected_tag = command_result_tag(
                pair_key,
                pc_id,
                phone_id,
                request_id,
                challenge,
                script_hash,
                status,
                exit_code,
            )
            if not signature_matches(expected_tag, received_tag):
                return CommandOutcome("unconfirmed", -1, False)
            return CommandOutcome(status, exit_code, True)
        except ProtocolError:
            return CommandOutcome("malformed", -1, False)
        except (ValueError, TypeError):
            return CommandOutcome("malformed", -1, False)
        except TimeoutError:
            return CommandOutcome("unconfirmed" if commit_sent else "offline", -1, False)
        except OSError:
            return CommandOutcome("unconfirmed" if commit_sent else "offline", -1, False)
        except Exception:  # noqa: BLE001 - malformed input must not crash the worker
            return CommandOutcome("unconfirmed" if commit_sent else "malformed", -1, False)
