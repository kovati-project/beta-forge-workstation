"""Storage and data management API endpoints."""

import asyncio
import io
import logging
import os
import shutil
from datetime import datetime
from typing import Dict, Iterator, List, Optional, Tuple
from fastapi import APIRouter, HTTPException
from pathlib import Path

try:
    from config import DATA_DIR, MINIO_ENDPOINT, POSTGRES_HOST, QDRANT_URL
except ImportError:
    from ..config import DATA_DIR, MINIO_ENDPOINT, POSTGRES_HOST, QDRANT_URL
from .env_number import env_number
from .envfile import read_env
from . import services as services_api

logger = logging.getLogger(__name__)

router = APIRouter()


def _credential(env_key: str, dotenv_key: str, default: str = "") -> str:
    """An explicit environment variable, else the value in docker/.env.

    The container gets docker/.env mounted (ENV_FILE), not its values as
    environment variables, so credentials are read from the file.
    """
    value = os.getenv(env_key)
    if value:
        return value
    env_file = Path(os.getenv("ENV_FILE", "/compose/.env"))
    return read_env(env_file).get(dotenv_key) or default


try:
    from minio import Minio
except ImportError as e:
    print(f"Warning: MinIO not available: {e}")
    Minio = None

_minio_cache: Dict = {}


def _minio():
    """A MinIO client with the credentials docker/compose.storage.yml gives the
    minio container, read now: rotating MINIO_ROOT_PASSWORD from the Secrets
    page must not leave a client with the old password (every call failing,
    buckets shown empty) until a restart (#285). One client per credential."""
    if Minio is None:
        return None
    access = os.getenv("MINIO_ACCESS_KEY", "admin")
    secret = _credential("MINIO_SECRET_KEY", "MINIO_ROOT_PASSWORD")
    key = (MINIO_ENDPOINT, access, secret)
    client = _minio_cache.get(key)
    if client is None:
        try:
            client = Minio(MINIO_ENDPOINT, access_key=access, secret_key=secret, secure=False)
        except Exception as e:
            print(f"Warning: MinIO client could not be created: {e}")
            return None
        _minio_cache.clear()
        _minio_cache[key] = client
    return client

try:
    import psutil
    _have_psutil = True
except ImportError:
    _have_psutil = False

try:
    import psycopg2
    _have_psycopg2 = True
except ImportError:
    _have_psycopg2 = False

import httpx
from urllib.parse import quote

from .vectors import _COLLECTION_RE as _QDRANT_COLLECTION_RE


def _fmt(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


# Filesystems that are not storage: kernel/pseudo, overlay and tmpfs-likes.
_PSEUDO_FSTYPES = frozenset({
    "", "overlay", "tmpfs", "devtmpfs", "ramfs", "proc", "sysfs", "nsfs", "cgroup", "cgroup2",
    "devpts", "mqueue", "debugfs", "tracefs", "securityfs", "pstore", "bpf", "configfs",
    "fusectl", "autofs", "binfmt_misc", "hugetlbfs", "rpc_pipefs", "squashfs", "efivarfs",
    "selinuxfs", "fuse.lxcfs", "fuse.gvfsd-fuse",
})


def _is_real_partition(part) -> bool:
    """A directory mount backed by a real block device (/dev/...) with a storage
    fstype. Bind-mounted single files (/usr/bin/nvidia-cuda-mps-control) report
    their backing device too, so a non-directory mountpoint is dropped."""
    if part.fstype in _PSEUDO_FSTYPES:
        return False
    if not str(part.device).startswith("/dev/"):
        return False
    return os.path.isdir(part.mountpoint)


def _get_partitions() -> List[Dict]:
    """Return disk partitions with usage stats."""
    if not _have_psutil:
        try:
            stat = shutil.disk_usage(DATA_DIR)
            return [{
                "device": "unknown",
                "mountpoint": str(DATA_DIR),
                "fstype": "unknown",
                "total": stat.total,
                "used": stat.used,
                "free": stat.free,
                "percent": round(stat.used / stat.total * 100, 1) if stat.total else 0,
                "total_human": _fmt(stat.total),
                "used_human": _fmt(stat.used),
                "free_human": _fmt(stat.free),
            }]
        except Exception:
            return []

    result = []
    seen = set()
    for part in psutil.disk_partitions(all=True):
        if not _is_real_partition(part) or part.device in seen:   # one entry per device
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            seen.add(part.device)
            result.append({
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total": usage.total,
                "used": usage.used,
                "free": usage.free,
                "percent": round(usage.percent, 1),
                "total_human": _fmt(usage.total),
                "used_human": _fmt(usage.used),
                "free_human": _fmt(usage.free),
            })
        except Exception:
            continue
    return result


def _mountpoint_for(path: str, partitions: List[Dict]) -> str:
    """Find the best-matching mountpoint for a given path."""
    best = ""
    for p in partitions:
        mp = p["mountpoint"]
        if path.startswith(mp) and len(mp) > len(best):
            best = mp
    return best or "/"


def _get_minio_collections(partitions: List[Dict]) -> List[Dict]:
    minio_client = _minio()
    if not minio_client:
        return []
    try:
        buckets = minio_client.list_buckets()
        result = []
        for bucket in buckets:
            size = 0
            count = 0
            try:
                for obj in minio_client.list_objects(bucket.name, recursive=True):
                    size += obj.size or 0
                    count += 1
            except Exception:
                pass
            result.append({
                "name": bucket.name,
                "object_count": count,
                "size_bytes": size,
                "size_human": _fmt(size),
                "created": bucket.creation_date.isoformat() if bucket.creation_date else None,
                "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
            })
        return result
    except Exception:
        return []


async def _get_qdrant_collections(partitions: List[Dict]) -> List[Dict]:
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{QDRANT_URL}/collections")
            data = resp.json()
            collections = data.get("result", {}).get("collections", [])
            result = []
            for col in collections:
                name = col.get("name", "")
                points = 0
                vectors_config = None
                try:
                    info_resp = await client.get(f"{QDRANT_URL}/collections/{name}")
                    info = info_resp.json().get("result", {})
                    points = info.get("points_count", 0)
                    vectors_config = info.get("config", {}).get("params", {}).get("vectors", None)
                except Exception:
                    pass
                result.append({
                    "name": name,
                    "points_count": points,
                    "vectors_config": vectors_config,
                    "size_bytes": 0,
                    "size_human": "—",
                    "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
                })
            return result
    except Exception:
        return []


def _postgres_port() -> int:
    return env_number("POSTGRES_PORT", 5432, minimum=1, maximum=65535, integer=True)


def _get_postgres_collections(partitions: List[Dict]) -> List[Dict]:
    if not _have_psycopg2:
        return []
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            port=_postgres_port(),
            user=os.getenv("POSTGRES_USER", "admin"),
            password=_credential("POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD"),
            database="postgres",
            connect_timeout=2,
        )
        cur = conn.cursor()
        cur.execute(
            "SELECT datname, pg_database_size(datname) FROM pg_database "
            "WHERE datistemplate = false ORDER BY datname"
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()
        mp = _mountpoint_for(str(DATA_DIR), partitions)
        return [
            {
                "name": row[0],
                "size_bytes": row[1] or 0,
                "size_human": _fmt(row[1] or 0),
                "mountpoint": mp,
            }
            for row in rows
        ]
    except Exception:
        return []


def _get_filesystem_collections(partitions: List[Dict]) -> List[Dict]:
    result = []
    for name in ("models", "datasets", "checkpoints", "backups"):
        dir_path = DATA_DIR / name
        size = 0
        if dir_path.exists():
            try:
                size = sum(f.stat().st_size for f in dir_path.rglob("*") if f.is_file())
            except Exception:
                pass
        result.append({
            "name": name,
            "path": str(dir_path),
            "browsable": name in READABLE_ROOTS,
            "size_bytes": size,
            "size_human": _fmt(size) if size else "0 B",
            "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
        })
    return result


def _under_data(path: str, *, follow_symlinks: bool = True) -> Path:
    """``path`` (relative to DATA_DIR, or absolute) as a path inside DATA_DIR.

    ``DATA_DIR / path`` alone is not a confinement: an absolute ``path``
    replaces DATA_DIR (``/compose/.env``) and ``..`` climbs out of it. The
    path is normalised and, by default, symlinks are resolved too, so a link
    under /data cannot point the caller elsewhere. With ``follow_symlinks``
    False only the parent is resolved, so the entry itself (possibly a link)
    is what is returned.
    """
    root = DATA_DIR.resolve()
    candidate = Path(os.path.normpath(DATA_DIR / path))
    real = candidate.resolve() if follow_symlinks else candidate.parent.resolve() / candidate.name
    if real != root and root not in real.parents:
        raise HTTPException(status_code=400, detail="Path is outside the data directory")
    return real


# What GET /storage/list, /storage/preview and /storage/detail?type=filesystem may
# read: the data directories. Read-only keys and non-admin users reach these
# routes, and the rest of /data holds credentials: backups/ (scripts/backup.sh
# copies docker/.env there), loadout-manager/ (assistant.json, the VPN key,
# alertmanager.yml) and other services' own state. An allowlist, so that a new
# directory under /data is private until somebody adds it here. training/ is what
# the UI's Text LoRA dataset picker browses.
READABLE_ROOTS = ("datasets", "outputs", "models", "checkpoints", "training")

# models/hf-cache and models/whisper are HF_HOME of the model servers
# (compose.inference.yml), where huggingface_hub keeps its login tokens.
HF_TOKEN_FILES = ("token", "stored_tokens")

# Preview counts lines, and one line can be the whole file.
PREVIEW_MAX_BYTES = 256 * 1024


def _is_readable(real: Path) -> bool:
    """Whether ``real``, a path with its symlinks resolved, may be read."""
    root = DATA_DIR.resolve()
    if root not in real.parents:
        return False
    parts = real.relative_to(root).parts
    if parts[0] == "models" and parts[-1] in HF_TOKEN_FILES:
        return False
    return parts[0] in READABLE_ROOTS


def _readable(path: str) -> Path:
    """_under_data for reading: after symlinks are resolved the path must also be
    in a readable directory. DATA_DIR itself passes; _entries filters it."""
    real = _under_data(path)
    if real != DATA_DIR.resolve() and not _is_readable(real):
        # Before any existence check: a refusal does not say what is there.
        raise HTTPException(
            status_code=403,
            detail=f"Only files under {', '.join(READABLE_ROOTS)} can be read through the API")
    return real


def _entries(directory: Path) -> Iterator[Tuple[Path, bool]]:
    """What a listing of ``directory`` shows, as (entry, follow). ``follow`` is
    False for a link that leads nowhere readable: it is described as a link, so
    the listing says nothing about its target."""
    at_root = directory == DATA_DIR.resolve()
    for entry in directory.iterdir():
        if at_root and entry.name not in READABLE_ROOTS:
            continue
        # exists() is False for a dangling or looping link
        yield entry, not entry.is_symlink() or (entry.exists() and _is_readable(entry.resolve()))


@router.get("/storage/summary")
async def get_storage_summary() -> Dict:
    """Get full storage summary: partitions + all collections."""
    # MinIO walks every object, Postgres connects, the filesystem part walks
    # all of /data: worker threads, run alongside the (async) Qdrant query (#274).
    partitions = await asyncio.to_thread(_get_partitions)
    minio, qdrant, postgres, filesystem = await asyncio.gather(
        asyncio.to_thread(_get_minio_collections, partitions),
        _get_qdrant_collections(partitions),
        asyncio.to_thread(_get_postgres_collections, partitions),
        asyncio.to_thread(_get_filesystem_collections, partitions),
    )

    return {
        "partitions": partitions,
        "collections": {
            "minio": minio,
            "qdrant": qdrant,
            "postgres": postgres,
            "filesystem": filesystem,
        },
    }


def _detail_blocking(type: str, name: str, hardware: Dict) -> Dict:
    """The MinIO, Postgres and filesystem branches of GET /storage/detail:
    every object, a DB connection or a recursive walk. Blocking; run in a
    worker thread (#274)."""
    if type == "minio":
        minio_client = _minio()
        if not minio_client:
            raise HTTPException(status_code=503, detail="MinIO unavailable")
        try:
            items = []
            for obj in minio_client.list_objects(name, recursive=True):
                items.append({
                    "name": obj.object_name,
                    "size_human": _fmt(obj.size or 0),
                    "size_bytes": obj.size or 0,
                    "last_modified": obj.last_modified.isoformat() if obj.last_modified else None,
                })
            items.sort(key=lambda x: x["size_bytes"], reverse=True)
            return {
                "type": "minio",
                "name": name,
                "hardware": hardware,
                "items": items,
                "meta": {"object_count": len(items)},
            }
        except Exception as e:
            logger.exception("MinIO error listing bucket %s", name)
            raise HTTPException(status_code=500, detail="MinIO request failed")

    elif type == "postgres":
        if not _have_psycopg2:
            raise HTTPException(status_code=503, detail="psycopg2 not installed")
        try:
            conn = psycopg2.connect(
                host=POSTGRES_HOST,
                port=_postgres_port(),
                user=os.getenv("POSTGRES_USER", "admin"),
                password=_credential("POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD"),
                database=name,
                connect_timeout=2,
            )
            cur = conn.cursor()
            cur.execute(
                "SELECT tablename, pg_total_relation_size(quote_ident(tablename)) "
                "FROM pg_tables WHERE schemaname = 'public' ORDER BY 2 DESC"
            )
            rows = cur.fetchall()
            cur.close()
            conn.close()
            items = [
                {"name": r[0], "size_human": _fmt(r[1] or 0), "size_bytes": r[1] or 0}
                for r in rows
            ]
            return {
                "type": "postgres",
                "name": name,
                "hardware": hardware,
                "items": items,
                "meta": {"table_count": len(items)},
            }
        except Exception as e:
            logger.exception("Postgres error listing database %s", name)
            raise HTTPException(status_code=500, detail="Postgres request failed")

    elif type == "filesystem":
        dir_path = _readable(name)
        if not dir_path.exists():
            raise HTTPException(status_code=404, detail=f"Directory not found: {name}")
        try:
            items = []
            for entry, follow in _entries(dir_path):
                size = 0
                is_dir = follow and entry.is_dir()
                info = entry.stat() if follow else entry.lstat()
                if follow and entry.is_file():
                    size = info.st_size
                elif is_dir:
                    try:
                        size = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                    except Exception:
                        pass
                items.append({
                    "name": entry.name,
                    "is_dir": is_dir,
                    "size_bytes": size,
                    "size_human": _fmt(size) if size else "0 B",
                    "modified": datetime.fromtimestamp(info.st_mtime).isoformat(),
                })
            items.sort(key=lambda x: x["size_bytes"], reverse=True)
            return {
                "type": "filesystem",
                "name": name,
                "hardware": hardware,
                "items": items,
                "meta": {"path": str(dir_path), "item_count": len(items)},
            }
        except Exception:
            # The text names host paths; it goes to the log only (#317).
            logger.exception("Cannot read storage directory %s", name)
            raise HTTPException(status_code=500, detail="Cannot read the storage directory")

    raise HTTPException(status_code=400, detail=f"Unknown type: {type}")


@router.get("/storage/detail")
async def get_storage_detail(type: str, name: str) -> Dict:
    """Get verbose detail for a specific collection."""
    partitions = await asyncio.to_thread(_get_partitions)

    def _hardware_card(mp: str) -> Dict:
        part = next((p for p in partitions if p["mountpoint"] == mp), None)
        if part:
            return {
                "device": part["device"],
                "mountpoint": part["mountpoint"],
                "fstype": part["fstype"],
                "total_human": part["total_human"],
                "used_human": part["used_human"],
                "free_human": part["free_human"],
                "percent": part["percent"],
            }
        return {"device": "—", "mountpoint": mp or "—", "fstype": "—",
                "total_human": "—", "used_human": "—", "free_human": "—", "percent": 0}

    mp = _mountpoint_for(str(DATA_DIR), partitions)

    if type == "qdrant":
        # Same rule as api/vectors.py: the name goes into Qdrant's URL path.
        if not _QDRANT_COLLECTION_RE.fullmatch(name):
            raise HTTPException(status_code=400, detail=f"Invalid collection name: {name!r}")
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{QDRANT_URL}/collections/{quote(name, safe='')}")
                data = resp.json().get("result", {})
                config = data.get("config", {}).get("params", {})
                return {
                    "type": "qdrant",
                    "name": name,
                    "hardware": _hardware_card(mp),
                    "items": [],
                    "meta": {
                        "status": data.get("status"),
                        "points_count": data.get("points_count", 0),
                        "segments_count": data.get("segments_count", 0),
                        "vectors_config": config.get("vectors", None),
                        "distance": config.get("distance", None),
                        "on_disk_payload": config.get("on_disk_payload", None),
                    },
                }
        except Exception as e:
            logger.error("Qdrant unavailable for collection %s: %s", name, e)
            raise HTTPException(status_code=503, detail="Qdrant unavailable")


    if type not in ("minio", "postgres", "filesystem"):
        raise HTTPException(status_code=400, detail=f"Unknown type: {type}")
    return await asyncio.to_thread(_detail_blocking, type, name, _hardware_card(mp))


@router.get("/storage/buckets")
def list_buckets() -> Dict:
    """List all MinIO buckets with sizes."""
    minio_client = _minio()
    if not minio_client:
        return {"buckets": []}
    try:
        buckets = minio_client.list_buckets()
        result = []
        for bucket in buckets:
            size = 0
            try:
                for obj in minio_client.list_objects(bucket.name, recursive=True):
                    size += obj.size
            except Exception:
                pass
            result.append({
                "name": bucket.name,
                "size": size,
                "created": bucket.creation_date.isoformat() if bucket.creation_date else None,
            })
        return {"buckets": result}
    except Exception as e:
        logger.exception("MinIO error listing buckets")
        raise HTTPException(status_code=500, detail="MinIO request failed")


@router.get("/storage/list")
def list_storage(path: str = "") -> Dict:
    """List files in a data directory (READABLE_ROOTS)."""
    try:
        full_path = _readable(path)
        if not full_path.is_dir():
            raise HTTPException(status_code=404, detail="Path not found")
        files = []
        for item, follow in _entries(full_path):
            info = item.stat() if follow else item.lstat()
            files.append({
                "name": item.name,
                "size": info.st_size if follow and item.is_file() else 0,
                "is_dir": follow and item.is_dir(),
                "modified": info.st_mtime,
            })
        return {"files": files, "path": str(full_path)}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Cannot list storage path %r", path)
        raise HTTPException(status_code=500, detail="Cannot list the directory")


@router.get("/storage/preview")
def preview_file(path: str, n: int = 3) -> Dict:
    """Preview the first N lines of a file in a data directory, reading at most
    PREVIEW_MAX_BYTES of it. ``truncated``: that limit cut the answer short."""
    try:
        full_path = _readable(path)
        if not full_path.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        n = max(0, min(n, 200))
        with open(full_path, "rb") as f:
            head = f.read(PREVIEW_MAX_BYTES + 1)
        cut = len(head) > PREVIEW_MAX_BYTES
        lines = []
        i = 0
        truncated = False
        text = io.TextIOWrapper(io.BytesIO(head[:PREVIEW_MAX_BYTES]), encoding="utf-8",
                                errors="ignore")
        for i, line in enumerate(text):
            if i >= n:
                break
            lines.append(line.strip())
        else:
            truncated = cut
        return {"path": path, "lines": lines, "total_lines": i + 1, "truncated": truncated}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Cannot preview storage file %r", path)
        raise HTTPException(status_code=500, detail="Cannot read the file")


# DELETE /storage/file is the dataset/output file manager (DatasetsTab). It may
# only remove things under these /data subdirectories (strictly below: the root
# itself is a mount, never a file). Everything else under /data is the platform's
# own state or somebody's stack: checkpoints (mounted read-only in
# loadout-manager, compose.loadout.yml; nothing in the UI deletes them), models (including the writable models/vllm slot
# store), loadout-manager (api_keys.json, state.json), backups, ...
DELETABLE_ROOTS = ("datasets", "outputs")

# Never deletable, whatever DELETABLE_ROOTS says. This is the fallback that
# still holds when the running containers' mounts cannot be inspected, and it
# keeps a future edit to DELETABLE_ROOTS from exposing them.
DELETE_DENYLIST = ("models/vllm", "loadout-manager")


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _running_mount_sources() -> List[tuple]:
    """(container name, host path) of every writable bind mount of every
    running container except this one. These are the directories somebody is
    writing right now: a training run's dataset, a UI's outputs.

    Read-only mounts (``RW`` false in the Engine API) are skipped: mcp-filesystem
    mounts /data/datasets and /data/outputs ``:ro``, and counting that would make
    every delete a 409 whenever it runs. A missing ``RW`` is treated as writable.

    Docker reports host paths. /data is bind-mounted at the same path here
    (compose.loadout.yml), so they compare directly against DATA_DIR.
    Raises when Docker cannot be asked, and the caller refuses the delete: no
    client (Docker was unreachable when the manager started) means unknown,
    not "no containers" (#440).
    """
    client = services_api.docker_client
    if client is None:
        raise RuntimeError("Docker client not available")
    own_id = os.getenv("HOSTNAME", "")
    out = []
    for c in client.containers.list():           # running only
        name = (c.name or "").lstrip("/")
        if name == "loadout-manager" or (own_id and c.id.startswith(own_id)):
            continue
        for m in (c.attrs or {}).get("Mounts") or []:
            if not m.get("Source"):
                continue
            if m.get("RW") is False:
                continue
            src = Path(m["Source"]).resolve()
            # Host-wide mounts (cadvisor and node-exporter mount /) are not
            # "in use" in any useful sense and would block every delete.
            if src in DATA_DIR.resolve().parents:
                continue
            out.append((name, src))
    return out


def _check_deletable(full_path: Path) -> None:
    """Raise unless ``full_path`` (already resolved inside DATA_DIR, final
    component unresolved) may be deleted."""
    root = DATA_DIR.resolve()
    if full_path == root or full_path.parent == root:
        raise HTTPException(status_code=400, detail="Refusing to delete a top-level data directory")

    for d in DELETE_DENYLIST:
        denied = root / d
        # inside it, or an ancestor that would take it along
        if _is_within(full_path, denied) or _is_within(denied, full_path):
            raise HTTPException(status_code=403, detail=f"Deleting {d} through the API is not allowed")

    if not any(root / r in full_path.parents for r in DELETABLE_ROOTS):
        raise HTTPException(
            status_code=403,
            detail=f"Only files under {', '.join(DELETABLE_ROOTS)} can be deleted through the API")

    try:
        mounts = _running_mount_sources()
    except Exception:
        # The Docker error can name the daemon socket or host (#317).
        logger.exception("Cannot list running containers' mounts; refusing delete of %s", full_path)
        raise HTTPException(status_code=503,
                            detail="Cannot check running containers' mounts, refusing to delete")
    for name, src in mounts:
        # inside a mounted directory, or an ancestor containing one
        if _is_within(full_path, src) or _is_within(src, full_path):
            # src is a host path (#364): log it, name only the container.
            logger.warning("Delete of %s refused: %s is mounted into running container %s",
                           full_path, src, name)
            raise HTTPException(
                status_code=409,
                detail=f"In use: the path is mounted into running container {name}. Stop it first.")


@router.delete("/storage/file")
def delete_file(path: str) -> Dict:
    """Delete a file or directory under datasets/ or outputs/
    that no running container has mounted."""
    try:
        # Not following the final link: deleting a symlink removes the link,
        # never what it points at.
        full_path = _under_data(path, follow_symlinks=False)
        _check_deletable(full_path)
        if not full_path.exists() and not full_path.is_symlink():
            raise HTTPException(status_code=404, detail="File not found")
        if full_path.is_symlink() or full_path.is_file():
            full_path.unlink()
        else:
            shutil.rmtree(full_path)
        return {"status": "deleted", "path": path}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Cannot delete storage path %r", path)
        raise HTTPException(status_code=500, detail="Cannot delete the file")
