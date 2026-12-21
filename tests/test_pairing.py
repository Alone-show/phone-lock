from __future__ import annotations

import socket
import threading

from phonelock.constants import KIND_PC, KIND_PHONE
from phonelock.pairing import DeviceIdentity, PairPrompt, pair_initiate, pair_respond
from phonelock.server import PairingServer


def _listener() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock, int(sock.getsockname()[1])


def _ident(device_id: str, kind: str, name: str = "Test") -> DeviceIdentity:
    return DeviceIdentity(device_id=device_id, name=name, kind=kind, port=53320)


INIT = _ident("pc-test", KIND_PC, "电脑")
RESP = _ident("phone-test", KIND_PHONE, "手机")


def test_pair_success_both_sides_agree() -> None:
    listener, port = _listener()
    prompts: dict[str, PairPrompt] = {}
    outcomes: dict[str, object] = {}

    def serve() -> None:
        conn, _ = listener.accept()
        outcomes["resp"] = pair_respond(
            conn, RESP, lambda p: prompts.setdefault("resp", p) and True, timeout=5
        )
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    outcomes["init"] = pair_initiate(
        "127.0.0.1", port, INIT, lambda p: prompts.setdefault("init", p) and True, timeout=5
    )
    thread.join(6)
    init, resp = outcomes["init"], outcomes["resp"]
    assert init.ok and init.success is not None
    assert resp.ok and resp.success is not None
    assert init.success.pair_key == resp.success.pair_key
    assert len(init.success.pair_key) == 32
    assert init.success.sas == resp.success.sas == prompts["init"].sas == prompts["resp"].sas
    assert len(init.success.sas) == 6 and init.success.sas.isdigit()
    assert init.success.peer.device_id == "phone-test"
    assert resp.success.peer.device_id == "pc-test"


def test_pair_initiator_decline_is_reported_to_responder() -> None:
    listener, port = _listener()
    result: dict[str, object] = {}

    def serve() -> None:
        conn, _ = listener.accept()
        result["resp"] = pair_respond(conn, RESP, lambda _p: True, timeout=5)
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    init = pair_initiate("127.0.0.1", port, INIT, lambda _p: False, timeout=5)
    thread.join(6)
    assert not init.ok and init.error == "declined"
    resp = result["resp"]
    assert not resp.ok and resp.error == "peer_declined"


def test_pair_responder_decline_is_reported_to_initiator() -> None:
    listener, port = _listener()
    result: dict[str, object] = {}

    def serve() -> None:
        conn, _ = listener.accept()
        result["resp"] = pair_respond(conn, RESP, lambda _p: False, timeout=5)
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    init = pair_initiate("127.0.0.1", port, INIT, lambda _p: True, timeout=5)
    thread.join(6)
    assert not init.ok and init.error == "peer_declined"
    assert not result["resp"].ok and result["resp"].error == "declined"


def test_pair_not_available() -> None:
    listener, port = _listener()
    result: dict[str, object] = {}

    def serve() -> None:
        conn, _ = listener.accept()
        result["resp"] = pair_respond(conn, RESP, lambda _p: True, available=False, timeout=5)
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    init = pair_initiate("127.0.0.1", port, INIT, lambda _p: True, timeout=5)
    thread.join(6)
    assert not init.ok and init.error == "not_available"
    assert result["resp"].error == "not_available"


def test_pairing_server_accepts_phone_initiated_pairing() -> None:
    successes: list[object] = []
    done = threading.Event()
    server = PairingServer(
        _ident("pc-server", KIND_PC, "Desktop"),
        confirm=lambda _p: True,
        on_success=lambda success: (successes.append(success), done.set()),
        on_error=lambda _reason: done.set(),
        host="127.0.0.1",
        port=0,
        timeout=5,
    )
    server.start()
    try:
        init = pair_initiate(
            "127.0.0.1",
            server.port,
            _ident("phone-initiator", KIND_PHONE, "Phone"),
            lambda _p: True,
            timeout=5,
        )
        assert init.ok
        assert done.wait(5)
        assert len(successes) == 1
        success = successes[0]
        assert success.peer.device_id == "phone-initiator"
        assert success.pair_key == init.success.pair_key
    finally:
        server.stop()


def test_pairing_server_rejects_second_concurrent_session() -> None:
    first_started = threading.Event()
    release = threading.Event()

    def slow_confirm(prompt: PairPrompt) -> bool:
        first_started.set()
        release.wait(3)
        return True

    server = PairingServer(
        _ident("pc-serial", KIND_PC, "Desktop"),
        confirm=slow_confirm,
        on_success=lambda _s: None,
        host="127.0.0.1",
        port=0,
        timeout=5,
    )
    server.start()
    try:
        first: dict[str, object] = {}

        def run_first() -> None:
            first["result"] = pair_initiate(
                "127.0.0.1",
                server.port,
                _ident("phone-one", KIND_PHONE, "One"),
                lambda _p: True,
                timeout=5,
            )

        thread = threading.Thread(target=run_first, daemon=True)
        thread.start()
        assert first_started.wait(3)
        second = pair_initiate(
            "127.0.0.1",
            server.port,
            _ident("phone-two", KIND_PHONE, "Two"),
            lambda _p: True,
            timeout=5,
        )
        assert not second.ok and second.error == "not_available"
        release.set()
        thread.join(6)
        assert first["result"].ok
    finally:
        release.set()
        server.stop()
