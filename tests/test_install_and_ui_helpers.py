from __future__ import annotations

import os
from pathlib import Path

import pytest

from phonelock.app import parse_manual_address
from phonelock.install_assets import desktop_entry, install_assets


def test_parse_manual_address() -> None:
    assert parse_manual_address("192.168.1.20") == ("192.168.1.20", 53320)
    assert parse_manual_address(" 192.168.1.20:60000 ") == ("192.168.1.20", 60000)
    assert parse_manual_address("") is None
    assert parse_manual_address("host.local") is None
    assert parse_manual_address("192.168.1.20:0") is None
    assert parse_manual_address("192.168.1.20:abc") is None
    assert parse_manual_address("999.1.1.1") is None


def test_desktop_entry_has_stable_identity_and_autostart() -> None:
    normal = desktop_entry("/home/example/.local/bin/phonelock")
    assert "Type=Application" in normal
    assert "Exec=/home/example/.local/bin/phonelock\n" in normal
    assert "Icon=io.github.phonelock.PhoneLock" in normal
    assert "Categories=Utility;" in normal
    auto = desktop_entry("/home/example/.local/bin/phonelock", autostart=True)
    assert "Exec=/home/example/.local/bin/phonelock --tray" in auto
    assert "X-GNOME-Autostart-enabled=true" in auto
    assert "OnlyShowIn=KDE;" in auto


@pytest.mark.skipif(os.name == "nt", reason="XDG desktop install is Linux-only")
def test_install_assets_writes_expected_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    launcher = tmp_path / ".local" / "bin" / "phonelock"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    paths = install_assets(str(launcher))
    assert len(paths) == 3
    app_entry = tmp_path / ".local/share/applications/io.github.phonelock.PhoneLock.desktop"
    auto_entry = tmp_path / ".config/autostart/io.github.phonelock.PhoneLock.desktop"
    icon = tmp_path / ".local/share/icons/hicolor/scalable/apps/io.github.phonelock.PhoneLock.svg"
    assert app_entry.exists() and auto_entry.exists() and icon.exists()
    assert "Exec=" in app_entry.read_text("utf-8")
    assert "--tray" in auto_entry.read_text("utf-8")
    assert icon.read_text("utf-8").lstrip().startswith("<svg")


def test_windows_uninstaller_cleans_panel_created_autostart_entries() -> None:
    script = (
        Path(__file__).parents[1] / "packaging" / "windows" / "phonelock.iss"
    ).read_text("utf-8")
    assert "RegDeleteValue(HKEY_CURRENT_USER" in script
    assert r"CurrentVersion\Run" in script
    assert r"StartupApproved\Run" in script
