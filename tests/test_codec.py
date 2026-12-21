from __future__ import annotations

import struct

import pytest

from phonelock.codec import encode_frame, recv_frame, send_frame
from phonelock.errors import FrameError


def test_frame_roundtrip() -> None:
    from socket import socketpair

    a, b = socketpair()
    try:
        send_frame(a, {"v": 1, "type": "hello", "text": "你好"})
        assert recv_frame(b) == {"v": 1, "type": "hello", "text": "你好"}
    finally:
        a.close()
        b.close()


def test_rejects_oversized_and_invalid_frames() -> None:
    with pytest.raises(FrameError):
        encode_frame({"v": 1, "type": "x", "data": "a" * 70000})
    with pytest.raises(FrameError):
        encode_frame({"v": 1, "type": "x", "data": float("nan")})

    with pytest.raises(FrameError):
        from phonelock.codec import decode_payload

        decode_payload(b"[]")
    with pytest.raises(FrameError):
        from phonelock.codec import decode_payload

        decode_payload(b'{"v":2,"type":"x"}')
    with pytest.raises(FrameError):
        from phonelock.codec import decode_payload

        decode_payload(b'{"v":1}')


def test_invalid_length_prefix() -> None:
    from socket import socketpair

    a, b = socketpair()
    try:
        a.sendall(struct.pack(">I", 0))
        with pytest.raises(FrameError):
            recv_frame(b)
    finally:
        a.close()
        b.close()
