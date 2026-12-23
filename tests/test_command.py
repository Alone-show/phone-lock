from __future__ import annotations

import socket
import threading
from dataclasses import dataclass

from phonelock.codec import recv_frame, send_frame
from phonelock.command import CommandOutcome, command_phone
from phonelock.crypto import command_result_tag, command_tag, sha256, signature_matches
from phonelock.messages import command_message
from phonelock.wire import b64d, b64e

KEY = bytes(range(32))
PC = "pc-command-test"
PHONE = "phone-command-test"
SCRIPT = "am start -n com.example.app/.MainActivity\necho '中文'\n"


@dataclass
class FakePhone:
    status: str = "ok"
    exit_code: int = 0
    tamper_result: bool = False
    close_without_result: bool = False
    reject_reason: str | None = None
    received_tag_ok: bool = False
    received_script: str | None = None


def _serve_fake_phone(sock: socket.socket, outcome: FakePhone) -> None:
    conn, _ = sock.accept()
    with conn:
        begin = recv_frame(conn)
        if begin.get("type") != "command_begin":
            return
        if outcome.reject_reason is not None:
            send_frame(conn, {"v": 1, "type": "command_reject", "reason": outcome.reject_reason})
            return
        if begin.get("pc_id") != PC or begin.get("phone_id") != PHONE:
            send_frame(conn, {"v": 1, "type": "command_reject", "reason": "unknown_peer"})
            return
        raw = b64d(begin.get("script"))
        outcome.received_script = raw.decode("utf-8")
        request_id = b64d(begin["request_id"])
        challenge = bytes(range(16))
        send_frame(
            conn,
            {
                "v": 1,
                "type": "command_challenge",
                "request_id": b64e(request_id),
                "nonce": b64e(challenge),
            },
        )
        commit = recv_frame(conn)
        expected = command_tag(KEY, PC, PHONE, request_id, challenge, sha256(raw))
        outcome.received_tag_ok = commit.get("type") == "command_commit" and signature_matches(
            expected, b64d(commit.get("tag", ""))
        )
        if not outcome.received_tag_ok or outcome.close_without_result:
            return
        tag = command_result_tag(
            KEY,
            PC,
            PHONE,
            request_id,
            challenge,
            sha256(raw),
            outcome.status,
            outcome.exit_code,
        )
        if outcome.tamper_result:
            tag = bytes([tag[0] ^ 0xFF]) + tag[1:]
        send_frame(
            conn,
            {
                "v": 1,
                "type": "command_result",
                "request_id": b64e(request_id),
                "status": outcome.status,
                "exit_code": outcome.exit_code,
                "tag": b64e(tag),
            },
        )


def _run_command(outcome: FakePhone) -> tuple[CommandOutcome, FakePhone]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    thread = threading.Thread(target=_serve_fake_phone, args=(listener, outcome), daemon=True)
    thread.start()
    try:
        result = command_phone("127.0.0.1", port, PC, PHONE, KEY, SCRIPT, timeout=3)
        thread.join(4)
        return result, outcome
    finally:
        listener.close()


def test_command_success_is_verified() -> None:
    result, phone = _run_command(FakePhone())
    assert phone.received_tag_ok and phone.received_script == SCRIPT
    assert result.verified and result.success and result.exit_code == 0


def test_command_nonzero_exit_is_verified_failure() -> None:
    result, _phone = _run_command(FakePhone(status="failed", exit_code=17))
    assert result.verified and not result.success
    assert result.status == "failed" and result.exit_code == 17
    assert "退出码 17" in command_message(result)[1]


def test_command_disabled_is_not_success() -> None:
    result, _phone = _run_command(FakePhone(status="commands_disabled", exit_code=-1))
    assert result.verified and not result.success
    assert result.status == "commands_disabled"


def test_tampered_command_result_is_unconfirmed() -> None:
    result, _phone = _run_command(FakePhone(tamper_result=True))
    assert not result.success and not result.verified
    assert result.status == "unconfirmed"


def test_command_closed_after_commit_is_unconfirmed() -> None:
    result, _phone = _run_command(FakePhone(close_without_result=True))
    assert not result.success and result.status == "unconfirmed"


def test_command_offline_and_invalid_arguments() -> None:
    tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp.bind(("127.0.0.1", 0))
    port = tmp.getsockname()[1]
    tmp.close()
    result = command_phone(
        "127.0.0.1", port, PC, PHONE, KEY, SCRIPT, timeout=0.5, connect_timeout=0.3
    )
    assert not result.success and result.status == "offline"
    assert command_phone("127.0.0.1", 1, PC, PHONE, KEY, "  ").status == "invalid_arguments"
    assert command_phone("127.0.0.1", 1, PC, PHONE, KEY, "x" * 9000).status == "invalid_arguments"


def test_command_messages_distinguish_local_and_phone_failures() -> None:
    assert command_message(CommandOutcome("ok", 0, True)) == (True, "执行成功。")
    assert command_message(CommandOutcome("adb_required", -1, True))[0] is False
    assert "可能已执行" in command_message(CommandOutcome("timeout", -1, True))[1]
    assert "可能已执行" in command_message(CommandOutcome("unconfirmed", -1, False))[1]
