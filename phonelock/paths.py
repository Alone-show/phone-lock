"""XDG-style paths used by PhoneLock."""

from __future__ import annotations

import os
from pathlib import Path


def _home() -> Path:
    return Path.home()


def _xdg(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable)
    if value:
        return Path(value).expanduser()
    return _home() / fallback


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "phonelock"


def config_file() -> Path:
    return config_dir() / "config.json"


def trust_file() -> Path:
    return config_dir() / "trust.json"


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "phonelock"


def log_file() -> Path:
    return state_dir() / "desktop.log"


def runtime_dir() -> Path:
    value = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(value) if value else _home() / ".cache"
    return base / "phonelock"


def lock_file() -> Path:
    return runtime_dir() / "instance.lock"
