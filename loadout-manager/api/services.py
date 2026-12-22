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
import yaml
from concurrent.futures import ThreadPoolExecutor
from fastapi import APIRouter, HTTPException, Request

logger = logging.getLogger(__name__)

try:
    from config import (SERVICE_MAP, PORT_MAP, COMPOSE_FILES, SERVICE_PROFILES,
                        COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT,
                        BATCH_SERVICES, SECRETS_REQUIRED)
except ImportError:
    from ..config import (SERVICE_MAP, PORT_MAP, COMPOSE_FILES, SERVICE_PROFILES,
                          COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT,
                          BATCH_SERVICES, SECRETS_REQUIRED)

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


def _missing_secrets(service_name: str) -> list:
    """Return list of required-but-missing secret keys for a service."""
    required = SECRETS_REQUIRED.get(service_name, [])
    if not required:
        return []
    if not _ENV_FILE.exists():
        return required
    env_vars: dict = {}
    try:
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env_vars[k.strip()] = v.strip()
    except Exception:
        return required
    return [k for k in required if not env_vars.get(k)]

try:
    docker_client = docker.from_env()
except Exception as e:
    docker_client = None
    print(f"Warning: Docker client not available: {e}")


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
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=_active_profile_env() if subcommand == "up" else None,
    )
    stdout, _ = await proc.communicate()
    output = stdout.decode(errors="replace") if stdout else ""
    for line in output.splitlines():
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
# admitted by the gates), and then with the switch slot held so a switch cannot
# run underneath it. Anything else is refused and pointed at /activate.
#
# One exception: services in VRAM_GATED_SERVICES (whisper-stt) belong to no
# profile and are controlled here directly. Stop is always allowed (it only
# frees VRAM); start is allowed when NVML shows room for the service's
# footprint on its GPU(s), checked with the switch slot held.

def _env_gb(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if value <= 0:
        logger.warning("Ignoring invalid %s=%r; using %g", name, raw, default)
        return default
    return value


# UI service name -> GiB of VRAM it needs free on each of its GPUs
# (config.GPU_ASSIGNMENT) to be started. whisper-stt: faster-whisper large-v3 at
# int8_float16 is ~1.6 GB plus working memory (compose.voice.yml); 2 GB is an
# estimate, not a measurement. Override with WHISPER_VRAM_GB.
VRAM_GATED_SERVICES: Dict[str, float] = {"whisper-stt": _env_gb("WHISPER_VRAM_GB", 2.0)}

_compose_gpu_cache: tuple = (None, frozenset())


def _compose_service(name: str) -> str:
    """The compose service key for a UI service name."""
    return COMPOSE_SERVICE_NAME.get(name, SERVICE_MAP.get(name, name))


def _compose_gpu_services() -> Set[str]:
    """Compose services that reserve specific GPUs (``device_ids`` under
    deploy.resources.reservations.devices) in any docker/compose.*.yml.
    ``count: all`` monitoring/exporter entries are deliberately not included:
    they do not hold VRAM."""
    found: Set[str] = set()
    for path in sorted(_COMPOSE_DIR.glob("compose.*.yml")):
        try:
            doc = yaml.safe_load(path.read_text()) or {}
        except Exception as e:
            logger.warning("GPU gate: cannot read %s: %s", path, e)
            continue
        for svc, spec in (doc.get("services") or {}).items():
            devices = ((((spec or {}).get("deploy") or {}).get("resources") or {})
                       .get("reservations") or {}).get("devices") or []
            if any(d.get("device_ids") for d in devices if isinstance(d, dict)):
                found.add(svc)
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
        _compose_gpu_cache = (sig, frozenset(_compose_gpu_services()))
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


def _gpu_gate(name: str):
    """Refuse (409) a GPU service outside the active profile, or while a switch
    is running. Returns the main module when the switch slot was claimed (the
    caller must release it with _release_gate), None for a non-GPU service."""
    lm = _loadout_main()
    if lm is None:
        raise HTTPException(status_code=503, detail="Loadout state unavailable; cannot verify GPU safety")
    try:
        profiles = lm.load_profiles()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Cannot read profiles.yaml: {e}")
    svc = _compose_service(name)
    gpu = _gpu_services(profiles)
    if svc not in gpu and name not in gpu:
        return None

    active = lm.state["active_profile"]
    members = set(((profiles.get(active) or {}).get("services")) or []) if active else set()
    if svc not in members:
        owners = sorted(n for n, p in profiles.items() if svc in ((p or {}).get("services") or []))
        hint = (f"Activate a loadout that includes it with POST /activate/<profile> "
                f"({', '.join(owners)})" if owners else "Use POST /activate/<profile>")
        raise HTTPException(
            status_code=409,
            detail=(f"{name} uses GPUs and is only managed through loadouts"
                    + (f" (active profile: {active})" if active else " (no active profile)")
                    + f". {hint}."))
    if not lm._claim_switch():
        raise HTTPException(status_code=409, detail="Profile switch in progress")
    return lm


def _vram_refusal(name: str, telemetry: Dict) -> Optional[str]:
    """Why ``name`` cannot start for lack of VRAM, or None. Fails closed: GPUs
    that cannot be read are a refusal, not a pass."""
    need = VRAM_GATED_SERVICES[name]
    wanted = sorted(GPU_ASSIGNMENT.get(name, []))
    if not telemetry.get("available"):
        return (f"Cannot verify VRAM for {name}: GPU telemetry unavailable "
                f"({telemetry.get('error')})")
    by_index = {g["index"]: g for g in telemetry["gpus"]}
    missing = [i for i in wanted if i not in by_index]
    if missing:
        return f"GPU(s) {missing} used by {name} are not visible"
    short = [(i, by_index[i]["vram_free_gb"]) for i in wanted
             if by_index[i]["vram_free_gb"] < need]
    if short:
        detail = ", ".join(f"GPU{i} {free:.1f}GB free" for i, free in short)
        return (f"Insufficient VRAM for {name}: {detail}, {need:g}GB needed. "
                f"The active loadout leaves no room; switch to a smaller one "
                f"(POST /activate/<profile>) or stop it first")
    return None


async def _vram_gate(name: str):
    """Start gate for a VRAM_GATED_SERVICES member. Claims the switch slot (a
    switch cannot run underneath the start, nor start while one runs), then
    refuses with 409 unless the GPU has room. Returns the main module for
    _release_gate. An already-running container passes: it holds its VRAM
    already, so free memory says nothing about it."""
    lm = _loadout_main()
    if lm is None:
        raise HTTPException(status_code=503, detail="Loadout state unavailable; cannot verify GPU safety")
    if not lm._claim_switch():
        raise HTTPException(status_code=409, detail="Profile switch in progress")
    try:
        existing = _sdk_find(SERVICE_MAP[name])
        if existing is not None and existing.status == "running":
            return lm
        telemetry = await asyncio.to_thread(lm.get_gpu_telemetry)
        reason = _vram_refusal(name, telemetry)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
    except BaseException:
        _release_gate(lm)
        raise
    return lm


def _release_gate(lm) -> None:
    if lm is not None:
        lm.state["switching"] = False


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


def _get_container(name: str):
    """Get Docker container by service name."""
    if not docker_client:
        raise HTTPException(status_code=503, detail="Docker not available")
    
    docker_name = SERVICE_MAP.get(name)
    if not docker_name:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    
    container = _find_exact(docker_client.containers.list(all=True), docker_name)
    
    if not container:
        raise HTTPException(status_code=404, detail=f"Container for {name} not found")
    
    return container


def _get_uptime(container) -> int:
    """Calculate container uptime in seconds."""
    if container.status != 'running':
        return 0
    try:
        started = datetime.fromisoformat(
            container.attrs['State']['StartedAt'].replace('Z', '+00:00')
        )
        return int((datetime.now(started.tzinfo) - started).total_seconds())
    except:
        return 0


# A running container is not proof the service works: whisper-stt's own
# /health does not load a model, so it stays "healthy" while every
# transcription fails (#246). A functional probe turns running into degraded.
# A container younger than this may still be loading, so it is not degraded yet.
_PROBE_GRACE_SECONDS = 30


async def _functional_status(name: str, status: str, uptime: int):
    """(status, detail): "running" becomes "degraded" when the service's
    functional probe fails. Stopped and other states pass through untouched."""
    if name != "whisper-stt" or status != "running":
        return status, None
    try:
        from . import voice
    except ImportError:
        import api.voice as voice
    try:
        ok, detail = await voice.probe_whisper()
    except Exception as e:  # a probe bug must not break the service list
        logger.warning("whisper probe error: %s", e)
        return status, None
    if ok is False and uptime >= _PROBE_GRACE_SECONDS:
        return "degraded", detail
    return status, None


@router.get("/services")
async def list_services() -> Dict:
    """List all managed services with their status."""
    result = {}
    
    if not docker_client:
        return result
    
    containers = docker_client.containers.list(all=True)
    
    _status_map = {"exited": "stopped", "created": "stopped", "dead": "error", "removing": "stopping"}

    by_name = {_container_name(c): c for c in containers}

    for svc_name, docker_name in SERVICE_MAP.items():
        container = by_name.get(docker_name)
        raw_status = container.status if container else "exited"

        status = _status_map.get(raw_status, raw_status)
        uptime = _get_uptime(container) if container else 0
        status, detail = await _functional_status(svc_name, status, uptime)

        result[svc_name] = {
            "status": status,
            "status_detail": detail,
            "port": PORT_MAP.get(svc_name),
            "image": container.attrs.get("Config", {}).get("Image") if container else None,
            "uptime_seconds": uptime,
            "compose_file": COMPOSE_FILES.get(svc_name),
            "gpus": GPU_ASSIGNMENT.get(svc_name, []),
        }
    
    return result


@router.get("/services/{name}")
async def get_service(name: str) -> Dict:
    """Get details for a specific service."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    
    container = _get_container(name)
    
    _status_map = {"exited": "stopped", "created": "stopped", "dead": "error", "removing": "stopping"}
    uptime = _get_uptime(container)
    status, detail = await _functional_status(
        name, _status_map.get(container.status, container.status), uptime)
    return {
        "name": name,
        "status": status,
        "status_detail": detail,
        "port": PORT_MAP.get(name),
        "image": container.attrs.get("Config", {}).get("Image"),
        "image_id": container.image.id,
        "uptime_seconds": uptime,
        "compose_file": COMPOSE_FILES.get(name),
        "gpus": GPU_ASSIGNMENT.get(name, []),
    }


def _sdk_find(docker_name: str):
    """Return the container object for docker_name, or None."""
    if not docker_client:
        return None
    return _find_exact(docker_client.containers.list(all=True), docker_name)


@router.post("/services/{name}/start")
async def start_service(name: str) -> Dict:
    """Start a service via Docker SDK (fast, no path-resolution issues).
    Falls back to docker compose only when the container doesn't exist yet.
    GPU services are refused unless they belong to the active profile
    (whisper-stt: unless its GPU has room)."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    if not docker_client:
        raise HTTPException(status_code=503, detail="Docker not available")
    gate = await _vram_gate(name) if name in VRAM_GATED_SERVICES else _gpu_gate(name)
    try:
        return await _start(name)
    finally:
        _release_gate(gate)


async def _start(name: str) -> Dict:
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
            hint = "Run: bash scripts/init-secrets.sh"
        raise HTTPException(
            status_code=424,
            detail=(
                f"Cannot start {name}: secrets not initialized. "
                f"Missing in docker/.env: {', '.join(missing)}. "
                f"{hint}"
            ),
        )

    docker_name = SERVICE_MAP[name]
    container = _sdk_find(docker_name)

    if container:
        try:
            await asyncio.to_thread(container.start)
            # Batch jobs exit immediately by design — skip liveness check
            if name not in BATCH_SERVICES:
                await asyncio.sleep(2)
                await asyncio.to_thread(container.reload)
                if container.status == "exited":
                    logs = await asyncio.to_thread(
                        lambda: container.logs(tail=30).decode("utf-8", errors="ignore")
                    )
                    raise HTTPException(status_code=500, detail=logs.strip() or "Container exited immediately")
            return {"status": "starting", "service": name}
        except HTTPException:
            raise
        except docker.errors.APIError as e:
            raise HTTPException(status_code=500, detail=e.explanation or str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # Container has never been created — fall back to compose to create + start it.
    compose_file = COMPOSE_FILES.get(name)
    if not compose_file:
        raise HTTPException(status_code=400, detail=f"No compose file for {name}")
    svc = _compose_service(name)
    profile = SERVICE_PROFILES.get(name)
    rc, output = await _compose(compose_file, "up", "-d", "--no-deps", svc, profile=profile)

    # Recover from "container name already in use" — orphan from a prior failed attempt
    if rc != 0 and "container name" in output and "already in use" in output:
        try:
            orphan = _sdk_find(docker_name)
            if orphan is None:
                raise docker.errors.NotFound(docker_name)
            if orphan.status != "running":
                await asyncio.to_thread(orphan.remove, force=True)
                logger.warning("Removed orphan container %s, retrying compose up", docker_name)
                rc, output = await _compose(compose_file, "up", "-d", "--no-deps", svc, profile=profile)
        except docker.errors.NotFound:
            pass

    if rc != 0:
        raise HTTPException(status_code=500, detail=output.strip() or f"docker compose up failed (exit {rc})")
    return {"status": "starting", "service": name}


@router.post("/services/{name}/stop")
async def stop_service(name: str) -> Dict:
    """Stop a service via Docker SDK. GPU services are refused unless they
    belong to the active profile; whisper-stt is always stoppable."""
    if name not in SERVICE_MAP:
        raise HTTPException(status_code=404, detail=f"Service {name} not found")
    if not docker_client:
        raise HTTPException(status_code=503, detail="Docker not available")
    gate = None if name in VRAM_GATED_SERVICES else _gpu_gate(name)
    try:
        return await _stop(name)
    finally:
        _release_gate(gate)


async def _stop(name: str) -> Dict:
    docker_name = SERVICE_MAP[name]
    container = _sdk_find(docker_name)
    if not container:
        raise HTTPException(status_code=404, detail=f"Container '{docker_name}' not found")

    try:
        await asyncio.to_thread(container.stop, timeout=10)
        return {"status": "stopping", "service": name}
    except docker.errors.APIError as e:
        raise HTTPException(status_code=500, detail=e.explanation or str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Upper bound for ?n= (the UI's "Max"). Larger values are rejected with 400, not
# clamped, so a caller never silently gets less than it asked for. 20000 keeps a
# request to a few MB: the Docker log is buffered whole, decoded and split.
# ui/src/components/ServiceCard.jsx offers the same number as "Max".
MAX_LOG_LINES = 20000


@router.get("/services/{name}/logs")
async def get_logs(name: str, n: int = 200, download: bool = False):
    """Get last N log lines for a service (1..MAX_LOG_LINES, else 400).

    ``download=1`` returns the same lines as a text/plain attachment.
    """
    if n < 1 or n > MAX_LOG_LINES:
        raise HTTPException(status_code=400, detail=f"n must be between 1 and {MAX_LOG_LINES}")
    container = _get_container(name)

    try:
        # Blocking Docker SDK call: keep it off the event loop.
        raw = await asyncio.to_thread(lambda: container.logs(tail=n, timestamps=True))
        logs = raw.decode('utf-8', errors='ignore')
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    if download:
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(
            logs, headers={"Content-Disposition": f'attachment; filename="{name}.log"'})
    return {"logs": logs.splitlines()}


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
    streams are open at once; more get 429.
    """
    from fastapi.responses import StreamingResponse

    if tail is not None and (tail < 0 or tail > MAX_LOG_LINES):
        raise HTTPException(status_code=400, detail=f"tail must be between 0 and {MAX_LOG_LINES}")
    # only what the caller asked for: no tail argument means docker's own default (all)
    log_opts = {"tail": tail} if tail is not None else {}

    if _open_log_streams >= MAX_LOG_STREAMS:
        raise HTTPException(status_code=429,
                            detail=f"Too many open log streams (max {MAX_LOG_STREAMS}); close one and retry")
    container = await asyncio.to_thread(_get_container, name)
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
        try:
            job = _log_stream_pool.submit(
                lambda: container.logs(stream=True, follow=True, timestamps=True, **log_opts))
            stream = await asyncio.wrap_future(job)
            job = None
            it = iter(stream)
            while True:
                job = _log_stream_pool.submit(next, it, _end)
                pending = asyncio.wrap_future(job)
                while True:
                    done, _ = await asyncio.wait({pending}, timeout=1.0)
                    if done:
                        break
                    if await request.is_disconnected():
                        return
                line = pending.result()
                job = None
                if line is _end:
                    return
                decoded = line.decode('utf-8', errors='ignore').strip()
                if decoded:
                    yield f"data: {decoded}\n\n"
        except Exception as e:
            yield f"data: Error: {e}\n\n"
        finally:
            close = getattr(stream, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    logger.debug("closing log stream failed", exc_info=True)
            if pending is not None:
                pending.cancel()     # nobody awaits it now; keeps the loop quiet
            if job is not None and not job.done():
                # A thread is still in a blocking read (closing the stream above
                # unblocks it). The slot stays taken until it has returned.
                job.add_done_callback(lambda _f: _release_log_stream())
            else:
                _release_log_stream()

    return StreamingResponse(event_generator(), media_type="text/event-stream")
