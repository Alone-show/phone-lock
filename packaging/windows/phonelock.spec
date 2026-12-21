# -*- mode: python ; coding: utf-8 -*-
import os

from PyInstaller.utils.hooks import collect_data_files


SPEC_DIR = os.path.abspath(SPECPATH)
ROOT = os.path.abspath(os.path.join(SPEC_DIR, "..", ".."))
ICON = os.path.join(ROOT, "phonelock", "assets", "icon.ico")
VERSION_FILE = os.environ.get("PHONELOCK_VERSION_FILE") or None

datas = [
    (os.path.join(ROOT, "phonelock", "assets", "icon.svg"), os.path.join("phonelock", "assets")),
    (ICON, os.path.join("phonelock", "assets")),
]
datas += collect_data_files("cryptography", include_py_files=False)

a = Analysis(
    [os.path.join(SPEC_DIR, "entry.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe_gui = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PhoneLock",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=ICON,
    version=VERSION_FILE,
)
exe_cli = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="phonelock-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=ICON,
    version=VERSION_FILE,
)
coll = COLLECT(
    exe_gui,
    exe_cli,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="PhoneLock",
)