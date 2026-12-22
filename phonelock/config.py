"""Desktop application configuration."""

from __future__ import annotations

import socket
import uuid
from dataclasses import dataclass
from pathlib import Path

from .constants import DEFAULT_BOSS_HOTKEY, DEFAULT_HOTKEY, DEFAULT_SWIPE_HOTKEY
from .errors import ConfigError
from .paths import config_file
from .storage import atomic_write_json, read_json
from .wire import clip_utf8, valid_device_id


@dataclass
class AppConfig:
    device_id: str
    device_name: str
    active_phone_id: str | None = None
    hotkey_preferred: str = DEFAULT_HOTKEY
    swipe_hotkey_preferred: str = DEFAULT_SWIPE_HOTKEY
    boss_hotkey_preferred: str = DEFAULT_BOSS_HOTKEY
    input_hotkey_enabled: bool = True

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
    return AppConfig(
        device_id=str(device_id),
        device_name=clip_utf8(device_name),
        active_phone_id=active,
        hotkey_preferred=hotkey,
        swipe_hotkey_preferred=swipe_hotkey,
        boss_hotkey_preferred=boss_hotkey,
        input_hotkey_enabled=input_hotkey,
    )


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
