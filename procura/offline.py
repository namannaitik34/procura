"""Offline mode for private deployment: no data, prompts or outputs leave the machine.

Turn it on with PROCURA_OFFLINE=1 (run_private.ps1 does). Then:

* the model is the local open-weight one (PROCURA_BACKEND=local), never a cloud API;
* discovery searches the local library instead of the web, and document links are refused;
* `enforce()` blocks every network connection that is not to this machine (loopback), in this process, so a
  missed code path fails loudly instead of quietly sending data out.
"""

from __future__ import annotations

import ipaddress
import os
import socket

_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex
_original_getaddrinfo = socket.getaddrinfo


class OfflineViolation(ConnectionRefusedError):
    """Something tried to reach a host outside this machine while offline mode was on."""


def is_offline() -> bool:
    return os.getenv("PROCURA_OFFLINE", "").strip().lower() in ("1", "true", "yes", "on")


def _private_hosts() -> set[str]:
    """Hosts on your own private network that may be reached: the model server (OLLAMA_HOST) and any listed in
    PROCURA_PRIVATE_HOSTS (comma-separated), e.g. a GPU box in the same building."""
    from urllib.parse import urlsplit

    out = {h.strip().lower() for h in os.getenv("PROCURA_PRIVATE_HOSTS", "").split(",") if h.strip()}
    oh = os.getenv("OLLAMA_HOST", "")
    if oh:
        out.add((urlsplit(oh if "://" in oh else f"http://{oh}").hostname or "").lower())
    return out - {""}


def _is_local_host(host) -> bool:
    if host in ("localhost", "", None):
        return True
    private = _private_hosts()
    if str(host).lower() in private:
        return True
    for name in private:  # a private host given by name: allow the addresses it resolves to
        try:
            if any(info[4][0] == str(host) for info in _original_getaddrinfo(name, None)):
                return True
        except OSError:
            continue
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return str(host).lower().endswith(".localhost")


def _check(address) -> None:
    if isinstance(address, tuple) and address and not _is_local_host(address[0]):
        raise OfflineViolation(f"offline mode: blocked a connection to {address[0]}")


def _connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        _check(address)
    return _original_connect(self, address)


def _connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        _check(address)
    return _original_connect_ex(self, address)


def _getaddrinfo(host, *args, **kwargs):
    if not _is_local_host(host):
        raise OfflineViolation(f"offline mode: blocked a lookup of {host}")
    return _original_getaddrinfo(host, *args, **kwargs)


def enforce() -> None:
    """Block non-loopback connections and DNS lookups for the rest of this process."""
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.getaddrinfo = _getaddrinfo


def release() -> None:
    """Undo `enforce()` (tests only)."""
    socket.socket.connect = _original_connect
    socket.socket.connect_ex = _original_connect_ex
    socket.getaddrinfo = _original_getaddrinfo


def enforce_if_offline() -> bool:
    if is_offline():
        enforce()
        return True
    return False
