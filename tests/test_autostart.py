from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from phonelock.app import autostart_status_text
from phonelock.autostart import (
    AutostartStatus,
    LaunchCommand,
    LinuxAutostart,
    WindowsAutostart,
    current_launch_command,
)
from phonelock.errors import AutostartError
from phonelock.install_assets import desktop_entry, install_assets

linux_only = pytest.mark.skipif(os.name == "nt", reason="XDG autostart is Linux-only")


class FakeRegistry:
    def __init__(self) -> None:
        self.run_values: dict[str, object] = {}
        self.approved_values: dict[str, object] = {}
        self.fail_write: OSError | None = None
        self.ignore_write = False

    def read_run(self, name: str) -> str | None:
        return self.run_values.get(name)  # type: ignore[return-value]

    def write_run(self, name: str, command: str) -> None:
        if self.fail_write is not None:
            raise self.fail_write
        if not self.ignore_write:
            self.run_values[name] = command

    def delete_run(self, name: str) -> None:
        self.run_values.pop(name, None)

    def read_approved(self, name: str) -> bytes | None:
        value = self.approved_values.get(name)
        return value if isinstance(value, bytes) else None

    def delete_approved(self, name: str) -> None:
        self.approved_values.pop(name, None)


def _linux_environment(tmp_path: Path, launcher: Path, system_dir: Path | None = None) -> dict[str, str]:
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    return {
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / ".config"),
        "XDG_CONFIG_DIRS": str(system_dir or tmp_path / "etc-xdg"),
        "XDG_CURRENT_DESKTOP": "KDE",
    }


@linux_only
def test_linux_enable_disable_roundtrip(tmp_path) -> None:
    launcher = tmp_path / "bin" / "phonelock"
    env = _linux_environment(tmp_path, launcher)
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)

    status = service.detect()
    assert status.state == "disabled"
    assert status.editable

    status = service.set_enabled(True)
    assert status.state == "enabled"
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    contents = entry.read_text("utf-8")
    assert f"Exec={launcher} --tray\n" in contents
    assert "OnlyShowIn=KDE;" in contents
    assert "Hidden=true" not in contents

    status = service.set_enabled(False)
    assert status.state == "disabled"
    assert "Hidden=true" in entry.read_text("utf-8")

    binary_launcher = tmp_path / "程序 文件" / "phonelock"
    env = _linux_environment(tmp_path, binary_launcher)
    spaced = LinuxAutostart(LaunchCommand((str(binary_launcher), "--tray")), env)
    assert spaced.set_enabled(True).state == "enabled"
    assert spaced.detect().state == "enabled"


@linux_only
def test_linux_user_override_masks_system_entry(tmp_path) -> None:
    launcher = tmp_path / "usr" / "bin" / "phonelock"
    system_dir = tmp_path / "etc-xdg"
    env = _linux_environment(tmp_path, launcher, system_dir)
    system_entry = system_dir / "autostart" / "io.github.phonelock.PhoneLock.desktop"
    system_entry.parent.mkdir(parents=True)
    system_entry.write_text(desktop_entry(str(launcher), autostart=True), encoding="utf-8")
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)

    assert service.detect().state == "enabled"
    assert service.set_enabled(False).state == "disabled"
    assert service.detect().state == "disabled"

    status = service.set_enabled(True)
    assert status.state == "enabled"
    user_entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    assert not user_entry.exists()
    assert system_entry.exists()


@linux_only
def test_linux_stale_entry_is_detected_and_repaired(tmp_path) -> None:
    launcher = tmp_path / "current" / "phonelock"
    env = _linux_environment(tmp_path, launcher)
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    entry.parent.mkdir(parents=True)
    entry.write_text(desktop_entry("/opt/old/PhoneLock/phonelock", autostart=True), encoding="utf-8")

    status = service.detect()
    assert status.state == "stale"
    assert status.editable

    assert service.set_enabled(True).state == "enabled"
    assert f"Exec={launcher} --tray\n" in entry.read_text("utf-8")


@linux_only
def test_linux_stale_entry_uses_relative_exec_as_stale(tmp_path) -> None:
    launcher = tmp_path / "phonelock"
    env = _linux_environment(tmp_path, launcher)
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    entry.parent.mkdir(parents=True)
    entry.write_text(desktop_entry("phonelock", autostart=True), encoding="utf-8")
    assert service.detect().state == "stale"


@linux_only
def test_linux_respects_desktop_session_and_only_show(tmp_path) -> None:
    launcher = tmp_path / "phonelock"
    env = _linux_environment(tmp_path, launcher)
    env["XDG_CURRENT_DESKTOP"] = "GNOME"
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)
    status = service.detect()
    assert status.state == "unavailable"
    assert not status.editable
    with pytest.raises(AutostartError):
        service.set_enabled(True)

    env["XDG_CURRENT_DESKTOP"] = "KDE"
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    entry.parent.mkdir(parents=True)
    entry.write_text(desktop_entry(str(launcher), autostart=True).replace("KDE;", "GNOME;"), encoding="utf-8")
    assert service.detect().state == "disabled"


@linux_only
def test_linux_invalid_entries_report_errors(tmp_path) -> None:
    launcher = tmp_path / "phonelock"
    env = _linux_environment(tmp_path, launcher)
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    entry.parent.mkdir(parents=True)

    entry.write_text("not a desktop entry\n", encoding="utf-8")
    status = service.detect()
    assert status.state == "error"
    assert not status.editable

    entry.write_text("[Desktop Entry]\nType=Application\n", encoding="utf-8")
    assert service.detect().state == "error"

    entry.write_text("[Desktop Entry]\nHidden=true\n", encoding="utf-8")
    assert service.detect().state == "disabled"


@linux_only
def test_linux_reinstall_preserves_user_autostart_choice(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    launcher = tmp_path / ".local" / "bin" / "phonelock"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    install_assets(str(launcher))

    env = _linux_environment(tmp_path, launcher)
    service = LinuxAutostart(LaunchCommand((str(launcher), "--tray")), env)
    assert service.set_enabled(False).state == "disabled"

    install_assets(str(launcher))
    entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    assert "Hidden=true" in entry.read_text("utf-8")
    assert service.detect().state == "disabled"


def test_current_launch_command_variants(tmp_path, monkeypatch) -> None:
    launcher = tmp_path / ("phonelock.exe" if os.name == "nt" else "phonelock")
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert current_launch_command() == LaunchCommand((os.path.abspath(launcher), "--tray"))

    monkeypatch.setattr(sys, "argv", ["pytest"])
    assert current_launch_command().argv[0] == os.path.abspath(sys.executable)
    assert current_launch_command().argv[1:] == ("-m", "phonelock", "--tray")

    executable = tmp_path / "PhoneLock.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    assert current_launch_command() == LaunchCommand((str(executable), "--tray"))


def test_windows_enable_disable_and_repair() -> None:
    executable = r"C:\Program Files\PhoneLock\PhoneLock.exe"
    launch = LaunchCommand((executable, "--tray"))
    registry = FakeRegistry()
    service = WindowsAutostart(launch, registry)

    assert service.detect().state == "disabled"
    status = service.set_enabled(True)
    assert status.state == "enabled"
    assert registry.run_values["PhoneLock"] == f'"{executable}" --tray'
    assert "PhoneLock" not in registry.approved_values

    registry.run_values["PhoneLock"] = r'"C:\Old\PhoneLock\PhoneLock.exe" --tray'
    status = service.detect()
    assert status.state == "stale"
    assert service.set_enabled(True).state == "enabled"

    status = service.set_enabled(False)
    assert status.state == "disabled"
    assert "PhoneLock" not in registry.run_values


@pytest.mark.parametrize("marker", [0x03, 0x07])
def test_windows_task_manager_disable_is_detected_and_cleared(marker: int) -> None:
    launch = LaunchCommand((r"C:\PhoneLock\PhoneLock.exe", "--tray"))
    registry = FakeRegistry()
    registry.run_values["PhoneLock"] = r'"C:\PhoneLock\PhoneLock.exe" --tray'
    registry.approved_values["PhoneLock"] = bytes([marker]) + b"\x00" * 11
    service = WindowsAutostart(launch, registry)

    status = service.detect()
    assert status.state == "disabled"
    assert status.editable
    assert "任务管理器" in status.detail

    assert service.set_enabled(True).state == "enabled"
    assert "PhoneLock" not in registry.approved_values


@pytest.mark.parametrize("marker", [0x02, 0x06])
def test_windows_known_enabled_approval_markers(marker: int) -> None:
    launch = LaunchCommand((r"C:\PhoneLock\PhoneLock.exe", "--tray"))
    registry = FakeRegistry()
    registry.run_values["PhoneLock"] = r'"C:\PhoneLock\PhoneLock.exe" --tray'
    registry.approved_values["PhoneLock"] = bytes([marker]) + b"\x00" * 11
    assert WindowsAutostart(launch, registry).detect().state == "enabled"


def test_windows_unknown_approval_and_bad_commands_are_errors() -> None:
    launch = LaunchCommand((r"C:\PhoneLock\PhoneLock.exe", "--tray"))
    registry = FakeRegistry()
    service = WindowsAutostart(launch, registry)

    registry.run_values["PhoneLock"] = '"C:\\PhoneLock\\PhoneLock.exe" --tray'
    registry.approved_values["PhoneLock"] = b"\x04" + b"\x00" * 11
    status = service.detect()
    assert status.state == "error"
    assert not status.editable

    registry.approved_values.pop("PhoneLock")
    for command in ("", '"C:\\PhoneLock\\PhoneLock.exe'):
        registry.run_values["PhoneLock"] = command
        assert service.detect().state == "error"

    registry.run_values["PhoneLock"] = b"bytes"
    assert service.detect().state == "error"


def test_windows_write_and_verification_failures() -> None:
    launch = LaunchCommand((r"C:\PhoneLock\PhoneLock.exe", "--tray"))
    registry = FakeRegistry()
    service = WindowsAutostart(launch, registry)
    registry.fail_write = PermissionError("denied")
    with pytest.raises(AutostartError, match="无法保存"):
        service.set_enabled(True)

    registry.fail_write = None
    registry.ignore_write = True
    with pytest.raises(AutostartError, match="未生效"):
        service.set_enabled(True)


def test_autostart_status_copy() -> None:
    assert autostart_status_text(AutostartStatus("enabled")) == "已开启：登录后会自动在托盘中运行。"
    assert "未设置" in autostart_status_text(AutostartStatus("disabled", "未设置登录自启动。"))
    assert "其他位置" in autostart_status_text(AutostartStatus("stale", "已有自启动项指向其他位置。"))
    assert "不支持" in autostart_status_text(AutostartStatus("unavailable", "当前系统不支持。", False))
    assert "失败" in autostart_status_text(AutostartStatus("error", "读取失败。", False))
