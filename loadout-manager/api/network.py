"""Network configuration API endpoints."""

import logging
import asyncio
import json
import os
import socket
from typing import Dict, Optional
from fastapi import APIRouter

logger = logging.getLogger(__name__)

from . import access as api_access
from . import runtime
from . import secrets as secrets_api  # owns ENV_FILE; _run for subprocesses
from .log_limit import warn_occasionally

router = APIRouter()

# Caddy's admin API listens on 127.0.0.1:2019 INSIDE the caddy container (its
# default; compose.caddy.yml's healthcheck relies on that). It is not reachable
# as caddy:2019 from other containers, and publishing it on the Docker networks
# would let any container rewrite the proxy's config with no authentication. So
# it is read from inside the container with `docker exec`.
CADDY_SERVERS_URL = "http://127.0.0.1:2019/config/apps/http/servers/"


# Seconds for each command here: they only read, as the container state does, and get
# its limit. The Expose page (ui/src/utils/readLimit.js) must still get the reason
# when one hangs.
READ_TIMEOUT = runtime.READ_TIMEOUT_S


def _how_it_ended(rc: int) -> str:
    """How a failed command ended, for a reason: _run's time limit, or the exit code."""
    return f"timed out after {READ_TIMEOUT}s" if rc == 124 else f"exit {rc}"


async def _get_wireguard_status() -> Dict:
    """WireGuard state from `wg show`: ``connected`` is True when a peer has
    completed a handshake. Unknown (None) when `wg` cannot be run here, which is
    the case inside the loadout-manager container."""
    rc, out = await secrets_api._run(["wg", "show"], timeout=READ_TIMEOUT)
    if rc == 127:
        return {"connected": None, "peers": None,
                "reason": "wg is not available in this container"}
    if rc != 0:
        warn_occasionally(logger, "Network status: wg show failed (exit %s): %s",
                          rc, secrets_api.log_tail(out))
        return {"connected": None, "peers": None,
                "reason": f"wg show failed ({_how_it_ended(rc)}); "
                          "see the loadout-manager log"}
    lines = [l.strip() for l in out.splitlines()]
    return {
        "connected": any(l.startswith("latest handshake:") for l in lines),
        "peers": len([l for l in lines if l.startswith("peer:")]),
        "reason": None,
    }


# Virtual interfaces that say nothing about the host's network.
_VIRTUAL_PREFIXES = ("lo", "docker", "br-", "veth")


def _get_network_interfaces() -> Dict:
    """The network interfaces visible to this process, from psutil.

    Inside the loadout-manager container these are the container's own
    interfaces, not the host's NICs (``scope`` says which)."""
    scope = "container" if os.path.exists("/.dockerenv") else "host"
    try:
        import psutil
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except Exception as e:
        warn_occasionally(logger, "Network status: cannot read interfaces: %s: %s",
                          type(e).__name__, e)
        return {"available": False, "scope": scope, "items": [],
                "reason": f"cannot read interfaces: {type(e).__name__}; see the loadout-manager log"}
    items = []
    for name in sorted(addrs):
        if name.startswith(_VIRTUAL_PREFIXES):
            continue
        ips = [a.address for a in addrs[name] if a.family == socket.AF_INET]
        st = stats.get(name)
        items.append({
            "name": name,
            "ip": ips[0] if ips else None,
            "ips": ips,
            "is_up": st.isup if st else None,
            "speed_mbps": (st.speed or None) if st else None,   # psutil reports 0 for unknown
        })
    return {"available": True, "scope": scope, "items": items}


async def _caddy_state() -> Dict:
    try:
        states = await runtime.container_states()
    except runtime.DockerUnavailable as e:
        warn_occasionally(logger, "Network status: Docker unavailable: %s", e)
        return {"running": None, "status": "unknown",
                "reason": f"{e.answer}; see the loadout-manager log"}
    st = states.get("caddy")
    if st is None:
        return {"running": False, "status": runtime.NOT_DEPLOYED, "reason": None}
    return {"running": st["status"] == "running", "status": st["status"], "reason": None}


# ── Routes: what Caddy is configured to proxy ────────────────────────────────
#
# Parsed from Caddy's running config (JSON), not from the Caddyfile text, so
# what is listed is what Caddy serves. Caddy nests routes: a site block is a
# route matching hosts whose handler is a subroute; a `handle /x/*` block is a
# route matching a path whose handler is another subroute holding the
# forward_auth check (a reverse_proxy with `handle_response`), any rewrites and
# the final reverse_proxy. The walk below follows that nesting.

def _is_forward_auth(handler: Dict) -> bool:
    return (handler.get("handler") == "reverse_proxy"
            and (bool(handler.get("handle_response"))
                 or str((handler.get("rewrite") or {}).get("uri", "")).startswith("/outpost.")))


def _dials(handler: Dict) -> list:
    return [str(u["dial"]) for u in handler.get("upstreams") or []
            if isinstance(u, dict) and u.get("dial")]


def _match_lists(route: Dict, key: str) -> list:
    out: list = []
    for m in route.get("match") or []:
        for v in (m.get(key) or []) if isinstance(m, dict) else []:
            if str(v) not in out:
                out.append(str(v))
    return out


def _walk_routes(routes, hosts: list, paths: list, auth: Optional[str], out: list) -> None:
    if not isinstance(routes, list):
        return
    # A forward_auth check guards the proxies beside it and below it.
    for r in routes:
        for h in r.get("handle") or []:
            if isinstance(h, dict) and _is_forward_auth(h) and auth is None:
                auth = ", ".join(_dials(h)) or "forward_auth"
    for r in routes:
        r_hosts = _match_lists(r, "host") or hosts
        r_paths = _match_lists(r, "path") or paths
        for h in r.get("handle") or []:
            if not isinstance(h, dict):
                continue
            kind = h.get("handler")
            if kind == "subroute":
                _walk_routes(h.get("routes"), r_hosts, r_paths, auth, out)
            elif kind == "reverse_proxy" and not _is_forward_auth(h):
                upstreams = _dials(h)
                out.append({"hosts": r_hosts, "path": ", ".join(r_paths) or None,
                            "action": "proxy", "upstreams": upstreams,
                            "service": ", ".join(u.rsplit(":", 1)[0] for u in upstreams) or None,
                            "auth": auth})
            elif kind == "static_response" and (h.get("headers") or {}).get("Location"):
                out.append({"hosts": r_hosts, "path": ", ".join(r_paths) or None,
                            "action": "redirect", "upstreams": [],
                            "service": None, "target": h["headers"]["Location"][0],
                            "auth": auth})


def _routes_from_servers(servers) -> list:
    """Flat list of routes from Caddy's ``apps.http.servers`` config."""
    out: list = []
    for srv in (servers or {}).values():
        _walk_routes(srv.get("routes"), [], [], None, out)
    seen, unique = set(), []
    for r in out:
        key = json.dumps(r, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


async def _caddy_routes(caddy: Dict) -> Dict:
    """``{"available", "reason", "routes"}`` from the running Caddy's admin API."""
    def nope(reason: str) -> Dict:
        return {"available": False, "reason": reason, "routes": []}

    if caddy["running"] is not True:
        return nope("caddy is not running" if caddy["running"] is False
                    else f"cannot tell whether caddy is running: {caddy['reason']}")
    rc, out = await secrets_api._run(
        ["docker", "exec", "caddy", "wget", "-q", "-O", "-", CADDY_SERVERS_URL],
        timeout=READ_TIMEOUT)
    if rc != 0:
        warn_occasionally(logger, "Network status: cannot read Caddy's admin API (exit %s): %s",
                          rc, secrets_api.log_tail(out))
        return nope(f"could not read Caddy's admin API in the caddy container "
                    f"({_how_it_ended(rc)}); see the loadout-manager log")
    try:
        routes = _routes_from_servers(json.loads(out or "null"))
    except (ValueError, AttributeError, TypeError) as e:
        warn_occasionally(logger, "Network status: Caddy's config has an unexpected shape: %s: %s",
                          type(e).__name__, e)
        return nope("Caddy's config has an unexpected shape; see the loadout-manager log")
    return {"available": True, "reason": None, "routes": routes}


@router.get("/network")
async def get_network_config() -> Dict:
    """Network configuration as it is now: the Caddy
    container state from Docker, the routes Caddy is configured to serve (read
    from its admin API), WireGuard from `wg`, and the interfaces psutil sees. Anything that cannot be determined is null with a reason, not a guess."""
    wg = await _get_wireguard_status()
    caddy = await _caddy_state()
    routes = await _caddy_routes(caddy)
    return {
        "wireguard_connected": wg["connected"],
        "wireguard_peers": wg["peers"],
        "wireguard_reason": wg["reason"],
        "caddy_running": caddy["running"],
        "caddy_status": caddy["status"],
        "caddy_reason": caddy["reason"],
        "routes": routes["routes"],
        "routes_available": routes["available"],
        "routes_reason": routes["reason"],
        "interfaces": await asyncio.to_thread(_get_network_interfaces),
        "mode": api_access.system_mode(),
    }


@router.patch("/network")
async def update_network_config() -> Dict:
    """Kept only for UI bundles from before #218, cached in a browser, which
    still send {"jumpbox_ip": ...}. There is no network setting to change: the
    request is not read, nothing is saved, and the note says so (those bundles
    show it because `applied` is false).
    """
    return {
        "status": "ignored",
        "persisted": False,
        "applied": False,
        "note": "The jumpbox IP setting was removed: nothing was saved. Reload the page. "
                "To restrict management access, dry run "
                "`sudo scripts/setup-ufw.sh --allow-from <CIDR> --docker-user`, then add --apply "
                "(docs/runbooks/ufw-setup.md).",
    }
