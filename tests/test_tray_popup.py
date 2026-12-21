from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from phonelock.app import TrayPopup


def test_tray_popup_state_and_signals() -> None:
    app = QApplication.instance() or QApplication([])
    popup = TrayPopup()
    events: list[str] = []
    popup.lock_requested.connect(lambda: events.append("lock"))
    popup.edit_hotkey_requested.connect(lambda: events.append("hotkey"))
    popup.edit_gesture_hotkey_requested.connect(lambda: events.append("gesture_hotkey"))
    popup.settings_requested.connect(lambda: events.append("settings"))
    popup.quit_requested.connect(lambda: events.append("quit"))

    popup.update_state(
        target_name="Test Phone",
        detail="192.168.1.23:53320",
        online=True,
        hotkey_display="Ctrl+M",
        gesture_hotkey_display="Ctrl+Alt+N",
        can_lock=True,
        busy=False,
    )
    assert popup.target_label.text() == "Test Phone"
    assert popup.connection_label.text() == "● 在线"
    assert popup.hotkey_label.text() == "锁屏：Ctrl+M"
    assert popup.gesture_hotkey_label.text() == "下滑：Ctrl+Alt+N"
    assert popup.lock_button.isEnabled()

    popup.lock_button.click()
    popup.edit_button.click()
    popup.edit_gesture_button.click()
    popup.settings_button.click()
    popup.quit_button.click()
    assert events == ["lock", "hotkey", "gesture_hotkey", "settings", "quit"]

    popup.update_state(
        target_name="Test Phone",
        detail="离线",
        online=False,
        hotkey_display="Ctrl+M",
        gesture_hotkey_display="Ctrl+Alt+N",
        can_lock=False,
        busy=True,
    )
    assert not popup.lock_button.isEnabled()
    assert popup.lock_button.text() == "正在锁定…"

    popup.update_state(
        target_name=None,
        detail="还没有配对手机",
        online=False,
        hotkey_display="Ctrl+M",
        gesture_hotkey_display="Ctrl+Alt+N",
        can_lock=False,
        busy=False,
    )
    assert popup.target_label.text() == "尚未选择手机"
    assert popup.connection_label.text() == "● 未连接"

    popup.show()
    app.processEvents()
    popup.event(QEvent(QEvent.Type.WindowDeactivate))
    app.processEvents()
    assert not popup.isVisible()
    popup.hide()
    app.processEvents()
