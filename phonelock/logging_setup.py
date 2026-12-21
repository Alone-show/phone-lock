"""Logging to a rotating private file and optionally stderr."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from .paths import log_file, state_dir
from .storage import ensure_private_dir

_configured = False


def setup_logging(verbose: bool = False) -> None:
    global _configured
    if _configured:
        if verbose:
            logging.getLogger().setLevel(logging.DEBUG)
        return
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    stream.setLevel(logging.DEBUG if verbose else logging.WARNING)
    root.addHandler(stream)

    try:
        target = log_file()
        ensure_private_dir(state_dir())
        ensure_private_dir(target.parent)
        handler = RotatingFileHandler(target, maxBytes=1_048_576, backupCount=3, encoding="utf-8")
        handler.setFormatter(formatter)
        root.addHandler(handler)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except OSError:
        root.warning("无法创建日志文件", exc_info=True)

    logging.getLogger("dbus_next").setLevel(logging.WARNING)
    logging.getLogger("global_shortcut_portal").setLevel(logging.INFO)
    _configured = True
