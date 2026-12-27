"""
Egress guard for mcp-server-fetch (issue #272).

mcp-fetch sits on ai-workstation, where it can reach openhands, the
loadout-manager, Qdrant, Grafana, n8n and the host's LAN. The model decides
what to fetch, and a prompt-injected page can steer it, so the bearer token on
the MCP port does not help: the caller is the model.

The image installs this module into the fetch server's venv with a ``.pth``
line, so it is loaded at interpreter start, before mcp-server-fetch imports
anything. It wraps ``socket.socket.connect`` (and ``connect_ex``): every TCP
connection the process opens, whatever library opens it (httpx for pages and
robots.txt, each redirect hop, anything else), is checked against the address
it is about to connect to, and refused unless that address is public. Checking
at connect time, on the resolved address, also covers redirects to private
hosts and DNS rebinding (a name that resolved to a public address for one
request and to a private one for the next).

Refused: private (RFC1918, unique local, site-local), loopback, link-local
(and cloud metadata), CGNAT, multicast, reserved and documentation ranges,
every IPv6 address outside global unicast (2000::/3), and the IPv6 forms that
carry an IPv4 address (NAT64, 6to4, Teredo; an IPv4-mapped address is judged
as the IPv4 address it carries). Container names resolve to the Docker
networks' private addresses, so they are refused too. The same policy as the
browser's (../browser/egress-proxy.mjs).
Unix sockets and other families are not affected.

One private address is allowed: the proxy the fetch server was started with
(``--proxy-url``, mcp-egress since #68), on its port only. The container has no
other way out, so page requests go there, and mcp-egress makes the same check on
the address it connects to. Stdlib only.
"""

import errno
import ipaddress
import socket
import sys
from urllib.parse import urlsplit

# ipaddress calls much of the unassigned and deprecated IPv6 space "global" (fec0::1,
# ::a00:1), so IPv6 is allowed from 2000::/3 only.
_GLOBAL_UNICAST6 = ipaddress.ip_network("2000::/3")
# Refused although ipaddress may call them global: IETF protocol assignments (all of
# 2001::/23, Teredo included), 6to4 (it carries an IPv4 address) and the old 6to4 relay.
_ALSO_BLOCKED = [ipaddress.ip_network(n) for n in ("192.0.0.0/24", "192.88.99.0/24", "2001::/23", "2002::/16")]
_INET = (socket.AF_INET, socket.AF_INET6)


def is_blocked(host: str) -> bool:
    """True unless ``host`` is a public unicast IP address (anything that is not an IP is blocked)."""
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return True
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return is_blocked(str(ip.ipv4_mapped))
        if ip not in _GLOBAL_UNICAST6:
            return True
    return not ip.is_global or ip.is_multicast or any(ip in net for net in _ALSO_BLOCKED)


def _proxy_from_args(argv):
    """(host, port) of the ``--proxy-url`` in ``argv``, or None."""
    url = None
    for i, arg in enumerate(argv):
        if arg == "--proxy-url" and i + 1 < len(argv):
            url = argv[i + 1]
        elif arg.startswith("--proxy-url="):
            url = arg.split("=", 1)[1]
    if not url:
        return None
    try:
        parts = urlsplit(url)
        return (parts.hostname, parts.port) if parts.hostname and parts.port else None
    except ValueError:
        return None


def _is_the_proxy(host, port) -> bool:
    """Is this the address and port of the configured proxy? Read at connect time: sys.argv is
    not set yet when the .pth line loads this module."""
    proxy = _proxy_from_args(getattr(sys, "argv", None) or [])
    if proxy is None or port != proxy[1]:
        return False
    if host == proxy[0]:
        return True
    try:
        return host in {info[4][0] for info in socket.getaddrinfo(proxy[0], proxy[1], type=socket.SOCK_STREAM)}
    except OSError:
        return False


def _refusal(host) -> PermissionError:
    return PermissionError(
        errno.EACCES,
        f"mcp-fetch egress policy (#272): refusing to connect to {host}, a private, loopback or link-local "
        "address; only public internet addresses can be fetched")


def _checked(sock, address):
    """The address to connect to, or PermissionError. A host name is resolved here, and every
    address it resolves to must be public; the connection then goes to the address that was checked."""
    if sock.family not in _INET or not isinstance(address, tuple) or not address:
        return address
    host, rest = address[0], address[1:]
    if rest and _is_the_proxy(str(host), rest[0]):
        return address
    try:
        ipaddress.ip_address(str(host).split("%", 1)[0])
        literal = True
    except ValueError:
        literal = False
    if literal:
        if is_blocked(str(host)):
            raise _refusal(host)
        return address
    infos = socket.getaddrinfo(host, rest[0] if rest else None, sock.family, sock.type)
    addresses = [info[4][0] for info in infos]
    if not addresses or any(is_blocked(a) for a in addresses):
        raise _refusal(host)
    return (addresses[0], *rest)


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def _guarded_connect(self, address):
    return _connect(self, _checked(self, address))


def _guarded_connect_ex(self, address):
    try:
        address = _checked(self, address)
    except PermissionError as exc:
        return exc.errno
    return _connect_ex(self, address)


def install():
    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex


def uninstall():
    """For the tests, which import this module into a process that needs loopback."""
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex


install()
