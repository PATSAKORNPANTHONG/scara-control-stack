"""Run pytest with controller/network access blocked before collection.

Only loopback ephemeral ports are allowed for isolated test servers and event
loops. Fixed local PLC ports and all non-loopback endpoints stay unavailable.
This guard is process-local; subprocess tests require separate review.
"""

import errno
import ipaddress
import socket
import sys
from pathlib import Path


def _allowed(host, port):
    try:
        local = str(host).lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        return local and 49152 <= int(port) <= 65535
    except (ValueError, TypeError):
        return False


def _check(address):
    if not isinstance(address, tuple) or len(address) < 2 or not _allowed(address[0], address[1]):
        raise OSError(errno.EPERM, "Offline pytest blocked a non-test network endpoint")


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_getaddrinfo = socket.getaddrinfo


def _offline_connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        _check(address)
    return _connect(self, address)


def _offline_connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        _check(address)
    return _connect_ex(self, address)


def _offline_getaddrinfo(host, port, *args, **kwargs):
    # Prevent external DNS lookups before connect() can reject them. Passive
    # server address discovery with host=None is local and remains available.
    if host is not None:
        _check((host, port))
    return _getaddrinfo(host, port, *args, **kwargs)


socket.socket.connect = _offline_connect
socket.socket.connect_ex = _offline_connect_ex
socket.getaddrinfo = _offline_getaddrinfo

if __name__ == "__main__":
    # Match `python -m pytest` from the project wrapper's application cwd.
    # Executing this helper by file path otherwise puts only tests/ on sys.path
    # and hides cross-layer modules such as Codesys_File during collection.
    sys.path.insert(0, str(Path.cwd()))
    import pytest

    raise SystemExit(pytest.main(sys.argv[1:]))
