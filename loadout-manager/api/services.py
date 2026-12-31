"""Service management API endpoints."""

import asyncio
import logging
import os
import threading
from datetime import datetime
from typing import Dict, Optional, Set
from pathlib import Path
import docker
import docker.errors
import requests
from concurrent.futures import ThreadPoolExecutor
from fastapi import APIRouter, HTTPException, Request

logger = logging.getLogger(__name__)

try:
    from config import (SERVICE_MAP, PORT_MAP, COMPOSE_FILES, SERVICE_PROFILES,
                        COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT,
                        BATCH_SERVICES, SECRETS_REQUIRED, LOG_ONLY_SERVICES,
                        SYSTEM_SERVICES, OPT_IN_SERVICES)
except ImportError:
    from ..config import (SERVICE_MAP, PORT_MAP, COMPOSE_FILES, SERVICE_PROFILES,
                          COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT,
                          BATCH_SERVICES, SECRETS_REQUIRED, LOG_ONLY_SERVICES,
                          SYSTEM_SERVICES, OPT_IN_SERVICES)

from . import custom_loadouts  # noqa: E402
from .envfile import EnvPendingError, read_env, shell_value  # noqa: E402
from . import secrets as secrets_api  # noqa: E402  (compose_env)
from .compose_deps import deps_flag  # noqa: E402
from . import db_gate  # noqa: E402
from . import progress  # noqa: E402
from . import service_locks  # noqa: E402
from .errors import DOCKER_UNAVAILABLE, busy, unavailable  # noqa: E402
from .log_limit import warn_occasionally  # noqa: E402
from . import optional_services  # noqa: E402  (DISABLED_SERVICES)
from . import receiver_mask  # noqa: E402
from . import yaml_load  # noqa: E402
from . import operations as operations_api  # noqa: E402  (ALERTMANAGER_CONFIG)
from . import runtime  # noqa: E402  (list_inspected, shared_client)
from . import switch_recovery  # noqa: E402

router = APIRouter()

# Compose files are mounted at /compose inside the container (docker/ dir).
# Fall back to the sibling docker/ dir when running outside a container.
_COMPOSE_DIR = Path(os.getenv("COMPOSE_DIR", "/compose"))
if not _COMPOSE_DIR.exists():
    _COMPOSE_DIR = Path(__file__).parent.parent.parent / "docker"

# HOST_COMPOSE_DIR is the real host-filesystem path to the docker/ directory.
# Without it, relative paths in compose files (e.g. ../configs/nccl/nccl.conf)
# resolve to /configs/... on the host instead of <repo>/configs/..., causing
# bind mount failures and silent container start failures.
_HOST_COMPOSE_DIR = os.getenv("HOST_COMPOSE_DIR", "")

# docker/.env is bind-mounted into the container at /compose/.env
_ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))


def _timeout_seconds(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        logger.warning("Ignoring invalid %s; using %s", name, default)
        return default


# Upper bound for one `docker compose` call made from a request. A start of a
# container that was never created runs `compose up -d`, which may pull a
# multi-GB image; without a bound a hung compose kept the request, and the
# slot that keeps switches out, forever. Same variable and default as the
# switch's `up` (api/switch_steps.py UP_TIMEOUT_S).
COMPOSE_TIMEOUT_S = _timeout_seconds("LOADOUT_UP_TIMEOUT", 300)


# The scripts/init-secrets.sh modes that add one of these keys and change nothing else.
_ENSURE_FLAGS = {
    "JUPYTER_TOKEN": "--ensure-jupyter-token",
    "LANGFUSE_SALT": "--ensure-langfuse-salt",
}
# Keys whose value the service's own data holds from its setup: a different one
# written into docker/.env does not change what is stored there.
_SET_UP_WITH = frozenset({
    "AUTHENTIK_PG_PASSWORD", "AUTHENTIK_SECRET_KEY", "LANGFUSE_DB_PASSWORD",
    "POSTGRES_ADMIN_PASSWORD",
})
# Keys read only when the service creates its admin account: any value lets an
# existing one start, and its login stays as it is.
_FIRST_LOGIN = frozenset({"GF_ADMIN_PASSWORD", "LABEL_STUDIO_PASSWORD"})


def _secrets_hint(missing: list) -> str:
    """How to set the ``missing`` keys of docker/.env. The full init-secrets.sh
    only where there is no docker/.env: over one it offers to replace every
    secret."""
    if not _ENV_FILE.exists():
        return "Run: bash scripts/init-secrets.sh"
    hints = []
    by_hand = [k for k in missing if k not in _ENSURE_FLAGS]
    if by_hand:
        hints.append(f"Add {', '.join(by_hand)} to docker/.env by hand (see docker/.env.example)")
    kept = [k for k in by_hand if k in _SET_UP_WITH]
    if kept:
        hints.append(f"If the service was set up before, do not make up a new value for "
                     f"{', '.join(kept)}: its data still holds the old one (an older "
                     f"docker/.env.bak-* or a backup's docker-env may have it)")
    login = [k for k in by_hand if k in _FIRST_LOGIN]
    if login:
        hints.append(f"If the service was set up before, a new value for {', '.join(login)} "
                     f"lets it start but does not change its login")
    # the one of these whose stored copy a script can set to a new value
    if "LANGFUSE_DB_PASSWORD" in kept:
        hints.append("If the old LANGFUSE_DB_PASSWORD is lost, add a new one of 16 or more "
                     "letters and digits, then use bash scripts/init-secrets.sh "
                     "--sync-db-role-passwords to give it to the Postgres role")
    hints += [f"For {k} run: bash scripts/init-secrets.sh {_ENSURE_FLAGS[k]}"
              for k in missing if k in _ENSURE_FLAGS]
    return ". ".join(hints)


def _missing_secrets(service_name: str) -> list:
    """Return list of required-but-missing secret keys for a service."""
    required = SECRETS_REQUIRED.get(service_name, [])
    if not required:
        return []
    try:
        env_vars = read_env(_ENV_FILE)      # {} when there is no file
    except (OSError, ValueError) as e:      # ValueError: not UTF-8
        # Not "missing": that sends the user to init-secrets.sh for secrets that
        # may well be there.
        logger.error("Cannot read docker/.env to check the secrets of %s: %s", service_name, e)
        raise unavailable("docker/.env cannot be read, so the required secrets cannot be "
                          "checked; see the loadout-manager log")
    return [k for k in required if not env_vars.get(k)]

# None: the shared client. Tests put a fake here.
docker_client = None


def get_client():
    """The Docker client, connected now if it is not yet. Raises DockerException
    while Docker does not answer: unknown, never "no containers". Blocking."""
    return docker_client if docker_client is not None else runtime.shared_client()


def _active_profile_env():
    """Compose environment of the active loadout profile (TP/PP for vllm-4gpu),
    so a start outside a switch does not fall back to the compose defaults."""
    lm = _loadout_main()
    if lm is None:
        return None
    try:
        return lm.active_profile_compose_env()
    except Exception as e:
        logger.warning("Could not resolve the active profile's environment: %s", e)
        return None


async def _compose(compose_file: str, subcommand: str, *args: str, profile: str = None) -> tuple[int, str]:
    """Run: docker compose [--project-directory <dir>] [--env-file <.env>] [--profile <name>] -f <file> <subcommand> [args...]
    Returns (exit_code, combined_output)."""
    cmd = ["docker", "compose", "--ansi", "never"]
    if _HOST_COMPOSE_DIR:
        cmd += ["--project-directory", _HOST_COMPOSE_DIR]
    # --project-directory is a host path that need not exist in this container,
    # so compose would not find docker/.env on its own; without it ${VAR}
    # references (secrets, WORKSTATION_HOST) resolve to blanks/defaults.
    if _ENV_FILE.exists():
        cmd += ["--env-file", str(_ENV_FILE)]
    if profile:
        cmd += ["--profile", profile]
    cmd += ["-f", str(_COMPOSE_DIR / compose_file), subcommand, *args]
    logger.info("compose cmd: %s", " ".join(cmd))
    proc = await secrets_api.start_process(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=secrets_api.compose_env(_active_profile_env() if subcommand == "up" else None),
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), COMPOSE_TIMEOUT_S)
    except asyncio.CancelledError:
        await secrets_api.stop_process(proc)    # before the claim on it is released
        raise
    except asyncio.TimeoutError:
        await secrets_api.stop_process(proc)
        logger.error("compose %s %s timed out after %ss", subcommand, compose_file, COMPOSE_TIMEOUT_S)
        return 124, f"timed out after {COMPOSE_TIMEOUT_S}s"
    output = stdout.decode(errors="replace") if stdout else ""
    for line in secrets_api.redact(output).splitlines():
        logger.info("compose[%s]: %s", subcommand, line)
    if proc.returncode != 0:
        logger.error("compose %s %s exited %d", subcommand, compose_file, proc.returncode)
    return proc.returncode, output


# ── GPU gate ─────────────────────────────────────────────────────────────────
# A GPU service started or stopped here bypasses everything POST /activate
# enforces (incompatibility, VRAM, the single switch slot, state). Starting
# vllm-4gpu while a pair is active OOMs and leaves state wrong. So a service
# that uses GPUs is only touched here when it already belongs to the active
# profile (the ModelsTab "Restart Service" button: same VRAM footprint, already
# admitted by the gates), and then registered with main._claim_maintenance so a
# switch cannot run underneath it. That is not the switch slot itself: a
# single-service start is not a switch, so /status does not report
# `switching` and the ProfileServiceDown alert is not muted meanwhile. Anything
# else is refused and pointed at /activate.
#
# whisper-stt is no exception (#250): it uses GPU memory, so it is a member of
# the loadouts that include it (profiles.yaml) and is gated like the vLLM
# services. In a loadout without it, a start is refused with the loadout list.

_compose_gpu_cache: tuple = (None, frozenset(), frozenset())


def _compose_service(name: str) -> str:
    """The compose service key for a UI service name."""
    return COMPOSE_SERVICE_NAME.get(name, SERVICE_MAP.get(name, name))


def _compose_gpu_services(unknown: Optional[Set[str]] = None) -> Set[str]:
    """Compose services that reserve specific GPUs (``device_ids`` under
    deploy.resources.reservations.devices) in any docker/compose.*.yml.
    ``count: all`` monitoring/exporter entries are deliberately not included:
    they do not hold VRAM. A service whose definition cannot be read for that is
    logged and added to ``unknown``."""
    found: Set[str] = set()
    for path in sorted(_COMPOSE_DIR.glob("compose.*.yml")):
        try:
            doc = yaml_load.load(path) or {}
        except Exception as e:
            logger.warning("GPU gate: cannot read %s: %s", path, e)
            continue
        services = doc.get("services") if isinstance(doc, dict) else None
        if not isinstance(services, dict):
            if services is not None or not isinstance(doc, dict):
                warn_occasionally(logger, "GPU gate: %s has no mapping of services", path.name)
            continue
        for svc, spec in services.items():
            try:
                if not isinstance(spec, dict):
                    raise TypeError
                devices = (((spec.get("deploy") or {}).get("resources") or {})
                           .get("reservations") or {}).get("devices") or []
                if any(d.get("device_ids") for d in devices if isinstance(d, dict)):
                    found.add(svc)
            except (AttributeError, TypeError):
                warn_occasionally(logger, "GPU gate: the definition of %s in %s cannot be "
                                  "read", svc, path.name)
                if unknown is not None:
                    unknown.add(svc)
    return found


def _profile_gpu_services(profiles: Dict) -> Set[str]:
    """Services given GPUs by any profile's gpu_assignment. A service merely
    listed in a GPU profile (rembg, label-studio) is not a GPU service."""
    return {svc for p in profiles.values()
            for svc, gpus in ((p or {}).get("gpu_assignment") or {}).items() if gpus}


def _gpu_services(profiles: Dict) -> Set[str]:
    """Every compose service name that uses a GPU: profiles.yaml gpu_assignment,
    compose device_ids, and config.GPU_ASSIGNMENT. The compose scan is cached
    on the compose files' mtimes; the profiles are already in hand."""
    global _compose_gpu_cache
    files = sorted(_COMPOSE_DIR.glob("compose.*.yml"))
    sig = tuple((str(f), f.stat().st_mtime_ns) for f in files)
    if _compose_gpu_cache[0] != sig:
        unknown: Set[str] = set()
        found = _compose_gpu_services(unknown)
        _compose_gpu_cache = (sig, frozenset(found), frozenset(unknown))
    return (_profile_gpu_services(profiles) | set(_compose_gpu_cache[1])
            | set(GPU_ASSIGNMENT) | {_compose_service(n) for n in GPU_ASSIGNMENT})


def _loadout_main():
    """The loadout manager's main module (profiles, state, switch slot). Imported
    lazily: main imports this package. None if it cannot be had, in which case
    callers refuse."""
    try:
        import main
        return main
    except ImportError:
        return None


def _profiles_for_list() -> Dict:
    """The loadouts, for marking GPU services in GET /api/services. Without them
    the list still answers: compose and config.GPU_ASSIGNMENT still mark most."""
    lm = _loadout_main()
    try:
        return lm.load_profiles() if lm is not None else {}
    except Exception as e:
        logger.warning("Service list: cannot read the loadouts: %s", e)
        return {}


def _active_loadout_members(profiles: Dict):
    """(name, compose services) of the active loadout, for ``managed_by_loadout``
    in GET /api/services; None when there is none to name.

    None while a switch runs: the outgoing loadout is being taken down and the
    incoming one is not up yet, so neither is said to own anything until
    /status reports the switch done (the GPU annotation in main does the same).
    None with no active loadout, with the active one missing from the profiles,
    or without the loadout state; the list answers either way (#705)."""
    lm = _loadout_main()
    if lm is None:
        return None
    try:
        st = lm.state
        if st.get("switching"):
            return None
        active = st.get("active_profile")
        if not active or active not in profiles:
            return None
        return active, set(((profiles.get(active) or {}).get("services")) or [])
    except Exception as e:
        logger.warning("Service list: cannot read the active loadout: %s", e)
        return None


# Why _gpu_gate refuses a GPU service of the active loadout (409, code busy).
GPU_SWITCH_BUSY = "A loadout switch or stop is in progress; retry when it finishes"
GPU_ROTATION_BUSY = "A secret rotation is in progress; retry when it finishes"


def _gpu_gate(name: str, action: str):
    """Refuse (409) a GPU service outside the active profile, or while a
    loadout switch or stop (GPU_SWITCH_BUSY) or a secret rotation
    (GPU_ROTATION_BUSY) runs. Returns (main module, label) when the operation was registered
    with main._claim_maintenance (the caller must release it with
    _release_gate), None for a non-GPU service."""
    lm = _loadout_main()
    if lm is None:
        raise HTTPException(status_code=503, detail="Loadout state unavailable; cannot verify GPU safety")
    try:
        profiles = lm.load_profiles()
    except Exception as e:
        logger.error("Cannot read profiles.yaml: %s", e)
        raise HTTPException(status_code=503, detail="Cannot read profiles.yaml; see the loadout-manager log")
    svc = _compose_service(name)
    gpu = _gpu_services(profiles)
    if svc not in gpu and name not in gpu:
        # Not known to use a GPU, and its definition cannot say: stopping it is
        # harmless, starting it might not be.
        if action != "stopping" and {svc, name} & _compose_gpu_cache[2]:
            raise HTTPException(
                status_code=409,
                detail=f"{name}: its definition in the compose files cannot be read, so whether "
                       f"it uses GPUs cannot be told; see the loadout-manager log")
        return None

    # After a restart cut a switch off, what is recorded is not yet what runs.
    if action != "stopping" and switch_recovery.checking():
        raise busy(switch_recovery.REFUSAL)

    active = lm.state["active_profile"]
    members = set(((profiles.get(active) or {}).get("services")) or []) if active else set()
    if svc not in members:
        broken = custom_loadouts.unusable().get(active) if active else None
        if broken:
            raise HTTPException(
                status_code=409,
                detail=f"{name} uses GPUs, and whether the active loadout '{active}' includes "
                       f"it is not known: {broken}. Stop it first (POST /stop).")
        owners = sorted(n for n, p in profiles.items() if svc in ((p or {}).get("services") or []))
        hint = (f"Activate a loadout that includes it with POST /activate/<profile> "
                f"({', '.join(owners)})" if owners else "Use POST /activate/<profile>")
        raise HTTPException(
            status_code=409,
            detail=(f"{name} uses GPUs and is only managed through loadouts"
                    + (f" (active profile: {active})" if active else " (no active profile)")
                    + f". {hint}."))
    label = f"{action} {name}"
    # A rotation recreates containers and takes the switch slot, which
    # _claim_maintenance does not check; no await between this and the claim.
    if lm.state["rotating"]:
        raise busy(GPU_ROTATION_BUSY)
    if not lm._claim_maintenance(label):
        raise busy(GPU_SWITCH_BUSY)
    return lm, label


def _release_gate(gate) -> None:
    if gate is not None:
        lm, label = gate
        lm._release_maintenance(label)


def _container_name(c) -> str:
    """A container's name as compose set it. The Engine API reports names with
    a leading slash (``/postgres``); docker-py strips it, but do not depend on
    that."""
    return (c.name or "").lstrip("/")


def _find_exact(containers, docker_name: str):
    """The container whose name IS docker_name, or None.

    Never a substring match: ``vllm-huihui`` is inside ``vllm-huihui-coder``,
    ``postgres`` inside ``authentik-postgres``, ``authentik`` inside
    ``authentik-worker``, so a substring match stops or starts the wrong one.
    """
    return next((c for c in containers if _container_name(c) == docker_name), None)


def _list_named(docker_name: str):
    """Containers whose name contains docker_name (the engine's name filter is
    a substring match; _find_exact picks the exact one). A plain list(all=True)
    inspects every container on the host, one API call each (#274). Blocking."""
    return get_client().containers.list(all=True, filters={"name": docker_name})


# Config.Image of each managed container seen, by container ID. A container's
# config never changes (a recreate makes a new ID), so a stopped one is not
# inspected again on every GET /api/services. Kept to the IDs of the last list.
_image_by_id: Dict[str, Optional[str]] = {}
_image_lock = threading.Lock()


# Listed statuses whose list entry is not enough: list_services needs their
# inspect data (State.StartedAt, RestartCount) on every poll.
_LIVE = ("running", "restarting")


class _Stopped:
    """A managed container that is not running or restarting, from the sparse
    list entry and the image remembered for its ID: what list_services reads of
    it."""

    def __init__(self, name: str, status: str, image: Optional[str]):
        self.name = name
        self.status = status
        self.attrs = {"Config": {"Image": image}}


def _managed_containers() -> list:
    """The SERVICE_MAP containers on the host, for list_services: one list call,
    and an inspect only for a container that is running or restarting (_LIVE) or
    whose image is not known yet. A plain list(all=True)
    inspects every container on the host, one Docker API call each, every
    10 s. Blocking."""
    wanted = set(SERVICE_MAP.values())
    seen: Dict[str, tuple] = {}         # id -> (name, listed status), of the wanted ones
    with _image_lock:
        known = dict(_image_by_id)

    def inspect(name, entry) -> bool:
        if name not in wanted:
            return False
        seen[entry.id] = (name, entry.status)
        return entry.status in _LIVE or entry.id not in known

    inspected = runtime.list_inspected(get_client(), inspect)
    out = list(inspected)
    id_of = {name: cid for cid, (name, _status) in seen.items()}
    images = {id_of[_container_name(c)]: (c.attrs.get("Config") or {}).get("Image")
              for c in inspected if _container_name(c) in id_of}
    got = set(images)
    for cid, (name, status) in seen.items():
        if cid not in got and status not in _LIVE and cid in known:
            out.append(_Stopped(name, status, known[cid]))
    with _image_lock:
        for cid in list(_image_by_id):
            if cid not in seen:
                del _image_by_id[cid]
        _image_by_id.update(images)
    return out


def _get_container(name: str):
    """Get Docker container by service name. Blocking (docker SDK): async
    callers use asyncio.to_thread."""
    docker_name = SERVICE_MAP.get(name)
    if not docker_name:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    
    container = _find_exact(_list_named(docker_name), docker_name)
    
    if not container:
        raise HTTPException(status_code=404, detail=f"Container for {name} not found")
    
    return container


# What the Docker SDK raises when the daemon cannot be reached or does not
# answer: its own errors, and requests' connection errors and timeouts, which
# are OSErrors. GET /services catches the same.
_DOCKER_DOWN = (docker.errors.DockerException, OSError)


def docker_unreachable(e: BaseException) -> bool:
    """Docker did not answer: neither an error it answered with (APIError) nor a
    fault of ours, another OSError included."""
    return (isinstance(e, (docker.errors.DockerException, requests.exceptions.RequestException))
            and not isinstance(e, docker.errors.APIError))


def _docker_unavailable(what: str, e: BaseException) -> HTTPException:
    """The 503 the list answers when Docker cannot be queried. Docker's text can
    name the socket path (#364), so it goes to the log only."""
    logger.warning("%s: Docker unavailable: %s", what, e)
    return unavailable(DOCKER_UNAVAILABLE)


async def _lookup(what: str, find, *args):
    """``find(*args)`` (_get_container, _sdk_find) off the event loop; 503 when
    the container list cannot be read, as for GET /services."""
    try:
        return await asyncio.to_thread(find, *args)
    except _DOCKER_DOWN as e:
        raise _docker_unavailable(what, e) from None


async def _docker_call(what: str, call, *args, **kwargs):
    """A Docker SDK call on a container off the event loop; 503 when Docker
    cannot be reached. An APIError (the daemon answered, with an error) is
    raised as it is: the caller says what failed."""
    try:
        return await asyncio.to_thread(call, *args, **kwargs)
    except docker.errors.APIError:
        raise
    except _DOCKER_DOWN as e:
        raise _docker_unavailable(what, e) from None


def _get_uptime(container) -> int:
    """Calculate container uptime in seconds."""
    if container.status != 'running':
        return 0
    try:
        started = datetime.fromisoformat(
            container.attrs['State']['StartedAt'].replace('Z', '+00:00')
        )
        return int((datetime.now(started.tzinfo) - started).total_seconds())
    except (KeyError, TypeError, ValueError, AttributeError):
        return 0


# What /api/services calls Docker's container states; the others pass through.
_STATUS_MAP = {"exited": "stopped", "created": "stopped", "dead": "error", "removing": "stopping"}

# A container that keeps dying under a restart policy is never "exited": it is
# "restarting" between tries and "running" during each one, so its state alone
# reads as a start in progress or as a healthy service. RestartCount (Docker
# zeroes it on a manual start) tells them apart. From this many restarts it is a
# crash loop while it is restarting; while it runs, for as long as its
# healthcheck is "starting" or "unhealthy" (a model load can take minutes to
# crash), and without a healthcheck until it has been up for the settle time.
_CRASH_LOOP_RESTARTS = 3
_CRASH_LOOP_SETTLE_SECONDS = 60


def _restart_count(container) -> int:
    count = (getattr(container, "attrs", None) or {}).get("RestartCount")
    return count if isinstance(count, int) else 0


def _last_exit(container) -> str:
    """Why a restarting container last exited. Docker zeroes both fields once it
    runs again, so this says nothing of a running one."""
    state = (getattr(container, "attrs", None) or {}).get("State") or {}
    if state.get("OOMKilled") is True:
        return "out of memory"
    code = state.get("ExitCode")
    return f"last exit code {code}" if isinstance(code, int) else ""


def _container_status(container, uptime: int):
    """(status, detail) of a container as /api/services says it. The detail is
    set for "crash_loop" only."""
    count = _restart_count(container)
    if count >= _CRASH_LOOP_RESTARTS:
        why = f"restarted {count} times"
        if container.status == "restarting":
            last = _last_exit(container)
            return "crash_loop", f"{why}, {last}" if last else why
        health = ((container.attrs.get("State") or {}).get("Health") or {}).get("Status")
        if container.status == "running" and (
                health in ("starting", "unhealthy")
                or (health != "healthy" and uptime < _CRASH_LOOP_SETTLE_SECONDS)):
            return "crash_loop", why
    return _STATUS_MAP.get(container.status, container.status), None


def _job_end(name: str, container) -> Optional[str]:
    """How a training job ended, for its status_detail; None for anything else."""
    if name not in BATCH_SERVICES:
        return None
    try:
        from . import job_watch
    except ImportError:
        import api.job_watch as job_watch
    end = job_watch.explain(name, container)
    return end[1] if end else None


# A running container is not proof the service works: whisper-stt's own
# /health does not load a model, so it stays "healthy" while every
# transcription fails (#246). A functional probe turns running into degraded.
# A container younger than this may still be loading, so it is not degraded yet.
_PROBE_GRACE_SECONDS = 30


async def _functional_status(name: str, status: str, uptime: int):
    """(status, detail): "running" becomes "degraded" when the service's
    functional probe fails. Stopped and other states pass through untouched."""
    if status != "running":
        return status, None
    if name != "whisper-stt":
        # vLLM and Piper (#467): the verdict of api/service_probe.py's background
        # watch, read from its cache; this never waits on a probe.
        try:
            from . import service_probe
        except ImportError:
            import api.service_probe as service_probe
        if not service_probe.probed(name):
            return status, None
        detail = service_probe.verdict(name)
        return ("degraded", detail) if detail else (status, None)
    try:
        from . import voice
    except ImportError:
        import api.voice as voice
    # Whisper that is not part of the active loadout (a leftover container) is
    # not a fault: never probed, never degraded (#250). Fails open (None) when
    # the loadout state cannot be read, and while a switch is in progress.
    if voice.whisper_unavailable_reason():
        return status, None
    try:
        ok, detail = await voice.probe_whisper()
    except Exception as e:  # a probe bug must not break the service list
        logger.warning("whisper probe error: %s", e)
        return status, None
    if ok is False and uptime >= _PROBE_GRACE_SECONDS:
        return "degraded", detail
    return status, None


def _opted_out() -> frozenset:
    """DISABLED_SERVICES for the listings. An unreadable docker/.env shows nothing
    as opted out here; a start still refuses (optional_services)."""
    try:
        return optional_services.disabled_services(_ENV_FILE)
    except OSError as e:
        logger.warning("Cannot read DISABLED_SERVICES: %s", e)
        return frozenset()


def _not_set_up(name: str) -> bool:
    """``name`` is an opt-in service (config.OPT_IN_SERVICES) whose docker/.env key has
    no value, or cannot be read. Only asked of one without a container."""
    key = OPT_IN_SERVICES.get(name)
    if not key:
        return False
    try:
        return not shell_value(_ENV_FILE, key)    # as the host scripts read it
    except OSError as e:
        logger.warning("Cannot read %s: %s", key, e)
        return True


@router.get("/services")
async def list_services() -> Dict:
    """List all managed services with their status.

    ``status`` is Docker's container state (_STATUS_MAP), "stopped" with no
    container, "degraded" (a functional probe fails) or "crash_loop"
    (_container_status); ``status_detail`` says why for the last two, and of a
    training job that has ended how it did (api/job_watch.py). An opt-in
    service that was never set up is not listed (config.OPT_IN_SERVICES).

    503 ``{"detail": {"message": ...}}`` when Docker cannot be queried (until
    #289 this answered 200 ``{}``, which read as "no services")."""
    result = {}

    # Docker API calls: off the event loop (#274).
    try:
        containers = await asyncio.to_thread(_managed_containers)
    except (docker.errors.DockerException, OSError) as e:   # requests errors are OSErrors
        logger.warning("Service list: Docker unavailable: %s", e)
        raise unavailable(DOCKER_UNAVAILABLE)

    by_name = {_container_name(c): c for c in containers}
    opted_out = _opted_out()
    profiles = _profiles_for_list()
    gpu = _gpu_services(profiles)
    owner = _active_loadout_members(profiles)

    for svc_name, docker_name in SERVICE_MAP.items():
        container = by_name.get(docker_name)
        if container is None and _not_set_up(svc_name):
            continue
        uptime = _get_uptime(container) if container else 0
        status, detail = _container_status(container, uptime) if container else ("stopped", None)
        detail = detail or _job_end(svc_name, container)
        if detail is None:
            status, detail = await _functional_status(svc_name, status, uptime)

        result[svc_name] = {
            "status": status,
            "status_detail": detail,
            "port": PORT_MAP.get(svc_name),
            "image": container.attrs.get("Config", {}).get("Image") if container else None,
            "uptime_seconds": uptime,
            "compose_file": COMPOSE_FILES.get(svc_name),
            "gpus": GPU_ASSIGNMENT.get(svc_name, []),
            "log_only_reason": LOG_ONLY_SERVICES.get(svc_name),
            "disabled_reason": optional_services.opt_out_reason(_compose_service(svc_name), opted_out),
            # What POST /api/operations/restart-service needs: the container name is
            # unambiguous (whisper-stt is the container whisper), and a GPU service
            # is refused there, so the Tools page offers no Restart for one.
            "container": docker_name,
            "gpu": svc_name in gpu or _compose_service(svc_name) in gpu,
            # A database is restarted as it is (docker restart), never recreated,
            # so a new image or docker/.env value is not applied (db_gate).
            "database": db_gate.is_database(COMPOSE_FILES.get(svc_name), _compose_service(svc_name)),
            # The active loadout's name when its profile includes this service,
            # else None (no loadout, a switch running, loadouts unreadable).
            # Shown on the Tools card; it locks nothing (#705).
            "managed_by_loadout": (owner[0] if owner and (
                svc_name in owner[1] or _compose_service(svc_name) in owner[1]) else None),
        }
    
    return result


@router.get("/services/{name}")
async def get_service(name: str) -> Dict:
    """Get details for a specific service. 503 as for GET /services when
    Docker cannot be queried."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    
    container = await _lookup(f"Details of {name}", _get_container, name)

    uptime = _get_uptime(container)
    status, detail = _container_status(container, uptime)
    detail = detail or _job_end(name, container)
    if detail is None:
        status, detail = await _functional_status(name, status, uptime)
    return {
        "name": name,
        "status": status,
        "status_detail": detail,
        "port": PORT_MAP.get(name),
        "image": container.attrs.get("Config", {}).get("Image"),
        # From the inspect data: container.image is one more API call and
        # raises ImageNotFound once the image has been pruned (#274).
        "image_id": container.attrs.get("Image"),
        "uptime_seconds": uptime,
        "compose_file": COMPOSE_FILES.get(name),
        "gpus": GPU_ASSIGNMENT.get(name, []),
        "log_only_reason": LOG_ONLY_SERVICES.get(name),
        "disabled_reason": optional_services.opt_out_reason(_compose_service(name), _opted_out()),
    }


def _sdk_find(docker_name: str):
    """Return the container object for docker_name, or None if there is none.
    Raises when Docker cannot be asked. Blocking (docker SDK): async callers use
    asyncio.to_thread."""
    return _find_exact(_list_named(docker_name), docker_name)


def stop_grace(container) -> Optional[int]:
    """The container's own stop grace period in seconds (compose
    ``stop_grace_period``), None when it sets none. Passed to the SDK's stop and
    restart, which also lengthens their HTTP timeout by it."""
    return ((getattr(container, "attrs", None) or {}).get("Config") or {}).get("StopTimeout")


def _refuse_log_only(name: str) -> None:
    """409 for a service that is listed for its status and logs only."""
    reason = LOG_ONLY_SERVICES.get(name)
    if reason:
        raise HTTPException(status_code=409,
                            detail=f"{name} cannot be started or stopped here: {reason}.")


@router.post("/services/{name}/start")
async def start_service(name: str, request: Request = None) -> Dict:
    """Start a service via Docker SDK (fast, no path-resolution issues).
    Falls back to docker compose only when the container doesn't exist yet.
    GPU services are refused unless they belong to the active profile;
    log-only services (config.LOG_ONLY_SERVICES) and those the host opted out
    of (DISABLED_SERVICES) always. One that is not running is also refused (409)
    while a database or Redis it depends on is not running and healthy, and any
    start while another action on the service runs (api/service_locks.py).
    503 when docker/.env cannot be read to check the secrets it requires, or
    when Docker cannot be queried (the answer GET /services gives).
    500 with the end of its log when it has exited or crashed 2 s after the
    start (not checked for batch jobs). A start Docker took and then did not
    answer that check for is "starting" all the same.

    With ``Accept: text/event-stream``, a wait for a database is streamed as
    progress lines, then the outcome (api/progress.py)."""
    return await progress.respond(request, lambda report: _gated_start(name, report))


async def _gated_start(name: str, report: Optional[progress.Report]) -> Dict:
    """Body of POST /services/{name}/start: the refusals, then _start under the
    GPU gate and the service's claim."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    _refuse_log_only(name)
    secrets_api.refuse_if_env_pending()     # before the opt-out list is read from it
    secrets_api.refuse_if_env_unreadable()
    optional_services.refuse_if_opted_out(_ENV_FILE, _compose_service(name))
    await _lookup(f"Starting {name}", get_client)       # before anything is claimed
    gate = _gpu_gate(name, "starting")
    return await service_locks.run("a start", SERVICE_MAP[name], lambda: _start(name, report),
                                   name=name, done=lambda: _release_gate(gate))


async def _check_started(name: str, container, restarts_before: int) -> None:
    """500 with the end of the log when the container has exited, or crashed and
    is being restarted, shortly after a start. ``restarts_before``: the
    RestartCount the start left it with, 0 when it really started the container.
    503 as for GET /services when Docker cannot be reached for the look, which
    the caller takes as "not checked"; an APIError is raised as it is."""
    await asyncio.sleep(2)
    await _docker_call(f"Starting {name}", container.reload)
    # A restart policy hides a crash from "exited": it shows as "restarting", or
    # as "running" again with a higher RestartCount.
    crashed = container.status == "restarting" or (
        container.status == "running" and _restart_count(container) > restarts_before)
    if not crashed and container.status != "exited":
        return
    try:
        logs = await asyncio.to_thread(lambda: _redact_logs_of(
            name, container.logs(tail=30).decode("utf-8", errors="ignore")))
    except Exception:      # the failed start is still the answer
        logger.warning("Cannot read the log of %s", name, exc_info=True)
        logs = ""
    if not crashed:
        raise HTTPException(status_code=500, detail=logs.strip() or "Container exited immediately")
    last = _last_exit(container) if container.status == "restarting" else ""
    why = f"{name} crashed right after starting and Docker is restarting it"
    if last:
        why += f" ({last})"
    raise HTTPException(status_code=500, detail=f"{why}.\n{logs.strip()}".strip())


async def _check_after_start(name: str, container, restarts_before: int) -> None:
    """_check_started once Docker has taken the start: not answering the check
    does not make it a start that did not happen."""
    try:
        await _check_started(name, container, restarts_before)
    except HTTPException as e:
        if e.status_code != 503:        # 503: Docker went away (logged)
            raise
        logger.warning("Cannot check %s after its start: Docker unavailable", name)


async def _start(name: str, report: Optional[progress.Report] = None) -> Dict:
    # Pre-flight: secrets gate
    missing = _missing_secrets(name)
    if missing:
        ghcr_keys = {"GHCR_TOKEN", "GHCR_USER"}
        if ghcr_keys & set(missing):
            hint = (
                "GHCR credentials required to pull this image. "
                "Add to docker/.env: GHCR_USER=<github-username> and "
                "GHCR_TOKEN=<PAT with read:packages>. "
                "Generate at: github.com → Settings → Developer settings → PAT (classic)"
            )
        else:
            hint = _secrets_hint(missing)
        raise HTTPException(
            status_code=424,
            detail=(
                f"Cannot start {name}: secrets not initialized. "
                f"Missing in docker/.env: {', '.join(missing)}. "
                f"{hint}"
            ),
        )

    docker_name = SERVICE_MAP[name]
    container = await _lookup(f"Starting {name}", _sdk_find, docker_name)
    compose_file = COMPOSE_FILES.get(name)
    svc = _compose_service(name)

    # A stopped container as much as a missing one: without its database it only
    # crash-loops. Neither `docker start` nor `up --no-deps` looks. A running one
    # is not changed by a start, so it is not waited for.
    if compose_file and (container is None or container.status != "running"):
        held = await progress.wait_for_databases(
            _COMPOSE_DIR, compose_file, svc, report,
            f"What {name} depends on is healthy; starting it…")
        if held:
            if held.first:
                # An existing container keeps the password it was created with, so it
                # is recreated; one that was never created can only be started.
                hint = db_gate.how_to_recreate(
                    _COMPOSE_DIR, compose_file, svc, held.first,
                    then=None if container else f"start {name}")
                todo = f"Once that is fixed, {hint}"
            else:
                # `why` has the commands. Not start-all.sh: it also starts what
                # the user has stopped
                todo = "Try again once that is fixed."
            raise HTTPException(status_code=409,
                                detail=f"Cannot start {name}, {held.why}. {todo}")

    if container:
        try:
            # what the start finds: looked at again, as the database wait above
            # can take minutes
            await _docker_call(f"Starting {name}", container.reload)
            # a Docker SDK start, so no command is refused for it; asked again
            # here for the same reason
            secrets_api.refuse_if_env_pending()
            # A start does nothing to a running or restarting container, so it
            # keeps its RestartCount; any other has it zeroed.
            restarts_before = _restart_count(container) if container.status in _LIVE else 0
            await _docker_call(f"Starting {name}", container.start)
            # Batch jobs exit immediately by design — skip liveness check
            if name not in BATCH_SERVICES:
                await _check_after_start(name, container, restarts_before)
            return {"status": "starting", "service": name}
        except (HTTPException, EnvPendingError):    # refusals keep their own answer
            raise
        except docker.errors.APIError as e:
            logger.error("Starting %s failed: %s", name, secrets_api.log_tail(str(e.explanation or e)))
            raise HTTPException(status_code=500, detail=f"Docker could not start {name}; see the loadout-manager log")
        except Exception:
            logger.exception("Starting %s failed", name)
            raise HTTPException(status_code=500, detail=f"Could not start {name}; see the loadout-manager log")

    # Container has never been created — fall back to compose to create + start it.
    if not compose_file:
        raise HTTPException(status_code=400, detail=f"No compose file for {name}")
    profile = SERVICE_PROFILES.get(name)
    # --no-deps, except for a service that waits for a one-shot init container (#68)
    deps = deps_flag(_COMPOSE_DIR, compose_file, svc)
    rc, output = await _compose(compose_file, "up", "-d", *deps, svc, profile=profile)

    # Recover from "container name already in use" — orphan from a prior failed attempt
    if rc != 0 and "container name" in output and "already in use" in output:
        try:
            orphan = await _lookup(f"Starting {name}", _sdk_find, docker_name)
            if orphan is None:
                raise docker.errors.NotFound(docker_name)
            if orphan.status != "running":
                await _docker_call(f"Starting {name}", orphan.remove, force=True)
                logger.warning("Removed orphan container %s, retrying compose up", docker_name)
                rc, output = await _compose(compose_file, "up", "-d", *deps, svc, profile=profile)
        except docker.errors.NotFound:
            pass

    if rc != 0:
        logger.error("docker compose up %s failed (exit %s): %s", svc, rc, secrets_api.log_tail(output))
        raise HTTPException(status_code=500, detail=f"docker compose up failed for {name} (exit {rc}); "
                                                    "see the loadout-manager log")
    # compose answers 0 for a container that dies at once, too
    if name not in BATCH_SERVICES:
        try:
            created = await asyncio.to_thread(_sdk_find, docker_name)
            if created is not None:
                await _check_after_start(name, created, restarts_before=0)
        except HTTPException:
            raise
        except Exception:      # compose did start it: not a failed start
            logger.warning("Cannot check %s after its start", name, exc_info=True)
    return {"status": "starting", "service": name}


@router.post("/services/{name}/stop")
async def stop_service(name: str) -> Dict:
    """Stop a service via Docker SDK. GPU services are refused unless they
    belong to the active profile; log-only services and system services
    (config.SYSTEM_SERVICES) always. 409 too while another action on the service
    runs (api/service_locks.py). 503 as for GET /services when Docker cannot be
    queried."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    _refuse_log_only(name)
    if name in SYSTEM_SERVICES:
        raise HTTPException(
            status_code=409,
            detail=f"{name} is a system service the platform depends on, so it is not stopped "
                   f"from here. Restart it on the Operations page, or stop it on the host with "
                   f"docker compose.")
    await _lookup(f"Stopping {name}", get_client)       # before anything is claimed
    gate = _gpu_gate(name, "stopping")
    return await service_locks.run("a stop", SERVICE_MAP[name], lambda: _stop(name),
                                   name=name, done=lambda: _release_gate(gate))


async def _stop(name: str) -> Dict:
    docker_name = SERVICE_MAP[name]
    container = await _lookup(f"Stopping {name}", _sdk_find, docker_name)
    if not container:
        raise HTTPException(status_code=404, detail=f"Container '{docker_name}' not found")

    try:
        await _docker_call(f"Stopping {name}", container.stop, timeout=stop_grace(container))
        return {"status": "stopping", "service": name}
    except HTTPException:
        raise
    except docker.errors.APIError as e:
        logger.error("Stopping %s failed: %s", name, secrets_api.log_tail(str(e.explanation or e)))
        raise HTTPException(status_code=500, detail=f"Docker could not stop {name}; see the loadout-manager log")
    except Exception:
        logger.exception("Stopping %s failed", name)
        raise HTTPException(status_code=500, detail=f"Could not stop {name}; see the loadout-manager log")


# Upper bound for ?n= (the UI's "Max"). Larger values are rejected with 400, not
# clamped, so a caller never silently gets less than it asked for. 20000 keeps a
# request to a few MB: the Docker log is buffered whole, decoded and split.
# ui/src/components/ServiceCard.jsx offers the same number as "Max".
MAX_LOG_LINES = 20000


def _redact_logs_of(name: str, *frames: str) -> str:
    """A service's container log as a response may hold it (secrets blanked):
    the text, or the frames of a stream. Blocking."""
    return receiver_mask.log_redactor(SERVICE_MAP.get(name),
                                      operations_api.ALERTMANAGER_CONFIG)(*frames)


def _log_lines(text: str) -> list:
    """Docker's timestamped log text as the lines GET /logs and the stream both send.

    Only a newline ends a line: Docker stamps those, and the UI takes a line
    without a timestamp for the end of the replayed overlap. A bare carriage
    return (tqdm progress) therefore does what it does in a terminal: the line
    shows its timestamp and the last non-empty text written after one.
    """
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    out = []
    for line in lines:
        stamp = secrets_api.LOG_STAMP.match(line)
        head = stamp.end() if stamp else 0
        written = [part for part in line[head:].split("\r") if part]
        out.append(line[:head] + (written[-1] if written else ""))
    return out


@router.get("/services/{name}/logs")
async def get_logs(name: str, n: int = 200, download: bool = False):
    """Get last N log lines for a service (1..MAX_LOG_LINES, else 400). 503 as
    for GET /services when Docker cannot be queried.

    Secret values in them are blanked (_redact_logs_of), as in the stream.
    ``download=1`` returns the whole text as a text/plain attachment, carriage
    returns included.
    """
    if n < 1 or n > MAX_LOG_LINES:
        raise HTTPException(status_code=400, detail=f"n must be between 1 and {MAX_LOG_LINES}")
    container = await _lookup(f"Logs of {name}", _get_container, name)

    try:
        # Blocking Docker SDK call, and redacting up to MAX_LOG_LINES lines:
        # keep both off the event loop.
        raw = await _docker_call(f"Logs of {name}", container.logs, tail=n, timestamps=True)
        logs = await asyncio.to_thread(lambda: _redact_logs_of(
            name, raw.decode('utf-8', errors='ignore')))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Reading logs of %s failed", name)
        raise HTTPException(status_code=500, detail=f"Could not read the logs of {name}; see the loadout-manager log")
    if download:
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(
            logs, headers={"Content-Disposition": f'attachment; filename="{name}.log"'})
    return {"logs": _log_lines(logs)}


# A stream holds an unfinished line back until its newline or carriage return
# (progress bars), so that a secret cut in two by the chunking is still found. A
# longer one is sent in pieces.
MAX_HELD_LOG_BYTES = 64 * 1024

# Each open log stream parks one worker thread in a blocking Docker read for as
# long as it is open, even on an idle container. On the default executor (about
# 32 threads, shared by every asyncio.to_thread in the app) a few browser tabs
# would exhaust it and hang every other threaded call. So streams get their own
# bounded pool, and a request beyond the cap is refused with 429 instead of
# queueing behind readers that may never finish.
MAX_LOG_STREAMS = 16
_log_stream_pool = ThreadPoolExecutor(max_workers=MAX_LOG_STREAMS,
                                      thread_name_prefix="log-stream")
# Streams holding a pool slot. A slot is given back when the stream's last
# worker thread has actually returned, not when the client goes away: otherwise
# threads still blocked in a read could outnumber the pool and later streams
# would wait in its queue. That happens on a pool thread, hence the lock.
_open_log_streams = 0
_log_stream_lock = threading.Lock()


def _acquire_log_stream() -> bool:
    global _open_log_streams
    with _log_stream_lock:
        if _open_log_streams >= MAX_LOG_STREAMS:
            return False
        _open_log_streams += 1
        return True


def _release_log_stream() -> None:
    global _open_log_streams
    with _log_stream_lock:
        _open_log_streams -= 1


@router.get("/services/{name}/logs/stream")
async def stream_logs(name: str, request: Request, tail: Optional[int] = None):
    """Stream logs for a service (SSE).

    ``tail`` (optional, 0..MAX_LOG_LINES, else 400) replays only the last N lines
    before following; ``tail=0`` is "new lines only". Without it the whole
    container log is replayed first, as before. A caller that already loaded the
    recent lines separately passes a small ``tail`` so the stream does not send
    them all again.

    The Docker SDK generator blocks, so each chunk is pulled in a worker thread
    of a dedicated pool (one in flight per stream, so nothing buffers
    unboundedly). On client disconnect or cancellation the docker stream is
    closed, which unblocks and ends the worker thread. At most MAX_LOG_STREAMS
    streams are open at once; more get 429. 503 as for GET /services when Docker
    cannot be queried before the stream starts.

    Only whole lines are redacted and sent (see MAX_HELD_LOG_BYTES): Docker need
    not end a chunk where a line ends. A carriage return ends one here too.
    """
    from fastapi.responses import StreamingResponse

    if tail is not None and (tail < 0 or tail > MAX_LOG_LINES):
        raise HTTPException(status_code=400, detail=f"tail must be between 0 and {MAX_LOG_LINES}")
    # only what the caller asked for: no tail argument means docker's own default (all)
    log_opts = {"tail": tail} if tail is not None else {}

    if _open_log_streams >= MAX_LOG_STREAMS:
        raise HTTPException(status_code=429,
                            detail=f"Too many open log streams (max {MAX_LOG_STREAMS}); close one and retry")
    container = await _lookup(f"Log stream of {name}", _get_container, name)
    _end = object()

    async def event_generator():
        # Taken here, not in the handler: if the client is gone before the
        # response starts this generator never runs and nothing leaks. The check
        # above is only the early 429; this one is what keeps the pool unfilled.
        if not _acquire_log_stream():
            yield f"data: Error: too many open log streams (max {MAX_LOG_STREAMS})\n\n"
            return
        stream = None
        pending = None
        job = None            # the concurrent future of the thread call in flight

        held: list = []       # the unfinished line, as the frames that hold it
        size = 0              # their bytes
        failed = []           # the read error to raise once ``held`` is sent
        after_cr = False      # the last piece sent ended in "\r"

        def next_line(it):
            """The next whole lines, redacted and split as for GET /logs (the UI
            compares the two); blocking, so it runs in the pool."""
            nonlocal after_cr, size
            if failed:
                raise failed[0]
            while True:
                try:
                    chunk = next(it, _end)
                except Exception as e:
                    if not held:
                        raise
                    failed.append(e)        # first what is held, then the error
                    chunk = _end
                if chunk is _end:
                    if not held:
                        return _end
                    ready, rest = held[:], b""      # the last line has no newline
                    break
                if after_cr and chunk:
                    after_cr = False
                    chunk = chunk.removeprefix(b"\n")   # of a "\r\n": that line is sent
                end = max(chunk.rfind(b"\n"), chunk.rfind(b"\r"))
                if end >= 0:
                    ready, rest = held + [chunk[:end + 1]], chunk[end + 1:]
                    break
                if chunk:
                    held.append(chunk)
                    size += len(chunk)
                if size > MAX_HELD_LOG_BYTES:
                    ready, rest = held[:], b""
                    break
            held[:] = [rest] if rest else []
            size = len(rest)
            after_cr = ready[-1].endswith(b"\r") and not rest
            # Each frame is decoded and handed over on its own: the redaction
            # reads it as a line's end too. No strip(): "<timestamp> " (an empty
            # line) must keep its space, or the timestamp is not recognised and
            # can be redacted (#480)
            frames = [frame.decode('utf-8', errors='ignore') for frame in ready]
            return _log_lines(_redact_logs_of(name, *frames))

        try:
            job = _log_stream_pool.submit(
                lambda: container.logs(stream=True, follow=True, timestamps=True, **log_opts))
            stream = await asyncio.wrap_future(job)
            job = None
            it = iter(stream)
            while True:
                job = _log_stream_pool.submit(next_line, it)
                pending = asyncio.wrap_future(job)
                while True:
                    done, _ = await asyncio.wait({pending}, timeout=1.0)
                    if done:
                        break
                    if await request.is_disconnected():
                        return
                lines = pending.result()
                job = None
                if lines is _end:
                    return
                for line in lines:
                    yield f"data: {line}\n\n"
        except Exception:
            # Docker's text names host paths (#364): log it, do not send it.
            logger.exception("Streaming logs of %s failed", name)
            yield f"data: Error: could not read the logs of {name}; see the loadout-manager log\n\n"
        finally:
            close = getattr(stream, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    # the reader thread and its slot may now stay busy
                    logger.warning("Closing the log stream of %s failed", name, exc_info=True)
            if pending is not None:
                pending.cancel()     # nobody awaits it now; keeps the loop quiet
            if job is not None and not job.done():
                # A thread is still in a blocking read (closing the stream above
                # unblocks it). The slot stays taken until it has returned.
                job.add_done_callback(lambda _f: _release_log_stream())
            else:
                _release_log_stream()

    class Closing(StreamingResponse):
        # ended while a send waits, the generator is left suspended: close it now
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                await self.body_iterator.aclose()

    return Closing(event_generator(), media_type="text/event-stream")
