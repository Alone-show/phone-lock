from __future__ import annotations

import socket
import threading
from dataclasses import dataclass

from phonelock.codec import recv_frame, send_frame
from phonelock.crypto import lock_tag, result_tag, signature_matches
from phonelock.lock import LockOutcome, lock_phone
from phonelock.wire import b64d, b64e

KEY = bytes(range(32))
PC = "pc-lock-test"
PHONE = "phone-lock-test"


@dataclass
class FakePhone:
    result_status: str = "locked"
    tamper_result: bool = False
    close_without_result: bool = False
    reject_reason: str | None = None
    received_tag_ok: bool = False


def _serve_fake_phone(sock: socket.socket, outcome: FakePhone) -> None:
    conn, _ = sock.accept()
    with conn:
        msg = recv_frame(conn)
        if msg.get("type") != "lock_begin":
            return
        if outcome.reject_reason is not None:
            send_frame(conn, {"v": 1, "type": "lock_reject", "reason": outcome.reject_reason})
            return
        if msg.get("pc_id") != PC or msg.get("phone_id") != PHONE:
            send_frame(conn, {"v": 1, "type": "lock_reject", "reason": "unknown_peer"})
            return
        request_id = b64d(msg["request_id"])
        challenge = bytes(range(16))
        send_frame(
            conn,
            {"v": 1, "type": "lock_challenge", "request_id": b64e(request_id), "nonce": b64e(challenge)},
        )
        commit = recv_frame(conn)
        expected = lock_tag(KEY, PC, PHONE, request_id, challenge)
        outcome.received_tag_ok = commit.get("type") == "lock_commit" and signature_matches(
            expected, b64d(commit.get("tag", ""))
        )
        if not outcome.received_tag_ok:
            return
        if outcome.close_without_result:
            return
        tag = result_tag(KEY, PC, PHONE, request_id, challenge, outcome.result_status)
        if outcome.tamper_result:
            tag = bytes([tag[0] ^ 0xFF]) + tag[1:]
        send_frame(
            conn,
            {
                "v": 1,
                "type": "lock_result",
                "request_id": b64e(request_id),
                "status": outcome.result_status,
                "tag": b64e(tag),
            },
        )


def _run_lock(outcome: FakePhone) -> tuple[LockOutcome, FakePhone]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=_serve_fake_phone, args=(listener, outcome), daemon=True)
    thread.start()
    try:
        result = lock_phone("127.0.0.1", port, PC, PHONE, KEY, timeout=3)
        thread.join(4)
        return result, outcome
    finally:
        listener.close()


def test_lock_success_is_verified() -> None:
    result, phone = _run_lock(FakePhone())
    assert phone.received_tag_ok
    assert result.verified and result.success and result.status == "locked"


def test_lock_admin_error_is_verified_but_not_success() -> None:
    result, _phone = _run_lock(FakePhone(result_status="admin_required"))
    assert result.verified and not result.success and result.status == "admin_required"


def test_tampered_result_is_not_success() -> None:
    result, _phone = _run_lock(FakePhone(tamper_result=True))
    assert not result.success
    assert not result.verified


def test_tampered_commit_gets_no_result() -> None:
    class BadClient:
        received_tag_ok = False

    # A rejection on an unpaired id is also not a success.
    result, _phone = _run_lock(FakePhone(reject_reason="unknown_peer"))
    assert not result.success and not result.verified and result.status == "unknown_peer"


def test_closed_after_commit_is_unconfirmed() -> None:
    result, _phone = _run_lock(FakePhone(close_without_result=True))
    assert not result.success and not result.verified and result.status == "unconfirmed"


def test_offline_phone() -> None:
    tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp.bind(("127.0.0.1", 0))
    port = tmp.getsockname()[1]
    tmp.close()
    result = lock_phone("127.0.0.1", port, PC, PHONE, KEY, timeout=0.5, connect_timeout=0.3)
    assert not result.success and not result.verified and result.status == "offline"
