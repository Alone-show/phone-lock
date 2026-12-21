"""Small validation and encoding helpers shared by the desktop modules."""

from __future__ import annotations

import base64
import binascii
import re

from .constants import KIND_PC, KIND_PHONE, MAX_DEVICE_ID_CHARS, MAX_NAME_BYTES

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(value: object, *, field: str = "field") -> bytes:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a base64 string")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError(f"{field} is not valid base64") from exc


def valid_device_id(value: object) -> bool:
    return isinstance(value, str) and bool(_DEVICE_ID_RE.fullmatch(value)) and len(value) <= MAX_DEVICE_ID_CHARS


def valid_kind(value: object) -> bool:
    return value in (KIND_PC, KIND_PHONE)


def valid_name(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return 1 <= size <= MAX_NAME_BYTES and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def clip_utf8(value: str, limit: int = MAX_NAME_BYTES) -> str:
    """Return a single-line string whose UTF-8 encoding fits within *limit* bytes."""
    value = " ".join((value or "").split())
    if not value:
        return "Unnamed"
    out: list[str] = []
    used = 0
    for ch in value:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            ch = " "
        size = len(ch.encode("utf-8"))
        if used + size > limit:
            break
        out.append(ch)
        used += size
    return "".join(out).strip() or "Unnamed"
