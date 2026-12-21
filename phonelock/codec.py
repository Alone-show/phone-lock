"""Length-prefixed JSON framing used on TCP."""

from __future__ import annotations

import json
import socket
import struct
from typing import Any

from .constants import MAX_FRAME_BYTES, PROTOCOL_VERSION
from .errors import FrameError

_HEADER = struct.Struct(">I")


def encode_frame(message: dict[str, Any]) -> bytes:
    if not isinstance(message, dict):
        raise FrameError("message must be a JSON object")
    try:
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise FrameError("message is not JSON serializable") from exc
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise FrameError(f"frame size {len(payload)} is outside 1..{MAX_FRAME_BYTES}")
    return _HEADER.pack(len(payload)) + payload


def decode_payload(payload: bytes) -> dict[str, Any]:
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise FrameError("frame size is outside the allowed range")
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameError("frame is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise FrameError("frame must contain a JSON object")
    if value.get("v") != PROTOCOL_VERSION:
        raise FrameError("unsupported protocol version")
    if not isinstance(value.get("type"), str) or not value["type"]:
        raise FrameError("message has no type")
    return value


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks: list[bytes] = []
    remaining = count
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("connection closed while reading a frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_frame(sock: socket.socket) -> dict[str, Any]:
    header = _recv_exact(sock, 4)
    (length,) = _HEADER.unpack(header)
    if not 1 <= length <= MAX_FRAME_BYTES:
        raise FrameError(f"frame length {length} is invalid")
    return decode_payload(_recv_exact(sock, length))


def send_frame(sock: socket.socket, message: dict[str, Any]) -> None:
    sock.sendall(encode_frame(message))
