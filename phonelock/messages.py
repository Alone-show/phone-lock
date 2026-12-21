"""User-facing Chinese explanations for protocol outcomes."""

from __future__ import annotations

from .lock import LockOutcome

LOCK_MESSAGES: dict[str, str] = {
    "offline": "手机不在线。请确认手机与电脑在同一 Wi-Fi，且手机 App 的“允许局域网控制”已开启。",
    "unconfirmed": "请求已发送，但未收到手机确认。请查看手机是否已锁屏。",
    "unknown_peer": "手机不认识这台电脑，可能已经解除配对。请重新配对。",
    "admin_required": "手机未启用设备管理员，无法锁屏。请在手机 App 的检查清单里开启。",
    "insecure_lock": "手机没有设置安全锁屏（PIN、图案或密码），无法安全锁定。",
    "system_denied": "手机系统拒绝了锁屏请求。",
    "auth_failed": "配对校验失败，请在电脑和手机上重新配对。",
    "malformed": "手机返回了无法识别的响应，无法确认锁屏。",
    "invalid_arguments": "内部参数无效，锁屏请求没有发出。",
    "no_phone": "还没有选择目标手机，请先完成配对。",
    "rejected": "手机拒绝了锁屏请求。",
    "unknown": "锁屏失败。",
}

PAIR_MESSAGES: dict[str, str] = {
    "busy": "已有配对正在进行，请先完成或取消。",
    "declined": "配对已取消。",
    "peer_declined": "对方取消了配对。",
    "not_available": "对方当前不能配对，请把两台设备的 App 都切到前台后重试。",
    "timeout": "配对超时，请重试。",
    "unreachable": "无法连接对方，请检查是否在同一 Wi-Fi，或手动输入对方 IP。",
    "auth_failed": "配对校验没有通过，请重试。",
    "protocol_error": "协议错误，请确认两端安装的是同一版本的 PhoneLock。",
    "closed": "连接已断开，请重试。",
    "self_pair": "不能与这台电脑自己配对。",
    "storage_error": "配对已完成，但保存信任记录失败，请检查配置目录权限。",
    "unknown": "配对失败。",
}


def lock_message(outcome: LockOutcome) -> tuple[bool, str]:
    """Return (is_success, message)."""
    if outcome.success:
        return True, "手机已锁定。"
    template = LOCK_MESSAGES.get(outcome.status)
    if template is None:
        return False, f"锁屏失败（{outcome.status}）。"
    return False, template


def pair_message(reason: str | None) -> str:
    reason = reason or "unknown"
    direct = PAIR_MESSAGES.get(reason)
    if direct is not None:
        return direct
    return f"配对失败（{reason}）。"
