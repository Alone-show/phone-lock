from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

from phonelock.codec import recv_frame, send_frame
from phonelock.config import AppConfig, save_config
from phonelock.crypto import lock_tag, result_tag, signature_matches
from phonelock.pairing import PairSuccess, PeerInfo
from phonelock.trust import TrustStore
from phonelock.wire import b64d, b64e

PC_ID = "pc-cli-test"
PHONE_ID = "phone-cli-test"
KEY = b"z" * 32


def _fake_phone(listener: socket.socket, seen: dict[str, bool]) -> None:
    conn, _ = listener.accept()
    with conn:
        begin = recv_frame(conn)
        request_id = b64d(begin["request_id"])
        challenge = bytes(range(16))
        send_frame(
            conn,
            {"v": 1, "type": "lock_challenge", "request_id": b64e(request_id), "nonce": b64e(challenge)},
        )
        commit = recv_frame(conn)
        seen["tag_ok"] = signature_matches(
            lock_tag(KEY, PC_ID, PHONE_ID, request_id, challenge), b64d(commit.get("tag", ""))
        )
        send_frame(
            conn,
            {
                "v": 1,
                "type": "lock_result",
                "request_id": b64e(request_id),
                "status": "locked",
                "tag": b64e(result_tag(KEY, PC_ID, PHONE_ID, request_id, challenge, "locked")),
            },
        )


def test_cli_lock_uses_saved_address(tmp_path) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])
    seen: dict[str, bool] = {}
    thread = threading.Thread(target=_fake_phone, args=(listener, seen), daemon=True)
    thread.start()

    config_home = tmp_path / "config"
    windows = os.name == "nt"
    config_dir = config_home / ("PhoneLock" if windows else "phonelock")
    config_dir.mkdir(parents=True)
    save_config(
        AppConfig(device_id=PC_ID, device_name="PC Test", active_phone_id=PHONE_ID),
        config_dir / "config.json",
    )
    store = TrustStore(config_dir / "trust.json")
    store.upsert(
        PairSuccess(
            PeerInfo(PHONE_ID, "Test Phone", "phone"),
            KEY,
            "000000",
            "initiated",
            host="127.0.0.1",
            port=port,
        )
    )

    env = dict(os.environ)
    if windows:
        env["LOCALAPPDATA"] = str(config_home)
    else:
        env["XDG_CONFIG_HOME"] = str(config_home)
        env["XDG_STATE_HOME"] = str(tmp_path / "state")
        env["XDG_RUNTIME_DIR"] = str(tmp_path / "run")
        (tmp_path / "run").mkdir()
    proc = subprocess.run(
        [sys.executable, "-m", "phonelock", "lock"],
        cwd=Path(__file__).parents[1],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    thread.join(3)
    listener.close()
    assert proc.returncode == 0, proc.stderr
    assert "已锁定" in proc.stdout
    assert seen.get("tag_ok") is True
