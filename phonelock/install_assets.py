"""Install the XDG desktop entry, icon and login autostart entry."""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path

from .constants import APP_ID, APP_NAME, APP_NAME_ZH, AUTOSTART_DESKTOP_NAME


def _exec_quote(value: str) -> str:
    if not any(ch in value for ch in ' \t\n"\'\\$`'):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def desktop_entry(
    exec_path: str,
    *,
    autostart: bool = False,
    arguments: tuple[str, ...] = (),
) -> str:
    argv = [exec_path, *arguments]
    if autostart and "--tray" not in argv:
        argv.append("--tray")
    name = APP_NAME_ZH
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={name}",
        f"Name[en]={APP_NAME}",
        "Comment=用电脑快捷键锁定同一局域网内的手机",
        "Exec=" + " ".join(_exec_quote(argument) for argument in argv),
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=Utility;",
        "StartupNotify=true",
    ]
    if autostart:
        lines.extend(
            [
                "X-GNOME-Autostart-enabled=true",
                "X-GNOME-Autostart-Delay=2",
                "X-KDE-autostart-after=panel",
                "X-KDE-autostart-phase=2",
                "OnlyShowIn=KDE;",
            ]
        )
    return "\n".join(lines) + "\n"


def install_assets(exec_path: str | None = None) -> list[Path]:
    home = Path.home()
    launcher = Path(exec_path).expanduser() if exec_path else home / ".local" / "bin" / "phonelock"
    launcher = launcher.resolve() if launcher.is_symlink() else launcher
    applications = home / ".local" / "share" / "applications"
    icons = home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    autostart = home / ".config" / "autostart"
    for directory in (applications, icons, autostart):
        directory.mkdir(parents=True, exist_ok=True)

    icon_src = Path(__file__).resolve().parent / "assets" / "icon.svg"
    icon_dst = icons / f"{APP_ID}.svg"
    shutil.copyfile(icon_src, icon_dst)
    os.chmod(icon_dst, 0o644)

    app_entry = applications / AUTOSTART_DESKTOP_NAME
    app_entry.write_text(desktop_entry(str(launcher)), encoding="utf-8")
    os.chmod(app_entry, 0o644)

    auto_entry = autostart / AUTOSTART_DESKTOP_NAME
    if not auto_entry.exists():
        # The app manages this file after installation. Reinstalling from
        # source must not silently undo a user's in-app autostart choice.
        auto_entry.write_text(desktop_entry(str(launcher), autostart=True), encoding="utf-8")
        os.chmod(auto_entry, 0o644)
    return [icon_dst, app_entry, auto_entry]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="安装 PhoneLock 的桌面入口、图标和自启动项")
    parser.add_argument("--exec", dest="exec_path", default=None, help="phonelock 可执行文件路径")
    args = parser.parse_args(argv)
    for path in install_assets(args.exec_path):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
