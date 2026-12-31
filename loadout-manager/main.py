#!/usr/bin/env python3
"""
Loadout Manager — GPU profile orchestrator for AI workstation.
Manages Docker Compose stack switching with GPU exclusivity and VRAM awareness.
Extends with Kovati OS backend API for all frontend operations.
"""

from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.middleware.cors import CORSMiddleware
import subprocess
import threading
import asyncio
import contextlib
import copy
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, List
import logging
import os
import sys

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Import API routers
import config
from api import create_router
from api import access as api_access
from api import live
from api.ui_files import UIFiles
from api import backup as backup_api
from api.gpu import HEALTH_LIMIT, cached_gpu_telemetry, read_gpu_telemetry
from api.filecache import FileCache
from api import secrets as secrets_api
from api import custom_loadouts
from api import activation_gates
from api import switch_steps
from api import switch_outcome
from api import switch_recovery
from api import assistant as assistant_api
from api import version as version_api
from api import errors as api_errors
from api import hostpath
from api import whisper_watch
from api import service_probe
from api.caller_left import CallerLeft, unless_gone
from api import container_watch
from api import leftovers
from api import job_watch
from api import alert_ends
from api import notify
from api import llm_proxy
from api import models as models_api
from api import optional_services
from api import state_files
from api import schedule_missed
from api import profiles_file
from api import runtime
from api import restart_busy
from api.request_size import RequestSizeLimit
from api.envfile import EnvPendingError, EnvUncheckedError
from api.log_limit import warn_occasionally
from api.activity import activity_log, log_event

# api/secrets.py reaches back for the switch/rotation slot and the active profile's
# environment; hand it this module rather than let it import one by name.
secrets_api.bind_host(sys.modules[__name__])
# The stable LLM address (#290, api/llm_proxy.py) reads the active loadout from here.
llm_proxy.bind_host(sys.modules[__name__])
# A switch or Stop that a restart cut off (api/switch_recovery.py) corrects the record here.
switch_recovery.bind_host(sys.modules[__name__])

app = FastAPI(title="Loadout Manager", version=version_api.get_version())

# Every error response has one body shape: {"detail": {"message": ..., "errors": [...]?}}
# (api/errors.py, #289). Routes keep raising HTTPException with a string.
api_errors.install(app)

# ── Middleware ───────────────────────────────────────────────────────────────

# Added first, so innermost: other refusals come before it, and CORS covers its 413.
app.add_middleware(RequestSizeLimit)
# Event streams follow changes to access settings and keys (api/live.py).
app.add_middleware(live.EventStreams)

# CORS: explicit origins only (WORKSTATION_HOST, ai.local, localhost, plus
# LOADOUT_ALLOWED_ORIGINS), never "*" together with credentials (FR-03). The UI
# is served same-origin, so browsers rarely need CORS at all; this just stops a
# hostile page from reading responses or passing a preflight for a write.
# Computed ONCE, at import: after changing WORKSTATION_HOST or
# LOADOUT_ALLOWED_ORIGINS (docker/.env or the Settings page), restart
# loadout-manager for the CORS response headers to follow. The write-side origin
# check (api/access.py check_csrf / origin_allowed) re-reads both on every
# request, so a new origin is accepted for writes at once, but a cross-origin
# page would still not be able to *read* responses until the restart. Rebuilding
# the CORS middleware per request was not worth it: same-origin use needs no
# CORS at all and the list changes about never.
app.add_middleware(CORSMiddleware,
    allow_origins=api_access.allowed_origins(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Requested-With"],
    allow_credentials=True
)

# Auth middleware: CSRF/origin check, opt-in API enforcement
# (LOADOUT_REQUIRE_AUTH, api/access.py) and the appliance-mode identity check.
@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Enforce API keys / forward-auth when enabled; validate auth in appliance mode."""
    # Enforcement runs before the exemptions below: they predate it, and the
    # setup wizard's writes must not stay open once the operator turns it on.
    denied = api_access.check_request(request)
    if denied is not None:
        return denied

    appliance_mode = api_access.appliance_mode()
    
    # Allow health checks and the setup status probe without auth. The Alertmanager
    # webhook is called container-to-container, never through Authentik, so it
    # carries no forward-auth headers; it can only append to the alert history.
    # /metrics is the Prometheus scrape target, likewise container-to-container
    # (prometheus -> loadout-manager:8800 over ai-workstation) and read-only.
    # Of the setup routes only the read-only status check is exempt (the UI asks
    # it before anyone has signed in); setup writes are admin-gated (#161).
    if (request.url.path.startswith("/health") or request.url.path.rstrip("/") == "/api/setup/status"
            or request.url.path in ("/api/alerts/webhook", "/metrics", api_access.BOOTSTRAP_PATH)):
        response = await call_next(request)
        return response

    if appliance_mode:
        if getattr(request.state, "auth_method", None) is None:
            # Same trust model as enforcement: a key, or the identity header
            # only when it arrives from a trusted proxy. (This used to accept
            # X-Authentik-Username from any source when enforcement was off.)
            denied = api_access.authenticate_request(request)
            if denied is not None:
                return denied
        denied = api_access.check_permissions(request)
        if denied is not None:
            return denied

    response = await call_next(request)
    return response

# ── Include API Routers ──────────────────────────────────────────────────────
api_router = create_router()
app.include_router(api_router)

# ── Configuration ────────────────────────────────────────────────────────────
CONFIG_PATH = Path(__file__).parent / "profiles.yaml"

# Profile `environment:` keys that reach `docker compose`, each with the
# pattern its whole value must match. They are interpolated into compose
# files (compose.inference.yml puts them inside vllm-4gpu's `command`), so an
# unchecked value could add vLLM flags and an unchecked key could override any
# ${VAR} the stacks read, secrets included. Add a key here only together with
# the ${KEY:-default} it feeds in a compose file.
PROFILE_ENV_ALLOWLIST = {
    "VLLM_TENSOR_PARALLEL_SIZE": re.compile(r"[1-8]"),
    "VLLM_PIPELINE_PARALLEL_SIZE": re.compile(r"[1-8]"),
}


def validate_profile_env(profile_name: str, raw) -> Dict[str, str]:
    """A profile's `environment:` mapping, checked and normalised to str values.

    Raises ValueError for anything but a mapping of allowlisted keys to values
    that match that key's pattern. Absent or empty means no overrides.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Profile '{profile_name}': environment must be a mapping, "
                         f"got {type(raw).__name__}")
    env: Dict[str, str] = {}
    for key, value in raw.items():
        pattern = PROFILE_ENV_ALLOWLIST.get(key) if isinstance(key, str) else None
        if pattern is None:
            raise ValueError(f"Profile '{profile_name}': environment key {str(key)[:60]!r} is "
                             f"not allowed (allowed: {', '.join(sorted(PROFILE_ENV_ALLOWLIST))})")
        # bool is an int subclass; `true` must not become "True".
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError(f"Profile '{profile_name}': {key} must be a string or integer, "
                             f"got {type(value).__name__}")
        text = str(value)
        if not pattern.fullmatch(text):
            raise ValueError(f"Profile '{profile_name}': {key}={text[:40]!r} does not match "
                             f"{pattern.pattern}")
        env[key] = text
    return env


def _profile_compose_env(profile_name: str, profile: Dict) -> Optional[Dict[str, str]]:
    """Process environment for this profile's `docker compose` calls, or None.

    None (subprocess inherits as-is) when the profile sets nothing, so those
    profiles run exactly as before. Otherwise the manager's own environment
    plus the validated overrides. Process env outranks --env-file in compose
    interpolation, so the profile wins over docker/.env.
    """
    overrides = validate_profile_env(profile_name, profile.get("environment"))
    if not overrides:
        return None
    logger.info(f"Profile '{profile_name}' compose environment: {overrides}")
    return {**(secrets_api.compose_env() or os.environ), **overrides}


def active_profile_compose_env() -> Optional[Dict[str, str]]:
    """The running profile's compose environment, for every compose call that
    can (re)create one of its containers outside do_switch: a single-service
    start (api/services.py), a secret rotation's force-recreate (api/secrets.py)
    and a stack image update (api/stack.py). Without it those would bring
    vllm-4gpu up with the compose defaults instead of the profile's TP/PP.

    None when no profile is active or it sets nothing. An invalid or unreadable
    profile also yields None (logged): a bad profiles.yaml must not break an
    unrelated recreate, and do_switch refuses such a profile anyway."""
    name = state["active_profile"]
    if not name:
        return None
    try:
        profile = load_profiles().get(name)
        return _profile_compose_env(name, profile) if isinstance(profile, dict) else None
    except Exception as e:
        logger.warning(f"Not applying profile environment for '{name}': {e}")
        return None


REPO_ROOT = Path(__file__).parent

# ── State ────────────────────────────────────────────────────────────────────
STATE_PATH = Path(os.environ.get("LOADOUT_STATE_PATH", "/data/loadout-manager/state.json"))

state = {
    "active_profile": None,
    "switching": False,
    # True while a platform-secret rotation (api/secrets.py) holds the switch
    # slot. Not persisted; see _claim_switch().
    "rotating": False,
    "last_switched": None,
    # Time of the last Stop the operator asked for. start-all.sh drops a loadout
    # recorded for after a reboot when it changes (#406).
    "last_stopped": None,
    "running_services": [],
    # [{service, reason}]: what the active loadout was started without, because
    # the host opted out of it (DISABLED_SERVICES, api/optional_services.py).
    # A record of that start: what is reported is skipped_now().
    "skipped_services": [],
    # The mark of a switch or Stop under way, and what a start corrected after one
    # that a restart cut off (api/switch_recovery.py).
    "switch_in_progress": None,
    "switch_interrupted": None,
    # Why the last switch or stop did not complete, or None. Not persisted:
    # it describes this process's last attempt, not the stack's state. /status
    # returns it without credentials, so it holds fixed text only (#434, _SEE_LOG).
    "last_error": None,
    # When last_error was set, None without one: tells a new failure from one
    # already seen, also with the same text. Set with it, by _set_last_error().
    "last_error_at": None,
    # Step of the switch or stop in progress (SWITCH_PHASES), None when idle.
    # Broadcast on every change so a client can tell a long pull from a hung
    # teardown. Not persisted.
    "phase": None,
}

# What `phase` can be while `switching` is true.
SWITCH_PHASES = ("pulling", "stopping", "checking_vram", "starting", "cleaning_up",
                 "rolling_back")

# Operations outside a switch that recreate or start containers (a GPU service
# started or stopped on its own, a config change, a stack update or rollback, a
# service restart), by label, while they run. A switch or stop is refused while
# any is held and they are refused while a switch runs, so neither can recreate
# containers underneath the other. They do not exclude each other (each keeps
# its own lock) and do not raise `switching`: /status and the
# ProfileServiceDown alert must not treat a single-service restart as a switch.
# Not persisted. See _claim_maintenance().
_maintenance: List[str] = []

def _is_text(value) -> bool:
    """A string an answer can carry: json.loads accepts a lone surrogate, UTF-8 does not."""
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _is_timestamp(value) -> bool:
    """A time as time.time() gives it: no NaN or Infinity, which json.loads accepts too."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value < 1e11)


# What is saved, and what a value read back has to be.
_PERSISTED_KEYS = {
    "active_profile": lambda v: v is None or _is_text(v),
    "last_switched": lambda v: v is None or _is_timestamp(v),
    "last_stopped": lambda v: v is None or _is_timestamp(v),
    "running_services": lambda v: isinstance(v, list) and all(map(_is_text, v)),
    "skipped_services": lambda v: isinstance(v, list) and all(
        isinstance(e, dict) and "service" in e and all(map(_is_text, (*e, *e.values())))
        for e in v),
    "switch_in_progress": lambda v: v is None
    or switch_recovery.usable_mark(v, _is_text, _is_timestamp),
    "switch_interrupted": lambda v: v is None
    or switch_recovery.usable_interrupted(v, _is_text, _is_timestamp),
}


# The state file is there and has not been read, or not all of it: save_state keeps a copy of it
# before replacing it, and scheduler_loop tries to read it again. Once a save has
# been tried, working or not, memory is the newer record and it is not read again.
_state_unread = False
_state_save_tried = False
# Why the last save failed, for /status (fixed text only), None after one that
# worked. scheduler_loop saves again while it is set.
_state_not_saved: Optional[str] = None


def save_state() -> None:
    """Persist state to disk. Never fatal — a failed write must not break a switch."""
    global _state_unread, _state_save_tried, _state_not_saved
    _state_save_tried = True
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        if _state_unread:
            try:
                kept = state_files.set_aside(STATE_PATH)
                logger.warning(f"The state file that was not read is kept as {kept.name}" if kept
                               else "Replacing the state file that was not read: every name "
                                    "for a copy of it is taken")
            except FileNotFoundError:
                pass        # removed since
            _state_unread = False
        payload = {k: state[k] for k in _PERSISTED_KEYS}
        # Write via a temp file in the same directory so a crash mid-write
        # cannot leave a truncated state.json behind.
        state_files.replace_durably(STATE_PATH, json.dumps(payload),
                                    STATE_PATH.with_suffix(".json.tmp"))
        _state_not_saved = None
    except Exception as e:
        _state_not_saved = ("The disk is full; free some space on the host"
                            if api_errors.disk_full(e) else
                            "The state file could not be written; see the loadout-manager log "
                            "on the host")
        warn_occasionally(logger, "Could not persist state to %s: %s", STATE_PATH, e)


def load_state() -> None:
    """Restore state from disk at startup. Absent or corrupt file is not an error.
    A value of the wrong type is left out; the file then counts as not read."""
    global _state_unread
    try:
        with open(STATE_PATH, "rb") as f:
            raw = f.read()
        if not raw.strip():
            logger.warning("The state file %s is empty: nothing is restored from it", STATE_PATH)
        saved = json.loads(raw) if raw.strip() else {}
        if not isinstance(saved, dict):
            raise ValueError("state file is not an object")
        wrong = [k for k, usable in _PERSISTED_KEYS.items() if k in saved and not usable(saved[k])]
        for k in _PERSISTED_KEYS:
            if k in saved and k not in wrong:
                state[k] = saved[k]
        # "switching" is deliberately not restored. A switch that was in flight
        # when the process died is not in flight now, and persisting True would
        # wedge every subsequent activate/stop behind the 409 guard.
        state["switching"] = False
        state["rotating"] = False
        state["phase"] = None
        _state_unread = bool(wrong)
        if wrong:
            warn_occasionally(logger, "The state file %s has unusable values, left out: %s",
                              STATE_PATH, ", ".join(wrong))
        else:
            logger.info(f"Restored state: active_profile={state['active_profile']}")
    except FileNotFoundError:
        _state_unread = False
        logger.info(f"No persisted state at {STATE_PATH}; starting cold")
    except Exception as e:
        _state_unread = True
        warn_occasionally(logger, "Ignoring unreadable state file %s (%s)",
                          STATE_PATH, type(e).__name__)


# When this process started, and how long after that a state file that could not be
# read still counts as "not known yet" (what_runs_known). It is read again on every
# scheduler pass; one that is still unreadable after this is not going to be.
_STARTED = time.monotonic()
STATE_UNREAD_WAIT_S = 120.0


def what_runs_known() -> bool:
    """False while what runs may still change without anyone acting: a switch that a
    restart cut off (switch_recovery settles it), or a state file not read yet that
    is still read again (no save tried since; STATE_UNREAD_WAIT_S after start at
    most). The LLM endpoint then asks clients to retry instead of "no loadout"."""
    if state.get("switch_in_progress"):
        return False
    return not (_state_unread and not _state_save_tried
                and time.monotonic() - _STARTED < STATE_UNREAD_WAIT_S)


def _retry_state_read() -> None:
    """Read a state file again that could not be read, while no save has been
    tried since and no switch is under way."""
    if _state_unread and not (_state_save_tried or state["switching"] or state["rotating"]):
        load_state()


load_state()


def _disabled_services():
    """DISABLED_SERVICES from docker/.env, read now; None when it cannot be."""
    return optional_services.disabled_services_or_none(secrets_api.ENV_FILE)


def left_out_now(services: List[str]) -> set:
    """Which of the active loadout's `services` this host does not expect to run:
    those in DISABLED_SERVICES now. When docker/.env cannot be read, those the
    last start left out."""
    disabled = _disabled_services()
    if disabled is None:
        return {e["service"] for e in state["skipped_services"]} & set(services)
    return set(disabled) & set(services)


def _running_containers() -> Optional[set]:
    """Names of the containers `docker ps` lists (restarting ones included), or
    None when docker cannot say. Blocking."""
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=runtime.READ_TIMEOUT_S)
    except Exception as e:
        logger.warning(f"docker ps failed: {e}")
        return None
    return set(out.stdout.split()) if out.returncode == 0 else None


# After docker failed to answer for skipped_now(), it is not asked again for this
# long: each try can take the whole timeout, on every /status and broadcast.
SKIPPED_PS_RETRY_S = 30
_skipped_ps_failed_at: Optional[float] = None


def _running_for_skipped() -> Optional[set]:
    """What skipped_now() needs: docker is asked only if something was left out,
    as this is on the path of every /status. A crash-looping (restarting)
    service is not running here: it has not been started. Asked through the SDK:
    a `docker ps` process on every /status cost far more. Blocking."""
    global _skipped_ps_failed_at
    if not state["skipped_services"]:
        return None
    if (_skipped_ps_failed_at is not None
            and time.monotonic() - _skipped_ps_failed_at < SKIPPED_PS_RETRY_S):
        return None
    try:
        running = runtime.running_names(timeout=5)
    except runtime.DockerUnavailable as e:
        logger.warning(f"Could not ask Docker what is running: {e}")
        running = None
    _skipped_ps_failed_at = time.monotonic() if running is None else None
    return running


def skipped_now(running: Optional[set], record: Optional[List[Dict]] = None) -> List[Dict]:
    """What to report as left out of the active loadout. The record is from when
    it was started; since then the service may have been started (dropped here;
    back if it stops) or DISABLED_SERVICES changed (the reason follows the list
    as it is now; kept as recorded while docker/.env cannot be read). `running`:
    the running containers, None when unknown. `record`: the caller's copy of
    state["skipped_services"]."""
    if record is None:
        record = state["skipped_services"]
    skipped = [e for e in record if e["service"] not in (running or ())]
    if not skipped:
        return []
    disabled = _disabled_services()
    if disabled is None:
        return skipped
    return [{"service": e["service"],
             "reason": optional_services.opt_out_reason(e["service"], disabled)
             or optional_services.no_longer_opted_out_reason(e["service"])}
            for e in skipped]


def reconcile_state(running: Optional[set] = None) -> None:
    """Adopt a profile whose services are already running.

    A stack started by hand with docker compose (or one that kept running
    while loadout-manager was replaced) otherwise shows as "no active
    profile" while its GPUs are fully in use, and both gates misread it: the
    incompatibility gate cannot see it, and the VRAM gate counts its memory as
    unmanaged, so every GPU profile is refused as "Insufficient VRAM".

    A profile is a candidate when all of its services are running, except
    config.OPTIONAL_LOADOUT_SERVICES (whisper may be down) and those the host
    opted out of (DISABLED_SERVICES), which a switch does not start. An opted-out
    service that is running anyway counts like any other. While docker/.env
    cannot be read, nothing is taken as opted out. Other
    managed services may run next to it (comfyui, rembg and label-studio run
    beside vllm-4gpu on Adapress), so an exact match is too strict. The
    candidate is adopted when its services include every other candidate's
    (inference-4gpu over inference-4gpu-large, which is vllm-4gpu alone); two
    candidates that don't nest are ambiguous and nothing is adopted. A
    recorded profile is never overridden. Read-only towards docker: nothing
    is started or stopped. `running`: the running containers, asked for when
    not given.
    """
    _retry_state_read()     # a record that could not be read comes first
    if state["active_profile"] or state["switching"] or state["switch_in_progress"]:
        return          # api/switch_recovery.py decides about a mark first
    if running is None:
        running = _running_containers()
    if running is None:
        return
    try:
        profiles = load_profiles()
    except profiles_file.ProfilesUnreadable:
        return          # logged by the loader; startup goes on
    managed = {s for p in profiles.values() for s in p.get("services") or []}
    live = running & managed
    if not live:
        return
    optional = config.OPTIONAL_LOADOUT_SERVICES
    # Unreadable is "nothing opted out" here, unlike for a switch: nothing gets
    # started, and guessing would adopt a loadout that is only partly up.
    disabled = _disabled_services() or frozenset()
    off = (disabled & managed) - live
    candidates = {}
    for n, p in profiles.items():
        declared = set(p.get("services") or [])
        wanted = declared - off
        required = wanted - optional
        # `required or wanted == declared`: a loadout the opt-out leaves with
        # nothing that must run would otherwise match anything that is up.
        if wanted and required <= live and (required or wanted == declared):
            candidates[n] = wanted
    widest = [n for n, s in candidates.items()
              if all(o <= s for o in candidates.values())]
    if len(widest) > 1:
        # A custom loadout with the same services as a built-in is a copy of
        # it; the running stack is indistinguishable, so prefer the built-in
        # rather than adopt nothing (which blinds the incompatibility gate).
        builtin = [n for n in widest if not profiles[n].get("custom")]
        if builtin:
            widest = builtin
    if len(widest) > 1:
        # Equal only because of the opt-out: prefer the one that needs none.
        whole = [n for n in widest if not off & set(profiles[n]["services"])]
        if len(whole) == 1:
            widest = whole
    if len(widest) != 1:
        logger.info(f"reconcile: running {sorted(live)} match "
                    f"{sorted(candidates) or 'no profile'}; not adopting")
        return
    name = widest[0]
    if custom_loadouts.unusable():
        # An entry that was left out may be the loadout that runs: adopt only if
        # that leaves no running GPU service over.
        try:
            catalog = custom_loadouts.compose_catalog(secrets_api.COMPOSE_DIR,
                                                      switch_steps.MANAGED_COMPOSE_FILES)
        except Exception as e:
            logger.warning(f"reconcile: not adopting {name}, cannot read the compose files "
                           f"({type(e).__name__})")
            return
        over = sorted(s for s, e in catalog.items()
                      if e["gpus"] and e["container_name"] in running
                      and s not in profiles[name]["services"])
        if over:
            logger.warning(f"reconcile: not adopting {name}: {over} run(s) too, and the "
                           f"loadout may be an unusable entry of profiles.yaml")
            return
    state["active_profile"] = name
    services = profiles[name]["services"]
    state["running_services"] = [s for s in services if s in live]
    state["skipped_services"] = optional_services.left_out(
        [s for s in services if s not in live], disabled)
    save_state()
    logger.info(f"reconcile: adopted already-running profile {name}")

def load_builtin_profiles() -> Dict:
    """The built-in loadouts in profiles.yaml (read-only, shipped with the repo),
    without the unusable entries (api/profiles_file.py). Raises
    ProfilesUnreadable (503) when the file as a whole cannot be used."""
    profiles = profiles_file.read(CONFIG_PATH)
    # Normalise each profile's `environment:` (unquoted 4 -> "4").
    #
    # One bad profile must not take every other profile (and the startup
    # reconcile) down with it. It is logged, left as written, and refused when
    # someone tries to activate it (validate_activation, and do_switch again).
    for name, profile in profiles.items():
        if "environment" in profile:
            try:
                profile["environment"] = validate_profile_env(name, profile["environment"])
            except ValueError as e:
                logger.error(f"Invalid profile environment, '{name}' cannot be activated: {e}")
    return profiles


_profiles_cache = FileCache()


def _profile_sources() -> List[Path]:
    """Every file load_profiles() reads: profiles.yaml, the custom loadouts
    file and the managed compose files (read when custom loadouts exist)."""
    return ([CONFIG_PATH, Path(custom_loadouts.CUSTOM_PATH)]
            + [Path(secrets_api.COMPOSE_DIR) / f
               for f in switch_steps.MANAGED_COMPOSE_FILES])


def _load_profiles_uncached() -> Dict:
    return custom_loadouts.merge(load_builtin_profiles(), secrets_api.COMPOSE_DIR,
                                 switch_steps.MANAGED_COMPOSE_FILES)


def load_profiles() -> Dict:
    """Built-in loadouts plus the custom ones (api/custom_loadouts.py). A bad
    custom file never hides the built-ins. Unusable entries of either are left
    out; an unreadable profiles.yaml raises ProfilesUnreadable.

    Re-parsed only when one of its files changes (api/filecache.py): /status,
    /loadouts and the gates call this on every request (#274). Returns a copy
    the caller may modify."""
    return copy.deepcopy(_profiles_cache.get(_profile_sources(), _load_profiles_uncached))

# ── GPU telemetry ────────────────────────────────────────────────────────────
# The NVML reader itself lives in api/gpu.py (shared with api/metrics.py); this
# section adds topology and profile-claim annotations on top of it.

# Workload kind per service name; drives the colour of the per-GPU service tag.
# Services not listed here render with the neutral tag colour.
SERVICE_TYPES = {
    "vllm-pair-a": "inference",
    "vllm-pair-b": "inference",
    "vllm-4gpu": "inference",
    "vllm-embed": "inference",
    "vllm-huihui": "inference",
    "vllm-huihui-coder": "inference",
    "vllm-huihui-fp8": "inference",
    "vllm-huihui-coder-fp8": "inference",
    "axolotl": "training",
    "kohya": "training",
    "unsloth": "training",
    "comfyui": "image",
    "invokeai": "image",
    "rembg": "image",
}

# NVLink bridges are derived from the `inference-pair-<letter>` profiles: each
# one's two exclusive GPUs are the GPUs joined by that bridge. This matches the
# physical topology (`nvidia-smi topo -m` shows NV4 only between 0-3 and 1-2).
_PAIR_PROFILE_RE = re.compile(r"^inference-pair-([a-z])$")


def _nvlink_bridge_labels(profiles: Dict) -> Dict[int, str]:
    """Map GPU index -> "Bridge X" from the inference-pair-X profiles."""
    labels: Dict[int, str] = {}
    for name, p in profiles.items():
        m = _PAIR_PROFILE_RE.match(name)
        if not m:
            continue
        try:
            pair = sorted({int(g) for g in (p.get("exclusive_gpus") or [])})
        except (TypeError, ValueError):
            continue
        if len(pair) != 2:
            continue
        for idx in pair:
            labels[idx] = f"Bridge {m.group(1).upper()}"
    return labels


def _nvlink_pairs(profiles: Dict) -> List[List[int]]:
    """The NVLink-bridged GPU pairs, ordered by bridge letter ([[0, 3], [1, 2]])."""
    pairs: Dict[str, List[int]] = {}
    for idx, label in _nvlink_bridge_labels(profiles).items():
        pairs.setdefault(label, []).append(idx)
    return [sorted(pairs[label]) for label in sorted(pairs)]


# Card accent per workload kind on the Loadout page; inference is the default.
_ACCENT_BY_TYPE = {"training": "amber", "image": "purple"}


def _profile_accent(p: Dict) -> str:
    """`accent` from profiles.yaml if set, else from the profile's services:
    any training service -> amber, else any image service -> purple, else cyan."""
    if p.get("accent"):
        return p["accent"]
    types = {SERVICE_TYPES.get(s) for s in p.get("services") or []}
    for kind in ("training", "image"):
        if kind in types:
            return _ACCENT_BY_TYPE[kind]
    return "cyan"


def _profile_nvlink_pairs(p: Dict, pairs: List[List[int]]) -> List[List[int]]:
    """`nvlink_pairs` from profiles.yaml if set, else the bridged pairs whose
    GPUs are both claimed by the profile."""
    if "nvlink_pairs" in p:
        return p["nvlink_pairs"] or []
    try:
        gpus = {int(g) for g in p.get("exclusive_gpus") or []}
    except (TypeError, ValueError):
        return []
    return [pair for pair in pairs if set(pair) <= gpus]


def _annotate_gpus(gpus: List[Dict]) -> None:
    """Add topology and profile-claim fields to each GPU dict, in place.

    nvlink_bridge        "Bridge A" / "Bridge B" / None
    claimed_by_profile   active profile name if it assigns or reserves this GPU
    active_service       service(s) the active profile runs on this GPU
    service_type         inference / training / image / None

    Claims reflect the manager's own profile state, not an observed process
    list: VRAM held by something the manager did not start shows no claim.
    While a switch is in flight the previous profile is being torn down, so no
    claim is asserted. Never raises; /status must not 500 on a bad profiles.yaml.
    """
    for g in gpus:
        g.update(nvlink_bridge=None, claimed_by_profile=None,
                 active_service=None, service_type=None)
    if not gpus:
        return
    try:
        profiles = load_profiles()
    except Exception as e:
        warn_occasionally(logger, "Could not load profiles for GPU annotation: %s", e)
        return

    bridges = _nvlink_bridge_labels(profiles)
    active = state["active_profile"]
    profile = None if state["switching"] else profiles.get(active)

    claimed = set()
    services_by_gpu: Dict[int, List[str]] = {}
    not_started = {e["service"] for e in state["skipped_services"]}
    if profile:
        try:
            for idx in profile.get("exclusive_gpus") or []:
                claimed.add(int(idx))
            for svc, idxs in (profile.get("gpu_assignment") or {}).items():
                for idx in idxs or []:
                    claimed.add(int(idx))
                    if svc not in not_started:
                        services_by_gpu.setdefault(int(idx), []).append(svc)
        except (TypeError, ValueError) as e:
            logger.warning(f"Malformed GPU assignment in profile {active}: {e}")
            claimed, services_by_gpu = set(), {}

    for g in gpus:
        idx = g["index"]
        g["nvlink_bridge"] = bridges.get(idx)
        if idx not in claimed:
            continue
        g["claimed_by_profile"] = active
        svcs = services_by_gpu.get(idx, [])
        if svcs:
            g["active_service"] = " + ".join(svcs)
            types = {SERVICE_TYPES.get(s) for s in svcs}
            g["service_type"] = types.pop() if len(types) == 1 else None


def get_gpu_telemetry(cached: bool = False, limit: Optional[float] = None) -> Dict:
    """read_gpu_telemetry() plus topology/claim annotations on each GPU.

    ``cached=True`` reuses a read up to LOADOUT_GPU_TELEMETRY_TTL seconds old
    (api/gpu.py, #274): for the polled, display-only endpoints, which wait
    up to `limit` seconds for the driver. The activation gates use the default, a
    fresh read."""
    telemetry = cached_gpu_telemetry(limit) if cached else read_gpu_telemetry()
    _annotate_gpus(telemetry["gpus"] + telemetry["unreadable"])
    return telemetry


def _telemetry_summary(telemetry: Dict) -> Dict:
    return {"available": telemetry["available"], "error": telemetry["error"],
            "unreadable": [{k: u[k] for k in ("index", "error", "nvlink_bridge")}
                           for u in telemetry["unreadable"]]}


def get_gpu_info() -> List[Dict]:
    """GPU list only, for callers that do not need the availability signal.

    An empty list means telemetry is unavailable (or zero devices); use
    get_gpu_telemetry() when the reason matters."""
    return get_gpu_telemetry()["gpus"]

def _claim_switch() -> bool:
    """Atomically take the single switch slot. Callers must not await between
    checking and claiming, so the flag is raised the moment a request is
    accepted rather than when its background task happens to start; a second
    request arriving meanwhile then sees it and is refused.

    A secret rotation recreates containers too, so it is mutually exclusive
    with a switch: it takes the same slot via _claim_rotation() and this
    refuses while it is held. So do the other container-recreating operations
    (_claim_maintenance)."""
    if state["switching"] or state["rotating"] or _maintenance:
        return False
    state["switching"] = True
    return True


def _claim_maintenance(label: str) -> bool:
    """Atomically register `label` (e.g. "a config update") as recreating
    containers outside a switch. Refused while a switch or stop runs; never
    refused by another maintenance operation. Release with
    _release_maintenance(label)."""
    if state["switching"]:
        return False
    _maintenance.append(label)
    return True


def _release_maintenance(label: str) -> None:
    try:
        _maintenance.remove(label)
    except ValueError:
        pass


def _claim_rotation() -> bool:
    """Atomically take the slot for a secret rotation (no await between the
    check and the claim). Refused while a switch/stop, another rotation or a
    maintenance operation (_claim_maintenance) runs."""
    if state["switching"] or state["rotating"] or _maintenance:
        return False
    state["rotating"] = True
    return True


def _release_rotation() -> None:
    state["rotating"] = False


def _busy_detail() -> str:
    if switch_recovery.checking() and not (state["switching"] or state["rotating"] or _maintenance):
        return switch_recovery.REFUSAL
    if state["rotating"]:
        return "A secret rotation is in progress"
    if _maintenance and not state["switching"]:
        return f"{_maintenance[0][:1].upper()}{_maintenance[0][1:]} is in progress"
    return "Profile switch already in progress"


# ── Activation gates ─────────────────────────────────────────────────────────
# Every path that starts a profile (POST /activate, the scheduler, and do_switch
# itself after teardown) goes through these checks. They fail closed: anything
# they cannot verify is refused. The incompatibility and VRAM checks themselves
# are in api/activation_gates.py; what is here reads the manager's own state,
# docker/.env and GPU telemetry and hands it to them.

def validate_activation(profile_name: str, profiles: Dict,
                        telemetry: Optional[Dict] = None) -> Optional[str]:
    """Pre-switch gate shared by POST /activate and the scheduler. Returns the
    refusal reason, or None if the activation may proceed. Never awaits, so a
    caller can check and then _claim_switch() atomically.

    NVML is a blocking call. Async callers read it first with
    ``await _read_gpu_telemetry()`` and pass it in, so the read happens off the
    event loop while the gate itself (which looks at ``state``) still runs with
    no await between it and the claim. Without ``telemetry`` it is read here,
    synchronously, which is only appropriate from a worker thread or a test."""
    pending = switch_steps._env_pending_refusal(profiles[profile_name])
    if pending:
        return str(pending)
    try:
        validate_profile_env(profile_name, profiles[profile_name].get("environment"))
    except ValueError as e:
        return f"Profile '{profile_name}' has an invalid environment and cannot be activated: {e}"
    reason = activation_gates._check_incompatibility(profile_name, profiles, state)
    if reason:
        return reason
    services = profiles[profile_name].get("services") or []
    disabled = _disabled_services()
    reason = optional_services.unverifiable_reason(profile_name, services, disabled)
    if reason:
        return reason
    profile = optional_services.without(profiles[profile_name],
                                        optional_services.left_out(services, disabled))
    if telemetry is None:
        telemetry = _gate_telemetry(profile)
    return activation_gates._check_vram(profile_name, profile, telemetry,
                                        outgoing_running=bool(state["running_services"]))


def _gate_telemetry(profile: Optional[Dict] = None) -> Dict:
    """get_gpu_telemetry() for the activation gates. Blocking. `profile` is the
    one about to be activated (unused: every GPU service is a loadout member
    now, so teardown frees everything the gate counts)."""
    return get_gpu_telemetry()


async def _read_gpu_telemetry(profile: Optional[Dict] = None) -> Dict:
    """_gate_telemetry() in a worker thread. NVML init + per-device queries and
    the docker lookup take tens of ms and stall the event loop (/ws, /health) if
    run on it. `profile` is the one about to be activated."""
    return await asyncio.to_thread(_gate_telemetry, profile)


# ── Switch and stop ──────────────────────────────────────────────────────────
# The compose calls and their timeouts, the teardown and the docker/.env refusal
# are in api/switch_steps.py; what reads or changes `state` is here.

# last_error goes out on /status, which needs no credentials (#434): it says
# which step failed and how (switch_steps._error_kind, an exit code), never an
# exception's or compose's own text, which can name host paths, containers and
# commands. That goes to the log, which every last_error points to.
_SEE_LOG = "see the loadout-manager log"

_ROLLBACK_PENDING = "as a write of docker/.env did not finish"


def _set_last_error(error: Optional[str]) -> None:
    """Set or clear last_error. One update, so that a /status that copies the
    state meanwhile (in its thread) has both or neither."""
    state.update(last_error=error, last_error_at=time.time() if error else None)


def _supersede_pending_error() -> None:
    """Called before last_error is reported. It outlives the switch that set it,
    so what it says about an unfinished write is reworded once that is over; what
    happened to the loadouts stays."""
    said = state["last_error"]
    if not said:
        return
    now = said.replace(_ROLLBACK_PENDING, "as a write of docker/.env was unfinished (resolved since)")
    for text in switch_steps._pending_said:
        now = now.replace(text, "a write of docker/.env was unfinished (resolved since)")
    if (now == said or switch_steps._env_write_unchecked()
            or switch_steps._env_write_pending_state() is not None):
        return
    # /status runs this in a worker thread: a switch or stop may have set a new
    # value while docker/.env was read, and that one stays.
    if state["last_error"] is said:
        state["last_error"] = now


async def _set_phase(phase: Optional[str]) -> None:
    state["phase"] = phase
    await broadcast_state()


async def _start_profile(profile_name: str, profile: Dict, plan: List[tuple],
                         compose_env: Optional[Dict[str, str]],
                         rolling_back: bool = False) -> None:
    """Start a profile with every managed stack already down: check free VRAM,
    then `up` each compose file of `plan`. If an `up` fails, take everything
    down again so nothing holds VRAM behind a state that says nothing runs.
    Raises _StartFailed. `rolling_back` keeps the phase at "rolling_back"."""
    if not rolling_back:
        await _set_phase("checking_vram")
    # The authoritative VRAM check: the pre-check could not see what the
    # outgoing profile was about to free, and the scheduler path may have
    # waited between checking and switching.
    telemetry = await _read_gpu_telemetry(profile)
    reason = activation_gates._check_vram(profile_name, profile, telemetry, outgoing_running=False)
    if reason:
        raise switch_steps._StartFailed(reason)

    # A profile with no services (idle) has nothing to start: no `up` at all,
    # since a bare `docker compose up` would pick up whatever compose file
    # happens to be in the working directory.
    if not (profile.get("services") or []):
        return
    if not rolling_back:
        await _set_phase("starting")
    exited = None    # "exit N" when compose itself reported the failure
    try:
        for cf, svcs in plan:
            # No --remove-orphans: the profile's other files are separate
            # projects now, and teardown already emptied them.
            result = await switch_steps._run_blocking(
                switch_steps._compose(cf) + ["up", "-d"] + svcs,
                capture_output=True, text=True, timeout=switch_steps.UP_TIMEOUT_S,
                env=compose_env)
            if result.returncode != 0:
                exited = f"exit {result.returncode}"
                raise RuntimeError(f"Docker compose failed for {cf}: "
                                   f"{secrets_api.log_tail(result.stderr)}")
    except Exception as e:
        # `up` may have started some containers before failing (or the CLI was
        # killed mid-start). Take them down again.
        logger.error(f"Starting {profile_name} failed, cleaning up: {e}")
        why = f"docker compose up for {cf}: {exited or switch_steps._error_kind(e)}"
        await _set_phase("cleaning_up")
        leftover = await switch_steps.stop_all_services()
        if leftover:
            raise switch_steps._StartFailed(
                f"Starting '{profile_name}' failed ({why}) and cleanup also "
                f"failed: {'; '.join(leftover)}", running=True)
        raise switch_steps._StartFailed(f"Starting '{profile_name}' failed: {why}")


def _record_running(profile_name: str, profile: Dict, skipped: List[Dict]) -> None:
    """`profile` as it was started (optional_services.without), `skipped` what
    was left out of it."""
    state["active_profile"] = profile_name
    state["running_services"] = list(profile.get("services") or [])
    state["skipped_services"] = skipped
    state["switch_in_progress"] = None      # this save records the result
    save_state()


async def _roll_back(outgoing: Optional[str], outgoing_profile: Optional[Dict],
                     disabled) -> str:
    """After a switch failed with everything down: start the profile that was
    running before it again, so a refused or failed switch does not leave the
    box with nothing running. Returns what happened, for last_error. Never
    raises."""
    if not outgoing:
        return "Nothing was running before the switch; nothing is running now"
    if not isinstance(outgoing_profile, dict):
        return (f"'{outgoing}' was running before but is no longer defined, so it was "
                f"not restarted; nothing is running now")
    try:
        pending = switch_steps._env_pending_refusal(outgoing_profile)
    except EnvUncheckedError:       # it would be refused command by command
        return (f"'{outgoing}' was not restarted, as docker/.env cannot be read "
                f"({_SEE_LOG}); nothing is running now")
    if pending:
        return (f"'{outgoing}' was not restarted, {_ROLLBACK_PENDING}; "
                f"nothing is running now")
    await _set_phase("rolling_back")
    logger.info(f"Rolling back to profile: {outgoing}")
    # It may have been opted out of since it started. With an unreadable
    # docker/.env the optional services stay down rather than blocking the rest.
    skipped = optional_services.left_out(outgoing_profile.get("services") or [], disabled)
    outgoing_profile = optional_services.without(outgoing_profile, skipped)
    try:
        plan = switch_steps._start_plan(outgoing, outgoing_profile)
        compose_env = _profile_compose_env(outgoing, outgoing_profile)
        await asyncio.sleep(3)  # Allow GPU memory from the failed start to release
        switch_recovery.now_holds(outgoing)
        save_state()
        await _start_profile(outgoing, outgoing_profile, plan, compose_env, rolling_back=True)
    except switch_steps._StartFailed as e:
        if e.running:
            _record_running(outgoing, outgoing_profile, skipped)
            return (f"Rolling back to '{outgoing}' failed too ({e}). '{outgoing}' is "
                    f"recorded as active because some of it may be running; /stop it")
        return f"Rolling back to '{outgoing}' failed too ({e}); nothing is running now"
    except Exception as e:
        logger.error(f"Rolling back to {outgoing} failed: {e}")
        return (f"Rolling back to '{outgoing}' failed too ({switch_steps._error_kind(e)}); "
                f"nothing is running now")
    _record_running(outgoing, outgoing_profile, skipped)
    switch_outcome.watch(outgoing, outgoing_profile)
    logger.info(f"Rolled back to profile: {outgoing}")
    without = (f" (without {', '.join(e['service'] for e in skipped)}: DISABLED_SERVICES)"
               if skipped else "")
    return f"Rolled back to '{outgoing}', which is running again{without}"


async def do_switch(profile_name: str):
    """Background task: switch to new profile. The caller has already claimed
    the switch slot with _claim_switch(); this releases it when done.

    If the new profile cannot start once the old one is down (VRAM taken by
    something unmanaged, a failed `up`), the old one is started again
    (_roll_back) and last_error says both what failed and how the rollback
    went."""
    state["switching"] = True
    _set_last_error(None)  # a new switch starts clean; failures re-set it
    state["phase"] = None
    await broadcast_state()
    # The profile to go back to if the new one cannot start. A profile with
    # nothing running (idle, or nothing recorded) has nothing to restore. With a
    # mark that was never decided, it is the one that may have containers.
    left = state["switch_in_progress"]
    outgoing = (left["holds"] if left
                else state["active_profile"] if state["running_services"] else None)
    marked = False      # whether this switch has saved its own mark
    try:
        try:
            profiles = load_profiles()
            profile = profiles[profile_name]
        except Exception as e:
            # Nothing has been stopped yet, so the state still describes reality.
            logger.exception(f"Cannot load profile '{profile_name}'")
            raise switch_steps._SwitchAborted(
                f"Cannot load profile '{profile_name}' ({switch_steps._error_kind(e)})")
        outgoing_profile = profiles.get(outgoing) if outgoing else None
        logger.info(f"Switching to profile: {profile_name}")
        switch_steps._abort_if_env_pending(profile_name, profile)

        # One reading for the whole switch: the plan, the gates, the rollback
        # and what gets recorded agree.
        disabled = _disabled_services()
        services = profile.get("services") or []
        reason = optional_services.unverifiable_reason(profile_name, services, disabled)
        if reason:
            raise switch_steps._SwitchAborted(reason)
        skipped = optional_services.left_out(services, disabled)
        profile = optional_services.without(profile, skipped)
        for entry in skipped:
            logger.info(f"Not starting {entry['service']}: {entry['reason']}")
        # Here too (log and Activity feed), for a scheduled switch: nobody reads an
        # answer to that one.
        for warning in models_api.slot_warnings(profile.get("services") or []):
            logger.warning(f"Loadout '{profile_name}': {warning}")
            log_event("loadout", f"loadout '{profile_name}': {warning}")

        step = "compose files"
        try:
            plan = switch_steps._start_plan(profile_name, profile)
            # Validated again here: this is where the values reach compose,
            # and `profile` need not have come through load_profiles().
            step = "environment"
            compose_env = _profile_compose_env(profile_name, profile)
        except Exception as e:
            logger.exception(f"Cannot plan '{profile_name}'")
            raise switch_steps._SwitchAborted(
                f"Cannot plan '{profile_name}' ({step}: {switch_steps._error_kind(e)})")

        # Download images while the old profile is still serving, so `up`
        # does not have to fit a multi-GB pull inside its timeout and a failed
        # download does not leave the box with nothing running. Best effort:
        # --policy missing makes this a no-op offline when images are local,
        # and if a pull really failed, `up` reports it.
        if plan:
            await _set_phase("pulling")
        for cf, svcs in plan:
            try:
                pulled = await switch_steps._run_blocking(
                    switch_steps._compose(cf)
                    + ["pull", "--policy", "missing", "--ignore-buildable", "--quiet"] + svcs,
                    capture_output=True, text=True, timeout=switch_steps.PULL_TIMEOUT_S,
                    env=compose_env)
                if pulled.returncode != 0:
                    logger.warning(f"Pre-pull for {cf} failed (exit {pulled.returncode}): "
                                   f"{secrets_api.log_tail(pulled.stderr)}")
            except Exception as e:
                logger.warning(f"Pre-pull for {cf} failed: {e}")

        # Stop all existing services. If any stack may still be running, do
        # not start another on top of it: that is the VRAM conflict the gates
        # exist to prevent. The old profile stays recorded as active (some of
        # it may still be up, so the gates keep treating it as running) and
        # last_error says which stacks did not stop.
        # Last look before the running loadout is taken down: a host write can
        # have failed during the pull, and the new one could not be started.
        switch_steps._abort_if_env_pending(profile_name, profile)
        await _set_phase("stopping")
        switch_outcome.stop_watch()     # its containers go down now
        job_watch.taken_down()
        switch_recovery.begin(profile_name)
        marked = True
        failures = await switch_steps.stop_all_services()
        if failures:
            raise switch_steps._SwitchAborted(
                f"Teardown partly failed, not starting '{profile_name}'. "
                f"{len(switch_steps.MANAGED_COMPOSE_FILES) - len(failures)} of "
                f"{len(switch_steps.MANAGED_COMPOSE_FILES)} stacks stopped; possibly still running: "
                f"{'; '.join(failures)}. '{state['active_profile']}' is still "
                f"recorded as active until a /stop succeeds")

        # Everything managed is down from here on.
        state["active_profile"] = None
        state["running_services"] = []
        state["skipped_services"] = []
        switch_recovery.now_holds(profile_name)
        save_state()
        await asyncio.sleep(3)  # Allow GPU memory to release

        try:
            await _start_profile(profile_name, profile, plan, compose_env)
        except switch_steps._StartFailed as e:
            if e.running:
                # Some of the new profile may be running and holding VRAM.
                # Record it as active so the gates keep treating it as
                # running, rather than claiming nothing is up; no rollback on
                # top of it.
                _record_running(profile_name, profile, skipped)
                raise switch_steps._SwitchAborted(
                    f"{e}. '{profile_name}' is recorded as active "
                    f"because some of it may be running; /stop it")
            logger.error(f"Switch to {profile_name} failed: {e}")
            raise switch_steps._SwitchAborted(
                f"Switch to '{profile_name}' failed: {e}. "
                f"{await _roll_back(outgoing, outgoing_profile, disabled)}")

        _record_running(profile_name, profile, skipped)
        state["last_switched"] = time.time()
        state["switch_interrupted"] = None
        _set_last_error(None)
        save_state()
        switch_outcome.switched(profile_name, profile, skipped)
        logger.info(f"Successfully activated profile: {profile_name}")

    except switch_steps._SwitchAborted as e:
        logger.error(f"Profile switch aborted: {e}")
        # e can quote the GPU telemetry error, twice with a rollback, and that
        # text points to the log too: once, at the end, is enough.
        said = str(e).replace(f"; {_SEE_LOG}", "").replace(f" ({_SEE_LOG})", "")
        _set_last_error(f"{said}; {_SEE_LOG}")
        switch_outcome.switch_failed(profile_name, state["last_error"])
        if marked and state["switch_in_progress"]:
            state["switch_in_progress"] = None
            save_state()
    except Exception as e:
        logger.exception("Profile switch failed")
        state["active_profile"] = None
        state["running_services"] = []
        state["skipped_services"] = []
        _set_last_error(f"Switch to '{profile_name}' failed during "
                        f"{state['phase'] or 'preparation'} "
                        f"({switch_steps._error_kind(e)}); {_SEE_LOG}")
        switch_outcome.switch_failed(profile_name, state["last_error"])
        if marked:
            state["switch_in_progress"] = None
        save_state()
    finally:
        state["switching"] = False
        state["phase"] = None
        await broadcast_state()

# ── WebSocket event stream ───────────────────────────────────────────────────
# The UI polls /status every 3s (1s while switching). That is the whole reason a
# switch feels laggy: a state change is invisible for up to a full interval. This
# pushes transitions instead. Polling still works and is left in place as a
# fallback for clients that cannot hold a socket open.

_ws_clients = set()


def _state_event(running: Optional[set] = None) -> Dict:
    _supersede_pending_error()
    return {
        "type": "state",
        "active_profile": state["active_profile"],
        "switching": state["switching"],
        "phase": state["phase"],
        "last_switched": state["last_switched"],
        "running_services": state["running_services"],
        "skipped_services": skipped_now(running),
        "last_error": state["last_error"],
        "last_error_at": state["last_error_at"],
    }


async def _current_state_event() -> Dict:
    """_state_event(), with docker asked off the event loop."""
    running = (await asyncio.to_thread(_running_for_skipped)
               if state["skipped_services"] else None)
    return _state_event(running)


async def broadcast_state() -> None:
    """Push current state to every connected client, dropping any that fail."""
    if not _ws_clients:
        return
    event = await _current_state_event()
    for ws in list(_ws_clients):
        try:
            await ws.send_json(event)
        except Exception:
            # A send failure means the peer is gone; discard rather than retry.
            _ws_clients.discard(ws)


@app.websocket("/ws")
async def ws_events(websocket: WebSocket):
    """Event stream. Sends current state on connect, then on every transition."""
    # The HTTP middleware never sees WebSocket handshakes: check origin (and,
    # when enforcing, credentials) here, before accepting.
    refusal = api_access.check_websocket(websocket)
    if refusal is not None:
        logger.warning(f"Refused /ws handshake: {refusal}")
        await websocket.close(code=1008)
        return
    await websocket.accept()
    _ws_clients.add(websocket)
    watch = live.watch_socket(websocket)
    try:
        await websocket.send_json(await _current_state_event())
        while True:
            # There is no client->server protocol yet. Receiving parks the
            # coroutine and gives us a disconnect signal without a poll loop.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.debug(f"WebSocket closed: {e}")
    finally:
        watch.cancel()
        _ws_clients.discard(websocket)


# ── Routes ───────────────────────────────────────────────────────────────────

@app.get("/loadouts")
def list_loadouts():
    """List all available loadout profiles."""
    profiles = load_profiles()
    pairs = _nvlink_pairs(profiles)
    return {
        name: {
            "description": p.get("description", ""),
            "services": p.get("services", []),
            "exclusive_gpus": p.get("exclusive_gpus", []),
            "vram_required_gb": p.get("vram_required_gb"),
            "compatible_with": p.get("compatible_with", []),
            "incompatible_with": p.get("incompatible_with", []),
            "accent": _profile_accent(p),
            "nvlink_pairs": _profile_nvlink_pairs(p, pairs),
            "active": name == state["active_profile"],
            "custom": bool(p.get("custom")),
            # For PUT /loadouts/{name}; custom loadouts only.
            **({"version": p["version"]} if p.get("version") else {}),
            # Why its vLLM services would find no model (slot links); [] if none.
            "model_warnings": models_api.slot_warnings(p.get("services") or []),
        }
        for name, p in profiles.items()
    }

@app.get("/status")
def get_status():
    """Get current system and profile status.

    `gpus` is always a list. `gpu_telemetry.available` is false (with `error`)
    when NVML could not be read; `gpus` is then [] because there is no data,
    not because the hardware is idle. `gpu_telemetry.unreadable` lists the GPUs
    ({index, error, nvlink_bridge}) that could not be read while others were. Each GPU's `vram_used_gb`,
    `vram_total_gb` and `vram_free_gb` are GiB (2**30 bytes) despite the
    names, as is each profile's `vram_required_gb`.

    `health` is about the start of the active loadout (api/switch_outcome.py):
    null, or {state, services} with state "waiting" (started, not healthy yet),
    "not_healthy" (a service keeps restarting or has exited) or "unknown"
    (Docker did not answer). Later "job_finished", "job_stopped" or "job_failed"
    say how its training job ended (api/job_watch.py). null says that there is nothing to report: all were
    healthy when last looked, or nothing is watched, as after a restart of
    loadout-manager. It is what the watch last saw; nothing is asked for here.
    """
    # docker and NVML first, then one copy of the state: a switch that ends
    # while they answer must not leave the reply half before and half after it.
    running = _running_for_skipped()
    telemetry = get_gpu_telemetry(cached=True)
    _supersede_pending_error()
    now = dict(state)
    return {
        "active_profile": now["active_profile"],
        "switching": now["switching"],
        # Step of the switch or stop in progress (SWITCH_PHASES), or null.
        "phase": now["phase"],
        "last_switched": now["last_switched"],
        "last_stopped": now["last_stopped"],
        "running_services": now["running_services"],
        # [{service, reason}] the active loadout was started without and that
        # are still not running.
        "skipped_services": skipped_now(running, now["skipped_services"]),
        "last_error": now["last_error"],
        "last_error_at": now["last_error_at"],
        # A switch or Stop that a restart cut off, until the next successful switch
        # or a Stop, else null (api/switch_recovery.py).
        "switch_interrupted": now["switch_interrupted"],
        "health": switch_outcome.status_health(now["active_profile"]),
        # busy, restart_stops: what else a restart of the manager would cut off.
        **restart_busy.fields(now["rotating"], _maintenance),
        "gpus": telemetry["gpus"],
        "gpu_telemetry": _telemetry_summary(telemetry),
        # An unfinished docker/.env write ({message, copies, command}), else null:
        # nothing is applied or started until it is resolved on the host.
        "env_write_pending": switch_steps._env_write_pending_state(),
        # Why the state file could not be saved, else null: a restart then brings
        # back what was saved before.
        "state_not_saved": _state_not_saved,
        # Why the saved state is not (all) shown here, else null: the active
        # loadout may then be unknown. Ends with the next save.
        "state_not_read": ("The state file could not be read; see the loadout-manager log on "
                           "the host" if _state_unread else None),
        # KOVATI_OS_MODE as the API applies it (environment, else docker/.env);
        # the UI switches between workstation and appliance views on it.
        "system_mode": api_access.system_mode(),
    }

async def _claim_activation(profile_name: str) -> List[Dict]:
    """Run the activation gates for profile_name and take the switch slot.
    Raises HTTPException (404 unknown, 409 refused, 503 when docker/.env cannot
    be read and the loadout has an optional service). The caller must then run
    do_switch(profile_name), which releases the slot. Returns what that switch
    will leave out (DISABLED_SERVICES), as [{service, reason}]."""
    profiles = load_profiles()
    
    if profile_name not in profiles:
        why = custom_loadouts.unusable().get(profile_name)
        if why:
            raise HTTPException(409, f"Loadout '{profile_name}' cannot be activated: {why}")
        raise HTTPException(404, f"Profile '{profile_name}' not found")
    if state["switching"] or state["rotating"] or _maintenance or switch_recovery.checking():
        raise api_errors.busy(_busy_detail())

    pending = switch_steps._env_pending_refusal(profiles[profile_name])
    if pending:
        raise api_errors.env_write_pending(pending)

    services = profiles[profile_name].get("services") or []
    disabled = _disabled_services()
    unverifiable = optional_services.unverifiable_reason(profile_name, services, disabled)
    if unverifiable:
        raise HTTPException(503, f"{unverifiable}; see the loadout-manager log")
    
    # Incompatibility and VRAM gates (shared with the scheduler). idle
    # (requirement 0) needs no telemetry, so it stays reachable with NVML down.
    # The NVML read is the only await; the gate runs on its result and claims
    # the slot with no await in between. What took the slot during that read is
    # the reason to give, not a gate that sees the loadout it is stopping.
    telemetry = await _read_gpu_telemetry(profiles[profile_name])
    if state["switching"] or state["rotating"] or _maintenance or switch_recovery.checking():
        raise api_errors.busy(_busy_detail())
    reason = validate_activation(profile_name, profiles, telemetry)
    if reason:
        raise HTTPException(409, reason)

    if not _claim_switch():
        raise api_errors.busy(_busy_detail())
    return optional_services.left_out(services, disabled)


def _model_warnings(profile_name: str) -> List[str]:
    """models_api.slot_warnings() for a loadout; [] when it cannot be told. Never
    raises: the switch slot is already claimed when this is asked."""
    try:
        return models_api.slot_warnings(load_profiles()[profile_name].get("services") or [])
    except Exception:
        logger.exception(f"Cannot check the model slots of '{profile_name}'")
        return []


def _switch_accepted(profile_name: str, skipped: List[Dict]) -> Dict:
    message = f"Switching to '{profile_name}'"
    if skipped:
        message += (f"; not starting {', '.join(e['service'] for e in skipped)} "
                    f"(DISABLED_SERVICES)")
    warnings = _model_warnings(profile_name)
    if warnings:
        message += f". Warning: {'; '.join(warnings)}"
    return {"message": message, "status": "switching", "skipped_services": skipped,
            "model_warnings": warnings}


@app.post("/activate/{profile_name}")
async def activate_profile(profile_name: str, background_tasks: BackgroundTasks):
    """Activate a profile (background task). Services in DISABLED_SERVICES are
    not started; `skipped_services` names them. `model_warnings` says which vLLM
    services have no model to load; the switch goes on."""
    secrets_api.refuse_if_env_unreadable()      # before anything is claimed or stopped
    skipped = await _claim_activation(profile_name)
    background_tasks.add_task(do_switch, profile_name)
    return _switch_accepted(profile_name, skipped)


def _claim_stop(keep_resume: bool = False) -> None:
    """Take the switch slot for a stop, or raise HTTPException(409). Hold it
    while stopping so an activation cannot start its `up` underneath our
    `down`. The caller must then run do_stop(), which releases it.
    Records the time of the Stop unless `keep_resume`."""
    if not _claim_switch():
        raise api_errors.busy(_busy_detail().replace("already ", ""))
    if not keep_resume:
        state["last_stopped"] = time.time()
        state["switch_interrupted"] = None
        save_state()
    _set_last_error(None)
    state["phase"] = "stopping"


async def do_stop() -> None:
    """Background task: stop every managed stack. The caller has claimed the
    slot with _claim_stop(); this releases it. A failure is reported through
    last_error (and /status, /ws), as a failed switch is."""
    await broadcast_state()
    was_active = state["active_profile"]
    try:
        switch_outcome.stop_watch()
        job_watch.taken_down()
        switch_recovery.begin(None)
        was_active = state["active_profile"]
        failures = await switch_steps.stop_all_services()
        if failures:
            # Something may still be running: do not claim otherwise.
            _set_last_error(f"Stop failed: {'; '.join(failures)}; {_SEE_LOG}")
        else:
            state["active_profile"] = None
            state["running_services"] = []
            state["skipped_services"] = []
            _set_last_error(None)
        state["switch_in_progress"] = None
        save_state()
        switch_outcome.stopped(was_active, state["last_error"])
    except Exception as e:
        logger.exception("Stop failed")
        _set_last_error(f"Stop failed: {switch_steps._error_kind(e)}; {_SEE_LOG}")
        state["switch_in_progress"] = None
        save_state()
        switch_outcome.stopped(was_active, state["last_error"])
    finally:
        state["switching"] = False
        state["phase"] = None
        await broadcast_state()


@app.post("/stop")
async def stop_all(background_tasks: BackgroundTasks, keep_resume: bool = False):
    """Stop all managed services (background task, as /activate is: tearing
    down three stacks can take minutes). Progress and the outcome are in
    /status and /ws: `switching` with phase "stopping", then `last_error`.
    `keep_resume`: a script stopping the GPUs around a reboot, which must not
    cancel the loadout it recorded to resume afterwards (#406). 503 with
    nothing stopped while docker/.env cannot be read (compose needs it)."""
    secrets_api.refuse_if_env_unreadable()
    _claim_stop(keep_resume)
    background_tasks.add_task(do_stop)
    return {"message": "Stopping all services", "status": "stopping"}

# ── Custom loadouts (GUI editor and assistant) ───────────────────────────────
# Built-ins stay in profiles.yaml (read-only); see api/custom_loadouts.py.

def _loadout_catalog() -> Dict[str, Dict]:
    try:
        return custom_loadouts.compose_catalog(secrets_api.COMPOSE_DIR,
                                               switch_steps.MANAGED_COMPOSE_FILES)
    except Exception:
        # OS/YAML errors name the compose paths (#364): log them, do not return them.
        logger.exception("Cannot read the managed compose files")
        raise HTTPException(503, "Cannot read the managed compose files; see the loadout-manager log")


def _write_loadout(op: str, name: str, spec: Optional[Dict], actor: str,
                   version: Optional[str] = None) -> Dict:
    """Create/update/delete a custom loadout. Raises HTTPException."""
    # A delete and POST /schedule take turns, so that no entry is added for a
    # loadout on its way out. Taken before any lock either of them takes.
    with _schedule_loadout_lock if op == "delete" else contextlib.nullcontext():
        return _apply_loadout_change(op, name, spec, actor, version)


def _apply_loadout_change(op: str, name: str, spec: Optional[Dict], actor: str,
                          version: Optional[str]) -> Dict:
    builtins = load_builtin_profiles()
    # An unusable entry keeps its name; deleting a custom loadout of that name is allowed.
    if name in builtins or (op != "delete" and name in builtins.unusable):
        raise HTTPException(403, f"'{name}' is a built-in loadout (profiles.yaml) and is "
                                 f"read-only; create a custom loadout under a new name")
    if op != "create" and (state["switching"] or name == state["active_profile"]):
        raise HTTPException(409, f"'{name}' is active or a switch is running; stop it "
                                 f"before changing it")
    if op == "delete":
        _require_schedule()         # whether it is scheduled must be known
        if any(e.get("profile") == name for e in schedule):
            raise HTTPException(409, f"'{name}' has schedule entries; remove them first")
        refs = custom_loadouts.referenced_by(name)
        if refs:
            raise HTTPException(409, f"'{name}' is listed in incompatible_with by {refs}; "
                                     f"remove it there first (custom-profiles.yaml), or they become invalid and disappear")
    try:
        profile, warnings = custom_loadouts.write(
            op, name, spec, builtins, secrets_api.COMPOSE_DIR,
            switch_steps.MANAGED_COMPOSE_FILES, version=version)
    except custom_loadouts.LoadoutError as e:
        raise HTTPException(422, {"message": "Invalid loadout", "errors": e.errors})
    except FileExistsError:
        raise HTTPException(409, f"A loadout named '{name}' already exists")
    except KeyError:
        raise HTTPException(404, f"No custom loadout '{name}'")
    except custom_loadouts.Changed:
        raise HTTPException(409, {"message": f"'{name}' has been changed since it was opened, "
                                             f"so nothing was saved", "code": "changed"})
    except custom_loadouts.Unreadable as e:
        logger.exception(f"Custom loadout {op} '{name}' failed")
        raise HTTPException(503, str(e))
    except Exception as e:
        logger.exception(f"Custom loadout {op} '{name}' failed")
        raise HTTPException(500, api_errors.DISK_FULL_MESSAGE if api_errors.disk_full(e)
                            else "Could not save custom loadouts; see the loadout-manager log")
    log_event("loadout", f"{actor} {op}d custom loadout '{name}'")
    logger.info(f"{actor} {op}d custom loadout '{name}'")
    return {"name": name, "profile": profile, "warnings": warnings}


@app.get("/loadouts/catalog")
def loadout_catalog():
    """Services a custom loadout can use, with the GPUs each reserves."""
    catalog = _loadout_catalog()
    load_profiles()          # refreshes custom_loadouts.skipped()
    return {
        "services": {n: {"compose_file": e["compose_file"], "gpus": e["gpus"]}
                     for n, e in catalog.items() if "unusable" not in e},
        "gpu_count": custom_loadouts.GPU_COUNT,
        "card_vram_gb": custom_loadouts.CARD_VRAM_GB,
        "accents": sorted(custom_loadouts.ACCENTS),
        # Stored custom loadouts that no longer validate (e.g. a compose service
        # was renamed) and unusable entries of profiles.yaml, which are left out
        # of /loadouts, and compose services left out of `services`: why.
        "skipped": {**custom_loadouts.skipped(),
                    **{f"service {n}": e["unusable"]
                       for n, e in catalog.items() if "unusable" in e}},
        # About the custom loadouts file; nothing here is left out.
        "notes": custom_loadouts.notes(),
    }


@app.post("/loadouts", status_code=201)
def create_loadout(body: Dict):
    name = body.get("name")
    if not isinstance(name, str):
        name = None     # a list or object is unhashable; refuse it as a bad name (422)
    spec = {k: v for k, v in body.items() if k != "name"}
    return _write_loadout("create", name, spec, actor="user")


@app.put("/loadouts/{name}")
def update_loadout(name: str, body: Dict):
    """``version`` (optional): the one GET /loadouts gave. A loadout changed since
    then is not saved over (409, code "changed"); without it, the last save wins."""
    spec = {k: v for k, v in body.items() if k not in ("name", "version")}
    return _write_loadout("update", name, spec, actor="user", version=body.get("version"))


@app.delete("/loadouts/{name}")
def delete_loadout(name: str):
    return _write_loadout("delete", name, None, actor="user")


# ── Loadout assistant ────────────────────────────────────────────────────────

def _http_detail(e: HTTPException) -> str:
    d = e.detail
    if isinstance(d, dict):
        return f"{d.get('message', 'Refused')}: {'; '.join(d.get('errors', []))}"
    return str(d)


class _AssistantOps:
    """The real operations behind the assistant's tools (api/assistant.py).

    Reads and loadout edits run directly. Activating and stopping only record a
    proposal; POST /api/assistant/confirm runs it once the user has confirmed.

    `hosted`: the model is a hosted provider (Anthropic, Bedrock), so what the
    tools return leaves this machine. Loadout names, descriptions, services and
    GPU numbers are the intent; a failure message can carry docker output, so
    only its first line goes out."""

    def __init__(self, hosted: bool = False):
        self.hosted = hosted

    def list_loadouts(self) -> List[Dict]:
        return [{"name": n, **{k: v for k, v in p.items()
                               if k in ("description", "services", "exclusive_gpus",
                                        "vram_required_gb", "incompatible_with",
                                        "active", "custom")}}
                for n, p in list_loadouts().items()]

    def status(self) -> Dict:
        running = _running_for_skipped()
        telemetry = get_gpu_telemetry(cached=True)
        _supersede_pending_error()
        now = dict(state)                              # as in get_status()
        return {
            "active_loadout": now["active_profile"],
            "switching": now["switching"],
            "skipped_services": [e["service"] for e in
                                 skipped_now(running, now["skipped_services"])],
            "last_error": self._outbound(now["last_error"]),
            "gpus": [{"index": g["index"], "vram_free_gb": g.get("vram_free_gb"),
                      "vram_total_gb": g.get("vram_total_gb")} for g in telemetry["gpus"]],
            "gpu_telemetry_available": telemetry["available"],
            "gpus_without_reading": [u["index"] for u in telemetry["unreadable"]],
        }

    def _outbound(self, text: Optional[str]) -> Optional[str]:
        if not self.hosted or not text:
            return text
        return text.splitlines()[0][:160]

    def write(self, op: str, name: str, spec: Dict) -> Dict:
        if not isinstance(name, str):
            raise assistant_api.ToolRefused("name is required")
        try:
            return _write_loadout(op, name, spec, actor="assistant")
        except HTTPException as e:
            raise assistant_api.ToolRefused(_http_detail(e))

    @staticmethod
    def _awaiting(proposal: Dict) -> Dict:
        return {"status": "awaiting_user_confirmation",
                "message": "NOT done yet. The user has been asked to confirm in the UI; "
                           "tell them what will happen and to press Confirm.",
                "proposal": proposal}

    async def propose_activate(self, name: str) -> Dict:
        if not isinstance(name, str):
            raise assistant_api.ToolRefused("name is required")
        profiles = load_profiles()
        if name not in profiles:
            why = custom_loadouts.unusable().get(name)
            raise assistant_api.ToolRefused(f"'{name}' cannot be activated: {why}" if why
                                            else f"No loadout named '{name}'")
        if state["switching"] or state["rotating"] or _maintenance or switch_recovery.checking():
            raise assistant_api.ToolRefused(_busy_detail())
        # Same gates as confirming will run; refusing now saves the user a click.
        telemetry = await _read_gpu_telemetry(profiles[name])
        try:
            reason = validate_activation(name, profiles, telemetry)
        except EnvUncheckedError as e:      # for the model to pass on, not the end of the chat
            reason = str(e)
        if reason:
            raise assistant_api.ToolRefused(reason)
        running = list(state["running_services"])
        skipped = optional_services.left_out(profiles[name].get("services") or [],
                                             _disabled_services())
        summary = (f"Switch to '{name}'" +
                   (f"; this stops '{state['active_profile'] or 'the running services'}' "
                    f"({', '.join(running)})" if running else "") +
                   (f"; {', '.join(e['service'] for e in skipped)} will not be started "
                    f"(DISABLED_SERVICES)" if skipped else ""))
        return self._awaiting(assistant_api.create_proposal("activate", name, summary))

    async def propose_stop(self) -> Dict:
        running = list(state["running_services"])
        summary = ("Stop every managed service" +
                   (f" ({', '.join(running)} running)" if running else ""))
        return self._awaiting(assistant_api.create_proposal("stop", None, summary))


def _assistant_state(cfg: Dict) -> Dict:
    catalog = _loadout_catalog()
    me = assistant_api.resolve_self(cfg, catalog)
    refusal = assistant_api.switch_refusal(me, catalog)
    return {**assistant_api.public_config(cfg), "self": me,
            "can_switch": refusal is None, "switch_refusal": refusal,
            "managed_services": sorted(catalog),
            "providers": list(assistant_api.PROVIDERS),
            "configs": assistant_api.config_summaries()}


def _config_errors(fn):
    """Run fn(); map the config store's errors to HTTP statuses."""
    try:
        return fn()
    except assistant_api.UnknownConfig as e:
        raise HTTPException(404, str(e))
    except assistant_api.ConfigConflict as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/assistant/config")
def get_assistant_config():
    """The active config (the key as `api_key_set` only) and a summary of all."""
    return _assistant_state(_config_errors(assistant_api.load_config))


@app.put("/api/assistant/config")
def put_assistant_config(body: Dict):
    """Edit the active config. Plain defs: the URL target check resolves names."""
    cfg = _config_errors(lambda: assistant_api.save_config(body, sorted(_loadout_catalog())))
    # no backend URL here or below: /api/activity needs no credentials (#409)
    log_event("loadout", f"assistant config '{cfg['name']}' set to {cfg['provider']}")
    return _assistant_state(cfg)


@app.get("/api/assistant/configs")
def list_assistant_configs():
    return {"active": assistant_api.load_store()["active"],
            "configs": assistant_api.config_summaries(),
            "providers": list(assistant_api.PROVIDERS)}


@app.post("/api/assistant/configs")
def create_assistant_config(body: Dict):
    """Create a named config: {name, provider?, ...fields, activate?}."""
    body = dict(body)
    name, activate = body.pop("name", None), bool(body.pop("activate", False))
    cfg = _config_errors(lambda: assistant_api.create_config(
        name, body, sorted(_loadout_catalog()), activate=activate))
    log_event("loadout", f"assistant config '{name}' created ({cfg['provider']})")
    return _assistant_state(assistant_api.load_config())


@app.put("/api/assistant/configs/{name}")
def update_assistant_config(name: str, body: Dict):
    cfg = _config_errors(lambda: assistant_api.save_config(
        body, sorted(_loadout_catalog()), name=name))
    log_event("loadout", f"assistant config '{name}' set to {cfg['provider']}")
    return _assistant_state(assistant_api.load_config())


@app.delete("/api/assistant/configs/{name}")
def delete_assistant_config(name: str):
    _config_errors(lambda: assistant_api.delete_config(name))
    log_event("loadout", f"assistant config '{name}' deleted")
    return _assistant_state(assistant_api.load_config())


@app.post("/api/assistant/configs/{name}/activate")
def activate_assistant_config(name: str):
    """Make a saved config the one the assistant uses. Any pending proposal is
    kept: confirming re-checks self-protection against the config active then."""
    cfg = _config_errors(lambda: assistant_api.activate_config(name))
    log_event("loadout", f"assistant config '{name}' activated ({cfg['provider']})")
    return _assistant_state(cfg)


@app.get("/api/assistant/discover")
async def discover_assistant_backends():
    """Local vLLM chat servers that answer /v1/models right now."""
    return {"servers": await assistant_api.discover_local()}


async def _test_assistant(build):
    """Try the config ``build(services)`` returns: a form as saving or creating
    it would store it. Nothing is saved.

    A stored key is only ever sent to the endpoint it was saved for: the same
    rule as saving, so a changed URL, region, provider or Bedrock auth is tried
    with the key in the request, if any, and otherwise with none. Falling back
    to the stored key would hand it to whatever host was typed."""
    services = sorted(_loadout_catalog())
    try:
        cfg = await asyncio.to_thread(build, services)
    except assistant_api.UnknownConfig as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    public = assistant_api.public_config(cfg)           # URL credentials masked
    shown = {"provider": cfg["provider"], "endpoint": public["endpoint"],
             "base_url": public.get("base_url")}
    try:
        models = await assistant_api.probe(cfg)
        return {"ok": True, **shown, "models": models}
    except assistant_api.AssistantUnavailable as e:
        return {"ok": False, **shown, "error": str(e)}


@app.post("/api/assistant/test")
async def test_assistant_backend(body: Optional[Dict] = None):
    """Test the active config, or the active config with body's fields applied."""
    return await _test_assistant(
        lambda services: assistant_api.build_candidate(body or {}, services))


@app.post("/api/assistant/configs/test")
async def test_new_assistant_config(body: Optional[Dict] = None):
    """Test what POST /api/assistant/configs with this body would store, before
    the config exists. No saved key is used; `name` and `activate` are ignored."""
    fields = {k: v for k, v in (body or {}).items() if k not in ("name", "activate")}
    return await _test_assistant(
        lambda services: assistant_api.new_config(fields, services))


@app.post("/api/assistant/configs/{name}/test")
async def test_assistant_config(name: str, body: Optional[Dict] = None):
    """Test what PUT /api/assistant/configs/{name} with this body would store."""
    return await _test_assistant(
        lambda services: assistant_api.build_candidate(body or {}, services, name))


@app.post("/api/assistant/chat")
async def assistant_chat(body: Dict, request: Request):
    """One user turn: body.messages is the [{role, content}] history, last one
    from the user. The assistant may call loadout tools; see api/assistant.py.
    Activate/stop come back as `proposals` for the user to confirm. The turn stops
    when the caller disconnects."""
    cfg = await asyncio.to_thread(assistant_api.load_config)   # the store lock: not on the loop
    catalog = _loadout_catalog()
    try:
        return await unless_gone(request, assistant_api.chat(
            body.get("messages"), cfg, _AssistantOps(hosted=assistant_api.is_hosted(cfg)),
            catalog, custom_loadouts.GPU_COUNT, custom_loadouts.CARD_VRAM_GB))
    except CallerLeft:
        return Response(status_code=499)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except assistant_api.AssistantUnavailable as e:
        raise HTTPException(502, f"Assistant backend unavailable: {e}")


@app.post("/api/assistant/confirm")
async def assistant_confirm(body: Dict, background_tasks: BackgroundTasks):
    """Run a switch or stop the assistant proposed, after the user confirmed it
    in the UI. Single use; the activation/stop gates run again now."""
    prop = assistant_api.take_proposal(body.get("id"))
    if prop is None:
        raise HTTPException(404, "No such pending action; it expired, was already "
                                 "used or was dismissed. Ask the assistant again.")
    try:
        secrets_api.refuse_if_env_unreadable()      # as POST /activate and /stop: nothing claimed
        catalog = _loadout_catalog()
        refusal = assistant_api.switch_refusal(
            assistant_api.resolve_self(await asyncio.to_thread(assistant_api.load_config),
                                       catalog), catalog)
        if refusal:
            raise HTTPException(409, refusal)
        if prop["action"] == "activate":
            skipped = await _claim_activation(prop["name"])
            # From here do_switch owns the slot; nothing below can fail.
            background_tasks.add_task(do_switch, prop["name"])
            log_event("loadout", f"user confirmed assistant-proposed switch to '{prop['name']}'")
            return _switch_accepted(prop["name"], skipped)
        _claim_stop()
        # From here do_stop owns the slot; nothing below can fail.
        background_tasks.add_task(do_stop)
        log_event("loadout", "user confirmed assistant-proposed stop of all loadouts")
        return {"message": "Stopping all services", "status": "stopping"}
    except HTTPException as e:
        if e.status_code in (409, 503):      # refused before anything ran: retryable
            assistant_api.restore_proposal(prop)
        raise
    except (EnvPendingError, EnvUncheckedError):     # refusals too (api/errors.py)
        assistant_api.restore_proposal(prop)
        raise


@app.post("/api/assistant/dismiss")
def assistant_dismiss(body: Dict):
    """Forget a proposal the user declined."""
    return {"dismissed": assistant_api.take_proposal(body.get("id")) is not None}


@app.get("/health")
def health():
    """Health check with GPU info. `status` reflects the API process only;
    GPU availability is reported separately in `gpu_telemetry`. It barely waits
    for the GPUs: the container's healthcheck asks this, and a driver that hangs
    does not make this process unhealthy."""
    telemetry = get_gpu_telemetry(cached=True, limit=HEALTH_LIMIT)
    return {"status": "ok", "gpus": telemetry["gpus"],
            "gpu_telemetry": _telemetry_summary(telemetry)}

# ── Prometheus exposition ────────────────────────────────────────────────────
# Scraped by configs/prometheus/prometheus.yml (job loadout-manager). Hand-written
# text exposition format 0.0.4; prometheus_client is not a dependency.
#
# loadout_service_degraded (LoadoutServiceDegraded) is api/whisper_watch.py's verdict
# for whisper and api/service_probe.py's for the vLLM services and piper (#467).
# loadout_container_* (ContainerRestartLoop, ContainerOOMKilled) come from
# api/container_watch.py: every container on the host, whatever the loadout.
# loadout_service_expected is what the ProfileServiceDown alert joins against:
# one series per service (= container name) the active profile runs, so a
# profile-gated scrape target alerts only while its profile is active. It is
# empty while a switch is in progress, because services are being stopped and
# started on purpose.

_METRICS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _label_value(v) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**labels) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_label_value(v)}"' for k, v in labels.items()) + "}"


def expected_services() -> List[str]:
    """Services (container names) the active profile should be running, from
    profiles.yaml less what the host opted out of (left_out_now). Empty with no
    active profile or while switching."""
    active = state["active_profile"]
    if not active or state["switching"]:
        return []
    try:
        profile = load_profiles().get(active)
    except Exception as e:
        logger.warning(f"/metrics: cannot read profiles: {e}")
        return []
    if profile is None and active in custom_loadouts.unusable():
        # its entry cannot say: keep watching what was recorded as started
        return list(state["running_services"])
    services = list((profile or {}).get("services") or [])
    left = left_out_now(services)
    return [s for s in services if s not in left]


def render_metrics() -> str:
    out: List[str] = []
    _release_interrupted_runs()

    def metric(name: str, help_: str, samples, type_: str = "gauge") -> None:
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {type_}")
        for labels, value in samples:
            out.append(f"{name}{_labels(**labels)} {value}")

    metric("loadout_manager_up", "1 while the loadout-manager API is serving.", [({}, 1)])
    metric("loadout_switching", "1 while a profile switch is in progress.",
           [({}, 1 if state["switching"] else 0)])
    metric("loadout_switch_interrupted",
           "1 from a restart that cut a switch or Stop off until the next successful "
           "switch or a Stop, else 0.",
           [({}, 1 if state["switch_interrupted"] else 0)])
    active = state["active_profile"]
    metric("loadout_active_profile_info",
           "The active loadout profile (no series when none is active).",
           [({"profile": active}, 1)] if active else [])
    metric("loadout_service_expected",
           "1 for each service (container name) the active profile should be running.",
           [({"profile": active, "service": svc}, 1) for svc in expected_services()])
    metric("loadout_service_degraded",
           "1 while a service of the active profile is up but cannot do its job "
           "(whisper: model load failed, or GPU memory held with no model; vLLM: "
           "/v1/models fails or lacks the expected model; piper: no valid speech), "
           "0 while it can.",
           [({"service": svc}, value)
            for svc, value in {**service_probe.degraded(), **whisper_watch.degraded()}.items()])

    # Docker's restart counts and OOM events (api/container_watch.py).
    restarts = container_watch.restarts()
    metric("loadout_container_state_available",
           "1 if the containers' restart counts were read from Docker recently, 0 if "
           "not (no restart series then).",
           [({}, 0 if restarts is None else 1)])
    metric("loadout_container_restarts_total",
           "Docker's RestartCount: restarts by the restart policy since the container "
           "was created or last started by hand.",
           [({"name": name}, count) for name, count in (restarts or {}).items()
            if count is not None], "counter")
    metric("loadout_container_oom_events_available",
           "1 while Docker's oom events are being followed.",
           [({}, int(container_watch.following_oom_events()))])
    # 0 for every other container, so that a first event shows as an increase.
    metric("loadout_container_oom_events_total",
           "oom events Docker reported for the container since loadout-manager started.",
           [({"name": name}, count) for name, count in
            {**dict.fromkeys(restarts or {}, 0), **container_watch.oom_events()}.items()],
           "counter")

    # Scheduled switches (alert ScheduledSwitchFailed). Both series exist from the
    # start, so the first failure after a restart is an increase Prometheus sees.
    metric("loadout_scheduled_switches_total",
           "Scheduled loadout switches that ended since loadout-manager started, by "
           "result: success (the containers were started, not that the models are "
           "healthy) or failure (refused, not started, the switch failed, or a "
           "restart interrupted it; GET /schedule says why).",
           [({"result": r}, n) for r, n in dict(_scheduled_switch_results).items()], "counter")
    metric("loadout_scheduled_switch_last_failure_timestamp_seconds",
           "Unix time of the last failed scheduled switch since loadout-manager "
           "started (no series when none has failed).",
           [] if _scheduled_switch_last_failure is None
           else [({}, _scheduled_switch_last_failure)])

    metric("loadout_schedule_file_usable",
           "0 while the schedule file cannot be used, so no scheduled switch runs "
           "(alert ScheduleFileUnusable), else 1.",
           [({}, int(not _schedule_unreadable))])

    # The nightly backup (#578), from the runs' manifests (api/backup.py).
    backups = backup_api.health()
    metric("loadout_backup_data_available",
           "1 if a finished backup run could be read under BACKUP_ROOT, 0 if there is "
           "none or they cannot be read.",
           [({}, 1 if backups["data_available"] else 0)])
    metric("loadout_backup_last_run_success",
           "1 if the last finished backup run succeeded, 0 if it failed or died "
           "(no series without backup data).",
           [({}, 0 if backups["failed"] else 1)] if backups["data_available"] else [])
    for name, key, help_ in (
            ("loadout_backup_last_run_age_seconds", "last_run_age_seconds",
             "Seconds since the last finished backup run ended."),
            ("loadout_backup_last_success_age_seconds", "last_success_age_seconds",
             "Seconds since the last successful backup run ended (no series when none has).")):
        metric(name, help_, [] if backups[key] is None else [({}, backups[key])])

    telemetry = cached_gpu_telemetry()
    gpus = telemetry["gpus"]
    metric("loadout_gpu_telemetry_available", "1 if NVML could be read.",
           [({}, 1 if telemetry["available"] else 0)])
    metric("loadout_gpu_vram_used_bytes", "VRAM in use per GPU, from NVML.",
           [({"gpu": g["index"]}, g["vram_used_bytes"]) for g in gpus])
    metric("loadout_gpu_vram_total_bytes", "Total VRAM per GPU, from NVML.",
           [({"gpu": g["index"]}, g["vram_total_bytes"]) for g in gpus])
    return "\n".join(out) + "\n"


@app.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics():
    """Prometheus scrape endpoint (text exposition format)."""
    return PlainTextResponse(render_metrics(), media_type=_METRICS_CONTENT_TYPE)

# ── Scheduler ────────────────────────────────────────────────────────────────
# Time-based profile switching: run training overnight, drop back to inference
# in the morning, without anyone being at the keyboard.

SCHEDULE_PATH = Path(os.environ.get("LOADOUT_SCHEDULE_PATH",
                                    str(STATE_PATH.parent / "schedule.json")))

schedule: List[Dict] = []
# The schedule file is there and could not be read: `schedule` is then empty and
# is not what the file holds. Nothing runs from it and nothing is saved over it.
_schedule_unreadable = False
_schedule_lock = threading.Lock()
# Held by a loadout delete (_write_loadout) and by POST /schedule.
_schedule_loadout_lock = threading.Lock()
_scheduler_task = None
_last_fired: Dict[str, str] = {}
# Strong references to in-flight switch tasks: the event loop only keeps weak
# ones, so an unreferenced task can be garbage-collected mid-switch.
_switch_tasks: set = set()
# Finished scheduled runs since this process started, by result, for /metrics
# (loadout_scheduled_switches_total, alert ScheduledSwitchFailed). A run counts
# once, when it ends: "success" when its containers were started (healthy or not),
# "failure" when it was refused, could not be started, the switch failed, or a
# restart of this process interrupted it (counted after the restart). Only these two labels:
# the reason is in GET /schedule and the log, never in a label.
_scheduled_switch_results: Dict[str, int] = {"success": 0, "failure": 0}
_scheduled_switch_last_failure: Optional[float] = None
_scheduled_switch_lock = threading.Lock()
# Runs a restart interrupted (found "running" by load_schedule), not yet in the
# counter. A counter that already starts at 1 is no increase() to Prometheus, so
# they are added only once /metrics has served the value without them for
# _INTERRUPTED_COUNT_DELAY seconds: three scrapes of the loadout-manager job
# (scrape_interval 10s in configs/prometheus/prometheus.yml).
_scheduled_switch_interrupted = 0
_INTERRUPTED_COUNT_DELAY = 30.0
_metrics_first_served: Optional[float] = None


def _count_scheduled_result(status: str) -> None:
    global _scheduled_switch_last_failure
    with _scheduled_switch_lock:
        if status == "fired":
            _scheduled_switch_results["success"] += 1
        elif status == "failed":
            _scheduled_switch_results["failure"] += 1
            _scheduled_switch_last_failure = time.time()


def _count_interrupted_runs(n: int) -> None:
    """n scheduled runs were interrupted by a restart: failures, counted later
    (see _release_interrupted_runs)."""
    global _scheduled_switch_interrupted, _scheduled_switch_last_failure
    with _scheduled_switch_lock:
        _scheduled_switch_interrupted += n
        _scheduled_switch_last_failure = time.time()


def _release_interrupted_runs() -> None:
    """Called by each /metrics render: the first one only notes the time."""
    global _scheduled_switch_interrupted, _metrics_first_served
    now = time.monotonic()
    with _scheduled_switch_lock:
        if _metrics_first_served is None:
            _metrics_first_served = now
        elif (_scheduled_switch_interrupted
              and now - _metrics_first_served >= _INTERRUPTED_COUNT_DELAY):
            _scheduled_switch_results["failure"] += _scheduled_switch_interrupted
            _scheduled_switch_interrupted = 0


def _record_result(entry: Dict, status: str, reason: str = None) -> None:
    """Remember what happened the last time `entry` came due, so a refused
    run is visible in GET /schedule instead of looking like it fired.
    Policy: a refused entry is marked failed, not retried; it runs again at
    its next scheduled time.

    status: "running" while the switch it started is in progress, then
    "fired" (its containers were started; their health is in the Activity
    feed) or "failed" (refused, or the switch itself failed; last_error says
    why). See _record_switch_outcome.

    last_due, saved in the same write, is the minute that run was for: it is
    there before a switch is started, so a restart does not start it again."""
    _count_scheduled_result(status)
    entry["last_status"] = status
    entry["last_error"] = reason
    entry["last_run"] = time.time()
    if entry["id"] in _last_fired:
        entry["last_due"] = _last_fired[entry["id"]]
    try:
        save_schedule(schedule)
    except Exception as e:
        # A switch must not fail because its result cannot be saved.
        logger.warning(f"Could not persist schedule: {e}")


def _record_not_started(entry: Dict, reason: str, said: str = None) -> None:
    """A due entry with no switch: do_switch, which writes the Activity line for
    one that ran, was not reached. `said`: for the feed, where `reason` can
    hold a claim's label."""
    _record_result(entry, "failed", reason)
    switch_outcome.scheduled_not_started(entry.get("profile"), said or reason)


def _record_switch_outcome(entry: Dict, profile: str, task=None) -> None:
    """Done-callback of a scheduled switch: record what the switch did, not
    just that it was started (#289). do_switch never raises; its outcome is
    in state.

    A cancelled switch (the process is shutting down: docker restart, a deploy,
    a reboot) records nothing: a failure saved and counted here would be lost
    with the process. The entry stays "running" in the schedule file, and the
    next start records and counts it as interrupted (load_schedule)."""
    if task is not None and task.cancelled():
        logger.warning(f"Schedule {entry['id']}: switch to {profile} cancelled; "
                       "the next start records it as interrupted")
        return
    if state["active_profile"] == profile and not state.get("last_error"):
        _record_result(entry, "fired")
    else:
        _record_result(entry, "failed",
                       state.get("last_error") or f"switch to '{profile}' did not complete")


# Time zone the HH:MM of every entry is in. LOADOUT_SCHEDULE_TZ (an IANA name,
# e.g. "Europe/Berlin") when set; otherwise the container's local time, which
# follows the host because compose.loadout.yml mounts /etc/localtime (#289).
# Without either, a container runs on UTC and "07:00" fires at 07:00 UTC.
def _schedule_tz():
    name = os.environ.get("LOADOUT_SCHEDULE_TZ", "").strip()
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as e:
        logger.warning(f"Ignoring LOADOUT_SCHEDULE_TZ={name!r} ({e}); using local time")
        return None


def _schedule_now():
    """The current time in the schedule's time zone (see _schedule_tz)."""
    tz = _schedule_tz()
    return datetime.now(tz) if tz else datetime.now()


def _schedule_tz_label() -> str:
    """e.g. "Europe/Berlin (UTC+01:00)" or "CET (UTC+01:00)", for GET /schedule."""
    now = _schedule_now()
    if now.tzinfo is None:
        now = now.astimezone()
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    name = str(_schedule_tz() or now.tzname() or "local")
    return f"{name} (UTC{sign}{minutes // 60:02d}:{minutes % 60:02d})"


def _normalize_time(at) -> Optional[str]:
    """ "7:00" -> "07:00"; None when `at` is not a 24h H:MM / HH:MM string.
    Entries are compared as strings with strftime("%H:%M"), so a stored "7:00"
    would never match."""
    if not isinstance(at, str) or not re.fullmatch(r"\d{1,2}:\d{2}", at.strip()):
        return None
    try:
        return datetime.strptime(at.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def _is_schedule_entry(entry) -> bool:
    """Can the scheduler and the routes handle this entry? The times of its last
    run are only a record: one that is not a time is dropped."""
    if not (isinstance(entry, dict)
            and all(isinstance(entry.get(k), str) for k in ("id", "profile", "time"))
            and isinstance(entry.get("days"), (list, type(None)))):
        return False
    for k in ("last_run", "last_missed"):
        if entry.get(k) is not None and not _is_timestamp(entry[k]):
            warn_occasionally(logger, "Schedule %r: %s is not a time and is left out",
                              entry["id"], k)
            del entry[k]
    # ValueError for what GET /schedule could not send (NaN, a lone surrogate).
    json.dumps(entry, ensure_ascii=False, allow_nan=False).encode()
    return True


_SCHEDULE_UNUSABLE = "the switch schedule file cannot be used"


def _schedule_lines() -> list:
    """The Activity feed's entries about the schedule file, newest first. The
    feed outlives restarts, so what is compared with it is not repeated by one."""
    return [e for e in list(activity_log) if e["type"] == "loadout"
            and e["detail"].startswith("the switch schedule file ")]


def _schedule_trouble_reported() -> bool:
    """Has the feed been told the file is unusable, and not since that it is
    usable again?"""
    lines = _schedule_lines()
    return _schedule_unreadable or bool(lines) and lines[0]["detail"].startswith(_SCHEDULE_UNUSABLE)


def _report_schedule_trouble(why: str) -> None:
    """Tell the feed, unless its last line about the file says the same. A read
    that fails after another reason was given adds nothing: a failing disk can
    alternate the two on every pass."""
    text = (f"{_SCHEDULE_UNUSABLE} ({why}): no scheduled switch runs until it is "
            "fixed, and it is not changed")
    lines = _schedule_lines()
    last = lines[0]["detail"] if lines else ""
    if last == text or (why == "it cannot be read" and last.startswith(_SCHEDULE_UNUSABLE)):
        return
    log_event("loadout", text)


def load_schedule() -> None:
    """Read the schedule file, all of it or nothing: with one entry unusable,
    running the others could leave the wrong loadout up."""
    global schedule, _schedule_unreadable
    why = "it cannot be read"           # for the Activity feed: no path, no content
    try:
        raw = SCHEDULE_PATH.read_bytes()
        why = "it is not a list of schedule entries"
        if not raw.strip():
            logger.warning("The schedule file %s is empty: no switch is scheduled", SCHEDULE_PATH)
        loaded = json.loads(raw) if raw.strip() else []
        if not isinstance(loaded, list):
            raise ValueError("not a list of schedule entries")
        for number, entry in enumerate(loaded, 1):
            why = f"entry number {number} cannot be used"
            if not _is_schedule_entry(entry):
                raise ValueError("not a schedule entry")
    except FileNotFoundError:
        if _schedule_trouble_reported():
            log_event("loadout", "the switch schedule file is gone: no switch is scheduled")
        _schedule_unreadable = False
        return
    except (OSError, ValueError, RecursionError) as e:
        schedule = []
        _report_schedule_trouble(why)
        _schedule_unreadable = True
        warn_occasionally(logger, "The schedule file %s cannot be read (%s): no scheduled "
                          "switch runs, and it is not changed", SCHEDULE_PATH, type(e).__name__)
        return
    interrupted = 0
    for entry in loaded:
        # Not guessed at: "false" would count as true.
        if not isinstance(entry.get("enabled", True), bool):
            entry["enabled"] = False
            text = (f"scheduled switch to loadout '{entry['profile']}' is off: \"enabled\" in "
                    "the schedule file is not true or false")
            logger.warning(f"Schedule {entry['id']}: {text}")
            log_event("loadout", text)
        # Entries saved before times were normalized ("7:00") never matched.
        if _normalize_time(entry["time"]):
            entry["time"] = _normalize_time(entry["time"])
        # A switch still "running" when the process stopped never finished.
        if entry.get("last_status") == "running":
            entry["last_status"] = "failed"
            entry["last_error"] = "interrupted: loadout-manager restarted during the switch"
            interrupted += 1
            due = entry.get("last_due")
            text = (f"scheduled switch to loadout '{entry['profile']}'"
                    f"{f' due {due}' if due else ''} did not finish before loadout-manager "
                    "restarted, or its result could not be saved; it is not run again, so "
                    "check what is running")
            logger.warning(f"Schedule {entry['id']}: {text}")
            log_event("loadout", text)
    if interrupted:
        # Saved, so the next start does not count these runs again.
        try:
            save_schedule(loaded)
        except Exception as e:
            logger.warning(f"Could not persist schedule: {e}")
        _count_interrupted_runs(interrupted)
    # The app writes "[]" for no entries: an empty file was emptied by something else.
    if not raw.strip() and schedule_missed.entries_last_seen(SCHEDULE_PATH):
        log_event("loadout", "the switch schedule file is empty, although switches were "
                  "scheduled: none runs now; add them again or restore the file")
    elif _schedule_trouble_reported():
        log_event("loadout", "the switch schedule file can be used again: "
                  f"{len(loaded)} scheduled switch(es) loaded")
    schedule = loaded
    _schedule_unreadable = False
    logger.info(f"Loaded {len(schedule)} schedule entries")


def _schedule_readable() -> bool:
    """Is `schedule` what the file holds? A failed read is tried again here."""
    if _schedule_unreadable:
        with _schedule_lock:        # a second reader would replace the first one's list
            if _schedule_unreadable:
                load_schedule()
    return not _schedule_unreadable


def _require_schedule() -> None:
    """503 while the schedule file cannot be read."""
    if not _schedule_readable():
        raise api_errors.unavailable(
            "The switch schedule file cannot be read, so it is left as it is and no scheduled "
            "switch runs; see the loadout-manager log")


def save_schedule(entries: List[Dict]) -> None:
    """Replace the schedule file with `entries`. Raises when it cannot, leaving
    the file as it was."""
    SCHEDULE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state_files.replace_durably(SCHEDULE_PATH, json.dumps(entries),
                                SCHEDULE_PATH.with_suffix(".json.tmp"))


def _save_schedule_change(entries: List[Dict], not_done: str) -> None:
    """Save a changed schedule before `schedule` takes it, so memory stays what
    the file holds: 500 when it cannot be saved. The caller must not await
    between building `entries` and taking them, or a change made in between is
    lost."""
    try:
        save_schedule(entries)
    except Exception as e:
        logger.error(f"Could not persist schedule: {e}")
        why = f". {api_errors.DISK_FULL_ADVICE}" if api_errors.disk_full(e) else f"; {_SEE_LOG}"
        raise HTTPException(500, f"Could not save the switch schedule, so {not_done}{why}")


def _entry_due(entry: Dict, now) -> bool:
    """True if entry should fire at `now` and has not already fired this minute."""
    if not entry.get("enabled", True):
        return False
    if entry.get("time") != now.strftime("%H:%M"):
        return False
    days = entry.get("days")
    if days and now.weekday() not in days:
        return False
    # Once per minute: _last_fired covers this process, the saved last_due a
    # restart within the minute. Both are the wall clock, so a time that
    # daylight saving repeats runs once.
    stamp = now.strftime("%Y-%m-%d %H:%M")
    if stamp in (_last_fired.get(entry["id"]), entry.get("last_due")):
        return False
    # An entry saved before last_due existed has only last_run to show for it.
    ran = entry.get("last_run")
    if ("last_due" not in entry and isinstance(ran, (int, float))
            and ran // 60 == now.timestamp() // 60):
        return False
    _last_fired[entry["id"]] = stamp
    return True


def _skip_busy_entry(entry: Dict) -> None:
    """Record that a due entry did not run because the switch slot is taken."""
    # A Stop holds `switching` too, and cannot be told from a switch here.
    why = ("another loadout switch or a Stop is in progress" if state["switching"]
           else _busy_detail())
    logger.warning(f"Schedule {entry['id']}: skipping {entry.get('profile')}: {why}")
    said = "another switch, a Stop or other work on the services was in progress"
    if why == switch_recovery.REFUSAL:
        said = "an interrupted switch was still being checked"
    _record_not_started(entry, f"refused: {why}", said)


async def _run_due_entry(entry: Dict) -> None:
    """Start the switch of an entry that is due, or record why not."""
    profile = entry.get("profile")
    profiles = load_profiles()
    if profile not in profiles:
        logger.error(f"Schedule {entry['id']}: unknown profile {profile}")
        _record_not_started(entry, f"unknown profile '{profile}'")
        return
    # Same gates as POST /activate; no await between this and the claim.
    telemetry = await _read_gpu_telemetry(profiles[profile])
    # Before the gates: during a Stop they would refuse because of a loadout
    # that is on its way out.
    if state["switching"] or state["rotating"] or _maintenance or switch_recovery.checking():
        _skip_busy_entry(entry)
        return
    try:
        secrets_api.refuse_if_env_unreadable()      # else do_switch fails stack by stack
        reason = validate_activation(profile, profiles, telemetry)
    except (EnvPendingError, EnvUncheckedError) as e:   # refusals that are no HTTPException
        reason = str(e)
    except HTTPException as e:
        reason = e.detail["message"]
    if reason:
        logger.error(f"Schedule {entry['id']}: not activating {profile}: {reason}")
        _record_not_started(entry, f"refused: {reason}")
        return
    if not _claim_switch():
        _skip_busy_entry(entry)
        return
    try:
        logger.info(f"Schedule {entry['id']} firing: activating {profile}")
        _record_result(entry, "running")
        with switch_outcome.scheduled_run():
            task = asyncio.create_task(do_switch(profile))
    except BaseException:
        state["switching"] = False      # do_switch, which releases it, was not started
        raise
    _switch_tasks.add(task)
    task.add_done_callback(_switch_tasks.discard)
    task.add_done_callback(
        lambda t, e=entry, p=profile: _record_switch_outcome(e, p, t))


async def scheduler_loop() -> None:
    """Check every 30s for entries due to fire."""
    while True:
        try:
            _retry_state_read()
            if _state_not_saved:        # until it works, and never on a poll
                save_state()
            await switch_recovery.check()
            readable = _schedule_readable()     # `schedule` is empty until a read succeeds
            now = _schedule_now()
            if readable:    # reports runs missed since the last pass or process
                schedule_missed.check(schedule, now, SCHEDULE_PATH, save_schedule)
            for entry in list(schedule):
                if not _entry_due(entry, now):
                    continue
                try:
                    await _run_due_entry(entry)
                except Exception as e:
                    # The other due entries still run. This one is not tried
                    # again: _entry_due() has marked its minute.
                    logger.exception(f"Schedule {entry['id']}: could not start "
                                     f"{entry.get('profile')}")
                    # GET /schedule returns this: the kind of error, never its text.
                    kind = f"({switch_steps._error_kind(e)}); {_SEE_LOG}"
                    _record_not_started(entry, f"not started {kind}", f"an error {kind}")
        except Exception as e:
            # A bad entry must never kill the loop.
            logger.error(f"Scheduler iteration failed: {e}")
        await asyncio.sleep(30)


def _due_weekdays(days: Optional[list]) -> set:
    """The weekdays _entry_due() lets an entry with `days` run on."""
    return {day for day in range(7) if not days or day in days}


def _missing_loadout(name: str, profiles: Dict) -> Optional[str]:
    """What to say about an entry's loadout when `profiles` does not have it."""
    if name in profiles:
        return None
    skipped = custom_loadouts.skipped()
    # Left out, or in a file that cannot be read: not the same as never made.
    why = (skipped.get(name) or skipped.get("(custom loadouts file)")
           or skipped.get("(custom loadouts)"))
    return f"loadout '{name}' cannot be used: {why}" if why else f"there is no loadout '{name}'"


def _with_problems(entries: List[Dict]) -> List[Dict]:
    """`entries` as GET /schedule lists them: a copy of one that cannot run as
    written, or whose loadout is not there, says so in `problems`."""
    try:
        profiles = load_profiles()
    except Exception as e:      # the list is still given; what is there is not known
        warn_occasionally(logger, "GET /schedule: cannot read the loadouts (%s)",
                          type(e).__name__)
        profiles = None
    listed, taken = [], {}      # taken: (id, time) -> weekdays of the enabled entries above
    for entry in entries:
        found = []
        days = _due_weekdays(entry.get("days"))
        if _normalize_time(entry["time"]) != entry["time"]:
            found.append("time is not HH:MM (24h), so it never runs")
        if not days:
            found.append("days names no day (0 = Monday to 6 = Sunday), so it never runs")
        if entry.get("enabled", True):
            same = (entry["id"], entry["time"])     # _last_fired is by id
            if days & taken.get(same, set()):
                found.append("an entry above has the same id and time, so this one is not "
                             "run when both are due")
            taken[same] = days | taken.get(same, set())
        missing = None if profiles is None else _missing_loadout(entry["profile"], profiles)
        if missing:
            found.append(missing)
        listed.append({**entry, "problems": found} if found else entry)
    return listed


@app.get("/schedule")
async def list_schedule():
    _require_schedule()         # an empty list would say there are none
    return {"schedule": _with_problems(schedule), "timezone": _schedule_tz_label()}


def _schedule_fields(entry: Dict) -> Dict:
    """profile, time, days and enabled of a POST /schedule body. 422 for a
    missing or wrongly typed field and for an unknown loadout, 400 for a time
    or day list of the right type with an unusable value. Nothing is coerced:
    bool("false") is True."""
    profile = entry.get("profile")
    if not isinstance(profile, str) or not profile:
        raise HTTPException(422, "profile is required and must be a string (a loadout name)")
    if profile not in load_profiles():
        raise HTTPException(422, f"Unknown profile '{profile}'")
    at = entry.get("time")
    if not isinstance(at, str):
        raise HTTPException(422, "time is required and must be a string, HH:MM (24h)")
    at = _normalize_time(at)
    if at is None:
        raise HTTPException(400, "time must be HH:MM (24h)")
    days = entry.get("days")
    if days is not None:
        # bool is an int subclass: True/False would pass as 1/0.
        if not isinstance(days, list) or any(
                isinstance(d, bool) or not isinstance(d, int) for d in days):
            raise HTTPException(422, "days must be a list of ints 0-6 (Mon=0)")
        if any(d < 0 or d > 6 for d in days):
            raise HTTPException(400, "days must be a list of ints 0-6 (Mon=0)")
        # The scheduler reads an empty list as "no restriction": it fired daily.
        if not days:
            raise HTTPException(400, "days must name at least one day; omit it to run daily")
        days = sorted(set(days))
    enabled = entry.get("enabled", True)
    if not isinstance(enabled, bool):
        raise HTTPException(422, "enabled must be true or false (a JSON boolean)")
    return {"profile": profile, "time": at, "days": days, "enabled": enabled}


@app.post("/schedule")
async def add_schedule(entry: Dict):
    # A loadout delete holds the lock in a worker thread while it writes: waited
    # for without blocking the event loop. Nothing below awaits.
    while not _schedule_loadout_lock.acquire(blocking=False):
        await asyncio.sleep(0.05)
    try:
        fields = _schedule_fields(entry)
        _require_schedule()
        new = {"id": f"sch-{int(time.time() * 1000)}", **fields}
        _save_schedule_change(schedule + [new], "the entry was not added")
        schedule.append(new)
    finally:
        _schedule_loadout_lock.release()
    return new


@app.delete("/schedule/{entry_id}")
async def delete_schedule(entry_id: str):
    global schedule
    _require_schedule()
    remaining = [e for e in schedule if e["id"] != entry_id]
    if len(remaining) == len(schedule):
        raise HTTPException(404, f"No schedule entry '{entry_id}'")
    _save_schedule_change(remaining, "the entry was not deleted")
    schedule = remaining
    _last_fired.pop(entry_id, None)
    return {"message": f"Deleted {entry_id}"}


@app.on_event("startup")
async def _resolve_host_compose_dir():
    """Before anything runs compose: take HOST_COMPOSE_DIR from the /compose mount (#379)."""
    await asyncio.to_thread(hostpath.apply)


@app.on_event("startup")
async def _log_security_posture():
    """Warn loudly when the API is unauthenticated; note bootstrap when it is not."""
    api_access.log_startup_posture()


@app.on_event("startup")
async def _save_wireguard_key():
    """Copy a WireGuard key from its old, unpersisted path to the persisted one (#230)."""
    try:
        from api import setup as setup_api
        await asyncio.to_thread(setup_api.migrate_wireguard_key)
    except Exception as e:      # never keep loadout-manager from starting
        logger.warning("WireGuard key migration skipped: %s", e)


@app.on_event("startup")
async def _start_scheduler():
    global _scheduler_task
    await switch_recovery.at_start()    # what a switch cut off by a restart left
    await asyncio.to_thread(reconcile_state)
    load_schedule()
    _scheduler_task = asyncio.create_task(scheduler_loop())
    logger.info("Scheduler started")


@app.on_event("startup")
async def _start_whisper_watch():
    """Failed whisper model loads and the GPU memory they leave (#403)."""
    whisper_watch.start()


@app.on_event("shutdown")
async def _stop_whisper_watch():
    await whisper_watch.stop()


@app.on_event("startup")
async def _start_service_probe():
    """Functional probes of vLLM and Piper; detection only (#467)."""
    service_probe.start()


@app.on_event("shutdown")
async def _stop_service_probe():
    await service_probe.stop()


@app.on_event("startup")
async def _start_leftover_cleanup():
    """Clean up temporary files left by an interrupted save."""
    leftovers.start()


@app.on_event("shutdown")
async def _stop_leftover_cleanup():
    await leftovers.stop()


@app.on_event("startup")
async def _start_container_watch():
    """Restart counts and OOM events for /metrics; detection only."""
    container_watch.start()


@app.on_event("shutdown")
async def _stop_container_watch():
    await container_watch.stop()


@app.on_event("startup")
async def _start_alert_queue():
    """Alert messages that still waited for their channel at the last stop."""
    notify.start()


@app.on_event("startup")
async def _start_alert_ends():
    """Alerts whose end Alertmanager did not report; it only reads from it and Prometheus."""
    alert_ends.start()


@app.on_event("shutdown")
async def _stop_alert_ends():
    await alert_ends.stop()


@app.on_event("shutdown")
async def _stop_alert_queue():
    await notify.stop()


@app.on_event("startup")
async def _start_job_watch():
    """How a training job of the active loadout ends; it only reads from Docker."""
    job_watch.start()


@app.on_event("shutdown")
async def _stop_job_watch():
    await job_watch.stop()


@app.on_event("shutdown")
async def _stop_health_watch():
    """The watch a switch leaves running (api/switch_outcome.py)."""
    await switch_outcome.shutdown()


_llm_proxy_server = None
_llm_proxy_task = None


@app.on_event("startup")
async def _start_llm_proxy():
    """Serve the stable LLM address (#290) on LLM_PROXY_PORT (8801), a listener of
    its own that compose does not publish: only the Docker networks reach it. It
    forwards to the active loadout's vLLM server and never starts anything."""
    global _llm_proxy_server, _llm_proxy_task
    port = llm_proxy.proxy_port()
    if not port:
        logger.info("LLM endpoint disabled (LLM_PROXY_PORT=0)")
        return
    try:
        _llm_proxy_server, sock = llm_proxy.make_server(port)
    except OSError as e:        # never keep loadout-manager from starting
        logger.error("LLM endpoint not started: cannot listen on port %s: %s", port, e)
        return
    _llm_proxy_task = asyncio.create_task(_llm_proxy_server.serve(sockets=[sock]))
    logger.info("LLM endpoint on :%s/v1 (model alias %s)", port, llm_proxy.MODEL_ALIAS)


@app.on_event("shutdown")
async def _stop_llm_proxy():
    if _llm_proxy_server is not None:
        _llm_proxy_server.should_exit = True
        if _llm_proxy_task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(_llm_proxy_task, timeout=10)
    await llm_proxy.close_client()


# ── Static Files (React Build) ───────────────────────────────────────────────
# Must stay the LAST route registration: a mount at "/" swallows every route
# registered after it (404/405). Add new routes above this block.

# LOADOUT_STATIC_DIR lets tests point at a scratch directory instead of the
# (gitignored) real build in ./static.
STATIC_DIR = Path(os.getenv("LOADOUT_STATIC_DIR") or Path(__file__).parent / "static")
if (STATIC_DIR / "index.html").exists():
    api_access.STATIC_DIR = STATIC_DIR   # these files stay readable without credentials
    app.mount("/", UIFiles(directory=str(STATIC_DIR), html=True), name="static")
    logger.info(f"Serving React UI from {STATIC_DIR}")
else:
    # React build not present — serve a minimal redirect page
    logger.warning(f"React build not found at {STATIC_DIR} — run: bash scripts/deploy-ui.sh")

    @app.get("/", response_class=HTMLResponse)
    def ui_fallback():
        return """<!DOCTYPE html><html><head><title>Kovati OS</title>
<style>body{font-family:monospace;background:#0a0e27;color:#e0e0e0;display:flex;
align-items:center;justify-content:center;height:100vh;margin:0;flex-direction:column;}
h1{color:#00d9ff;}code{background:#1a1f3a;padding:.4rem .8rem;border-radius:4px;}
</style></head><body>
<h1>⚡ Kovati OS</h1>
<p>React UI not built yet.</p>
<p>On the workstation, run:</p>
<code>bash scripts/deploy-ui.sh</code>
</body></html>"""

# ── Startup ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8800,
        log_level="info",
        reload=False
    )
