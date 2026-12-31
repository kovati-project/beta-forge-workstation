"""API access control (#102, FR-02, FR-03).

Two independent layers, both implemented here and applied by main.py:

1. CSRF / origin check (always on, see check_csrf). Every state-changing request
   from something that looks like a browser must come from an allowed origin and
   carry X-Requested-With (the UI sends it; a hostile page cannot add it without
   a CORS preflight, which the CORS policy denies). curl and scripts send neither
   Origin nor Cookie and are not affected.

2. Authentication, when LOADOUT_REQUIRE_AUTH=true (or KOVATI_OS_MODE=appliance).
   Protected requests must carry either

     * a valid API key (``Authorization: Bearer nk_...`` or ``X-API-Key: nk_...``),
       checked with keys.verify_api_key (which also records last_used), or
     * the Authentik forward-auth identity header (X-Authentik-Username) AND come
       from a trusted proxy address (LOADOUT_TRUSTED_PROXIES; by default exactly
       Caddy's pinned address on ai-loadout, see DEFAULT_CADDY_IP). Caddy sets
       that header only after Authentik has authenticated the user; from any
       other source it is trivially forged, so it, and X-Authentik-Groups, are
       ignored there.

   Policy is default-deny: everything is protected except the explicit allowlists
   below (health/status/telemetry reads the dashboard polls, the built UI files,
   the Alertmanager webhook, and the first-key bootstrap, which guards itself).

   Some routes also need the admin role (requires_admin): an admin-scoped API
   key, or an Authentik user in LOADOUT_ADMIN_GROUP. API keys carry a scope
   (api/keys.py): ``admin`` (also what a key without a scope has) is a full
   operator credential, ``read-only`` may only read: such a key gets role
   "viewer" and is refused on any write and on every admin route (check_permissions).

3. Host header allowlist (always on, see check_host): a DNS-rebinding page is
   served from a hostname the attacker controls, so refusing unknown hostnames
   stops it reading this API from a victim's browser.

Settings are read from the process environment first, then from docker/.env
(ENV_FILE), so the Settings page can toggle them without a recreate. The
default for LOADOUT_REQUIRE_AUTH is still off (see docs/security-api-access.md
for why); startup logs a loud warning while it is.

A docker/.env that exists but cannot be read (permissions, I/O error, not
UTF-8, emptied after it had settings) fails closed, and so does an unfinished
write of it (envfile.pending_copies). The settings as last read stay in effect,
and if sign-in is on in them, or the file was never read since this process
started, every request that needs sign-in is refused with 503
(settings_unavailable). A missing file is not unreadable: it has no settings,
so the defaults apply.
"""

import contextvars
import hmac
import ipaddress
import logging
import os
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from .envfile import PENDING_COMMAND, PENDING_DIR, pending_write_age, read_env
from .errors import error_response
from .filecache import FileCache
from .log_limit import warn_occasionally
from .keys import ACCESS_ADMIN, KEY_PREFIX, KeysUnreadable, key_count, lookup_api_key

logger = logging.getLogger(__name__)

ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))

REQUIRE_AUTH_SETTING = "LOADOUT_REQUIRE_AUTH"
TRUSTED_PROXIES_SETTING = "LOADOUT_TRUSTED_PROXIES"
ADMIN_GROUP_SETTING = "LOADOUT_ADMIN_GROUP"
ALLOWED_ORIGINS_SETTING = "LOADOUT_ALLOWED_ORIGINS"
WORKSTATION_HOST_SETTING = "WORKSTATION_HOST"
CADDY_IP_SETTING = "CADDY_LOADOUT_IP"
WEBHOOK_TOKEN_SETTING = "ALERTMANAGER_WEBHOOK_TOKEN"
ALLOWED_HOSTS_SETTING = "LOADOUT_ALLOWED_HOSTS"

WEBHOOK_PATH = "/api/alerts/webhook"

# The 503 while docker/.env cannot be read. Fixed text: nothing from the file or
# from the error belongs in it (they go to the log, the error as its type only).
UNAVAILABLE_MESSAGE = ("Access settings are unavailable: docker/.env cannot be read, so sign-in "
                       "is required and requests that need it are refused. Fix the file on the "
                       "host (docs/security-api-access.md).")

# For a request whose key is all it signs in with. No path: the caller is not
# signed in.
KEYS_UNAVAILABLE_MESSAGE = ("API keys cannot be checked right now: the key file cannot be read. "
                            "Repair it on the host (the loadout-manager log names it), or sign in "
                            "through https://ai.local/loadout/.")

# Caddy is the only front end that may vouch for an Authentik identity, and it
# reaches this service over the ai-loadout bridge. docker/compose.loadout.yml
# pins that network's subnet (172.29.250.0/24, LOADOUT_NET_SUBNET) and
# docker/compose.caddy.yml gives Caddy a fixed address on it (CADDY_LOADOUT_IP),
# so the trusted set is exactly one /32. The default used to be Docker's whole
# private pool (172.16.0.0/12), which includes the bridge *gateway*: connections
# to the published port (localhost:8800) arrive from it through Docker's
# userland proxy, so any local process could present X-Authentik-Username.
# The gateway (172.29.250.1) is deliberately not in this set.
# tests/test_trusted_proxy_default.py keeps these defaults equal to the compose files.
DEFAULT_CADDY_IP = "172.29.250.254"
DEFAULT_TRUSTED_PROXIES = f"{DEFAULT_CADDY_IP}/32"

# Authentik's built-in administrators group.
DEFAULT_ADMIN_GROUP = "authentik Admins"

# configs/caddy/Caddyfile.security:
#   forward_auth ... copy_headers X-Authentik-Username X-Authentik-Groups ...
IDENTITY_HEADER = "X-Authentik-Username"
GROUPS_HEADER = "X-Authentik-Groups"      # group names joined with "|"

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
READ_METHODS = {"GET", "HEAD"}

# ── Allowlists: everything NOT listed here needs credentials ──────────────────
# Matched exactly (a trailing slash is ignored). Unattended callers that cannot
# present a key, any method: Prometheus scrapes /metrics, Docker/uptime checks
# call /health, Alertmanager posts to its webhook (it can only append to the
# alert history).
OPEN_PATHS = {"/health", "/metrics", WEBHOOK_PATH}
# Read-only GET/HEAD the dashboard polls or the setup wizard needs before any
# credential exists. Nothing here returns secrets, file contents or logs.
# (GET /api/alerts, the active-alert list, is deliberately NOT here: it needs a key
# or a sign-in, like the rest of the alert API; only the Alertmanager webhook is open.)
OPEN_READ_PATHS = {
    "/status", "/loadouts",
    "/api/setup/status", "/api/auth/status",
    "/api/metrics/gpu", "/api/metrics/system", "/api/metrics/containers",
    "/api/services", "/api/activity", "/api/training/status",
}
# POST that guards itself (loopback + no admin key): api/keys.py bootstrap_api_key.
BOOTSTRAP_PATH = "/api/keys/bootstrap"

# The built React app. main.py sets this when static/index.html exists. A GET is
# "static" only if it names a file that really is under this directory (or is
# the root page), so unknown paths and /api/* never fall into the open set.
STATIC_DIR: Optional[Path] = None

# Needs the admin role (API key, or Authentik group), on top of authentication.
# /api/keys and /api/config are included because a non-admin who could mint a
# key (keys count as admin) or flip LOADOUT_REQUIRE_AUTH would escalate.
ADMIN_PREFIXES = ("/api/admin", "/api/secrets", "/api/keys", "/api/config")
ADMIN_ROUTES = {("DELETE", "/api/storage/file")}
# Admin for any state-changing method (GET stays ordinary: /api/setup/status is
# read before login, and the UI lists backups, images, loadouts and the assistant's
# settings for everyone):
#   /api/setup/*             wizard: writes docker/.env, provisions, resets the flag
#   /api/stack/update        pulls every image in the stack
#   /api/stack/rollback/*    swaps a service's image
#   /api/backup/restore/*    restores a backup
#   /loadouts                create, edit, delete custom loadouts (what the GPU stack runs)
#   /api/assistant           backend URL and key (PUT config), probing arbitrary URLs
#                            (test), and chat, whose tools edit loadouts without a
#                            confirmation step, so it must not be a way around /loadouts
#   /activate, /stop         switch or stop the whole GPU loadout (#216)
#   /api/services/*/start|stop  start or stop one service (#216)
#   /api/backup/run          trigger a backup (#216)
#   /api/operations/backup   the same backup run, from the Operations page (#216)
#   /api/operations/restart-service  force-recreates a service, i.e. stop + start (#216)
#   /api/training/start|stop|export          GPU work (#302)
#   /api/models/vllm/activate|download       repoint a vLLM slot, pull large models (#302)
#   /api/models/vllm/incomplete              delete a partial download (#398)
#   /schedule                add or delete a scheduled loadout switch (#302)
#   /api/operations/alert-routing  rewrites Alertmanager's routing and reloads it (#328)
#   /api/alerts/channels/test      sends a notification through every channel (#328)
#   /api/backup/config, /api/network, /api/models/load-lora  config writes; 501 or
#                            no-op stubs today, gated before they do anything (#328)
#   /api/operations/system-update  501 stub today, gated before it can do anything (#353)
#   /api/models/local/register     symlinks a model directory into the vLLM model dir (#353)
#   /api/mcp                 POST /api/mcp/test and /api/mcp/{name}/test open an MCP
#                            session on each probed server; every MCP read is a GET (#353)
ADMIN_WRITE_PREFIXES = ("/api/setup", "/api/stack/update", "/api/stack/rollback",
                        "/api/backup/restore", "/loadouts", "/api/assistant",
                        "/activate", "/stop", "/api/backup/run",
                        "/api/training/start", "/api/training/stop", "/api/training/export",
                        "/api/models/vllm/activate", "/api/models/vllm/download", "/schedule",
                        "/api/operations/backup", "/api/operations/restart-service",
                        "/api/operations/alert-routing", "/api/alerts/channels/test",
                        "/api/backup/config", "/api/network", "/api/models/load-lora",
                        "/api/operations/system-update", "/api/models/local/register",
                        "/api/mcp", "/api/models/vllm/incomplete")
_SERVICE_POWER = re.compile(r"^/api/services/[^/]+/(start|stop)$")
# DELETE /api/backup/{id} removes a backup run (as root, via a helper container);
# DELETE /api/vectors/collections/{name} drops a Qdrant collection with all its points.
ADMIN_DELETE_PREFIXES = ("/api/backup", "/api/vectors/collections")

# CSRF: no browser sends these, so requests without them are not browser traffic.
CSRF_HEADER = "x-requested-with"
CSRF_EXEMPT_PATHS = {"/api/alerts/webhook"}      # Alertmanager, never a browser
DEFAULT_ORIGIN_HOSTS = ("ai.local", "localhost", "127.0.0.1")
# Host header names accepted without configuration (see host_allowed).
DEFAULT_HOST_SUFFIXES = (".local",)
LOADOUT_PORT = "8800"

_TRUE = {"1", "true", "yes", "on"}

Network = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


_env_cache = FileCache()
# The last successful read of docker/.env since start, and the type of the error
# while it cannot be read.
_last_read: Optional[Dict[str, str]] = None
_read_error: Optional[str] = None
# (settings,) while would_refuse judges a connection: what env_file_settings answers
# then, so that one read serves every open connection.
_held_settings: contextvars.ContextVar = contextvars.ContextVar("held_settings", default=None)


# A write of docker/.env takes moments. While the copy it keeps is newer than
# this, it may still be running.
WRITE_SECONDS = 10


class UnfinishedWrite(OSError):
    """A write of docker/.env is unfinished, by the rule that makes a settings save
    answer 409 (envfile.pending_copies); treated like an unreadable file.
    ``running``: the write may still be going on."""

    def __init__(self, running: bool):
        super().__init__()
        self.running = running


def _file_stamp(path: Path) -> Optional[Tuple[int, int, int, int]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


def _read_written(path: Path) -> Dict[str, str]:
    """read_env(path), or UnfinishedWrite."""
    before = _file_stamp(path)
    values = read_env(path)
    # looked for after the read: a write that the read caught half done still has its copy
    age = pending_write_age(path)
    if age is not None:
        raise UnfinishedWrite(running=age < WRITE_SECONDS)
    if _file_stamp(path) != before:     # a write came and went meanwhile
        raise UnfinishedWrite(running=True)
    return values


def _env_file_values() -> Dict[str, str]:
    """docker/.env, parsed again only when it changes. The middleware reads
    several settings per request, static assets included (#274). Raises
    OSError or UnicodeError like read_env, and UnfinishedWrite. Callers must not
    modify the result."""
    path = Path(ENV_FILE)
    # the directories too: a copy that appears or goes away changes theirs
    return _env_cache.get([path, path.parent, path.parent / PENDING_DIR],
                          lambda: _read_written(path))


class EmptyEnvFile(OSError):
    """docker/.env is there and holds no settings, although it did before."""


def env_file_settings() -> Optional[Dict[str, str]]:
    """The settings of docker/.env: as it is now or, while it cannot be read, as
    last read. None when it has not been read since start. Callers must not
    modify the result. Logs when reading starts to fail, fails differently or
    works again, not on every call.

    A file that has lost every setting it had counts as unreadable: it holds all
    secrets, so it is being rewritten or was cut short, and taking it at its word
    would turn sign-in off.

    An unfinished write counts as unreadable too (UnfinishedWrite), except that
    while it may still be running the settings as last read are returned and
    nothing is refused or logged."""
    global _last_read, _read_error
    held = _held_settings.get()
    if held is not None:
        return held[0]
    try:
        values = _env_file_values()
        if not values and _last_read and os.path.exists(ENV_FILE):
            raise EmptyEnvFile()
    except (OSError, UnicodeError) as e:
        if isinstance(e, UnfinishedWrite) and e.running and _last_read is not None:
            return _last_read       # a save in progress: nothing to report yet
        error = type(e).__name__    # the type only: the text can quote the file
        if error != _read_error:
            _read_error = error
            logger.error(
                "Cannot read docker/.env (%s): %s. %sSee docs/security-api-access.md.", error,
                "it has not been read since start, so every request that needs sign-in is "
                "refused (503)" if _last_read is None else
                "the access settings as last read stay in effect, and if sign-in is on in "
                "them every request that needs it is refused (503)",
                f"A write of it did not finish; run in the repository directory on the host "
                f"to see how to restore it: {PENDING_COMMAND} . " 
                if isinstance(e, UnfinishedWrite) else "")
        return _last_read
    if _read_error is not None:
        _read_error = None
        logger.warning("docker/.env can be read again: its access settings are in effect")
    _last_read = values
    return values


def _unknown(key: str) -> bool:
    """Whether there is no telling what ``key`` is set to: not in the process
    environment, and docker/.env cannot be read and never was."""
    return key not in os.environ and env_file_settings() is None


def _setting(key: str, default: str, saving: Optional[Tuple[str, str]] = None) -> str:
    """``saving``: a (setting, value as it will be read) about to be written to
    docker/.env; the answer is then for the file with it."""
    value = os.environ.get(key)
    if value is None:
        if saving and saving[0] == key:
            value = saving[1]
        else:
            value = (env_file_settings() or {}).get(key)
    # read_env and compose have already removed the quotes (#408); stripping
    # them again would eat a quote that is part of the value (#429).
    value = (value or "").strip()
    return value or default


def require_auth_enabled() -> bool:
    """The switch; on while it cannot be known (fail closed)."""
    return _unknown(REQUIRE_AUTH_SETTING) or _setting(REQUIRE_AUTH_SETTING, "false").lower() in _TRUE


SYSTEM_MODE_SETTING = "KOVATI_OS_MODE"
SYSTEM_MODES = ("workstation", "appliance")
_warned_modes = set()   # /status polls every few seconds: warn once per bad value


def system_mode() -> str:
    """KOVATI_OS_MODE from the environment or docker/.env: "workstation" or "appliance".

    Read like the other settings here, so changing it on the Settings page
    takes effect without a recreate (compose.loadout.yml does not pass it).
    An unknown value counts as workstation and is logged."""
    value = _setting(SYSTEM_MODE_SETTING, "workstation").lower()
    if value not in SYSTEM_MODES:
        if value not in _warned_modes:
            _warned_modes.add(value)
            logger.warning("Ignoring invalid %s: %r (using workstation)", SYSTEM_MODE_SETTING, value)
        return "workstation"
    return value


def appliance_mode() -> bool:
    return system_mode() == "appliance"


def auth_enforced() -> bool:
    """Whether callers must authenticate: the switch, or appliance mode (on
    while the mode cannot be known)."""
    return require_auth_enabled() or appliance_mode() or _unknown(SYSTEM_MODE_SETTING)


def would_turn_sign_in_on(key: str, value: str) -> bool:
    """Whether saving ``value`` for ``key`` in docker/.env starts enforcing
    sign-in: it is off now, and the process environment does not override the
    setting."""
    if auth_enforced() or key in os.environ:
        return False
    value = value.strip().lower()
    if key == REQUIRE_AUTH_SETTING:
        return value in _TRUE
    return key == SYSTEM_MODE_SETTING and value == "appliance"


def settings_unavailable() -> bool:
    """Whether docker/.env cannot be read now and sign-in is, or may be, on."""
    env_file_settings()
    return _read_error is not None and auth_enforced()


def _refused_as_unavailable(method: str, path: str) -> bool:
    """Whether (method, path) is answered 503 because docker/.env cannot be read."""
    # The webhook has its own secret, which only the file holds: a token as
    # last read is still asked for, but with none read it may not stay open.
    if _norm(path) == WEBHOOK_PATH:
        return method.upper() != "OPTIONS" and _unknown(WEBHOOK_TOKEN_SETTING)
    return is_protected(method, path) and settings_unavailable()


def _warn_ignored(message: str, *args) -> None:
    """A setting that cannot be used is reported each time a request reads it, but
    only now and then by the looks at open connections, which come every second."""
    if _held_settings.get() is None:
        logger.warning(message, *args)
    else:
        warn_occasionally(logger, message, *args)


def _default_trusted_proxies() -> str:
    """Caddy's pinned address (CADDY_LOADOUT_IP) as a /32, else the built-in default."""
    ip = _setting(CADDY_IP_SETTING, DEFAULT_CADDY_IP)
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        _warn_ignored("Ignoring invalid %s: %r", CADDY_IP_SETTING, ip)
        return DEFAULT_TRUSTED_PROXIES
    return f"{addr}/{addr.max_prefixlen}"


def trusted_proxies() -> List[Network]:
    """Networks whose X-Authentik-* headers are believed.

    LOADOUT_TRUSTED_PROXIES when set (comma-separated CIDRs), otherwise Caddy's
    own address. An empty or invalid result trusts nobody (fail closed)."""
    return _networks(_setting(TRUSTED_PROXIES_SETTING, _default_trusted_proxies()))


def _networks(value: str) -> List[Network]:
    nets = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            _warn_ignored("Ignoring invalid %s entry: %r", TRUSTED_PROXIES_SETTING, part)
    return nets


def admin_group() -> str:
    return _setting(ADMIN_GROUP_SETTING, DEFAULT_ADMIN_GROUP)


def auth_enforcement_source() -> Optional[str]:
    """Why auth_enforced() is true: "env" (LOADOUT_REQUIRE_AUTH), "appliance"
    (KOVATI_OS_MODE=appliance), "both", "unreadable", or None when it is off.

    "unreadable" whenever sign-in is enforced while docker/.env cannot be read
    (settings_unavailable): requests are then refused for that reason, and which
    setting the file now has on is not known, so none is named. That includes a
    file never read, where the switch or the mode is simply unknown.

    Built from the same checks as auth_enforced(), so the Security Policies
    report (api/admin.py) names the reason the middleware actually applies."""
    if settings_unavailable():
        return "unreadable"
    env, appliance = require_auth_enabled(), appliance_mode()
    if env and appliance:
        return "both"
    if env:
        return "env"
    if appliance:
        return "appliance"
    return None


# ── Which requests need credentials ──────────────────────────────────────────

def _norm(path: str) -> str:
    return path.rstrip("/") or "/"


def _is_static(path: str) -> bool:
    if path == "/":
        return True
    if STATIC_DIR is None or path.startswith(("/api/", "/ws")):
        return False
    try:
        root = STATIC_DIR.resolve()
        target = (root / path.lstrip("/")).resolve()
        return target.is_file() and root in target.parents
    except (OSError, ValueError):
        return False


def is_protected(method: str, path: str) -> bool:
    """Whether (method, path) needs credentials when enforcement is on.

    Default-deny: True unless the request matches an allowlist above."""
    method = method.upper()
    norm = _norm(path)
    if method == "OPTIONS" or norm in OPEN_PATHS:
        return False
    if method == "POST" and norm == BOOTSTRAP_PATH:
        return False
    if method in READ_METHODS and (norm in OPEN_READ_PATHS or _is_static(path)):
        return False
    return True


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def requires_admin(method: str, path: str) -> bool:
    method = method.upper()
    norm = _norm(path)
    if (method, norm) in ADMIN_ROUTES:
        return True
    if method == "POST" and norm == BOOTSTRAP_PATH:
        return False
    if method in WRITE_METHODS and any(_under(norm, p) for p in ADMIN_WRITE_PREFIXES):
        return True
    if method in WRITE_METHODS and _SERVICE_POWER.match(norm):
        return True
    if method == "DELETE" and any(_under(norm, p) for p in ADMIN_DELETE_PREFIXES):
        return True
    return any(_under(norm, p) for p in ADMIN_PREFIXES)


# ── Host header allowlist (FR-03, DNS rebinding) ─────────────────────────────

def _hostname_of(value: str) -> str:
    """Lower-case hostname from a Host header or origin: no port, brackets or trailing dot."""
    value = value.strip().lower()
    if "://" in value:
        try:
            value = urlsplit(value).netloc
        except ValueError:          # "http://[x": names no host
            return ""
    if value.startswith("["):                       # [::1]:8800
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:                       # name:8800, 10.0.0.2:8800
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def allowed_hosts(saving: Optional[Tuple[str, str]] = None) -> List[str]:
    """Host names (and ``*.suffix`` patterns) accepted besides the built-in rules.

    WORKSTATION_HOST, ai.local, localhost, the hosts of LOADOUT_ALLOWED_ORIGINS
    and LOADOUT_ALLOWED_HOSTS (comma-separated; ``*.example.com`` or
    ``.example.com`` matches subdomains)."""
    names = [_setting(WORKSTATION_HOST_SETTING, ""), *DEFAULT_ORIGIN_HOSTS]
    names += [_hostname_of(o) for o in _setting(ALLOWED_ORIGINS_SETTING, "", saving).split(",")
              if o.strip()]
    result = [_hostname_of(n) for n in names if n.strip()]
    for pattern in _setting(ALLOWED_HOSTS_SETTING, "", saving).split(","):
        pattern = pattern.strip().lower()
        if pattern.startswith(("*.", ".")):
            result.append("*." + pattern.lstrip("*."))
        elif pattern:
            result.append(_hostname_of(pattern))
    return list(dict.fromkeys(n for n in result if n))


def host_allowed(host_header: str, saving: Optional[Tuple[str, str]] = None) -> bool:
    """Whether a request's Host header names this machine rather than an attacker.

    DNS rebinding needs a hostname the attacker's DNS answers for, so the rule
    is: an IP literal (the box reached at its LAN address; a rebound page never
    has one), a name with no dot (``localhost``, the Docker service name
    ``loadout-manager`` that Prometheus and Caddy use; a public site always has
    a dot), ``*.local`` (mDNS; cannot be registered in public DNS), or a name
    the operator listed. No Host header (HTTP/1.0 scripts) is not a browser; a
    header that names no host is refused."""
    name = _hostname_of(host_header or "")
    if not name:
        return not (host_header or "").strip()
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if "." not in name or name.endswith(DEFAULT_HOST_SUFFIXES):
        return True
    for allowed in allowed_hosts(saving):
        if allowed.startswith("*."):
            if name.endswith(allowed[1:]):
                return True
        elif name == allowed:
            return True
    return False


def check_host(request: HTTPConnection) -> Optional[JSONResponse]:
    """400 when the Host header is not one of ours. Applies in every mode."""
    host = request.headers.get("host", "")
    if host_allowed(host):
        return None
    logger.warning("400 %s %s: Host %r not allowed", request.scope.get("method", "GET"),
                   request.url.path, host)
    return error_response(400, f"Host {host!r} is not allowed. Reach this service by IP address, "
                               f"ai.local or WORKSTATION_HOST, or add the name to {ALLOWED_HOSTS_SETTING}.")


# ── Origin / CSRF (FR-03) ────────────────────────────────────────────────────

def allowed_origins(saving: Optional[Tuple[str, str]] = None) -> List[str]:
    """Origins allowed to make state-changing browser requests (and CORS).

    http/https for WORKSTATION_HOST, ai.local, localhost and 127.0.0.1, on the
    default port and on :8800 (the UI served straight from this service), plus
    anything in LOADOUT_ALLOWED_ORIGINS (e.g. http://localhost:5173 for the Vite
    dev server). Other ports on those hosts are NOT included: Open WebUI,
    Grafana and friends run there and must not be able to drive this API."""
    hosts = [h.strip().lower() for h in
             (_setting(WORKSTATION_HOST_SETTING, ""),) + DEFAULT_ORIGIN_HOSTS if h.strip()]
    origins = []
    for host in dict.fromkeys(hosts):
        host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        for scheme in ("http", "https"):
            origins += [f"{scheme}://{host}", f"{scheme}://{host}:{LOADOUT_PORT}"]
    for extra in _setting(ALLOWED_ORIGINS_SETTING, "", saving).split(","):
        extra = extra.strip().rstrip("/").lower()
        if extra and extra != "*":
            origins.append(extra)
    return list(dict.fromkeys(origins))


def origin_allowed(origin: str, host_header: str = "",
                   saving: Optional[Tuple[str, str]] = None) -> bool:
    """Whether an Origin header value may drive this API.

    Besides the configured list, an origin whose host is an IP literal and
    equals this request's own Host header is the UI served from whatever
    address the operator typed (the box is reached at its LAN IP, which need
    not be WORKSTATION_HOST). DNS-rebinding cannot use that: a rebound page
    has a hostname origin, never an IP literal. "null" (sandboxed frames) and
    opaque origins never match."""
    origin = origin.strip().rstrip("/").lower()
    if origin in allowed_origins(saving):
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:              # "http://[x": no address
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        return False
    return bool(host_header) and parts.netloc == host_header.strip().lower()


def check_csrf(request: HTTPConnection) -> Optional[JSONResponse]:
    """403 for a state-changing request that looks like cross-site browser traffic.

    1. An Origin header (browsers always send one on non-GET) must be allowed.
    2. Anything browser-like (Origin or Cookie present) must also carry
       X-Requested-With or an API key header. A cross-site page cannot set
       either without a CORS preflight, which allowed_origins() denies, so a
       simple form/fetch POST from another site can no longer reach /stop,
       /activate/*, /api/keys/generate, ...
    Requests with neither Origin nor Cookie (curl, scripts, Alertmanager) are
    not a CSRF vector and pass. Applies whether or not auth is enforced."""
    method = request.scope.get("method", "GET").upper()
    if method not in WRITE_METHODS or _norm(request.url.path) in CSRF_EXEMPT_PATHS:
        return None
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(origin, request.headers.get("host", "")):
        logger.warning("403 %s %s: origin %r not allowed", method, request.url.path, origin)
        return error_response(403, f"Origin {origin!r} is not allowed. Add it to LOADOUT_ALLOWED_ORIGINS "
                                   "if it is a legitimate front end.")
    browser_like = origin is not None or "cookie" in request.headers
    if browser_like and not (request.headers.get(CSRF_HEADER) or _presented_key(request)):
        return error_response(403, "Missing X-Requested-With header (required on browser writes).")
    return None


def refused_address(request: HTTPConnection, saving: Tuple[str, str]) -> Optional[str]:
    """The Origin or Host of ``request`` that check_csrf or check_host would not
    accept with ``saving`` (see _setting) written, else None."""
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(origin, host, saving):
        return origin
    return None if host_allowed(host, saving) else host


# ── Alertmanager webhook secret ──────────────────────────────────────────────

def webhook_token() -> str:
    """The shared secret Alertmanager must present, or "" while none is set."""
    return _setting(WEBHOOK_TOKEN_SETTING, "")


def webhook_authorized(request: HTTPConnection) -> bool:
    """Whether a POST to the Alertmanager webhook carries the shared secret.

    Alertmanager sends ``Authorization: Bearer <token>`` (http_config in
    configs/alertmanager/alertmanager.yml). With no token configured the webhook
    stays open, as before, so an upgrade cannot silently drop alerts on a host
    whose docker/.env predates the setting; startup logs a warning then.
    Independent of LOADOUT_REQUIRE_AUTH: the webhook cannot present an API key."""
    expected = webhook_token()
    if not expected:
        return True
    auth = request.headers.get("authorization", "")
    scheme, _, presented = auth.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(presented.strip().encode(), expected.encode())


# ── Authentication ───────────────────────────────────────────────────────────

def _from_trusted_proxy(request: HTTPConnection, proxies: Optional[List[Network]] = None) -> bool:
    host = request.client.host if request.client else None
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr.version == net.version and addr in net
               for net in (trusted_proxies() if proxies is None else proxies))


def _presented_key(request: HTTPConnection) -> Optional[str]:
    # Only Bearer / X-API-Key count: a browser never attaches either on its own,
    # whereas it does replay Basic credentials and cookies.
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    key = request.headers.get("x-api-key", "").strip()
    return key or None


def authenticate(request: HTTPConnection,
                 lookup: Optional[Callable] = None) -> Optional[Tuple[str, str]]:
    """(method, principal) for a request that proves who sent it, else None.

    Every X-Authentik-* header is only believed when the socket peer is a
    trusted proxy; from anyone else it is ignored, in every mode.
    ``request.state.keys_unreadable`` is set when a key was sent and the key
    file could not be read to check it. ``lookup``: instead of lookup_api_key."""
    key = _presented_key(request)
    if key and key.startswith(KEY_PREFIX):
        try:
            found = (lookup or lookup_api_key)(key)
        except KeysUnreadable:
            found = None
            request.state.keys_unreadable = True
        if found:
            name, request.state.key_access = found
            return "api_key", name
    user = request.headers.get(IDENTITY_HEADER, "").strip()
    if user and _from_trusted_proxy(request):
        return "forward_auth", user
    return None


def role_for(request: HTTPConnection, auth_method: str) -> str:
    """"admin", "user" or "viewer" for a request authenticate() accepted.

    An API key is admin or, with any other scope, viewer (read-only); a missing
    scope record means authenticate() did not vouch for it, so least privilege."""
    if auth_method == "api_key":
        return "admin" if getattr(request.state, "key_access", None) == ACCESS_ADMIN else "viewer"
    return "admin" if _in_admin_group(request, admin_group(), trusted_proxies()) else "user"


def _in_admin_group(request: HTTPConnection, group: str, proxies: List[Network]) -> bool:
    groups = [g.strip() for g in request.headers.get(GROUPS_HEADER, "").split("|")]
    return _from_trusted_proxy(request, proxies) and group in groups


def signs_in_as_admin(request: HTTPConnection, saving: Optional[Tuple[str, str]] = None) -> bool:
    """Whether Authentik says, through the trusted proxy, that this caller is an
    admin, so that sign-in lets them in without an API key.

    ``saving``: the answer for a value about to be written (see _setting)."""
    if not request.headers.get(IDENTITY_HEADER, "").strip():
        return False
    proxies = _networks(_setting(TRUSTED_PROXIES_SETTING, _default_trusted_proxies(), saving))
    return _in_admin_group(request, _setting(ADMIN_GROUP_SETTING, DEFAULT_ADMIN_GROUP, saving),
                           proxies)


def unauthorized() -> JSONResponse:
    return error_response(
        401,
        "Authentication required: send an API key "
        "(Authorization: Bearer nk_... or X-API-Key) "
        "or sign in through https://ai.local/loadout/",
        headers={"WWW-Authenticate": "Bearer"},
    )


def authenticate_request(request: Request,
                         lookup: Optional[Callable] = None) -> Optional[JSONResponse]:
    """Authenticate and record who/role on request.state; a 401 response if not,
    or a 503 when the key sent with it could not be checked."""
    who = authenticate(request, lookup)
    if who is None:
        client = request.client.host if request.client else "?"
        if getattr(request.state, "keys_unreadable", False):
            logger.info("503 %s %s from %s: the API key cannot be checked",
                        request.method, request.url.path, client)
            return error_response(503, KEYS_UNAVAILABLE_MESSAGE)
        logger.info("401 %s %s from %s: no valid credentials",
                    request.method, request.url.path, client)
        return unauthorized()
    request.state.auth_method, request.state.user = who
    request.state.role = role_for(request, who[0])
    return None


def check_admin(request: Request) -> Optional[JSONResponse]:
    """403 when the route needs the admin role and the caller lacks it.

    Only meaningful after authentication (request.state.role is set); with
    enforcement off nobody is authenticated and nothing is role-gated."""
    if not requires_admin(request.method, request.url.path):
        return None
    if getattr(request.state, "role", None) == "admin":
        return None
    logger.warning("403 %s %s: %s lacks admin (group %r)", request.method, request.url.path,
                   getattr(request.state, "user", "?"), admin_group())
    return error_response(403, f"Admin only: sign in as a member of the '{admin_group()}' group "
                               "or use an API key with scope 'admin'.")


def check_scope(request: Request) -> Optional[JSONResponse]:
    """403 when a read-only API key attempts a write.

    Only meaningful after authenticate_request set request.state.role."""
    if getattr(request.state, "role", None) != "viewer" or request.method.upper() in READ_METHODS | {"OPTIONS"}:
        return None
    logger.warning("403 %s %s: read-only API key %r", request.method, request.url.path,
                   getattr(request.state, "user", "?"))
    return error_response(403, "This API key is read-only (GET and HEAD only). "
                               "Use a key with scope 'admin' to change anything.")


def check_permissions(request: Request) -> Optional[JSONResponse]:
    """Role and scope checks for an authenticated request: read-only keys may
    not write, admin routes need the admin role. 403 response or None."""
    denied = check_scope(request)
    if denied is not None:
        return denied
    return check_admin(request)


def check_request(request: Request) -> Optional[JSONResponse]:
    """None when the request may proceed; a 400/401/403/503 response otherwise."""
    # First: without docker/.env the host and origin lists can be incomplete,
    # and their 400/403 would hide the actual problem.
    if _refused_as_unavailable(request.method, request.url.path):
        return error_response(503, UNAVAILABLE_MESSAGE)
    return _check_caller(request)


def _check_caller(request: Request, lookup: Optional[Callable] = None) -> Optional[JSONResponse]:
    denied = check_csrf(request) or check_host(request)
    if denied is not None:
        return denied
    if not auth_enforced() or not is_protected(request.method, request.url.path):
        return None
    denied = authenticate_request(request, lookup)
    if denied is not None:
        return denied
    return check_permissions(request)


def check_websocket(websocket: HTTPConnection) -> Optional[str]:
    """Reason to refuse a /ws handshake, or None.

    Browsers do not apply CORS to WebSockets, so the Origin check here is the
    only thing stopping any web page from reading the event stream
    (cross-site WebSocket hijacking). With auth enforced the handshake must
    also authenticate (API key header, or identity from a trusted proxy);
    browsers cannot set custom headers on a WebSocket, so a browser client
    needs the Authentik session via Caddy."""
    if _refused_as_unavailable("GET", websocket.url.path):
        return "access settings unavailable: docker/.env cannot be read"
    return _check_socket_caller(websocket)


def _check_socket_caller(websocket: HTTPConnection,
                         lookup: Optional[Callable] = None) -> Optional[str]:
    if not host_allowed(websocket.headers.get("host", "")):
        return f"host {websocket.headers.get('host', '')!r} not allowed"
    origin = websocket.headers.get("origin")
    if origin is not None and not origin_allowed(origin, websocket.headers.get("host", "")):
        return f"origin {origin!r} not allowed"
    if (auth_enforced() and is_protected("GET", websocket.url.path)
            and authenticate(websocket, lookup) is None):
        if getattr(websocket.state, "keys_unreadable", False):
            return "the API key cannot be checked: the key file cannot be read"
        return "authentication required"
    return None


def would_refuse(connection: HTTPConnection, settings: Optional[Dict[str, str]],
                 lookup: Callable) -> bool:
    """Whether an open connection, a /ws socket or a request whose answer is still
    being streamed, would be refused if it started now.

    ``settings``: env_file_settings() as just taken. A docker/.env that cannot be
    read refuses nothing here: it counts as last read. ``lookup``: see authenticate."""
    scope = dict(connection.scope, state={})    # the request being served keeps its own
    token = _held_settings.set((settings,))
    try:
        if scope["type"] == "websocket":
            return _check_socket_caller(HTTPConnection(scope), lookup) is not None
        return _check_caller(Request(scope), lookup) is not None
    finally:
        _held_settings.reset(token)


# ── Startup posture ──────────────────────────────────────────────────────────

def _warn_webhook_open() -> None:
    if not webhook_token():
        logger.warning(
            "%s is not set: POST /api/alerts/webhook accepts unauthenticated alerts from "
            "anything that can reach :8800. Generate one with `bash scripts/init-secrets.sh "
            "--ensure-webhook-token`, then recreate alertmanager.", WEBHOOK_TOKEN_SETTING)


def log_startup_posture() -> None:
    """Say, loudly, whether the API is protected. Called once at startup."""
    if settings_unavailable():
        logger.error("API access REFUSED: docker/.env cannot be read and sign-in is, or may be, "
                     "on. Fix the file on the host (docs/security-api-access.md).")
        return
    if auth_enforced():
        try:
            n = key_count()
        except OSError as e:
            n = -1
            logger.warning("Could not read the API key store: %s", e)
        logger.info("API auth ENFORCED (%s); admin group %r; trusted proxies %s; %s API key(s)",
                    "appliance mode" if appliance_mode() else f"{REQUIRE_AUTH_SETTING}=true",
                    admin_group(), ", ".join(str(net) for net in trusted_proxies()) or "none",
                    "?" if n == -1 else n or 0)
        _warn_webhook_open()
        if n is None:
            logger.warning(
                "The API key file cannot be used, so no API key is accepted and no first key "
                "can be bootstrapped: repair the file on the host.")
        elif n == 0:
            logger.warning(
                "No API keys exist yet. Sign in through https://ai.local/loadout/ (Authentik), "
                "or create the first key from inside the container: "
                "docker exec loadout-manager curl -sX POST "
                "'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'")
        return
    _warn_webhook_open()
    banner = "!" * 78
    for line in (
        banner,
        f"SECURITY WARNING: {REQUIRE_AUTH_SETTING} is OFF. The Loadout Manager API on port 8800",
        "has NO authentication: anyone who can reach it can read secrets, rotate keys,",
        "stop/switch the GPU stack and delete files. The container holds docker.sock, so",
        "this is effectively root on the host. Only run like this on a closed network.",
        f"To fix: set {REQUIRE_AUTH_SETTING}=true in docker/.env (see docs/security-api-access.md",
        "for the lockout-safe order of steps).",
        banner,
    ):
        logger.warning(line)
