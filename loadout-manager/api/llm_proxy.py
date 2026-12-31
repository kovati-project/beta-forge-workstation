"""Stable OpenAI-compatible LLM address (#290).

n8n, Dify and OpenHands used to name one vLLM container (http://vllm-4gpu:8000/v1),
so a loadout switch to any other model left them pointing at nothing. They now use

    http://loadout-manager:8801/v1      model: kovati-chat

and this module forwards each request to the vLLM server of the active loadout.

Listener. A second uvicorn server inside the loadout-manager process (main.py,
_start_llm_proxy), on LLM_PROXY_PORT (8801). That port is NOT published in
compose.loadout.yml, so it is reachable only on the Docker networks loadout-manager
is on (ai-workstation, where n8n, Dify's plugin daemon and OpenHands are, and
ai-loadout), and from the LAN only through Caddy (https://ai.local/v1, see Auth).
The main API on 8800 has no /v1 route: it is published on all interfaces, and its
auth is opt-in.

Auth. Not needed by default on the Docker networks: only containers there can reach
the listener directly, and they can already reach every vLLM container (which has no
key either). LLM_PROXY_API_KEY in docker/.env (read per request, #429), when set,
makes the proxy require `Authorization: Bearer <key>` (or X-API-Key). The client's
Authorization header is never sent on to vLLM.
LAN clients come through Caddy (https://ai.local/v1, #213; the vLLM host ports are
loopback only). A request from Caddy's address (access.trusted_proxies()) is let in
with an Authentik identity (forward auth, a browser) or with LLM_PROXY_LAN_API_KEY (or
LLM_PROXY_API_KEY), also read per request from docker/.env; without either it is
refused, and so is every keyed request while neither key is set, because Caddy lets
Bearer requests skip forward auth.
While docker/.env cannot be read, the keys as last read stay in effect; if it was
never read since start, every request is refused with 503 access_settings_unavailable.

Routing, per request, from the loadout manager's own state (never from Docker):
  * `model` = MODEL_ALIAS ("kovati-chat") goes to the loadout's primary chat
    server, the first vLLM service in the profile's `services` other than the
    embedder, and `model` is rewritten to that server's real served name;
  * `model` = a name any running vLLM service of the loadout serves (the real
    name, vLLM's own aliases, nomic-embed-text) goes to that service unchanged;
  * no `model` (a GET) goes to the primary.
  GET /v1/models lists the alias (with `root` set to the real name) and then every
  model the loadout's servers list.

Model lists. A server's /v1/models is asked once at a time, on a client of its own,
and every request that needs it waits for that one answer, for MODELS_DEADLINE_S at
most. A list is reused for MODELS_TTL_S and a failure for MODELS_FAILED_TTL_S; a
loadout switch voids both.
  * The alias and a GET wait for the primary only.
  * A real name goes to the first server, in the order above, that lists it among
    those that have answered: once one does, the servers before it get
    MODELS_EXTRA_WAIT_S more, and the ones after it are not waited for. If none
    does, all are waited for.
  * GET /v1/models waits for the primary, then MODELS_EXTRA_WAIT_S for the others.
    A server slower than that is missing from that answer. Its list is kept like any
    other once it arrives, so it is in an answer asked for within MODELS_TTL_S after
    that; a client that asks less often does not see it.
  * GET /v1/models/{id} looks for a real name as a request naming it does, and
    answers 404 only once every lookup has ended without it.

Errors are OpenAI-shaped ({"error": {"message", "type", "param", "code"}}) so the
tools show them as they would show an OpenAI error. These are local to /v1; the
main API's exception handlers are not used here.
  503 loadout_switching   a switch or stop is in progress, or cut off a request before
                          its answer began (Retry-After)
  503 loadout_unknown     what runs is not known yet after a restart: a switch it cut
                          off, or a state file not read yet (Retry-After; see
                          main.what_runs_known)
  503 no_active_model     no loadout, or none with a running vLLM chat server
  503 model_not_ready     the server is not answering yet (vLLM still loading; Retry-After)
  503 access_settings_unavailable  docker/.env cannot be read
A 503 that waiting can end has Retry-After. The others need a person (activate a
loadout, fix docker/.env): they have no Retry-After and `x-should-retry: false`, so
that SDK clients (openai-python and the tools built on it) show the error at once
instead of retrying it for a minute.
  404 model_not_found     a `model` the active loadout does not serve
  404 not_found           not a plain /v1 path
  413 request_too_large   body over LLM_PROXY_MAX_BODY_BYTES
  502 upstream_closed     vLLM took the request, then closed or reset the connection
                          before its answer began (it stopped, or the request made it
                          fail): `x-should-retry: false`, so the request is not sent
                          again. While a switch or Stop runs, that is what cut it off:
                          loadout_switching instead. Never reached at all (refused,
                          connect timeout) is model_not_ready. A break after the
                          answer began aborts it.
  504 upstream_timeout    no byte from vLLM within LLM_PROXY_READ_TIMEOUT

GPU rule: this module only forwards. It never starts a service or a loadout and
never calls Docker; with nothing running it answers 503. A client that disconnects
has its upstream request closed, so that vLLM can stop generating for it.
"""

import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import socket
import time
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import access

try:
    from config import VLLM_URLS
except ImportError:
    from ..config import VLLM_URLS

logger = logging.getLogger(__name__)

# The stable model name the tools are configured with. Deliberately not a setting:
# n8n credentials, Dify providers and OpenHands settings store it, so changing it
# would break exactly what it exists to keep working.
MODEL_ALIAS = "kovati-chat"
OWNED_BY = "kovati"

# vLLM services that serve embeddings, never the chat model the alias names.
EMBED_SERVICES = {"vllm-embed"}

DEFAULT_PORT = 8801
API_KEY_SETTING = "LLM_PROXY_API_KEY"
LAN_API_KEY_SETTING = "LLM_PROXY_LAN_API_KEY"     # LAN clients through Caddy (#213)
DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
DEFAULT_CONNECT_TIMEOUT = 5.0
# Between two bytes from vLLM, not for the whole answer: a long streamed generation
# keeps sending. A non-streamed answer arrives in one piece, so this also caps how
# long one can take. Same as OpenHands' LLM_TIMEOUT.
DEFAULT_READ_TIMEOUT = 600.0
# How long the served names of a vLLM server are reused (they change only with a
# switch, and the cache is keyed by the switch).
MODELS_TTL_S = 10.0
# A server that did not answer is left alone this long; short, so that a model that
# has just finished loading is found soon.
MODELS_FAILED_TTL_S = 1.5
MODELS_TIMEOUT_S = 5.0          # httpx: for each step of the lookup
MODELS_DEADLINE_S = 6.0         # for the whole lookup, however slowly bytes arrive
MODELS_EXTRA_WAIT_S = 0.5       # for another server, once the needed one has answered
MODELS_CLOSE_WAIT_S = 1.0       # for closing a lookup's client; the close goes on after it
RETRY_AFTER_S = "30"
# The 503 codes that end without anyone doing anything; only these have Retry-After.
RETRY_CODES = {"loadout_switching", "loadout_unknown", "model_not_ready"}

# Request and response headers that are not forwarded: hop-by-hop ones, what
# httpx sets itself, and the client's credentials.
_DROP_REQUEST_HEADERS = {"host", "content-length", "connection", "keep-alive",
                         "transfer-encoding", "te", "upgrade", "proxy-authorization",
                         "proxy-connection", "authorization", "x-api-key", "cookie",
                         "accept-encoding"}
_KEEP_RESPONSE_HEADERS = {"content-type", "cache-control", "x-request-id"}

_host = None


def bind_host(host) -> None:
    """main.py hands over itself: `state` and `load_profiles()` are read from it."""
    global _host
    _host = host


def _env_float(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
        return v if v > 0 else default
    except ValueError:
        logger.warning("%s is not a number; using %s", name, default)
        return default


def max_body_bytes() -> int:
    return int(_env_float("LLM_PROXY_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES))


def timeouts() -> httpx.Timeout:
    return httpx.Timeout(connect=_env_float("LLM_PROXY_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT),
                         read=_env_float("LLM_PROXY_READ_TIMEOUT", DEFAULT_READ_TIMEOUT),
                         write=60.0, pool=10.0)


def proxy_port() -> int:
    """LLM_PROXY_PORT, 0 = listener off."""
    raw = os.environ.get("LLM_PROXY_PORT", "")
    try:
        port = int(raw) if raw.strip() else DEFAULT_PORT
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:      # bind() raises OverflowError, not OSError
        logger.warning("LLM_PROXY_PORT=%r is not a port; using %s", raw, DEFAULT_PORT)
        return DEFAULT_PORT
    return port


# ── upstream client ──────────────────────────────────────────────────────────

# Tests set TRANSPORT (an httpx.MockTransport).
TRANSPORT: Optional[httpx.AsyncBaseTransport] = None
_SSL_CONTEXT = httpx.create_ssl_context(trust_env=False)    # 3 ms to build, so shared


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeouts(), transport=TRANSPORT, verify=_SSL_CONTEXT,
                             follow_redirects=False, trust_env=False)


async def close_client() -> None:
    """For shutdown (main.py): cancel the model-list lookups that still run and wait
    until they are over. Each closes its own client."""
    loop = asyncio.get_running_loop()
    running = [t for t in _lookups.values() if t.get_loop() is loop]
    for task in running:
        task.cancel()
    if running:
        await asyncio.wait(running)
    _lookups.clear()


# ── errors ───────────────────────────────────────────────────────────────────

def openai_error(status: int, message: str, code: str, err_type: Optional[str] = None,
                 headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    if err_type is None:
        err_type = {400: "invalid_request_error", 401: "invalid_request_error",
                    404: "invalid_request_error", 413: "invalid_request_error"}.get(
                        status, "service_unavailable" if status in (502, 503, 504) else "api_error")
    if status in (502, 503):
        wait = ({"Retry-After": RETRY_AFTER_S} if code in RETRY_CODES
                else {"x-should-retry": "false"})
        headers = {**wait, **(headers or {})}
    return JSONResponse({"error": {"message": message, "type": err_type, "param": None, "code": code}},
                        status_code=status, headers=headers)


class _ProxyError(Exception):
    def __init__(self, response: JSONResponse):
        self.response = response


def _unavailable(message: str, code: str) -> _ProxyError:
    return _ProxyError(openai_error(503, message, code))


# ── active loadout ───────────────────────────────────────────────────────────

def _upstream_url(service: str) -> Optional[str]:
    if service in VLLM_URLS:
        return VLLM_URLS[service].rstrip("/")
    return None


def active_servers() -> Tuple[str, List[Tuple[str, str]]]:
    """(profile, [(service, base url)]) of the running vLLM servers of the active
    loadout, in the profile's `services` order. Raises _ProxyError (503) while a
    switch or stop runs and when nothing is serving."""
    if _host is None:
        raise _unavailable("The loadout manager is not ready. Retry shortly.", "loadout_unknown")
    state = _host.state
    if state.get("switching"):
        raise _unavailable("The workstation is switching loadouts; the model is unavailable "
                           "until the switch finishes. Retry shortly.", "loadout_switching")
    profile = state.get("active_profile")
    running = list(state.get("running_services") or [])
    if not profile or not running:
        raise _nothing_served("No loadout is active, so no model is being served. "
                                     "Activate a loadout in the Loadout Manager.")
    try:
        order = list((_host.load_profiles().get(profile) or {}).get("services") or [])
    except Exception as e:      # a broken profiles file must not hide what is running
        logger.warning("llm proxy: could not load profiles: %s", e)
        order = []
    ordered = [s for s in order if s in running] + [s for s in running if s not in order]
    servers = [(s, url) for s in ordered if (url := _upstream_url(s))]
    if not any(s not in EMBED_SERVICES for s, _ in servers):
        raise _nothing_served(f"The active loadout ({profile}) serves no chat model.")
    return profile, servers


def _nothing_served(message: str) -> _ProxyError:
    """no_active_model, which only a person ends; unless the manager does not know yet
    what runs, after a restart (main.what_runs_known): that ends by itself."""
    if not getattr(_host, "what_runs_known", lambda: True)():
        return _unavailable("The loadout manager is still finding out which loadout runs "
                            "(after a restart). Retry shortly.", "loadout_unknown")
    return _unavailable(message, "no_active_model")


# service -> (switch key, expires, [model entries], or None if it did not answer)
_models_cache: Dict[str, Tuple[tuple, float, Optional[List[Dict]]]] = {}
# (service, switch key) -> the lookup that runs now; it takes itself out when done
_lookups: Dict[Tuple[str, tuple], asyncio.Task] = {}
# closes of lookup clients that are not over yet (kept, so that they are not collected)
_closing: Set[asyncio.Task] = set()


def _switch_key() -> tuple:
    s = _host.state
    return (s.get("active_profile"), s.get("last_switched"))


async def _close_after_lookup(service: str, client: httpx.AsyncClient) -> None:
    """Close a lookup's client. Does not raise and waits MODELS_CLOSE_WAIT_S at most,
    so it cannot spoil or hold up the answer; the close itself is never cancelled."""
    def closed(task: asyncio.Task) -> None:
        _closing.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.info("llm proxy: %s: closing after the lookup failed: %s",
                        service, type(task.exception()).__name__)

    task = asyncio.create_task(client.aclose())
    _closing.add(task)
    task.add_done_callback(closed)
    await asyncio.wait((task,), timeout=MODELS_CLOSE_WAIT_S)


async def _look_up(service: str, url: str, key: tuple) -> Optional[List[Dict]]:
    """Ask the server once and keep the answer, unless a switch came in between."""
    try:
        client = _new_client()      # a pool of its own, as in forward(): nothing can add up
        try:
            async with asyncio.timeout(MODELS_DEADLINE_S):
                r = await client.get(f"{url}/v1/models", timeout=MODELS_TIMEOUT_S)
            r.raise_for_status()
            data = [m for m in r.json().get("data") or [] if isinstance(m, dict) and m.get("id")]
        finally:
            await _close_after_lookup(service, client)
    except Exception as e:
        logger.info("llm proxy: %s /v1/models not answering: %s", service, type(e).__name__)
        data = None
    if _switch_key() == key:
        ttl = MODELS_FAILED_TTL_S if data is None else MODELS_TTL_S
        _models_cache[service] = (key, time.monotonic() + ttl, data)
    return data


def _lookup(service: str, url: str, key: tuple) -> asyncio.Task:
    """The running lookup of this server, started if there is none."""
    slot = (service, key)
    task = _lookups.get(slot)
    # one of another event loop (a restarted listener, tests) cannot be awaited here
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        task = _lookups[slot] = asyncio.create_task(_look_up(service, url, key))

        def forget(done: asyncio.Task) -> None:
            if _lookups.get(slot) is done:
                del _lookups[slot]
        task.add_done_callback(forget)
    return task


async def served_models(service: str, url: str) -> Optional[List[Dict]]:
    """The `data` entries of the server's /v1/models; None if it does not answer
    (container down or vLLM still loading the model)."""
    key = _switch_key()
    hit = _models_cache.get(service)
    if hit and hit[0] == key and hit[1] > time.monotonic():
        return hit[2]
    task = _lookup(service, url, key)
    await asyncio.wait((task,))     # unlike `await task`, a cancelled caller leaves it running
    if task.cancelled() or _switch_key() != key:
        return None                 # shutting down, or the answer is about the old loadout
    return task.result()


async def _listings(servers, enough: Callable) -> List[Optional[List[Dict]]]:
    """served_models() of all `servers`, asked side by side, in their order. All are
    waited for while enough(lists so far) is None. Once it is a number, that many of
    the first servers get MODELS_EXTRA_WAIT_S more. None: no answer (yet)."""
    tasks = [asyncio.create_task(served_models(s, u)) for s, u in servers]
    loop = asyncio.get_running_loop()
    deadline = None
    try:
        while True:
            lists = [t.result() if t.done() else None for t in tasks]
            wanted = enough(lists)
            pending = [t for t in tasks[:wanted] if not t.done()]     # [:None] is all
            if not pending:
                return lists
            if wanted is not None and deadline is None:
                deadline = loop.time() + MODELS_EXTRA_WAIT_S
            left = None if deadline is None else max(0.0, deadline - loop.time())
            done, _ = await asyncio.wait(pending, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                return lists
    finally:    # ends the waiting only; the lookups go on and fill the cache
        unfinished = [t for t in tasks if not t.done()]
        for task in unfinished:
            task.cancel()
        if unfinished:
            await asyncio.wait(unfinished)


def _primary(servers: List[Tuple[str, str]]) -> Tuple[str, str]:
    return next((s, u) for s, u in servers if s not in EMBED_SERVICES)


async def _primary_model(servers) -> Tuple[str, str, str, Dict]:
    """(service, url, real model name, its /v1/models entry) of the chat server."""
    service, url = _primary(servers)
    models = await served_models(service, url)
    if not models:
        raise _primary_not_ready(service)
    return service, url, models[0]["id"], models[0]


def _primary_not_ready(service: str) -> _ProxyError:
    return _unavailable(f"The active loadout's model ({service}) is not ready yet; vLLM may "
                        "still be loading it. Retry shortly.", "model_not_ready")


async def _find_model(servers, model: str) -> Tuple[Optional[int], List[Optional[List[Dict]]]]:
    """(index of the server a real name goes to, the lists). The index is None if no
    server that answered lists it; every lookup has then ended."""
    def first_with_it(lists) -> Optional[int]:
        return next((i for i, listed in enumerate(lists)
                     if listed and any(m["id"] == model for m in listed)), None)

    lists = await _listings(servers, first_with_it)
    return first_with_it(lists), lists


async def resolve(model: Optional[str]) -> Tuple[str, str, Optional[str]]:
    """(service, url, model name to send) for a request naming `model`."""
    _, servers = active_servers()
    if not model or model == MODEL_ALIAS:
        service, url, real, _ = await _primary_model(servers)
        return service, url, (real if model else None)
    found, names = await _find_model(servers, model)
    if found is not None:
        service, url = servers[found]
        return service, url, model
    if any(m is None for m in names):
        raise _unavailable(f"Model '{model}' is not available: a server of the active loadout "
                           "is not ready yet. Retry shortly.", "model_not_ready")
    known = [MODEL_ALIAS] + [m["id"] for ms in names for m in ms or []]
    raise _ProxyError(openai_error(
        404, f"The model '{model}' does not exist in the active loadout. Use '{MODEL_ALIAS}' "
             f"(always the active loadout's chat model) or one of: {', '.join(known)}.",
        "model_not_found"))


# ── app ──────────────────────────────────────────────────────────────────────

app = FastAPI(title="Kovati LLM endpoint", docs_url=None, redoc_url=None, openapi_url=None)


def _setting(name: str) -> str:
    """A key from docker/.env, read on each request (cached until the file changes),
    so it is always the key compose gives OpenHands (#429). A key present in the file
    wins, even when empty; the environment is the fallback (tests, or a run outside
    the container)."""
    file_env = access.env_file_settings() or {}
    if name in file_env:
        return file_env[name].strip()
    return os.environ.get(name, "").strip()


def _api_key() -> str:
    return _setting(API_KEY_SETTING)


# Set by Caddy (header_up) on both https://ai.local/v1 routes (#213). A container that
# sends it itself only makes its own check stricter.
VIA_HEADER = "X-Kovati-Via"


def _trusted_peer(request: Request) -> bool:
    """The socket peer is a trusted proxy (LOADOUT_TRUSTED_PROXIES, by default exactly
    Caddy's fixed ai-loadout IP). Only then is X-Authentik-Username believed."""
    try:
        return access._from_trusted_proxy(request)
    except Exception:       # a broken setting never vouches for anyone
        return False


def _via_caddy(request: Request) -> bool:
    """The request may come from the LAN (https://ai.local/v1, #213). Decided apart
    from the identity trust above, and failing closed: Caddy's marker header, any
    X-Forwarded-For (Caddy's reverse_proxy always sends one) or a trusted peer each
    count. A LOADOUT_TRUSTED_PROXIES that misses Caddy's real address (a bad CIDR, a
    changed CADDY_LOADOUT_IP) therefore never lets a made-up Bearer key in."""
    if request.headers.get(VIA_HEADER) is not None or request.headers.get("x-forwarded-for") is not None:
        return True
    try:
        return access._from_trusted_proxy(request)
    except Exception:
        return True


def _keys(request: Request) -> List[str]:
    """The keys this request may present. From the LAN (through Caddy) that is
    LLM_PROXY_LAN_API_KEY, the key for desktop clients, or LLM_PROXY_API_KEY; on the
    Docker networks LLM_PROXY_API_KEY only, so the LAN key can be set or rotated
    without touching n8n, Dify and OpenHands."""
    names = (LAN_API_KEY_SETTING, API_KEY_SETTING) if _via_caddy(request) else (API_KEY_SETTING,)
    return [k for k in (_setting(n) for n in names) if k]


def _keys_unknown() -> bool:
    """docker/.env was never read since start and cannot be now: it may set a key."""
    return access.env_file_settings() is None


def _authorized(request: Request) -> bool:
    if _keys_unknown():
        return False
    keys = _keys(request)
    if _via_caddy(request):
        # From the LAN. Authentik forward auth vouched for the user (a browser session):
        # believed only from a trusted peer, and Caddy strips the header on its key
        # route, so only forward auth can set it.
        if _trusted_peer(request) and request.headers.get(access.IDENTITY_HEADER, "").strip():
            return True
        # Otherwise a key is the only way in, and without one configured nothing is
        # (fail closed: Caddy lets any Bearer request skip forward auth).
        if not keys:
            return False
    elif not keys:
        return True
    auth = request.headers.get("authorization", "")
    given = auth[7:].strip() if auth[:7].lower() == "bearer " else request.headers.get("x-api-key", "")
    # compare against every key, no early exit
    return sum(hmac.compare_digest(given.encode(), k.encode()) for k in keys) > 0


async def _read_body(request: Request) -> bytes:
    limit = max_body_bytes()
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise _ProxyError(openai_error(413, f"Request body is larger than {limit} bytes.",
                                       "request_too_large"))
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _ProxyError(openai_error(413, f"Request body is larger than {limit} bytes.",
                                           "request_too_large"))
    return bytes(body)


def _alias_entry(real: str, entry: Dict) -> Dict:
    return {**entry, "id": MODEL_ALIAS, "root": real, "owned_by": OWNED_BY, "parent": None}


@app.get("/v1/models")
async def list_models(request: Request):
    if not _authorized(request):
        return _bad_key(request)
    try:
        _, servers = active_servers()
        _, _, real, entry = await _primary_model(servers)
        listed = await _listings(servers, lambda _: len(servers))    # primary is in: wait briefly
    except _ProxyError as e:
        return e.response
    data = [_alias_entry(real, entry)]
    seen = {MODEL_ALIAS}
    for models in listed:
        for m in models or []:
            if m["id"] not in seen:
                seen.add(m["id"])
                data.append(m)
    return {"object": "list", "data": data}


@app.get("/v1/models/{model_id:path}")
async def get_model(model_id: str, request: Request):
    if not _authorized(request):
        return _bad_key(request)
    try:
        _, servers = active_servers()
        if model_id == MODEL_ALIAS:
            _, _, real, entry = await _primary_model(servers)
            return _alias_entry(real, entry)
        found, lists = await _find_model(servers, model_id)
        if found is not None:
            return next(m for m in lists[found] if m["id"] == model_id)
        primary = _primary(servers)
        if not lists[servers.index(primary)]:       # as for the list: not ready, not "no such model"
            raise _primary_not_ready(primary[0])
    except _ProxyError as e:
        return e.response
    return openai_error(404, f"The model '{model_id}' does not exist in the active loadout.",
                        "model_not_found")


def _bad_key(request: Request) -> JSONResponse:
    if _keys_unknown():
        return openai_error(503, access.UNAVAILABLE_MESSAGE, "access_settings_unavailable")
    if _via_caddy(request):
        if not _keys(request):
            return openai_error(401, "The Kovati LLM endpoint at https://ai.local/v1 needs an API key, "
                                     "and none is set on the workstation: set LLM_PROXY_LAN_API_KEY in "
                                     "docker/.env.", "invalid_api_key")
        # The LAN key is the one for LAN clients. Without it, only LLM_PROXY_API_KEY opens this route.
        name = LAN_API_KEY_SETTING if _setting(LAN_API_KEY_SETTING) else API_KEY_SETTING
        return openai_error(401, "Incorrect API key for the Kovati LLM endpoint at https://ai.local/v1: "
                                 f"use the value of {name} in docker/.env on the workstation.",
                            "invalid_api_key")
    return openai_error(401, "Incorrect API key for the Kovati LLM endpoint (LLM_PROXY_API_KEY).",
                        "invalid_api_key")


# Only plain /v1 paths are forwarded; the same pattern as configs/caddy/Caddyfile.security.
_PLAIN_V1_PATH = re.compile(r"^/v1(/[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)*)*/?([?].*)?$")


def _plain_v1_path(request: Request) -> bool:
    """Judged on the path as sent (raw_path). ASGI allows a server to leave that
    out; the decoded path, quoted again, is checked instead."""
    raw = request.scope.get("raw_path")
    sent = raw.decode("latin-1") if raw else quote(request.scope["path"])
    return _PLAIN_V1_PATH.fullmatch(sent) is not None


# A forwarded request has a client, so a connection pool, of its own: whatever a cancel
# leaves behind in it goes when the client is closed, and nothing can add up.
# Accepted: cancelled in a TLS handshake (https upstream only), a socket waits for the GC.

async def _close(client: httpx.AsyncClient) -> None:
    """Close a request's client. Safe to call twice; a cancel does not stop the close."""
    await asyncio.shield(client.aclose())


class _ClosingResponse(StreamingResponse):
    """Closes the request's client however the response ends (a BackgroundTask is
    skipped when the body raises)."""

    def __init__(self, client: httpx.AsyncClient, content, **kwargs):
        super().__init__(content, **kwargs)
        self.client = client

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _close(self.client)


def _not_reached(service: str, error: httpx.HTTPError) -> JSONResponse:
    """Nothing reached the model server: not listening yet, so the client may retry."""
    logger.info("llm proxy: %s unreachable: %s", service, type(error).__name__)
    return openai_error(503, f"The active loadout's model server ({service}) is not reachable; "
                             "it may still be starting. Retry shortly.", "model_not_ready")


async def _client_gone(request: Request) -> None:
    """Returns once the client has disconnected. Call only when the body is read."""
    try:
        while (await request.receive())["type"] != "http.disconnect":
            pass    # the empty body of a GET, which _read_body() did not read
    except Exception as e:      # says nothing about the client: never give up on it
        logger.warning("llm proxy: cannot watch for a disconnect: %s", type(e).__name__)
        await asyncio.get_running_loop().create_future()


async def _send_unless_gone(request: Request, client: httpx.AsyncClient,
                            upstream_req: httpx.Request) -> Optional[httpx.Response]:
    """client.send(stream=True); None if the client disconnects first. The caller then
    closes `client`, and with it the request to the model server, so that it can stop
    generating (it sends no headers for a non-streamed answer until that is complete)."""
    send = asyncio.create_task(client.send(upstream_req, stream=True))
    gone = asyncio.create_task(_client_gone(request))
    try:
        await asyncio.wait((send, gone), return_when=asyncio.FIRST_COMPLETED)
        return None if gone.done() else send.result()
    finally:
        gone.cancel()
        send.cancel()       # if already failed, this only keeps asyncio from logging it
        await asyncio.wait((send, gone))    # over before StreamingResponse reads receive()


@app.api_route("/v1/{path:path}", methods=["GET", "POST"])
async def forward(path: str, request: Request):
    if not _authorized(request):
        return _bad_key(request)
    if not _plain_v1_path(request):
        return openai_error(404, "Unknown path: only plain /v1 paths are accepted.", "not_found")
    try:
        body = await _read_body(request) if request.method == "POST" else b""
        model = None
        payload = None
        if body and "json" in request.headers.get("content-type", "application/json"):
            try:
                payload = json.loads(body)
            except ValueError:
                return openai_error(400, "Request body is not valid JSON.", "invalid_json")
            except RecursionError:
                # Too deep for the parser itself. No json_depth limit here: the body is
                # only passed on, and a tool's schema may be deeper than MAX_DEPTH.
                return openai_error(400, "Request body is nested too deeply to read.", "invalid_json")
            if isinstance(payload, dict) and isinstance(payload.get("model"), str):
                model = payload["model"]
        service, url, send_model = await resolve(model)
    except _ProxyError as e:
        return e.response
    if send_model and send_model != model:
        payload["model"] = send_model
        body = json.dumps(payload).encode()

    headers = {k: v for k, v in request.headers.items() if k.lower() not in _DROP_REQUEST_HEADERS}
    target = f"{url}/v1/{path}"
    client = _new_client()
    upstream_req = client.build_request(request.method, target, params=request.url.query or None,
                                        headers=headers, content=body or None)
    upstream = None
    try:
        upstream = await _send_unless_gone(request, client, upstream_req)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        return _not_reached(service, e)
    except httpx.TimeoutException:
        return openai_error(504, f"The model server ({service}) did not answer in time.",
                            "upstream_timeout")
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as e:
        # It took the connection and then closed or reset it: it stopped, or the request
        # itself made it fail (out of memory on a long prompt). Sending the same request
        # again can only do that again, so the client is told not to.
        logger.info("llm proxy: %s closed the connection before answering: %s",
                    service, type(e).__name__)
        if _host is not None and _host.state.get("switching"):
            # A switch or Stop took the server down, not this request: as for a new request
            return openai_error(503, "The workstation is switching loadouts or stopping, and "
                                     "the request was cut off. Retry shortly.", "loadout_switching")
        return openai_error(502, f"The model server ({service}) closed the connection before "
                                 "answering. It may have stopped, or failed on this request, "
                                 "so the request should not be sent again as it is.",
                            "upstream_closed")
    except httpx.HTTPError as e:     # the request never left (a bad address, for example)
        return _not_reached(service, e)
    finally:
        if upstream is None:    # an error, the client left, or this handler is cancelled
            await _close(client)
    if upstream is None:
        logger.info("llm proxy: the client left before %s answered; request closed", service)
        return Response(status_code=499)        # nobody receives it
    logger.debug("llm proxy: %s /v1/%s -> %s (%s)", request.method, path, service, upstream.status_code)

    async def body_iter():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        except httpx.TimeoutException:
            # Headers are already sent, so no error status is possible. Re-raise so
            # the server aborts the connection: the client sees a failed request,
            # not a 200 that ended normally with a truncated body.
            logger.warning("llm proxy: %s stopped sending for %ss; aborting the response",
                           service, timeouts().read)
            raise
        except httpx.HTTPError as e:
            logger.warning("llm proxy: stream from %s broke: %s; aborting the response",
                           service, type(e).__name__)
            raise

    out_headers = {k: v for k, v in upstream.headers.items() if k.lower() in _KEEP_RESPONSE_HEADERS}
    if upstream.headers.get("content-encoding"):
        out_headers["content-encoding"] = upstream.headers["content-encoding"]
    out_headers["X-Accel-Buffering"] = "no"
    out_headers["X-Kovati-Upstream"] = service
    return _ClosingResponse(client, body_iter(), status_code=upstream.status_code, headers=out_headers)


# ── listener ─────────────────────────────────────────────────────────────────

def make_server(port: int):
    """A uvicorn server for `app` on an already bound socket, without signal
    handling of its own: main.py's uvicorn owns SIGTERM and stops this one from
    its shutdown hook. Binding here, not in uvicorn, means a port in use is a
    logged error instead of uvicorn's sys.exit() inside loadout-manager."""
    import uvicorn

    class _Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield

        def install_signal_handlers(self):     # uvicorn < 0.29
            return None

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
    sock.set_inheritable(True)
    config = uvicorn.Config(app, lifespan="off", log_level="info", access_log=False,
                            timeout_keep_alive=75)
    return _Server(config), sock
