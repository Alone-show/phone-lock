"""User-facing Chinese explanations for protocol outcomes."""

from __future__ import annotations

from .command import CommandOutcome
from .gesture import GestureOutcome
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


GESTURE_MESSAGES: dict[str, str] = {
    "offline": "手机不在线。请确认手机与电脑在同一 Wi-Fi，且手机 App 的锁屏服务已开启。",
    "unconfirmed": "下滑请求已发送，但未收到手机确认。请查看手机是否已切换。",
    "unknown_peer": "手机不认识这台电脑，可能已经解除配对。请重新配对。",
    "unsupported_gesture": "手机不支持这个手势，请确认两端都是最新版本。",
    "accessibility_required": "手机没有开启“兼容”的无障碍服务，无法执行下滑。请在手机 App 里开启。",
    "gesture_failed": "手机系统没有执行下滑手势。请确认手机屏幕已点亮且处于短视频界面。",
    "auth_failed": "配对校验失败，请在电脑和手机上重新配对。",
    "malformed": "手机返回了无法识别的响应，无法确认下滑。",
    "invalid_arguments": "内部参数无效，下滑请求没有发出。",
    "no_phone": "还没有选择目标手机，请先完成配对。",
    "rejected": "手机拒绝了下滑请求。",
    "unknown": "下滑失败。",
}


def gesture_message(outcome: GestureOutcome) -> tuple[bool, str]:
    """Return (is_success, message)."""
    if outcome.verified and outcome.status == "swiped":
        return True, "已切换到下一个短视频。"
    template = GESTURE_MESSAGES.get(outcome.status)
    if template is None:
        return False, f"下滑失败（{outcome.status}）。"
    return False, template


BOSS_MESSAGES: dict[str, str] = {
    "offline": "手机不在线。请确认手机与电脑在同一 Wi-Fi，且手机 App 的锁屏服务已开启。",
    "unconfirmed": "老板键请求已发送，但未收到手机确认。请查看手机当前状态。",
    "unknown_peer": "手机不认识这台电脑，可能已经解除配对。请重新配对。",
    "unsupported_gesture": "手机不支持老板键，请确认两端都是最新版本。",
    "accessibility_required": "手机没有开启“兼容”的无障碍服务，无法使用老板键。请在手机 App 里开启。",
    "no_previous_app": "没有可返回的上一个应用。",
    "launch_failed": "打开上一个应用失败，可能被系统拦截，或应用已卸载。",
    "action_failed": "手机系统没有执行老板键动作。",
    "gesture_failed": "手机没有完成老板键动作。",
    "auth_failed": "配对校验失败，请在电脑和手机上重新配对。",
    "malformed": "手机返回了无法识别的响应，无法确认老板键结果。",
    "invalid_arguments": "内部参数无效，老板键请求没有发出。",
    "no_phone": "还没有选择目标手机，请先完成配对。",
    "rejected": "手机拒绝了老板键请求。",
    "unknown": "老板键操作失败。",
}


def boss_message(outcome: GestureOutcome) -> tuple[bool, str]:
    """Return (is_success, message) for the boss-key toggle."""
    if outcome.verified and outcome.status == "went_home":
        return True, "已回到桌面。"
    if outcome.verified and outcome.status == "resumed":
        return True, "已返回上一个应用。"
    template = BOSS_MESSAGES.get(outcome.status)
    if template is None:
        return False, f"老板键失败（{outcome.status}）。"
    return False, template


def pair_message(reason: str | None) -> str:
    reason = reason or "unknown"
    direct = PAIR_MESSAGES.get(reason)
    if direct is not None:
        return direct
    return f"配对失败（{reason}）。"


COMMAND_MESSAGES: dict[str, str] = {
    "offline": "手机不在线。请确认手机与电脑在同一 Wi-Fi，且手机 App 的锁屏服务已开启。",
    "unconfirmed": "命令已发送，但未收到手机确认；脚本可能已执行。",
    "unknown_peer": "手机不认识这台电脑，可能已经解除配对。请重新配对。",
    "malformed": "手机返回了无法识别的响应，无法确认命令结果。请确认手机端已更新。",
    "invalid_arguments": "内部参数无效，命令没有发出。",
    "no_phone": "还没有选择目标手机，请先完成配对。",
    "rejected": "手机拒绝了命令请求。",
    "busy": "手机正在执行其他脚本，请稍后再试。",
    "commands_disabled": "手机没有允许电脑执行自定义脚本，请在手机 App 的 ADB 区域开启。",
    "adb_required": "手机未配对回环 ADB，或无线调试暂不可用。请在手机 App 完成 ADB 配对。",
    "timeout": "手机执行超时；脚本可能已执行，结果不确定。",
    "execution_error": "手机无法启动或完成这次脚本执行。",
    "already_running": "这条命令还在执行，请等它结束后再试。",
    "unknown": "执行命令失败。",
}


def command_message(outcome: CommandOutcome) -> tuple[bool, str]:
    """Return (is_success, message) for a custom shell command."""
    if outcome.success:
        return True, "执行成功。"
    if outcome.verified and outcome.status == "failed":
        return False, f"执行失败（退出码 {outcome.exit_code}）。"
    template = COMMAND_MESSAGES.get(outcome.status)
    if template is None:
        return False, f"执行失败（{outcome.status}）。"
    return False, template
