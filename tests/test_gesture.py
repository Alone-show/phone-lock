from __future__ import annotations

import socket
import threading
from dataclasses import dataclass

from phonelock.codec import recv_frame, send_frame
from phonelock.crypto import gesture_result_tag, gesture_tag, signature_matches
from phonelock.gesture import GestureOutcome, gesture_phone
from phonelock.wire import b64d, b64e

KEY = bytes(range(32))
PC = "pc-gesture-test"
PHONE = "phone-gesture-test"
GESTURE = "swipe_up"


@dataclass
class FakePhone:
    result_status: str = "swiped"
    tamper_result: bool = False
    close_without_result: bool = False
    reject_reason: str | None = None
    received_tag_ok: bool = False
    received_gesture: str | None = None


def _serve_fake_phone(sock: socket.socket, outcome: FakePhone) -> None:
    conn, _ = sock.accept()
    with conn:
        msg = recv_frame(conn)
        if msg.get("type") != "gesture_begin":
            return
        outcome.received_gesture = msg.get("gesture")
        if outcome.reject_reason is not None:
            send_frame(conn, {"v": 1, "type": "gesture_reject", "reason": outcome.reject_reason})
            return
        if msg.get("pc_id") != PC or msg.get("phone_id") != PHONE:
            send_frame(conn, {"v": 1, "type": "gesture_reject", "reason": "unknown_peer"})
            return
        request_id = b64d(msg["request_id"])
        challenge = bytes(range(16))
        send_frame(
            conn,
            {
                "v": 1,
                "type": "gesture_challenge",
                "request_id": b64e(request_id),
                "nonce": b64e(challenge),
            },
        )
        commit = recv_frame(conn)
        expected = gesture_tag(KEY, PC, PHONE, request_id, challenge, GESTURE)
        outcome.received_tag_ok = commit.get("type") == "gesture_commit" and signature_matches(
            expected, b64d(commit.get("tag", ""))
        )
        if not outcome.received_tag_ok:
            return
        if outcome.close_without_result:
            return
        tag = gesture_result_tag(
            KEY, PC, PHONE, request_id, challenge, GESTURE, outcome.result_status
        )
        if outcome.tamper_result:
            tag = bytes([tag[0] ^ 0xFF]) + tag[1:]
        send_frame(
            conn,
            {
                "v": 1,
                "type": "gesture_result",
                "request_id": b64e(request_id),
                "gesture": GESTURE,
                "status": outcome.result_status,
                "tag": b64e(tag),
            },
        )


def _run_gesture(outcome: FakePhone) -> tuple[GestureOutcome, FakePhone]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=_serve_fake_phone, args=(listener, outcome), daemon=True)
    thread.start()
    try:
        result = gesture_phone("127.0.0.1", port, PC, PHONE, KEY, timeout=3)
        thread.join(4)
        return result, outcome
    finally:
        listener.close()


def test_gesture_success_is_verified() -> None:
    result, phone = _run_gesture(FakePhone())
    assert phone.received_tag_ok
    assert phone.received_gesture == GESTURE
    assert result.verified and result.success and result.status == "swiped"


def test_gesture_accessibility_required_is_verified_but_not_success() -> None:
    result, _phone = _run_gesture(FakePhone(result_status="accessibility_required"))
    assert result.verified and not result.success and result.status == "accessibility_required"


def test_gesture_failed_is_verified_but_not_success() -> None:
    result, _phone = _run_gesture(FakePhone(result_status="gesture_failed"))
    assert result.verified and not result.success and result.status == "gesture_failed"


def test_tampered_gesture_result_is_not_success() -> None:
    result, _phone = _run_gesture(FakePhone(tamper_result=True))
    assert not result.success
    assert not result.verified


def test_gesture_rejection_is_not_verified() -> None:
    result, _phone = _run_gesture(FakePhone(reject_reason="unknown_peer"))
    assert not result.success and not result.verified and result.status == "unknown_peer"


def test_gesture_closed_after_commit_is_unconfirmed() -> None:
    result, _phone = _run_gesture(FakePhone(close_without_result=True))
    assert not result.success and not result.verified and result.status == "unconfirmed"


def test_gesture_offline_phone() -> None:
    tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp.bind(("127.0.0.1", 0))
    port = tmp.getsockname()[1]
    tmp.close()
    result = gesture_phone("127.0.0.1", port, PC, PHONE, KEY, timeout=0.5, connect_timeout=0.3)
    assert not result.success and not result.verified and result.status == "offline"
