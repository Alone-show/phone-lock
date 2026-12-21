"""Small, dependency-free platform helpers shared by the desktop modules."""

from __future__ import annotations

import os
import sys


def is_windows() -> bool:
    """Return True when running on Windows.

    ``os.name`` is preferred for runtime checks; ``sys.platform`` keeps the
    helper testable on other systems by monkeypatching either value.
    """

    return os.name == "nt" or sys.platform.startswith("win")


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def platform_label() -> str:
    if is_windows():
        return "windows"
    if is_linux():
        return "linux"
    return sys.platform or os.name