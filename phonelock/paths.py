"""Application data paths for Linux (XDG) and Windows (LocalAppData)."""

from __future__ import annotations

import getpass
import hashlib
import os
from pathlib import Path

from .platform_support import is_windows


def _home() -> Path:
    return Path.home()


def _xdg(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable)
    if value:
        return Path(value).expanduser()
    return _home() / fallback


def _windows_root() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    base = Path(value).expanduser() if value else _home() / "AppData" / "Local"
    return base / "PhoneLock"


def config_dir() -> Path:
    if is_windows():
        return _windows_root()
    return _xdg("XDG_CONFIG_HOME", ".config") / "phonelock"


def config_file() -> Path:
    return config_dir() / "config.json"


def trust_file() -> Path:
    return config_dir() / "trust.json"


def state_dir() -> Path:
    if is_windows():
        return _windows_root()
    return _xdg("XDG_STATE_HOME", ".local/state") / "phonelock"


def log_file() -> Path:
    if is_windows():
        return state_dir() / "logs" / "desktop.log"
    return state_dir() / "desktop.log"


def runtime_dir() -> Path:
    if is_windows():
        return state_dir() / "runtime"
    value = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(value) if value else _home() / ".cache"
    return base / "phonelock"


def lock_file() -> Path:
    return runtime_dir() / "instance.lock"


def instance_name() -> str:
    """Stable single-instance identifier for Qt's local socket API.

    POSIX can use a filesystem socket path. Windows uses a named pipe, so the
    identifier must not contain path separators. A hash of domain and user name
    keeps separate accounts from sharing one pipe.
    """

    if not is_windows():
        return str(runtime_dir() / "app.sock")
    try:
        user = getpass.getuser()
    except (KeyError, OSError):  # pragma: no cover - restricted environments
        user = os.environ.get("USERNAME") or "user"
    domain = os.environ.get("USERDOMAIN", "")
    identity = f"{domain}\\{user}".lower().encode("utf-8", "replace")
    digest = hashlib.sha256(identity).hexdigest()[:12]
    safe = "".join(ch for ch in user if ch.isascii() and ch.isalnum()) or "user"
    return f"phonelock-{safe[:24]}-{digest}"