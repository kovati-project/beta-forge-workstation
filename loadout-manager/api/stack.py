"""Docker stack management API endpoints."""

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime
from typing import AsyncIterator, Dict, List, Optional, Tuple
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
import docker

try:
    from config import COMPOSE_FILES, GPU_ASSIGNMENT, SERVICE_MAP, SERVICE_PROFILES
except ImportError:
    from ..config import COMPOSE_FILES, GPU_ASSIGNMENT, SERVICE_MAP, SERVICE_PROFILES

from . import runtime
from . import secrets as secrets_api  # compose invocation (_compose) and COMPOSE_DIR

logger = logging.getLogger(__name__)
router = APIRouter()

try:
    docker_client = docker.from_env()
except:
    docker_client = None

# SQLite for image history
IMAGE_HISTORY_DB = "/data/image_history.db"

# The image each service ran before its last update that changed it, for rollback:
# {service: {"image_id", "image_ref", "recorded_at"}}. /data/loadout-manager is the
# volume compose.loadout.yml persists.
PREVIOUS_IMAGES_PATH = os.getenv(
    "STACK_PREVIOUS_IMAGES_PATH", "/data/loadout-manager/stack-previous-images.json")

_rollback_lock = asyncio.Lock()


def _load_previous() -> Dict[str, Dict]:
    """The recorded previous images; {} when there are none yet. A file that exists
    but cannot be parsed raises, so rollback says so instead of "nothing recorded"."""
    try:
        with open(PREVIOUS_IMAGES_PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{PREVIOUS_IMAGES_PATH} is not a JSON object")
    return data


def _write_previous(data: Dict[str, Dict]) -> None:
    """Atomic: write a temp file in the same directory, then rename over the old one."""
    directory = os.path.dirname(PREVIOUS_IMAGES_PATH) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".stack-previous-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, PREVIOUS_IMAGES_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _record_previous(service: str, image_id: str, image_ref: str) -> None:
    # read-modify-write with no await in between, so it cannot interleave with another one
    data = _load_previous()
    data[service] = {"image_id": image_id, "image_ref": image_ref,
                     "recorded_at": datetime.now().isoformat()}
    _write_previous(data)


def _clear_previous(service: str) -> None:
    data = _load_previous()
    if data.pop(service, None) is not None:
        _write_previous(data)


def _init_db():
    """Initialize image history database."""
    try:
        conn = sqlite3.connect(IMAGE_HISTORY_DB)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS image_history (
                service TEXT,
                digest TEXT,
                pulled_at TIMESTAMP,
                is_current BOOLEAN
            )
        """)
        conn.commit()
        conn.close()
    except:
        pass


def _store_image_digest(service: str, digest: str):
    """Store image digest history."""
    try:
        _init_db()
        conn = sqlite3.connect(IMAGE_HISTORY_DB)
        
        # Mark previous as not current
        conn.execute(
            "UPDATE image_history SET is_current = 0 WHERE service = ? AND is_current = 1",
            (service,)
        )
        
        # Insert new
        conn.execute(
            "INSERT INTO image_history (service, digest, pulled_at, is_current) VALUES (?, ?, ?, 1)",
            (service, digest, datetime.now().isoformat())
        )
        
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Failed to store image digest: {e}")


@router.get("/stack/images")
async def list_stack_images() -> Dict:
    """List current Docker images and their digests."""
    if not docker_client:
        return {"images": []}
    
    try:
        images = []
        try:
            previous = _load_previous()
        except (OSError, ValueError):
            previous = {}
        containers = docker_client.containers.list(all=True)
        
        seen = set()
        for container in containers:
            # The reference the container was started with (e.g. v0.23.0), not
            # tags[0], which is arbitrary when one image id carries many tags (#135)
            ref = container.attrs.get("Config", {}).get("Image") or "unknown"
            key = (ref, container.image.id)
            if key in seen:
                continue
            seen.add(key)

            try:
                entry = runtime.find_service(container.name)
            except Exception:
                entry = None
            rec = previous.get((entry or {}).get("name") or container.name) or {}
            images.append({
                "service": container.name,
                "image": ref,
                "digest": container.image.id,
                "previous_digest": rec.get("image_id"),
            })
        
        return {"images": images}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _is_gpu_service(name: str) -> bool:
    """GPU or profile-gated services are owned by the loadout (profiles.yaml):
    which of them runs, and with what GPU split, is decided by the active
    loadout. A bare `compose up` would start them regardless and can contend for
    VRAM with the active one, so the update never `up`s them."""
    return name in GPU_ASSIGNMENT or name in SERVICE_PROFILES


async def _stream_cmd(argv: List[str], result: Dict) -> AsyncIterator[str]:
    """Run argv, yield its output lines as they arrive, put the exit code in
    result["rc"]. If the consumer goes away mid-run (client disconnect), the
    process is killed."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError as e:
        result["rc"] = 127
        yield str(e)
        return
    try:
        async for line in proc.stdout:
            text = line.decode("utf-8", errors="ignore").strip()
            if text:
                yield text
        result["rc"] = await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()


async def _running_image(container: str) -> Optional[Tuple[str, str]]:
    """(image id, image reference) of a container, or None if docker cannot say."""
    rc, out = await secrets_api._run(
        ["docker", "inspect", "--format", "{{.Image}} {{.Config.Image}}", container])
    parts = out.split()
    if rc != 0 or len(parts) != 2:
        return None
    return parts[0], parts[1]


async def _remember_previous(name: str, before: Optional[Tuple[str, str]]) -> Optional[str]:
    """After a service was applied, keep the image it ran before as the rollback
    target, unless the update did not change the image (then the older record, if
    any, still describes the real previous image). Returns a note for the stream
    when the rollback target could not be recorded."""
    if before is None:
        return f"Note: {name}: could not read its previous image, so it cannot be rolled back"
    image_id, image_ref = before
    rc, out = await secrets_api._run(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref])
    if rc == 0 and out.strip() == image_id:
        return None  # same image: nothing to roll back to
    try:
        _record_previous(name, image_id, image_ref)
    except (OSError, ValueError) as e:
        return f"Note: {name}: could not record its previous image ({e}); it cannot be rolled back"
    return None


def _sse(text: str) -> str:
    return f"data: {text}\n\n"


@router.post("/stack/update")
async def update_all_services():
    """Pull the latest images, then apply them (SSE stream).

    1. `docker compose pull` for every stack, with the same compose dir,
       --env-file and --project-directory the rest of the API uses.
    2. For each service that is RUNNING and is not a GPU/profile service,
       `up -d --no-deps <service>`: compose recreates it only if its image
       changed. Stopped services are left stopped. GPU and profile services are
       skipped with a message: the loadout brings them up, so activate the
       current loadout again to move them onto the new images.

    The response is a stream, so it is HTTP 200 once it starts; the last line
    says whether anything failed ("Update finished with N error(s)").
    """
    if not docker_client:
        raise HTTPException(status_code=503, detail="Docker not available")

    async def event_generator():
        errors: List[str] = []
        pulled: List[str] = []
        try:
            for compose_file in sorted(set(COMPOSE_FILES.values())):
                if not (secrets_api.COMPOSE_DIR / compose_file).exists():
                    errors.append(f"{compose_file}: not found in {secrets_api.COMPOSE_DIR}")
                    yield _sse(f"ERROR: {compose_file} not found in {secrets_api.COMPOSE_DIR}")
                    continue
                yield _sse(f"Pulling images from {compose_file}...")
                result: Dict = {}
                # --ignore-buildable: locally built images (minio) have nothing to pull
                argv = secrets_api._compose(compose_file) + ["pull", "--ignore-buildable"]
                async for line in _stream_cmd(argv, result):
                    yield _sse(line)
                if result.get("rc") != 0:
                    errors.append(f"{compose_file}: pull failed (exit {result.get('rc')})")
                    yield _sse(f"ERROR: pull failed for {compose_file} (exit {result.get('rc')}); not applying it")
                    continue
                pulled.append(compose_file)
                yield _sse(f"✓ Pulled images from {compose_file}")

            skipped = [n for n, f in COMPOSE_FILES.items() if f in pulled and _is_gpu_service(n)]
            if skipped:
                yield _sse("Skipped GPU/loadout services (the loadout brings them up; activate the "
                           "current loadout again to run them on the new images): "
                           + ", ".join(sorted(skipped)))

            for name, compose_file in sorted(COMPOSE_FILES.items(), key=lambda kv: (kv[1], kv[0])):
                if compose_file not in pulled or _is_gpu_service(name):
                    continue
                svc = SERVICE_MAP.get(name, name)
                rc, out = await secrets_api._run(
                    secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc])
                if rc != 0:
                    errors.append(f"{name}: could not check whether it is running")
                    yield _sse(f"ERROR: {name}: could not check whether it is running: {out[-300:]}")
                    continue
                if not out:
                    continue  # stopped: left stopped, it starts on the new image
                before = await _running_image(out.splitlines()[0])
                rc, out = await secrets_api._run(
                    secrets_api._compose(compose_file) + ["up", "-d", "--no-deps", svc])
                if rc != 0:
                    errors.append(f"{name}: up failed (exit {rc})")
                    yield _sse(f"ERROR: {name}: up -d failed (exit {rc}): {out[-300:]}")
                else:
                    yield _sse(f"✓ {name} is up to date")
                    note = await _remember_previous(name, before)
                    if note:
                        yield _sse(note)
        except Exception as e:
            logger.exception("stack update failed")
            errors.append(str(e))
            yield _sse(f"ERROR: {e}")

        if errors:
            yield _sse(f"Update finished with {len(errors)} error(s): " + "; ".join(errors))
        else:
            yield _sse("Update complete")

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/stack/rollback/{service}")
async def rollback_service(service: str) -> Dict:
    """Put a service back on the image it ran before the last update that changed it.

    /api/stack/update records that image (id and compose image reference) per
    service. Rollback tags the recorded id back onto the reference and recreates
    the service from it (`up -d --no-deps --force-recreate`; nothing is pulled).

    404 unknown service, or no previous image recorded; 409 for GPU/loadout
    services (the loadout owns them), and when the
    recorded image is no longer on this host (pruned); 502 when docker or compose
    fails or the service is not running afterwards.
    """
    try:
        entry = runtime.find_service(service)
    except Exception:
        entry = None
    name = entry["name"] if entry else service
    if name not in COMPOSE_FILES:
        raise HTTPException(status_code=404, detail=f"Service {service} not found")
    if _is_gpu_service(name) or (entry and runtime.is_gpu_service(entry)):
        raise HTTPException(
            status_code=409,
            detail=f"{name} is a GPU/loadout service; the active loadout owns it. Roll back its "
                   f"image on the host, then activate the loadout again")

    try:
        rec = _load_previous().get(name)
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=500, detail=f"Cannot read the recorded previous images: {e}")
    if not rec or not rec.get("image_id") or not rec.get("image_ref"):
        raise HTTPException(
            status_code=404,
            detail=f"No previous image is recorded for {name}: POST /api/stack/update has not "
                   f"replaced its image since recording was added")
    image_id, image_ref = rec["image_id"], rec["image_ref"]

    async with _rollback_lock:
        rc, out = await secrets_api._run(["docker", "image", "inspect", "--format", "{{.Id}}", image_id])
        if rc != 0:
            raise HTTPException(
                status_code=409,
                detail=f"The previous image of {name} ({image_id[:19]}) is no longer on this host "
                       f"(removed or pruned), so it cannot be restored: {out[-200:]}")
        rc, out = await secrets_api._run(["docker", "tag", image_id, image_ref])
        if rc != 0:
            raise HTTPException(status_code=502,
                                detail=f"docker tag {image_ref} failed (exit {rc}): {out[-300:]}")
        compose_file = COMPOSE_FILES[name]
        svc = SERVICE_MAP.get(name, name)
        rc, out = await secrets_api._run(
            secrets_api._compose(compose_file) + ["up", "-d", "--no-deps", "--force-recreate", svc])
        if rc != 0:
            raise HTTPException(
                status_code=502,
                detail=f"{image_ref} was re-tagged but recreating {name} failed (exit {rc}): "
                       f"{out[-300:]}")
        rc, out = await secrets_api._run(
            secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc])
        if rc != 0 or not out:
            raise HTTPException(
                status_code=502,
                detail=f"{name} was recreated from the previous image but is not running; "
                       f"see its logs (GET /api/operations/logs?service={name})")
        try:
            _clear_previous(name)
        except (OSError, ValueError) as e:
            logger.warning("rolled back %s but could not clear its record: %s", name, e)

    return {"status": "rolled back", "service": name, "image": image_ref, "image_id": image_id}
