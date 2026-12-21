"""Domain errors with user-presentable messages."""

from __future__ import annotations


class PhoneLockError(Exception):
    """Base error."""


class ProtocolError(PhoneLockError):
    """Malformed or unexpected protocol data."""


class FrameError(ProtocolError):
    """Invalid frame on the wire."""


class PairError(PhoneLockError):
    """A pairing attempt failed."""

    def __init__(self, reason: str, message: str | None = None):
        super().__init__(message or reason)
        self.reason = reason


class ConfigError(PhoneLockError):
    """Configuration or trust store cannot be used."""


class DiscoveryError(PhoneLockError):
    """Discovery socket could not be started."""


class AutostartError(PhoneLockError):
    """The login autostart entry could not be read or changed."""
