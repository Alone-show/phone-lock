#!/usr/bin/env python3
"""Build a Debian package for the PhoneLock desktop application.

The package contains only PhoneLock's own Python code and assets. Qt,
cryptography and Python are declared as Debian dependencies, so the package is
architecture independent and does not bundle third-party libraries.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phonelock.constants import APP_ID, AUTOSTART_DESKTOP_NAME
from phonelock.install_assets import desktop_entry


def project_version() -> str:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]["version"]


def build_deb(version: str, revision: str, output_dir: Path) -> Path:
    staging = Path(tempfile.mkdtemp(prefix="phonelock-deb-"))
    try:
        staging.chmod(0o755)
        package = staging / "usr/lib/python3/dist-packages/phonelock"
        shutil.copytree(
            ROOT / "phonelock",
            package,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )

        launcher = staging / "usr/bin/phonelock"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(
            "#!/usr/bin/python3\n"
            "from phonelock.cli import main\n"
            "raise SystemExit(main())\n",
            encoding="utf-8",
        )

        icon = staging / f"usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg"
        icon.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "phonelock/assets/icon.svg", icon)

        app_entry = staging / f"usr/share/applications/{AUTOSTART_DESKTOP_NAME}"
        app_entry.parent.mkdir(parents=True, exist_ok=True)
        app_entry.write_text(desktop_entry("/usr/bin/phonelock"), encoding="utf-8")

        auto_entry = staging / f"etc/xdg/autostart/{AUTOSTART_DESKTOP_NAME}"
        auto_entry.parent.mkdir(parents=True, exist_ok=True)
        auto_entry.write_text(desktop_entry("/usr/bin/phonelock", autostart=True), encoding="utf-8")

        doc = staging / "usr/share/doc/phonelock"
        doc.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "README.md", doc / "README.md")
        shutil.copyfile(ROOT / "packaging/debian/copyright", doc / "copyright")
        preview = doc / "docs/tray-panel-preview.png"
        preview.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "docs/tray-panel-preview.png", preview)

        # Normalise modes before computing metadata. The launcher is the only
        # executable file; every other installed file is documentation or data.
        for path in staging.rglob("*"):
            if path.is_file():
                path.chmod(0o755 if path == launcher else 0o644)
            elif path.is_dir():
                path.chmod(0o755)

        md5_lines: list[str] = []
        installed_bytes = 0
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            data = path.read_bytes()
            installed_bytes += len(data)
            md5_lines.append(f"{hashlib.md5(data).hexdigest()}  {path.relative_to(staging)}")

        control_dir = staging / "DEBIAN"
        control_dir.mkdir()
        (control_dir / "md5sums").write_text("\n".join(md5_lines) + "\n", encoding="utf-8")
        depends = (
            "python3 (>= 3.11), python3-pyside6.qtcore, python3-pyside6.qtgui, "
            "python3-pyside6.qtwidgets, python3-pyside6.qtnetwork, "
            "python3-pyside6.qtsvg, python3-cryptography"
        )
        control = (
            "Package: phonelock\n"
            f"Version: {version}-{revision}\n"
            "Section: utils\n"
            "Priority: optional\n"
            "Architecture: all\n"
            f"Depends: {depends}\n"
            "Maintainer: Alone-show <1309732800@qq.com>\n"
            "Homepage: https://github.com/Alone-show/phone-lock\n"
            f"Installed-Size: {max(1, (installed_bytes + 1023) // 1024)}\n"
            "Description: Lock an Android phone from a Linux/KDE desktop over the local network\n"
            " PhoneLock pairs a Linux/KDE desktop with an Android app over the local network.\n"
            " A global hotkey or the tray panel locks the paired phone.\n"
        )
        (control_dir / "control").write_text(control, encoding="utf-8")
        for path in control_dir.iterdir():
            path.chmod(0o644)

        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / f"phonelock_{version}-{revision}_all.deb"
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "--build", str(staging), str(output)],
            check=True,
        )
        return output
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the PhoneLock .deb package")
    parser.add_argument("--version", default=project_version())
    parser.add_argument("--revision", default="1")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)
    output = build_deb(args.version, args.revision, args.output_dir)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
