"""Network configuration API endpoints."""

import asyncio
import ipaddress
import json
import os
import socket
from typing import Dict, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from config import APPLIANCE_MODE
except ImportError:
    from ..config import APPLIANCE_MODE

from . import runtime
from . import secrets as secrets_api  # owns ENV_FILE; _run for subprocesses
from .envfile import read_env, set_env_values

router = APIRouter()

# The Caddyfile as mounted in the caddy container (docker/compose.caddy.yml).
CADDYFILE = "/etc/caddy/Caddyfile"
# Caddy's admin API listens on 127.0.0.1:2019 INSIDE the caddy container (its
# default; compose.caddy.yml's healthcheck relies on that). It is not reachable
# as caddy:2019 from other containers, and publishing it on the Docker networks
# would let any container rewrite the proxy's config with no authentication. So
# it is read from inside the container, the way `caddy reload` is run.
CADDY_SERVERS_URL = "http://127.0.0.1:2019/config/apps/http/servers/"


def _jumpbox_ip() -> Optional[str]:
    """JUMPBOX_IP from docker/.env (where PATCH /network and the setup wizard
    save it), else the JUMPBOX_IP environment variable. None when neither is
    set: there is no default address to report. Read per call so a saved value
    shows without recreating loadout-manager."""
    try:
        saved = read_env(secrets_api.ENV_FILE).get("JUMPBOX_IP")
    except OSError:
        saved = None
    return saved or os.getenv("JUMPBOX_IP") or None


async def _get_wireguard_status() -> Dict:
    """WireGuard state from `wg show`: ``connected`` is True when a peer has
    completed a handshake. Unknown (None) when `wg` cannot be run here, which is
    the case inside the loadout-manager container."""
    rc, out = await secrets_api._run(["wg", "show"])
    if rc == 127:
        return {"connected": None, "peers": None,
                "reason": "wg is not available in this container"}
    if rc != 0:
        return {"connected": None, "peers": None, "reason": f"wg show failed: {out[-200:]}"}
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
        return {"available": False, "reason": f"cannot read interfaces: {e or type(e).__name__}",
                "scope": scope, "items": []}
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
        return {"running": None, "status": "unknown", "reason": str(e)}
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
        ["docker", "exec", "caddy", "wget", "-q", "-O", "-", CADDY_SERVERS_URL])
    if rc != 0:
        return nope(f"could not read Caddy's admin API in the caddy container (exit {rc}): "
                    f"{out[-200:]}")
    try:
        routes = _routes_from_servers(json.loads(out or "null"))
    except (ValueError, AttributeError, TypeError) as e:
        return nope(f"Caddy's config has an unexpected shape: {e or type(e).__name__}")
    return {"available": True, "reason": None, "routes": routes}


@router.get("/network")
async def get_network_config() -> Dict:
    """Network configuration as it is now: JUMPBOX_IP (docker/.env), the Caddy
    container state from Docker, the routes Caddy is configured to serve (read
    from its admin API), WireGuard from `wg`, and the interfaces psutil sees. Anything that cannot be determined is null with a reason, not a guess."""
    wg = await _get_wireguard_status()
    caddy = await _caddy_state()
    routes = await _caddy_routes(caddy)
    jumpbox_ip = _jumpbox_ip()
    return {
        "jumpbox_ip": jumpbox_ip,
        "jumpbox_ip_configured": jumpbox_ip is not None,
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
        "mode": "appliance" if APPLIANCE_MODE else "workstation",
    }


class NetworkUpdate(BaseModel):
    jumpbox_ip: Optional[str] = None


@router.patch("/network")
async def update_network_config(
    body: Optional[NetworkUpdate] = None,
    jumpbox_ip: Optional[str] = Query(None),
) -> Dict:
    """Set the jumpbox IP: validate it, save it to docker/.env, reload Caddy.

    Takes the JSON body the UI sends ({"jumpbox_ip": ...}) or a query parameter.
    Nothing is reported as done that was not: a missing or invalid address is a
    400, a failed write is a 500, and a failed Caddy reload is a 502 (the value
    is saved by then, and the message says so).
    """
    raw = body.jumpbox_ip if body and body.jumpbox_ip is not None else jumpbox_ip
    if raw is None or not raw.strip():
        raise HTTPException(status_code=400, detail="jumpbox_ip is required")
    try:
        ip = str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail="jumpbox_ip is not an IP address")

    try:
        set_env_values(secrets_api.ENV_FILE, {"JUMPBOX_IP": ip})
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save JUMPBOX_IP to docker/.env: {e}")

    # Reload only a Caddy that is running; a stopped or never-deployed Caddy has
    # nothing to reload and reads its config when it starts.
    if await secrets_api._db_container_state("caddy") != "running":
        reload_result = "skipped: caddy is not running"
    else:
        rc, out = await secrets_api._run(
            ["docker", "exec", "caddy", "caddy", "reload", "--config", CADDYFILE])
        if rc != 0:
            raise HTTPException(
                status_code=502,
                detail=f"JUMPBOX_IP was saved to docker/.env, but the Caddy reload failed "
                       f"(exit {rc}): {out[-300:]}")
        reload_result = "reloaded"

    return {"status": "updated", "jumpbox_ip": ip, "persisted": True, "caddy_reload": reload_result}
