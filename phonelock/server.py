"""TCP listener that accepts pairing requests (used by the desktop app)."""

from __future__ import annotations

import logging
import socket
import threading
from collections.abc import Callable

from .constants import CONTROL_PORT, PAIR_TIMEOUT
from .pairing import ConfirmFn, DeviceIdentity, PairOutcome, PairSuccess, pair_respond
from .platform_support import is_windows

log = logging.getLogger(__name__)


class PairingServer:
    """Accept pairing handshakes on a fixed TCP port.

    Only one pairing can be in progress at a time. Other connection attempts are
    read just far enough to answer ``pair_reject(not_available)``; this keeps a
    second unsolicited prompt from stacking up on the desktop.
    """

    def __init__(
        self,
        identity: DeviceIdentity,
        confirm: ConfirmFn,
        on_success: Callable[[PairSuccess], None],
        on_error: Callable[[str], None] | None = None,
        *,
        host: str = "0.0.0.0",
        port: int = CONTROL_PORT,
        timeout: float = PAIR_TIMEOUT,
    ) -> None:
        self.identity = identity.validated()
        self._confirm = confirm
        self._on_success = on_success
        self._on_error = on_error
        self._host = host
        self._requested_port = int(port)
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._active: set[socket.socket] = set()
        self._in_progress = False
        self.port = int(port)
        self.error: str | None = None

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if not is_windows():
            # On Windows SO_REUSEADDR allows another socket to hijack or share
            # the port; the default exclusive bind is what we want for pairing.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self._host, self._requested_port))
            sock.listen(8)
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.25)
        self.port = int(sock.getsockname()[1])
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="phonelock-pair-server", daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with self._lock:
                available = not self._in_progress
                if available:
                    self._in_progress = True
                self._active.add(conn)
            threading.Thread(
                target=self._handle,
                args=(conn, available),
                name="phonelock-pair-handler",
                daemon=True,
            ).start()

    def _handle(self, conn: socket.socket, available: bool) -> None:
        try:
            result: PairOutcome = pair_respond(
                conn,
                self.identity,
                self._confirm,
                available=available,
                timeout=self._timeout,
            )
            if result.ok and result.success is not None:
                if not self._stop.is_set():
                    try:
                        self._on_success(result.success)
                    except Exception:
                        log.exception("pairing success handler failed")
            else:
                if self._on_error is not None and not self._stop.is_set():
                    try:
                        self._on_error(result.error or "pairing_failed")
                    except Exception:
                        log.exception("pairing error handler failed")
        except Exception:
            log.exception("unexpected pairing server failure")
            try:
                conn.close()
            except OSError:
                pass
        finally:
            with self._lock:
                self._active.discard(conn)
                self._in_progress = False

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with self._lock:
            active = list(self._active)
        for conn in active:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
