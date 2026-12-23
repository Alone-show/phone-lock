"""Desktop application configuration."""

from __future__ import annotations

import socket
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .constants import DEFAULT_BOSS_HOTKEY, DEFAULT_HOTKEY, DEFAULT_SWIPE_HOTKEY
from .errors import ConfigError
from .input_hotkey import parse_qt_hotkey
from .paths import config_file
from .storage import atomic_write_json, read_json
from .wire import clip_utf8, valid_device_id

MAX_CUSTOM_ACTIONS = 20
MAX_CUSTOM_NAME_CHARS = 32
MAX_CUSTOM_SCRIPT_BYTES = 8 * 1024


@dataclass
class CustomAction:
    """A user-defined shell script triggered by name or global hotkey."""

    action_id: str
    name: str
    hotkey: str
    script: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.action_id,
            "name": self.name,
            "hotkey": self.hotkey,
            "script": self.script,
        }


def new_action_id() -> str:
    return uuid.uuid4().hex


def normalize_script(script: str) -> str:
    return script.replace("\r\n", "\n").replace("\r", "\n")


def clean_custom_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("名称无效")
    name = value.strip()
    if (
        not name
        or len(name) > MAX_CUSTOM_NAME_CHARS
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name)
    ):
        raise ValueError(f"名称需为 1–{MAX_CUSTOM_NAME_CHARS} 个字符，且不能包含换行或控制字符")
    return name


def clean_custom_script(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("脚本无效")
    script = normalize_script(value)
    if "\x00" in script or not script.strip():
        raise ValueError("脚本不能为空，也不能包含 NUL 字符")
    if len(script.encode("utf-8")) > MAX_CUSTOM_SCRIPT_BYTES:
        raise ValueError(f"脚本不能超过 {MAX_CUSTOM_SCRIPT_BYTES // 1024} KiB")
    return script


def _hotkey_identity(text: str) -> tuple[str, tuple[str, ...]] | None:
    parsed = parse_qt_hotkey(text)
    if parsed is None:
        return None
    return parsed.key_label, tuple(sorted(parsed.modifier_tokens))


@dataclass
class AppConfig:
    device_id: str
    device_name: str
    active_phone_id: str | None = None
    hotkey_preferred: str = DEFAULT_HOTKEY
    swipe_hotkey_preferred: str = DEFAULT_SWIPE_HOTKEY
    boss_hotkey_preferred: str = DEFAULT_BOSS_HOTKEY
    input_hotkey_enabled: bool = True
    custom_actions: list[CustomAction] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "version": 1,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "active_phone_id": self.active_phone_id,
            "hotkey_preferred": self.hotkey_preferred,
            "swipe_hotkey_preferred": self.swipe_hotkey_preferred,
            "boss_hotkey_preferred": self.boss_hotkey_preferred,
            "input_hotkey_enabled": self.input_hotkey_enabled,
            "custom_actions": [action.to_dict() for action in self.custom_actions],
        }


def default_config() -> AppConfig:
    name = clip_utf8(socket.gethostname() or "Desktop")
    return AppConfig(device_id=str(uuid.uuid4()), device_name=name)


def _validate(data: object) -> AppConfig:
    if not isinstance(data, dict):
        raise ConfigError("config.json 顶层不是对象")
    device_id = data.get("device_id")
    device_name = data.get("device_name")
    active = data.get("active_phone_id")
    hotkey = data.get("hotkey_preferred", DEFAULT_HOTKEY)
    swipe_hotkey = data.get("swipe_hotkey_preferred", DEFAULT_SWIPE_HOTKEY)
    boss_hotkey = data.get("boss_hotkey_preferred", DEFAULT_BOSS_HOTKEY)
    input_hotkey = data.get("input_hotkey_enabled", True)
    if not valid_device_id(device_id):
        raise ConfigError("config.json 的 device_id 无效")
    if not isinstance(device_name, str) or not device_name.strip():
        raise ConfigError("config.json 的 device_name 无效")
    if active is not None and not valid_device_id(active):
        raise ConfigError("config.json 的 active_phone_id 无效")
    if not isinstance(input_hotkey, bool):
        raise ConfigError("config.json 的 input_hotkey_enabled 开关无效")
    if not isinstance(hotkey, str) or not hotkey:
        raise ConfigError("config.json 的 hotkey_preferred 无效")
    if not isinstance(swipe_hotkey, str) or not swipe_hotkey:
        raise ConfigError("config.json 的 swipe_hotkey_preferred 无效")
    if not isinstance(boss_hotkey, str) or not boss_hotkey:
        raise ConfigError("config.json 的 boss_hotkey_preferred 无效")
    raw_actions = data.get("custom_actions", [])
    custom_actions = _validate_custom_actions(raw_actions, hotkey, swipe_hotkey, boss_hotkey)
    return AppConfig(
        device_id=str(device_id),
        device_name=clip_utf8(device_name),
        active_phone_id=active,
        hotkey_preferred=hotkey,
        swipe_hotkey_preferred=swipe_hotkey,
        boss_hotkey_preferred=boss_hotkey,
        input_hotkey_enabled=input_hotkey,
        custom_actions=custom_actions,
    )


def _validate_custom_actions(
    raw_actions: object,
    lock_hotkey: str,
    swipe_hotkey: str,
    boss_hotkey: str,
) -> list[CustomAction]:
    if not isinstance(raw_actions, list):
        raise ConfigError("config.json 的 custom_actions 必须是列表")
    if len(raw_actions) > MAX_CUSTOM_ACTIONS:
        raise ConfigError(f"自定义命令最多 {MAX_CUSTOM_ACTIONS} 条")

    reserved = {
        _hotkey_identity(text)
        for text in (lock_hotkey, swipe_hotkey, boss_hotkey)
    }
    reserved_keys = {identity[0] for identity in reserved if identity is not None}
    names: set[str] = set()
    ids: set[str] = set()
    reserved_ids = {"lock", "swipe", "boss"}
    hotkeys: set[tuple[str, tuple[str, ...]]] = set()
    actions: list[CustomAction] = []
    for index, item in enumerate(raw_actions, start=1):
        label = f"config.json 的第 {index} 条自定义命令"
        if not isinstance(item, dict):
            raise ConfigError(f"{label}不是对象")
        action_id = item.get("id")
        name = item.get("name")
        hotkey = item.get("hotkey")
        script = item.get("script")
        if (
            not isinstance(action_id, str)
            or not action_id
            or len(action_id) > 64
            or action_id in reserved_ids
        ):
            raise ConfigError(f"{label}的 id 无效")
        if action_id in ids:
            raise ConfigError(f"{label}的 id 重复")
        try:
            name = clean_custom_name(name)
        except ValueError as exc:
            raise ConfigError(f"{label}：{exc}") from None
        if name.casefold() in names:
            raise ConfigError(f"自定义命令名称重复：{name}")
        if not isinstance(hotkey, str):
            raise ConfigError(f"{label}的快捷键无效")
        identity = _hotkey_identity(hotkey)
        if identity is None:
            raise ConfigError(f"{label}的快捷键无法识别：{hotkey}")
        if identity in reserved:
            raise ConfigError(f"{label}的快捷键与内置动作重复：{hotkey}")
        if identity[0] in reserved_keys:
            raise ConfigError(f"{label}的快捷键主键与内置动作冲突：{hotkey}")
        if identity in hotkeys:
            raise ConfigError(f"{label}的快捷键重复：{hotkey}")
        try:
            script = clean_custom_script(script)
        except ValueError as exc:
            raise ConfigError(f"{label}：{exc}") from None
        actions.append(CustomAction(action_id, name, hotkey, script))
        ids.add(action_id)
        names.add(name.casefold())
        hotkeys.add(identity)
        reserved_keys.add(identity[0])
    return actions


def load_config(path: Path | None = None, *, create: bool = True) -> AppConfig:
    target = path or config_file()
    if not target.exists():
        if not create:
            raise ConfigError(f"缺少配置文件：{target}")
        config = default_config()
        save_config(config, target)
        return config
    try:
        data = read_json(target)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"无法读取 {target}: {exc}") from exc
    return _validate(data)


def save_config(config: AppConfig, path: Path | None = None) -> None:
    target = path or config_file()
    try:
        atomic_write_json(target, config.to_dict(), mode=0o600)
    except OSError as exc:
        raise ConfigError(f"无法写入 {target}: {exc}") from exc
