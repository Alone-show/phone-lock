"""IPv4 interface enumeration for LAN discovery (Linux and Windows)."""

from __future__ import annotations

import ctypes
import ipaddress
import logging
import socket
import struct
from collections.abc import Callable, Iterable

from .platform_support import is_windows

log = logging.getLogger(__name__)

InterfaceInfo = tuple[str, str, str | None]

_AF_INET = 2
_ERROR_BUFFER_OVERFLOW = 111
_GAA_FLAG_SKIP_ANYCAST = 0x0002
_GAA_FLAG_SKIP_MULTICAST = 0x0004
_GAA_FLAG_SKIP_DNS_SERVER = 0x0008
_IF_OPER_STATUS_UP = 1
_IF_TYPE_SOFTWARE_LOOPBACK = 24


def broadcast_for(address: str, prefix_length: int) -> str | None:
    """Return the directed IPv4 broadcast address, or None when not useful."""

    if not 1 <= prefix_length <= 30:
        return None
    try:
        network = ipaddress.IPv4Interface(f"{address}/{prefix_length}").network
    except ValueError:
        return None
    return str(network.broadcast_address)


class _SocketAddress(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _SockaddrIn(ctypes.Structure):
    _fields_ = [
        ("sin_family", ctypes.c_ushort),
        ("sin_port", ctypes.c_ushort),
        ("sin_addr", ctypes.c_ubyte * 4),
        ("sin_zero", ctypes.c_ubyte * 8),
    ]


class _UnicastAddress(ctypes.Structure):
    pass


_UnicastAddress._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_UnicastAddress)),
    ("Address", _SocketAddress),
    ("PrefixOrigin", ctypes.c_int),
    ("SuffixOrigin", ctypes.c_int),
    ("DadState", ctypes.c_int),
    ("ValidLifetime", ctypes.c_ulong),
    ("PreferredLifetime", ctypes.c_ulong),
    ("LeaseLifetime", ctypes.c_ulong),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
]


class _AdapterAddresses(ctypes.Structure):
    pass


_AdapterAddresses._fields_ = [
    ("Length", ctypes.c_ulong),
    ("IfIndex", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_AdapterAddresses)),
    ("AdapterName", ctypes.c_void_p),
    ("FirstUnicastAddress", ctypes.POINTER(_UnicastAddress)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_void_p),
    ("Description", ctypes.c_void_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Mtu", ctypes.c_ulong),
    ("IfType", ctypes.c_ulong),
    ("OperStatus", ctypes.c_int),
]


def _query_adapters_addresses() -> list[_AdapterAddresses]:
    """Call GetAdaptersAddresses and return copied adapter records."""

    from ctypes import wintypes

    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    function = iphlpapi.GetAdaptersAddresses
    function.argtypes = [
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
    ]
    function.restype = wintypes.ULONG
    flags = _GAA_FLAG_SKIP_ANYCAST | _GAA_FLAG_SKIP_MULTICAST | _GAA_FLAG_SKIP_DNS_SERVER
    size = wintypes.ULONG(16 * 1024)
    buffer = None
    for _attempt in range(3):
        buffer = ctypes.create_string_buffer(size.value)
        result = function(_AF_INET, flags, None, ctypes.cast(buffer, ctypes.c_void_p), ctypes.byref(size))
        if result != _ERROR_BUFFER_OVERFLOW:
            break
    else:
        return []
    if result != 0 or not size.value:
        log.debug("GetAdaptersAddresses failed: code=%s", result)
        return []
    adapters: list[_AdapterAddresses] = []
    pointer = ctypes.cast(buffer, ctypes.POINTER(_AdapterAddresses))
    while pointer:
        adapters.append(pointer.contents)
        if not pointer.contents.Next:
            break
        pointer = pointer.contents.Next
    return adapters


def _adapters_from_pointer(query: Callable[[], list[_AdapterAddresses]]) -> list[InterfaceInfo]:
    result: list[InterfaceInfo] = []
    try:
        adapters = query()
    except Exception as exc:  # noqa: BLE001 - network listing is best effort
        log.debug("Windows interface enumeration failed: %s", exc)
        return []
    for adapter in adapters:
        if adapter.OperStatus != _IF_OPER_STATUS_UP or adapter.IfType == _IF_TYPE_SOFTWARE_LOOPBACK:
            continue
        name = adapter.FriendlyName or f"adapter-{int(adapter.IfIndex)}"
        unicast = adapter.FirstUnicastAddress
        while unicast:
            info = unicast.contents.Address
            if info.lpSockaddr and info.iSockaddrLength >= ctypes.sizeof(_SockaddrIn):
                sockaddr = ctypes.cast(info.lpSockaddr, ctypes.POINTER(_SockaddrIn)).contents
                if sockaddr.sin_family == _AF_INET:
                    address = socket.inet_ntoa(bytes(sockaddr.sin_addr))
                    if address != "0.0.0.0" and not address.startswith("127."):
                        broadcast = broadcast_for(address, int(unicast.contents.OnLinkPrefixLength))
                        result.append((str(name), address, broadcast))
            unicast = unicast.contents.Next
    return result


def windows_ipv4_interfaces(query: Callable[[], list[_AdapterAddresses]] | None = None) -> list[InterfaceInfo]:
    return _adapters_from_pointer(query or _query_adapters_addresses)


def _linux_ipv4_interfaces() -> list[InterfaceInfo]:
    result: list[InterfaceInfo] = []
    try:
        import fcntl

        def ifreq(name: str) -> bytes:
            return struct.pack("256s", name.encode("utf-8")[:15])

        probes: list[tuple[str, socket.socket]] = []
        try:
            for _index, name in socket.if_nameindex():
                if not name or name == "lo":
                    continue
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probes.append((name, probe))
            for name, probe in probes:
                try:
                    flags = struct.unpack_from("H", fcntl.ioctl(probe.fileno(), 0x8913, ifreq(name)), 16)[0]
                    if not flags & 0x1 or flags & 0x8:
                        continue
                    address = socket.inet_ntoa(fcntl.ioctl(probe.fileno(), 0x8915, ifreq(name))[20:24])
                    broadcast: str | None
                    try:
                        broadcast = socket.inet_ntoa(fcntl.ioctl(probe.fileno(), 0x8919, ifreq(name))[20:24])
                    except OSError:
                        broadcast = None
                    result.append((name, address, broadcast))
                except OSError:
                    continue
        finally:
            for _name, probe in probes:
                probe.close()
    except (ImportError, OSError):
        pass
    return result


def ipv4_interfaces() -> list[InterfaceInfo]:
    """Best-effort active IPv4 interfaces: (name, address, broadcast)."""

    if is_windows():
        return windows_ipv4_interfaces()
    return _linux_ipv4_interfaces()


def normalize_interfaces(interfaces: Iterable[InterfaceInfo]) -> list[InterfaceInfo]:
    """Deduplicate interface records while preserving a stable order."""

    seen: set[tuple[str, str]] = set()
    result: list[InterfaceInfo] = []
    for name, address, broadcast in interfaces:
        key = (name, address)
        if key in seen:
            continue
        seen.add(key)
        result.append((name, address, broadcast))
    return result