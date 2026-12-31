"""Storage and data management API endpoints."""

import asyncio
import contextlib
import heapq
import io
import logging
import math
import os
import shutil
import socket
import threading
import time
from concurrent.futures import Executor, ThreadPoolExecutor
from stat import S_ISREG
from datetime import datetime, timezone
from typing import Annotated, Callable, Dict, Iterator, List, Optional, Tuple
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pathlib import Path

try:
    from config import DATA_DIR, MINIO_ENDPOINT, POSTGRES_HOST, QDRANT_URL
except ImportError:
    from ..config import DATA_DIR, MINIO_ENDPOINT, POSTGRES_HOST, QDRANT_URL
from . import limits
from .activity import log_event
from .caller_left import CallerLeft, unless_gone
from .env_number import env_number
from .envfile import EnvUnreadableError, read_env
from .log_limit import warn_env_unreadable
from . import services as services_api
from .upstream import SSL_CONTEXT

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
    try:
        return read_env(env_file).get(dotenv_key) or default
    except (OSError, UnicodeError) as e:
        # not the default: a wrong password would be reported as the backend's fault
        warn_env_unreadable(e)
        raise EnvUnreadableError() from None


try:
    from minio import Minio
except ImportError as e:
    logger.warning("MinIO client library not available: %s", e)
    Minio = None

try:
    from minio.error import S3Error
except ImportError:
    S3Error = None

try:
    import urllib3
    # What the MinIO client raises when the server cannot be reached
    # (MaxRetryError, timeouts): urllib3's, which are not OSErrors.
    _MINIO_DOWN: tuple = (OSError, urllib3.exceptions.HTTPError)
    # Of those, the ones that took the whole time limit to arrive.
    _MINIO_SLOW: tuple = (TimeoutError, urllib3.exceptions.TimeoutError)
except ImportError:
    _MINIO_DOWN = (OSError,)
    _MINIO_SLOW = (TimeoutError,)

_minio_cache: Dict = {}

# Seconds. Connect as for Qdrant; read long enough for a listing page of a large
# bucket on cold disks. The library's own default is five minutes and five
# retries, which holds a request for half an hour on a MinIO that hangs.
_MINIO_CONNECT_TIMEOUT = 3.0
_MINIO_READ_TIMEOUT = 30.0
# For the two small questions, the list of buckets and a bucket's region: a MinIO that
# hangs holds up the summary and the bucket list for this long and not for 30 s. Room
# for disks that have to spin up. A bucket's detail starts with the object listing when
# the client knows the region already, and then waits the full 30 s.
_MINIO_FIRST_TIMEOUT = 10.0
# One whole request, answer included: the two read limits above start again with every
# byte, so on their own they never end an answer that drips in.
_MINIO_PAGE_TIMEOUT = 40.0

# Seconds. What GET /storage/summary gives each backend in total; what was read by then is
# shown and the rest is marked as not read. The backends are read side by side, so the
# summary ends with the slowest one, well inside the 300 s the page waits (SCAN_TIMEOUT_MS
# in the UI). MinIO gets the most: a healthy one with many objects takes long to list.
_MINIO_SUMMARY_TIMEOUT = 120.0
_QDRANT_SUMMARY_TIMEOUT = 60.0
_POSTGRES_SUMMARY_TIMEOUT = 30.0
# How long past its limit a MinIO or Postgres read is waited for before the summary goes
# on without it: for what no socket limit covers.
_SUMMARY_GRACE = 5.0

# How many collections' info the summary asks Qdrant for at once, and the time one of its
# requests may take as a whole (the client's 3 s start again with every byte).
_QDRANT_AT_ONCE = 8
_QDRANT_REQUEST_TIMEOUT = 10.0


class _Stop:
    """When a blocking read of the summary is to give up: its time is over, or nobody is
    waiting for it any more."""

    def __init__(self, seconds: float):
        self.deadline = time.monotonic() + seconds
        self.abandoned = threading.Event()

    def left(self) -> float:
        return 0.0 if self.abandoned.is_set() else self.deadline - time.monotonic()


_this_thread = threading.local()


def _time_left() -> float:
    """Seconds the summary's read on this thread has left; infinite outside the summary."""
    stop = getattr(_this_thread, "stop", None)
    return math.inf if stop is None else stop.left()


@contextlib.contextmanager
def _shut_down_after(connection, seconds: float) -> Iterator[threading.Event]:
    """Shuts down ``connection``'s socket (``fileno()``) after ``seconds``, so that the
    thread waiting on it gets an end of stream. The event is set when that happened."""
    late = threading.Event()
    try:
        sock = socket.socket(fileno=os.dup(connection.fileno()))
    except (AttributeError, OSError):       # no socket to watch
        yield late
        return

    def cut():
        late.set()
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(seconds, cut)
    timer.daemon = True
    timer.start()
    try:
        yield late
    finally:
        timer.cancel()
        timer.join()
        sock.close()


def _minio_http():
    class Connection(urllib3.connection.HTTPConnection):
        def getresponse(self):
            # Reads the body too, for every request made here (preload_content).
            with _shut_down_after(self.sock, min(_MINIO_PAGE_TIMEOUT, _time_left())) as late:
                try:
                    response = super().getresponse()
                except Exception:
                    if not late.is_set():
                        raise
            if late.is_set():       # also an answer that the cut merely ended
                raise TimeoutError("MinIO's answer took too long")
            return response

    class ConnectionPool(urllib3.HTTPConnectionPool):
        ConnectionCls = Connection

    class Pool(urllib3.PoolManager):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.pool_classes_by_scheme = {**self.pool_classes_by_scheme, "http": ConnectionPool}

        def urlopen(self, method, url, redirect=True, **kw):
            asked = urllib3.util.parse_url(url)
            if method == "GET" and (asked.path in (None, "", "/") or asked.query == "location="):
                kw["timeout"] = urllib3.Timeout(connect=_MINIO_CONNECT_TIMEOUT, read=_MINIO_FIRST_TIMEOUT)
            return super().urlopen(method, url, redirect=redirect, **kw)

    return Pool(
        timeout=urllib3.Timeout(connect=_MINIO_CONNECT_TIMEOUT, read=_MINIO_READ_TIMEOUT),
        retries=False, maxsize=10)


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
            client = Minio(MINIO_ENDPOINT, access_key=access, secret_key=secret, secure=False,
                           http_client=_minio_http())
        except (ValueError, TypeError):
            # A malformed MINIO_ENDPOINT. Callers report "MinIO unavailable".
            logger.exception("MinIO client could not be created")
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

# Postgres cannot be reached: refused, timed out, bad credentials (all
# OperationalError) or a socket error from below.
_POSTGRES_DOWN: tuple = (OSError,) + ((psycopg2.OperationalError,) if _have_psycopg2 else ())

import httpx
from urllib.parse import quote

from .vectors import (_COLLECTION_RE as _QDRANT_COLLECTION_RE, INVALID_ANSWER as _QDRANT_INVALID,
                      collection_names, collection_params, point_count, result_of,
                      says_not_found)


def _fmt(n: int) -> str:
    """Bytes in binary units: each step divides by 1024, so KiB, MiB, GiB, TiB, PiB."""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PiB"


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


class _SourceDown(Exception):
    """A source of GET /storage/summary that cannot be read. ``str(e)`` is the
    fixed text the response gives (never a path or the backend's own error,
    #364); the cause has been logged by whoever raises it."""


# Per-item errors in listings: fixed text, the cause goes to the log.
_DIR_SIZE_ERROR = "Cannot read the whole directory; the size is incomplete"
_BUCKET_ERROR = "Cannot list the bucket's objects"
_BUCKET_PARTLY = "Cannot list all of the bucket's objects; the counts are incomplete"
_BUCKET_TIMED_OUT = "MinIO did not answer in time; the bucket's objects are not all listed"
_BUCKET_NOT_ASKED = "Not listed: MinIO had stopped answering"
_BUCKET_OUT_OF_TIME = "The time limit for MinIO was reached; the bucket's objects are not all listed"
_BUCKET_NO_TIME = "Not listed: the time limit for MinIO was reached"
_QDRANT_INFO_ERROR = "Cannot read the collection's info"
_QDRANT_NOT_ASKED = "Not read: Qdrant had stopped answering"
_QDRANT_NO_TIME = "Not read: the time limit for Qdrant was reached"
_MINIO_LATE = "MinIO did not answer in time"
_POSTGRES_LATE = "Postgres did not answer in time"

# What GET /storage/detail sends of a bucket: a whole large one freezes the tab.
MINIO_DETAIL_MAX_ITEMS = 500


def _dir_size(path: Path) -> Tuple[int, Optional[str]]:
    """Total size of the files under ``path`` and, when part of it could not be
    read, the per-item ``error`` text. A file that disappears during the walk is
    not an error; an unreadable directory or file is (logged, then counted as
    missing, so the size is a lower bound).

    Each file counts once. Links are not followed: a target under ``path`` is
    counted where it is (a Hugging Face snapshot links to its blobs), one
    outside is not part of it."""
    failures: List[OSError] = []
    total = 0
    linked = set()      # files with more than one hard link, already counted
    for dirpath, _dirs, files in os.walk(path, onerror=failures.append):
        if _time_left() <= 0:       # nobody is waiting for this summary any more
            return total, _DIR_SIZE_ERROR
        for f in files:
            fp = os.path.join(dirpath, f)
            try:
                st = os.stat(fp, follow_symlinks=False)
            except FileNotFoundError:
                continue             # removed during the walk
            except OSError as e:
                failures.append(e)
                continue
            if not S_ISREG(st.st_mode):
                continue
            if st.st_nlink > 1:
                if (st.st_dev, st.st_ino) in linked:
                    continue
                linked.add((st.st_dev, st.st_ino))
            total += st.st_size
    if failures:
        logger.warning("Size of %s is incomplete: %d unreadable entries, first: %s",
                       path, len(failures), failures[0])
        return total, _DIR_SIZE_ERROR
    return total, None


def _get_partitions(errors: Optional[Dict[str, str]] = None) -> List[Dict]:
    """Return disk partitions with usage stats. When some cannot be read, and
    ``errors`` is given, ``errors["partitions"]`` says so (the summary's
    per-source error)."""
    if not _have_psutil:
        try:
            stat = shutil.disk_usage(DATA_DIR)
            used = stat.total - stat.free   # as below
            return [{
                "device": "unknown",
                "mountpoint": str(DATA_DIR),
                "fstype": "unknown",
                "total": stat.total,
                "used": used,
                "free": stat.free,
                "percent": round(used / stat.total * 100, 1) if stat.total else 0,
                "total_human": _fmt(stat.total),
                "used_human": _fmt(used),
                "free_human": _fmt(stat.free),
            }]
        except OSError:
            # DATA_DIR missing or unreadable: no partition to show, and say why.
            logger.exception("Cannot read the disk usage of %s", DATA_DIR)
            if errors is not None:
                errors["partitions"] = "Cannot read the data directory's disk usage"
            return []

    result = []
    seen = set()
    unreadable = 0
    for part in psutil.disk_partitions(all=True):
        if not _is_real_partition(part) or part.device in seen:   # one entry per device
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            seen.add(part.device)
            # root's reserved blocks count as used, as in the FilesystemCritical
            # alert (usage.used and usage.percent are df's figures)
            used = usage.total - usage.free
            result.append({
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total": usage.total,
                "used": used,
                "free": usage.free,
                "percent": round(used / usage.total * 100, 1) if usage.total else 0,
                "total_human": _fmt(usage.total),
                "used_human": _fmt(used),
                "free_human": _fmt(usage.free),
            })
        except OSError:
            # A mount that cannot be stat'ed (stale network mount, no permission):
            # left out of the list, logged, and counted in the summary's errors.
            logger.warning("Cannot read the usage of %s (%s)", part.mountpoint, part.device,
                           exc_info=True)
            unreadable += 1
    if unreadable and errors is not None:
        errors["partitions"] = (f"Cannot read the usage of {unreadable} mount(s); "
                                "see the loadout-manager log")
    return result


def _mountpoint_for(path: str, partitions: List[Dict]) -> str:
    """Find the best-matching mountpoint for a given path."""
    best = ""
    for p in partitions:
        mp = p["mountpoint"]
        if path.startswith(mp) and len(mp) > len(best):
            best = mp
    return best or "/"


def _bucket_usage(minio_client, name: str) -> Tuple[int, int, Optional[str]]:
    """(size, object count, error) of one bucket. A bucket that cannot be
    listed is one row with an ``error``, not a failed listing."""
    size = 0
    count = 0
    try:
        for obj in minio_client.list_objects(name, recursive=True):
            size += obj.size or 0
            count += 1
            if _time_left() <= 0:       # before the next page is asked for
                return size, count, _BUCKET_OUT_OF_TIME
    except _MINIO_SLOW:
        logger.exception("MinIO did not answer listing the objects of bucket %s", name)
        return size, count, _BUCKET_OUT_OF_TIME if _time_left() <= 0 else _BUCKET_TIMED_OUT
    except Exception:
        logger.exception("MinIO error listing the objects of bucket %s", name)
        return size, count, _BUCKET_PARTLY if count else _BUCKET_ERROR
    return size, count, None


def _usage_of_each(minio_client, buckets) -> Iterator[tuple]:
    """(bucket, size, object count, error) for each. After one that timed out the
    rest are not asked: a hung MinIO would hold the request that long for each. Nor
    are they once the summary's time for MinIO is over."""
    hung = False
    for bucket in buckets:
        if hung or _time_left() <= 0:
            yield bucket, 0, 0, _BUCKET_NOT_ASKED if hung else _BUCKET_NO_TIME
            continue
        size, count, error = _bucket_usage(minio_client, bucket.name)
        hung = error == _BUCKET_TIMED_OUT
        yield bucket, size, count, error


def _list_buckets(minio_client) -> list:
    """MinIO's bucket list; _SourceDown (logged) when it cannot be had."""
    try:
        return minio_client.list_buckets()
    except _MINIO_DOWN:
        logger.exception("MinIO unreachable listing buckets")
        raise _SourceDown("MinIO unavailable")
    except Exception:
        logger.exception("MinIO error listing buckets")
        raise _SourceDown("MinIO request failed")


def _get_minio_collections(partitions: List[Dict]) -> List[Dict]:
    minio_client = _minio()
    if not minio_client:
        raise _SourceDown("MinIO unavailable")
    result = []
    for bucket, size, count, error in _usage_of_each(minio_client, _list_buckets(minio_client)):
        unread = bool(error) and not count      # unknown, which is not 0
        row = {
            "name": bucket.name,
            "object_count": None if unread else count,
            "size_bytes": None if unread else size,
            "size_human": "—" if unread else _fmt(size),
            "created": bucket.creation_date.isoformat() if bucket.creation_date else None,
            "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
        }
        if error:
            row["error"] = error
        result.append(row)
    return result


async def _qdrant_get(client: httpx.AsyncClient, url: str) -> httpx.Response:
    async with asyncio.timeout(_QDRANT_REQUEST_TIMEOUT):
        return await client.get(url)


async def _qdrant_infos(names: List[str], until: float) -> Tuple[List[Optional[tuple]], str]:
    """(points, vectors config, error) of each of ``names``, in their order, a few asked
    at once. Once Qdrant has stopped answering, or at ``until`` (the loop's time), the
    rest are not asked: None, with the returned text as the reason."""
    infos: List[Optional[tuple]] = [None] * len(names)
    queue = iter(enumerate(names))
    answered = unanswered = 0
    stopped = False

    async def ask():
        nonlocal answered, unanswered, stopped
        # A client each: requests at once through one client's pool cost more than one
        # after another.
        async with httpx.AsyncClient(timeout=3.0, verify=SSL_CONTEXT) as client:
            for i, name in queue:
                answered_before = answered
                try:
                    resp = await _qdrant_get(
                        client, f"{QDRANT_URL}/collections/{quote(name, safe='')}")
                    answered += 1
                    unanswered = 0
                    resp.raise_for_status()
                    info = result_of(resp, dict)
                    infos[i] = (point_count(info), collection_params(info).get("vectors"), None)
                except Exception as e:
                    # One collection: a row with an error, not a failed listing.
                    logger.exception("Qdrant error reading collection %s", name)
                    infos[i] = (None, None, _QDRANT_INFO_ERROR)
                    if isinstance(e, (httpx.TransportError, TimeoutError)):     # no answer
                        unanswered += 1
                        # Nothing at all came back while this one waited in vain (one slow
                        # collection among others that answer is not that), or nothing to
                        # a whole round of requests.
                        waited = isinstance(e, (httpx.TimeoutException, httpx.ConnectError,
                                                TimeoutError))
                        if ((waited and answered == answered_before)
                                or unanswered >= _QDRANT_AT_ONCE):
                            stopped = True
                if stopped:
                    return

    reason = _QDRANT_NOT_ASKED
    try:
        async with asyncio.timeout_at(until):
            await asyncio.gather(*(ask() for _ in range(min(_QDRANT_AT_ONCE, len(names)))))
    except TimeoutError:
        reason = _QDRANT_NO_TIME
    skipped = infos.count(None)
    if skipped:
        logger.warning("%d of %d Qdrant collections: %s", skipped, len(names), reason)
    return infos, reason


async def _get_qdrant_collections(partitions: List[Dict]) -> List[Dict]:
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            until = asyncio.get_running_loop().time() + _QDRANT_SUMMARY_TIMEOUT
            resp = await _qdrant_get(client, f"{QDRANT_URL}/collections")
            resp.raise_for_status()
            names = collection_names(resp)
            infos, reason = await _qdrant_infos(names, until)
            result = []
            for name, info in zip(names, infos):
                points, vectors_config, error = info or (None, None, reason)
                row = {
                    "name": name,
                    "points_count": points,
                    "vectors_config": vectors_config,
                    "size_bytes": 0,
                    "size_human": "—",
                    "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
                }
                if error:
                    row["error"] = error
                result.append(row)
            return result
    except (httpx.HTTPError, OSError):
        logger.exception("Qdrant unreachable listing collections")
        raise _SourceDown("Qdrant unavailable")
    except ValueError:
        logger.exception("Qdrant's list of collections cannot be used")
        raise _SourceDown(_QDRANT_INVALID)
    except Exception:
        logger.exception("Qdrant error listing collections")
        raise _SourceDown("Qdrant request failed")


def _postgres_port() -> int:
    return env_number("POSTGRES_PORT", 5432, minimum=1, maximum=65535, integer=True)


def _get_postgres_collections(partitions: List[Dict]) -> List[Dict]:
    if not _have_psycopg2:
        logger.warning("psycopg2 not installed: no Postgres databases to list")
        raise _SourceDown("psycopg2 not installed")
    password = _credential("POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD")
    late = threading.Event()
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            port=_postgres_port(),
            user=os.getenv("POSTGRES_USER", "admin"),
            password=password,
            database="postgres",
            connect_timeout=2,
        )
        try:
            # libpq has no limit of its own on the wait for a query's answer.
            with _shut_down_after(conn, min(_POSTGRES_SUMMARY_TIMEOUT, _time_left())) as late:
                cur = conn.cursor()
                cur.execute(
                    "SELECT datname, pg_database_size(datname) FROM pg_database "
                    "WHERE datistemplate = false ORDER BY datname"
                )
                rows = cur.fetchall()
                cur.close()
        finally:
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
    except _POSTGRES_DOWN:
        logger.exception("Postgres unreachable listing databases")
        raise _SourceDown(_POSTGRES_LATE if late.is_set() else "Postgres unavailable")
    except Exception:
        logger.exception("Postgres error listing databases")
        raise _SourceDown(_POSTGRES_LATE if late.is_set() else "Postgres request failed")


def _get_filesystem_collections(partitions: List[Dict]) -> List[Dict]:
    result = []
    for name in ("models", "datasets", "checkpoints", "backups"):
        dir_path = DATA_DIR / name
        size = 0
        error = None
        # A directory that does not exist (yet) is empty, not an error.
        if dir_path.exists():
            size, error = _dir_size(dir_path)
        row = {
            "name": name,
            "path": str(dir_path),
            "browsable": name in READABLE_ROOTS,
            "size_bytes": size,
            "size_human": _fmt(size) if size else "0 B",
            "mountpoint": _mountpoint_for(str(DATA_DIR), partitions),
        }
        if error:
            row["error"] = error
        result.append(row)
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
# the UI's Text LoRA dataset picker browsed before it moved to datasets/, which
# the trainers mount; it stays readable for files put there.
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


# One thread each for the summary's reads of MinIO and Postgres. A read nobody waits for
# ends within one request's time limit and the next queues behind it, so a service that
# hangs holds one thread and one connection however often the page is reloaded.
_minio_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="summary-minio")
_postgres_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="summary-postgres")


def _under(stop: _Stop, collect: Callable, partitions: List[Dict]) -> List[Dict]:
    _this_thread.stop = stop
    try:
        return collect(partitions)
    finally:
        _this_thread.stop = None


async def _in_thread(executor: Optional[Executor], collect: Callable, partitions: List[Dict],
                     seconds: float = math.inf, late: str = "") -> List[Dict]:
    """``collect(partitions)`` on a worker thread with ``seconds`` to read in. A thread
    cannot be cancelled: it is told to stop when this is."""
    stop = _Stop(seconds)
    job = asyncio.get_running_loop().run_in_executor(executor, _under, stop, collect, partitions)
    try:
        done, _ = await asyncio.wait(
            (job,), timeout=None if seconds == math.inf else seconds + _SUMMARY_GRACE)
        if not done:
            logger.error("Storage summary: %s", late)
            raise _SourceDown(late)
        return job.result()
    finally:
        stop.abandoned.set()
        job.cancel()        # one still queued is never run


async def _read_summary() -> Dict:
    """One reading of GET /storage/summary."""
    # MinIO walks every object, Postgres connects, the filesystem part walks
    # all of /data: worker threads, run alongside the (async) Qdrant query (#274).
    #
    # A source that cannot be read leaves its list empty and is named in
    # ``errors`` ({source: message}, only when something failed), so the page
    # can tell "none" from "could not ask". One backend down never fails the
    # whole summary.
    errors: Dict[str, str] = {}
    partitions = await asyncio.to_thread(_get_partitions, errors)
    sources = ("minio", "qdrant", "postgres", "filesystem")
    results = await asyncio.gather(
        _in_thread(_minio_thread, _get_minio_collections, partitions,
                   _MINIO_SUMMARY_TIMEOUT, _MINIO_LATE),
        _get_qdrant_collections(partitions),
        _in_thread(_postgres_thread, _get_postgres_collections, partitions,
                   _POSTGRES_SUMMARY_TIMEOUT, _POSTGRES_LATE),
        _in_thread(None, _get_filesystem_collections, partitions),
        return_exceptions=True,
    )
    collections: Dict[str, List[Dict]] = {}
    for source, res in zip(sources, results):
        if isinstance(res, (_SourceDown, EnvUnreadableError)):     # fixed texts
            collections[source] = []
            errors[source] = str(res)
        elif isinstance(res, Exception):
            # A bug of ours, not a backend: log it, the summary still answers.
            logger.error("Storage summary: %s collector failed", source, exc_info=res)
            collections[source] = []
            errors[source] = "Cannot read this source; see the loadout-manager log"
        elif isinstance(res, BaseException):
            raise res
        else:
            collections[source] = res

    summary: Dict = {"partitions": partitions, "collections": collections}
    if errors:
        summary["errors"] = errors
    return summary


class _Reading:
    """The summary being read, and how many callers are waiting for it."""

    def __init__(self):
        self.task = asyncio.create_task(_read_summary())
        self.waiting = 0


_reading: Optional[_Reading] = None


async def _shared_summary() -> Dict:
    """Callers that arrive while a summary is being read wait for that one, so reloads do
    not add up. It is stopped when the last of them has gone."""
    global _reading
    reading = _reading
    # one of another event loop (tests) cannot be awaited here; one with no caller left
    # is being stopped
    if (reading is None or reading.task.done() or not reading.waiting
            or reading.task.get_loop() is not asyncio.get_running_loop()):
        reading = _reading = _Reading()
    reading.waiting += 1
    try:
        return await asyncio.shield(reading.task)
    finally:
        reading.waiting -= 1
        if not reading.waiting:
            reading.task.cancel()       # does nothing to one that has ended


@router.get("/storage/summary")
async def get_storage_summary(request: Request) -> Dict:
    """Get full storage summary: partitions + all collections.

    A backend that does not answer within its time limit does not hold up the others:
    a row that was not read has an ``error`` and no numbers, and a backend of which
    nothing could be read is named in ``errors``."""
    try:
        return await unless_gone(request, _shared_summary())
    except CallerLeft:
        logger.info("storage summary: the caller left, reading stopped")
        return Response(status_code=499)


def _detail_blocking(type: str, name: str, hardware: Dict) -> Dict:
    """The MinIO, Postgres and filesystem branches of GET /storage/detail:
    every object, a DB connection or a recursive walk. Blocking; run in a
    worker thread (#274)."""
    if type == "minio":
        minio_client = _minio()
        if not minio_client:
            raise HTTPException(status_code=503, detail="MinIO unavailable")
        try:
            count = total = 0

            def counted():
                nonlocal count, total
                for obj in minio_client.list_objects(name, recursive=True):
                    count += 1
                    total += obj.size or 0
                    yield obj

            # nlargest holds no more than the ones it returns, largest first
            largest = heapq.nlargest(MINIO_DETAIL_MAX_ITEMS, counted(), key=lambda o: o.size or 0)
            items = [{
                "name": obj.object_name,
                "size_human": _fmt(obj.size or 0),
                "size_bytes": obj.size or 0,
                "last_modified": obj.last_modified.isoformat() if obj.last_modified else None,
            } for obj in largest]
            return {
                "type": "minio",
                "name": name,
                "hardware": hardware,
                "items": items,
                # the whole bucket, also what "items" leaves out
                "meta": {"object_count": count, "total_size_bytes": total,
                         "total_size_human": _fmt(total)},
            }
        except _MINIO_DOWN:
            logger.exception("MinIO unreachable listing bucket %s", name)
            raise HTTPException(status_code=503, detail="MinIO unavailable")
        except Exception as e:
            if S3Error is not None and isinstance(e, S3Error) and e.code == "NoSuchBucket":
                logger.warning("MinIO bucket %s does not exist", name)
                raise HTTPException(status_code=404, detail=f"Bucket not found: {name}")
            logger.exception("MinIO error listing bucket %s", name)
            raise HTTPException(status_code=500, detail="MinIO request failed")

    elif type == "postgres":
        if not _have_psycopg2:
            raise HTTPException(status_code=503, detail="psycopg2 not installed")
        password = _credential("POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD")
        try:
            conn = psycopg2.connect(
                host=POSTGRES_HOST,
                port=_postgres_port(),
                user=os.getenv("POSTGRES_USER", "admin"),
                password=password,
                database=name,
                connect_timeout=2,
            )
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT tablename, pg_total_relation_size(quote_ident(tablename)) "
                    "FROM pg_tables WHERE schemaname = 'public' ORDER BY 2 DESC"
                )
                rows = cur.fetchall()
                cur.close()
            finally:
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
        except _POSTGRES_DOWN:
            # Includes a database that does not exist (OperationalError too).
            logger.exception("Postgres unreachable for database %s", name)
            raise HTTPException(status_code=503, detail="Postgres unavailable")
        except Exception:
            logger.exception("Postgres error listing database %s", name)
            raise HTTPException(status_code=500, detail="Postgres request failed")

    elif type == "filesystem":
        dir_path = _readable(name)
        if not dir_path.is_dir():     # missing, or a file
            raise HTTPException(status_code=404, detail=f"Directory not found: {name}")
        try:
            items = []
            for entry, follow in _entries(dir_path):
                size = 0
                error = None
                is_dir = follow and entry.is_dir()
                try:
                    info = entry.stat() if follow else entry.lstat()
                except FileNotFoundError:
                    continue             # removed since the directory was read
                if follow and entry.is_file():
                    size = info.st_size
                elif is_dir:
                    size, error = _dir_size(entry)
                item = {
                    "name": entry.name,
                    "is_dir": is_dir,
                    "size_bytes": size,
                    "size_human": _fmt(size) if size else "0 B",
                    "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc)
                        .isoformat().replace("+00:00", "Z"),
                }
                if error:
                    item["error"] = error
                items.append(item)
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
async def get_storage_detail(
        type: Annotated[str, Query(max_length=limits.MAX_ID)],
        name: Annotated[str, Query(max_length=limits.MAX_PATH)]) -> Dict:
    """Get verbose detail for a specific collection.

    For a MinIO bucket, ``items`` is its largest MINIO_DETAIL_MAX_ITEMS objects;
    ``meta.object_count`` and ``meta.total_size_bytes`` count all of them."""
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
                if says_not_found(resp):
                    raise HTTPException(status_code=404, detail=f"Collection not found: {name}")
                if resp.status_code == 404:
                    raise ValueError("HTTP 404 that is not Qdrant's")
                resp.raise_for_status()
                data = result_of(resp, dict)
                config = collection_params(data)
                return {
                    "type": "qdrant",
                    "name": name,
                    "hardware": _hardware_card(mp),
                    "items": [],
                    "meta": {
                        "status": data.get("status"),
                        "points_count": point_count(data),
                        "segments_count": data.get("segments_count"),
                        "vectors_config": config.get("vectors", None),
                        "distance": config.get("distance", None),
                        "on_disk_payload": config.get("on_disk_payload", None),
                    },
                }
        except HTTPException:
            raise
        except (httpx.HTTPError, OSError) as e:
            logger.error("Qdrant unavailable for collection %s: %s", name, e)
            raise HTTPException(status_code=503, detail="Qdrant unavailable")
        except ValueError as e:
            logger.error("Qdrant's info on collection %s cannot be used: %s", name, e)
            raise HTTPException(status_code=502, detail=_QDRANT_INVALID)
        except Exception:
            logger.exception("Qdrant error reading collection %s", name)
            raise HTTPException(status_code=500, detail="Qdrant request failed")


    if type not in ("minio", "postgres", "filesystem"):
        raise HTTPException(status_code=400, detail=f"Unknown type: {type}")
    return await asyncio.to_thread(_detail_blocking, type, name, _hardware_card(mp))


@router.get("/storage/buckets")
def list_buckets() -> Dict:
    """List all MinIO buckets with sizes."""
    minio_client = _minio()
    if not minio_client:
        # Was 200 {"buckets": []}: "no buckets" when there was no client to ask.
        raise HTTPException(status_code=503, detail="MinIO unavailable")
    try:
        buckets = _list_buckets(minio_client)
    except _SourceDown as e:
        raise HTTPException(status_code=503 if str(e) == "MinIO unavailable" else 500,
                            detail=str(e))
    result = []
    for bucket, size, _count, error in _usage_of_each(minio_client, buckets):
        row = {
            "name": bucket.name,
            "size": size,
            "created": bucket.creation_date.isoformat() if bucket.creation_date else None,
        }
        if error:
            row["error"] = error
        result.append(row)
    return {"buckets": result}


@router.get("/storage/list")
def list_storage(path: Annotated[str, Query(max_length=limits.MAX_PATH)] = "") -> Dict:
    """List files in a data directory (READABLE_ROOTS)."""
    try:
        full_path = _readable(path)
        if not full_path.is_dir():
            raise HTTPException(status_code=404, detail="Path not found")
        files = []
        for item, follow in _entries(full_path):
            try:
                info = item.stat() if follow else item.lstat()
            except FileNotFoundError:
                continue                 # removed since the directory was read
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
def preview_file(path: Annotated[str, Query(max_length=limits.MAX_PATH)], n: int = 3) -> Dict:
    """Preview the first N lines of a file in a data directory, reading at most
    PREVIEW_MAX_BYTES of it. ``truncated``: that limit cut the answer short.
    ``total_lines``: the number of lines in the file, or null when the file is
    larger than that limit (the rest is not read, so the number is not known)."""
    try:
        full_path = _readable(path)
        if not full_path.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        n = max(0, min(n, 200))
        with open(full_path, "rb") as f:
            head = f.read(PREVIEW_MAX_BYTES + 1)
        cut = len(head) > PREVIEW_MAX_BYTES
        lines = []
        count = 0
        text = io.TextIOWrapper(io.BytesIO(head[:PREVIEW_MAX_BYTES]), encoding="utf-8",
                                errors="ignore")
        for line in text:
            if count < n:
                lines.append(line.strip())
            count += 1
        return {"path": path, "lines": lines, "total_lines": None if cut else count,
                "truncated": cut and count <= n}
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
    answer means unknown, not "no containers" (#440).
    """
    client = services_api.get_client()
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
def delete_file(path: Annotated[str, Query(max_length=limits.MAX_PATH)]) -> Dict:
    """Delete a file or directory under datasets/ or outputs/
    that no running container has mounted."""
    try:
        # Not following the final link: deleting a symlink removes the link,
        # never what it points at.
        full_path = _under_data(path, follow_symlinks=False)
        _check_deletable(full_path)
        if not full_path.exists() and not full_path.is_symlink():
            raise HTTPException(status_code=404, detail="File not found")
        # The activity line names the top-level area (datasets, outputs) only.
        area = full_path.relative_to(DATA_DIR.resolve()).parts[0]
        if full_path.is_symlink():
            kind = "a link"
        elif full_path.is_file():
            kind = "a file"
        else:
            kind = "a folder"
        try:
            if kind == "a folder":
                shutil.rmtree(full_path)
            else:
                full_path.unlink()
        except Exception:
            # Not the exception: its text names the host path. rmtree stops at
            # the first error, so a folder may be partly gone.
            gone = "; part of it may be gone" if kind == "a folder" else ""
            log_event("storage", f"delete of {kind} under {area} failed{gone}")
            raise
        log_event("storage", f"deleted {kind} under {area}")
        return {"status": "deleted", "path": path}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Cannot delete storage path %r", path)
        raise HTTPException(status_code=500, detail="Cannot delete the file")
