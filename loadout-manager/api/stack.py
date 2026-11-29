"""Docker stack management API endpoints."""

import asyncio
import logging
import sqlite3
from datetime import datetime
from typing import AsyncIterator, Dict, List
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
import docker

try:
    from config import COMPOSE_FILES, GPU_ASSIGNMENT, SERVICE_MAP, SERVICE_PROFILES
except ImportError:
    from ..config import COMPOSE_FILES, GPU_ASSIGNMENT, SERVICE_MAP, SERVICE_PROFILES

from . import secrets as secrets_api  # compose invocation (_compose) and COMPOSE_DIR

logger = logging.getLogger(__name__)
router = APIRouter()

try:
    docker_client = docker.from_env()
except:
    docker_client = None

# SQLite for image history
IMAGE_HISTORY_DB = "/data/image_history.db"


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

            images.append({
                "service": container.name,
                "image": ref,
                "digest": container.image.id,
                "previous_digest": None,  # Placeholder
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


def _sse(text: str) -> str:
    return f"data: {text}\n\n"


# Edge services are applied after everything else. SELF_CUTTING ones also break
# the connection the update stream is delivered on, so they go last and detached.
APPLY_LAST = ("authentik", "caddy")
SELF_CUTTING = {"caddy"}
_DETACHED: set = set()   # strong refs so detached apply tasks are not garbage collected


def _apply_rank(name: str) -> int:
    return 1 + APPLY_LAST.index(name) if name in APPLY_LAST else 0


async def _apply_service(name: str, compose_file: str):
    """Recreate one service if its image changed (only if it is running).
    Returns (stream lines, error text or None)."""
    svc = SERVICE_MAP.get(name, name)
    rc, out = await secrets_api._run(
        secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc])
    if rc != 0:
        return ([f"ERROR: {name}: could not check whether it is running: {out[-300:]}"],
                f"{name}: could not check whether it is running")
    if not out:
        return [], None  # stopped: left stopped, it starts on the new image
    rc, out = await secrets_api._run(
        secrets_api._compose(compose_file) + ["up", "-d", "--no-deps", svc],
        env=secrets_api.active_profile_env())
    if rc != 0:
        return ([f"ERROR: {name}: up -d failed (exit {rc}): {out[-300:]}"],
                f"{name}: up failed (exit {rc})")
    return [f"✓ {name} is up to date"], None


@router.post("/stack/update")
async def update_all_services():
    """Pull the latest images, then apply them (SSE stream).

    1. `docker compose pull` for every stack, with the same compose dir,
       --env-file and --project-directory the rest of the API uses.
    2. For each service that is RUNNING and is not a GPU/profile service,
       `up -d --no-deps <service>`: compose recreates it only if its image
       changed. Authentik and then Caddy are applied last, Caddy detached from
       the client connection, because recreating Caddy drops this stream. Stopped services are left stopped. GPU and profile services are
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

            todo = [(n, f) for n, f in COMPOSE_FILES.items() if f in pulled and not _is_gpu_service(n)]
            todo.sort(key=lambda nf: (_apply_rank(nf[0]), nf[1], nf[0]))
            for name, compose_file in todo:
                if name in SELF_CUTTING:
                    # Recreating Caddy drops the very connection this stream
                    # travels over (the UI reaches the API through Caddy). Run it
                    # detached and shielded so a dropped client cannot cancel the
                    # apply half way, and say so before it happens.
                    yield _sse(f"Applying {name} last: this connection may drop while it restarts; "
                               f"the update continues on the server.")
                    task = asyncio.ensure_future(_apply_service(name, compose_file))
                    _DETACHED.add(task)
                    task.add_done_callback(_DETACHED.discard)
                    try:
                        msgs, err = await asyncio.shield(task)
                    except asyncio.CancelledError:
                        logger.warning("client went away while %s was being applied; "
                                       "the apply continues detached", name)
                        raise
                else:
                    msgs, err = await _apply_service(name, compose_file)
                for m in msgs:
                    yield _sse(m)
                if err:
                    errors.append(err)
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
    """Rollback a service to previous image."""
    if service not in COMPOSE_FILES:
        raise HTTPException(status_code=404, detail=f"Service {service} not found")
    
    return {
        "status": "rolling back",
        "service": service,
    }
