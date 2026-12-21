"""Per-user login autostart for Windows and Linux/KDE.

The operating system's startup registration is the source of truth.  The
settings panel therefore detects the current entry instead of caching a
preference in ``config.json``.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from .constants import AUTOSTART_DESKTOP_NAME, AUTOSTART_WINDOWS_VALUE
from .errors import AutostartError
from .install_assets import desktop_entry
from .platform_support import is_linux, is_windows

AutostartState = Literal["enabled", "disabled", "stale", "unavailable", "error"]

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


@dataclass(frozen=True)
class AutostartStatus:
    state: AutostartState
    detail: str = ""
    editable: bool = True


@dataclass(frozen=True)
class LaunchCommand:
    argv: tuple[str, ...]


def _absolute(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def current_launch_command() -> LaunchCommand:
    """Describe how this running copy can be started again after login."""

    if getattr(sys, "frozen", False):
        return LaunchCommand((_absolute(sys.executable), "--tray"))
    script = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if script is not None and script.name.lower() in {"phonelock", "phonelock.exe"}:
        candidate = Path(_absolute(str(script)))
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return LaunchCommand((str(candidate), "--tray"))
    return LaunchCommand((_absolute(sys.executable), "-m", "phonelock", "--tray"))


def _windows_command(argv: tuple[str, ...]) -> str:
    command = f'"{argv[0]}"'
    if len(argv) > 1:
        command += " " + subprocess.list2cmdline(list(argv[1:]))
    return command


def _windows_command_executable(command: str) -> str:
    value = command.strip()
    if not value:
        raise ValueError("启动命令为空")
    if value.startswith('"'):
        end = value.find('"', 1)
        if end < 0:
            raise ValueError("启动命令的引号未闭合")
        target = value[1:end]
    else:
        target = value.split(None, 1)[0]
    if not target:
        raise ValueError("启动命令缺少程序路径")
    return target


def _same_windows_executable(candidate: str, expected: str) -> bool:
    if not ntpath.isabs(candidate) or not ntpath.isabs(expected):
        return False
    return ntpath.normcase(ntpath.normpath(candidate)) == ntpath.normcase(ntpath.normpath(expected))


def _same_linux_executable(candidate: str, expected: str) -> bool:
    candidate_path = Path(candidate)
    expected_path = Path(expected)
    if not candidate_path.is_absolute() or not expected_path.is_absolute():
        return False
    if os.path.normpath(str(candidate_path)) == os.path.normpath(str(expected_path)):
        return True
    try:
        return candidate_path.resolve() == expected_path.resolve()
    except OSError:
        return False


class _DesktopParseError(ValueError):
    pass


@dataclass(frozen=True)
class _DesktopEntry:
    hidden: bool
    only_show: tuple[str, ...]
    not_show: tuple[str, ...]
    exec_line: str | None


def _split_desktop_exec(value: str) -> list[str]:
    """Split a Desktop Entry Exec value without treating single quotes specially."""

    arguments: list[str] = []
    current: list[str] = []
    token_started = False
    quoted = False
    index = 0
    while index < len(value):
        char = value[index]
        if quoted:
            if char == '"':
                quoted = False
            elif char == "\\":
                index += 1
                if index >= len(value):
                    raise _DesktopParseError("Exec 的转义不完整")
                current.append(value[index])
            else:
                current.append(char)
        elif char == '"':
            quoted = True
            token_started = True
        elif char in " \t":
            if token_started:
                arguments.append("".join(current))
                current = []
                token_started = False
        elif char == "\\":
            index += 1
            if index >= len(value):
                raise _DesktopParseError("Exec 的转义不完整")
            current.append(value[index])
            token_started = True
        else:
            current.append(char)
            token_started = True
        index += 1
    if quoted:
        raise _DesktopParseError("Exec 的引号未闭合")
    if token_started:
        arguments.append("".join(current))
    if not arguments:
        raise _DesktopParseError("Exec 为空")
    return arguments


def _desktop_boolean(value: str, key: str) -> bool:
    lowered = value.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise _DesktopParseError(f"{key} 不是 true/false")


def _desktop_list(value: str) -> tuple[str, ...]:
    return tuple(part.strip().casefold() for part in value.split(";") if part.strip())


def _parse_desktop_entry(text: str) -> _DesktopEntry:
    section: str | None = None
    saw_desktop_section = False
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            if section == "Desktop Entry":
                saw_desktop_section = True
            continue
        if section != "Desktop Entry" or "=" not in raw_line:
            continue
        key, value = raw_line.split("=", 1)
        values[key.strip().casefold()] = value.strip()
    if not saw_desktop_section:
        raise _DesktopParseError("缺少 [Desktop Entry]")
    hidden = _desktop_boolean(values.get("hidden", "false"), "Hidden")
    exec_line = values.get("exec")
    if not hidden and not exec_line:
        raise _DesktopParseError("缺少 Exec")
    return _DesktopEntry(
        hidden=hidden,
        only_show=_desktop_list(values.get("onlyshowin", "")),
        not_show=_desktop_list(values.get("notshowin", "")),
        exec_line=exec_line,
    )


def _current_desktops(env: Mapping[str, str]) -> tuple[str, ...]:
    return _desktop_list(env.get("XDG_CURRENT_DESKTOP", ""))


def _entry_applies(entry: _DesktopEntry, env: Mapping[str, str]) -> bool:
    current = _current_desktops(env)
    if not current:
        return True
    if entry.not_show and current and set(entry.not_show) & set(current):
        return False
    return not (entry.only_show and not (set(entry.only_show) & set(current)))


def _desktop_exec_target(exec_line: str) -> str:
    arguments = _split_desktop_exec(exec_line)
    return arguments[0]


def _write_desktop_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class LinuxAutostart:
    """Detect and edit the XDG autostart entry used on Linux/KDE."""

    def __init__(self, launch: LaunchCommand, env: Mapping[str, str] | None = None) -> None:
        self.launch = launch
        self.env = os.environ if env is None else env

    def _home(self) -> Path:
        value = self.env.get("HOME")
        return Path(value) if value else Path.home()

    def _config_home(self) -> Path:
        value = self.env.get("XDG_CONFIG_HOME", "")
        if value and Path(value).is_absolute():
            return Path(value)
        return self._home() / ".config"

    def _config_dirs(self) -> tuple[Path, ...]:
        value = self.env.get("XDG_CONFIG_DIRS", "")
        directories = [
            Path(part)
            for part in value.split(":")
            if part and Path(part).is_absolute()
        ]
        if not directories:
            directories = [Path("/etc/xdg")]
        return tuple(directories)

    def _user_file(self) -> Path:
        return self._config_home() / "autostart" / AUTOSTART_DESKTOP_NAME

    def _system_file(self) -> Path | None:
        for base in self._config_dirs():
            path = base / "autostart" / AUTOSTART_DESKTOP_NAME
            if path.exists():
                return path
        return None

    def _session_supported(self) -> bool:
        current = _current_desktops(self.env)
        return not current or "kde" in current

    def _read_entry(self, path: Path) -> _DesktopEntry:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise AutostartError(f"无法读取自启动项 {path}：{exc}") from exc
        try:
            return _parse_desktop_entry(text)
        except _DesktopParseError as exc:
            raise AutostartError(f"自启动项 {path} 格式无效：{exc}") from exc

    def _entry_is_current(self, entry: _DesktopEntry) -> bool:
        assert entry.exec_line is not None
        target = _desktop_exec_target(entry.exec_line)
        return _same_linux_executable(target, self.launch.argv[0])

    def _system_entry_is_usable(self) -> bool:
        system_file = self._system_file()
        if system_file is None:
            return False
        try:
            entry = self._read_entry(system_file)
            if entry.hidden or not _entry_applies(entry, self.env):
                return False
            return self._entry_is_current(entry)
        except (AutostartError, _DesktopParseError):
            return False

    def detect(self) -> AutostartStatus:
        if not self._session_supported():
            return AutostartStatus("unavailable", "当前桌面会话不是 KDE。", False)
        for path in (self._user_file(), self._system_file()):
            if path is None or not path.exists():
                continue
            try:
                entry = self._read_entry(path)
                if entry.hidden:
                    return AutostartStatus("disabled", f"用户已关闭自启动（{path}）。")
                if not _entry_applies(entry, self.env):
                    return AutostartStatus("disabled", "当前桌面会话不会运行该自启动项。")
                if entry.exec_line is None:
                    raise AutostartError(f"自启动项 {path} 缺少 Exec")
                try:
                    current = self._entry_is_current(entry)
                except _DesktopParseError as exc:
                    raise AutostartError(f"自启动项 {path} 的 Exec 无效：{exc}") from exc
                if not current:
                    return AutostartStatus(
                        "stale",
                        "已有自启动项指向其他位置的 PhoneLock；勾选后会改用当前程序。",
                    )
                return AutostartStatus("enabled", f"已设置登录自启动（{path}）。")
            except AutostartError as exc:
                return AutostartStatus("error", str(exc), False)
        return AutostartStatus("disabled", "未设置登录自启动。")

    def _entry_text(self, *, hidden: bool) -> str:
        text = desktop_entry(
            self.launch.argv[0],
            autostart=True,
            arguments=self.launch.argv[1:],
        )
        if hidden:
            text += "Hidden=true\n"
        return text

    def set_enabled(self, enabled: bool) -> AutostartStatus:
        if not self._session_supported():
            raise AutostartError("当前桌面会话不是 KDE，无法设置开机自启动。")
        user_file = self._user_file()
        try:
            if enabled:
                if self._system_entry_is_usable():
                    # Reveal the package-managed entry again instead of
                    # creating a second user-owned copy.
                    user_file.unlink(missing_ok=True)
                else:
                    _write_desktop_file(user_file, self._entry_text(hidden=False))
            else:
                _write_desktop_file(user_file, self._entry_text(hidden=True))
        except OSError as exc:
            raise AutostartError(f"无法保存自启动设置：{exc}") from exc
        status = self.detect()
        expected: AutostartState = "enabled" if enabled else "disabled"
        if status.state != expected:
            raise AutostartError(f"自启动设置未生效：{status.detail or status.state}")
        return status


class WindowsRegistry(Protocol):
    def read_run(self, name: str) -> str | None: ...

    def write_run(self, name: str, command: str) -> None: ...

    def delete_run(self, name: str) -> None: ...

    def read_approved(self, name: str) -> bytes | None: ...

    def delete_approved(self, name: str) -> None: ...


class _WinReg:
    """Thin ``winreg`` adapter; imported lazily so other platforms can import this module."""

    @staticmethod
    def _module():
        import winreg

        return winreg

    def read_run(self, name: str) -> str | None:
        winreg = self._module()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None
        if not isinstance(value, str):
            raise AutostartError("Windows 自启动项不是字符串值。")
        return value

    def write_run(self, name: str, command: str) -> None:
        winreg = self._module()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)

    def delete_run(self, name: str) -> None:
        winreg = self._module()
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass

    def read_approved(self, name: str) -> bytes | None:
        winreg = self._module()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None
        if not isinstance(value, (bytes, bytearray)):
            raise AutostartError("Windows 自启动批准标记不是二进制值。")
        return bytes(value)

    def delete_approved(self, name: str) -> None:
        winreg = self._module()
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass


class WindowsAutostart:
    """Detect and edit the per-user Run entry and Task Manager approval marker."""

    def __init__(
        self,
        launch: LaunchCommand,
        registry: WindowsRegistry | None = None,
        value_name: str = AUTOSTART_WINDOWS_VALUE,
    ) -> None:
        self.launch = launch
        self.registry = registry or _WinReg()
        self.value_name = value_name

    def detect(self) -> AutostartStatus:
        try:
            command = self.registry.read_run(self.value_name)
            if command is None:
                return AutostartStatus("disabled", "未设置 Windows 登录自启动项。")
            if not isinstance(command, str):
                return AutostartStatus("error", "Windows 自启动项不是字符串值。", False)
            approved = self.registry.read_approved(self.value_name)
            if approved is not None:
                if len(approved) != 12 or approved[0] not in {0x02, 0x03, 0x06, 0x07}:
                    return AutostartStatus(
                        "error",
                        "无法识别 Windows 的启动批准状态，请在任务管理器中检查。",
                        False,
                    )
                if approved[0] in {0x03, 0x07}:
                    return AutostartStatus(
                        "disabled",
                        "已被 Windows 任务管理器禁用；勾选后会重新启用当前程序。",
                    )
            try:
                target = _windows_command_executable(command)
            except ValueError as exc:
                raise AutostartError(f"Windows 自启动命令无效：{exc}") from exc
            if not _same_windows_executable(target, self.launch.argv[0]):
                return AutostartStatus(
                    "stale",
                    "已有自启动项指向其他位置的 PhoneLock；勾选后会改用当前程序。",
                )
            return AutostartStatus("enabled", "已设置 Windows 登录自启动。")
        except OSError as exc:
            return AutostartStatus("error", f"无法读取 Windows 自启动设置：{exc}", False)
        except AutostartError as exc:
            return AutostartStatus("error", str(exc), False)

    def set_enabled(self, enabled: bool) -> AutostartStatus:
        try:
            if enabled:
                self.registry.write_run(self.value_name, _windows_command(self.launch.argv))
                # Clear a Task Manager "disabled" marker for this same entry.
                self.registry.delete_approved(self.value_name)
            else:
                self.registry.delete_run(self.value_name)
                self.registry.delete_approved(self.value_name)
        except OSError as exc:
            raise AutostartError(f"无法保存 Windows 自启动设置：{exc}") from exc
        status = self.detect()
        expected: AutostartState = "enabled" if enabled else "disabled"
        if status.state != expected:
            raise AutostartError(f"自启动设置未生效：{status.detail or status.state}")
        return status


def detect_autostart(launch: LaunchCommand | None = None) -> AutostartStatus:
    launch = launch or current_launch_command()
    if is_windows():
        return WindowsAutostart(launch).detect()
    if is_linux():
        return LinuxAutostart(launch).detect()
    return AutostartStatus("unavailable", "当前系统不支持设置登录自启动。", False)


def set_autostart(enabled: bool, launch: LaunchCommand | None = None) -> AutostartStatus:
    launch = launch or current_launch_command()
    if is_windows():
        return WindowsAutostart(launch).set_enabled(enabled)
    if is_linux():
        return LinuxAutostart(launch).set_enabled(enabled)
    raise AutostartError("当前系统不支持设置登录自启动。")


__all__ = [
    "AutostartState",
    "AutostartStatus",
    "LaunchCommand",
    "LinuxAutostart",
    "WindowsAutostart",
    "current_launch_command",
    "detect_autostart",
    "set_autostart",
]
