from __future__ import annotations

import threading
import time

from phonelock import app as app_module
from phonelock.app import CommandReport, PhoneLockController
from phonelock.command import CommandOutcome
from phonelock.config import AppConfig, CustomAction
from phonelock.pairing import PairSuccess, PeerInfo
from phonelock.trust import TrustStore

KEY = bytes(range(32))
PHONE_ID = "phone-controller-test"


def _qapp():
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.instance() or QCoreApplication([])


def _wait_for(app, predicate, timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


def test_custom_command_prevents_overlap_and_only_retries_never(tmp_path, monkeypatch) -> None:
    app = _qapp()
    config = AppConfig("pc-controller-test", "PC Test", active_phone_id=PHONE_ID)
    action = CustomAction("cmd-1", "测试命令", "CTRL+ALT+W", "echo test")
    config.custom_actions.append(action)
    trust = TrustStore(tmp_path / "trust.json")
    trust.upsert(PairSuccess(PeerInfo(PHONE_ID, "Phone", "phone"), KEY, "123456", "initiated"))
    trust.set_last_address(PHONE_ID, "127.0.0.1", 53320)
    controller = PhoneLockController(config, trust)
    started = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, str]] = []

    def fake_command(host, port, pc_id, phone_id, pair_key, script, *, timeout):
        calls.append((phone_id, script))
        started.set()
        assert release.wait(3)
        return CommandOutcome("ok", 0, True)

    monkeypatch.setattr(app_module, "command_phone", fake_command)
    reports: list[CommandReport] = []
    controller.customCommandFinished.connect(reports.append)
    try:
        controller.custom_command_active("cmd-1")
        assert started.wait(3)
        controller.custom_command_active("cmd-1")
        _wait_for(app, lambda: len(reports) == 1)
        assert reports[0].outcome.status == "already_running"

        release.set()
        _wait_for(app, lambda: len(reports) == 2)
        assert reports[1].outcome.success
        assert calls == [(PHONE_ID, "echo test")]
    finally:
        release.set()
        controller.stop()
