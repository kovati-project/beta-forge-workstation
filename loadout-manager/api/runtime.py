"""What is really deployed and running: the compose catalog plus live container state.

Shared by the endpoints that used to return hand-written service lists and
status strings (#124): /api/operations/{services,logs,diagnostics,runbook},
/api/network and /api/training/status.

* The catalog is read from the compose files in COMPOSE_DIR, so only services
  that exist in compose are ever listed, with the ports compose publishes.
* Container state comes from the Docker SDK (the socket loadout-manager already
  mounts). When Docker cannot be reached that is an error to report
  (``DockerUnavailable``), never a guess.
* Clients are made when needed, never at import, and a read waits
  READ_TIMEOUT_S for the daemon, not docker-py's 60 s.
* A compose file or profiles.yaml that cannot be read is logged, and a name
  that is then not found is not called unknown (``CatalogIncomplete``).
"""

import asyncio
import copy
import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

import docker
import yaml
# bound here: tests replace `docker`
from docker.errors import DockerException as _DockerException, NotFound as _NotFound
from fastapi import HTTPException

from . import profiles_file
from . import secrets as secrets_api  # owns COMPOSE_DIR
from .filecache import FileCache

logger = logging.getLogger(__name__)

# One value per compose service that has no container: it was never created
# on this host (or was removed), which is different from "exited".
NOT_DEPLOYED = "not_deployed"

CATALOG_UNREADABLE = "Could not read the compose files; see the loadout-manager log"

# How long the daemon may take to answer one request that only reads.
READ_TIMEOUT_S = 10
# For what changes a container (stop, start, restart, remove): docker-py's own
# default. A stop or restart adds the container's grace period to it.
ACTION_TIMEOUT_S = 60
# After a failed attempt to connect, the next one is at least this much later.
CONNECT_RETRY_S = 2
# How long the others wait for the outcome of the attempt under way after that.
RETRY_WAIT_S = 1.5

_shared_client = None                                   # see shared_client()
_shared_lock = threading.Lock()
# The last attempt to connect, if it failed: (when, what was said, _failure_kind).
# Words only: an exception would keep its half-built client alive (_new_client).
_connect_failed: Optional[Tuple[float, str, str]] = None
_retry_lock = threading.Lock()

_VAR = re.compile(r"\$\{[^}]*\}")
_catalog_cache: Dict = {"value": None}     # (key, services, unreadable file names)
# path -> what was last warned about it, so a broken file is logged once per change
_warned: Dict[str, Tuple] = {}


class DockerUnavailable(Exception):
    """Docker could not be queried. str(exc) says why and can name the socket,
    so it is for the log; ``answer`` is what a response says, in fixed words."""

    def __init__(self, detail: str, answer: str = "Docker cannot be queried") -> None:
        super().__init__(detail)
        self.answer = answer


def _failure_kind(error: Optional[BaseException]) -> str:
    """How a Docker call failed, in fixed words. docker-py wraps what requests
    and the socket raised, so the whole chain is looked at."""
    kind = getattr(error, "failure_kind", None)     # said before (_connect_error)
    if kind:
        return kind
    chain: List[BaseException] = []
    while error is not None and error not in chain:
        chain.append(error)
        error = error.__cause__ or error.__context__
    names = {type(e).__name__ for e in chain}
    if names & {"ReadTimeout", "ConnectTimeout"} or any(isinstance(e, TimeoutError) for e in chain):
        return "timed out"
    if any(isinstance(e, PermissionError) for e in chain):
        return "permission denied"
    for e in chain:     # the daemon answered, with an error
        status = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(status, int):
            return f"HTTP {status}"
    if "ConnectionError" in names or any(isinstance(e, (ConnectionError, FileNotFoundError))
                                         for e in chain):
        return "not reachable"
    return type(chain[0]).__name__


def _unavailable(what: str, error: Exception) -> DockerUnavailable:
    return DockerUnavailable(f"{what}: {str(error) or type(error).__name__}",
                             f"{what}: {_failure_kind(error)}")


class CatalogIncomplete(HTTPException):
    """A name was not found, but a compose file that could define it could not be
    read, so it cannot be called unknown. An HTTPException, so that a route which
    does not catch it answers 500 with this message instead of 404."""

    def __init__(self) -> None:
        super().__init__(status_code=500, detail=CATALOG_UNREADABLE)


class NotAMapping(TypeError):
    """Valid YAML without the mapping that compose or profiles.yaml needs there."""


def _mapping(value) -> Dict:
    """``value`` if it is a mapping; {} for an empty document or key."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise NotAMapping()
    return value


def _stamp(path: Path) -> Optional[Tuple]:
    """What changes when a file is edited or its permissions are; None if it
    cannot be stat'ed."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _warn_unreadable(path: Path, consequence: str, exc: Exception) -> None:
    """Log that ``path`` could not be read, once until the file changes. Only the
    error's type and YAML position: its text can quote the file."""
    seen = (_stamp(path), type(exc).__name__)
    if _warned.get(str(path)) == seen:
        return
    _warned[str(path)] = seen
    mark = getattr(exc, "problem_mark", None)
    where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
    logger.warning("Cannot read %s, %s: %s%s", path, consequence, type(exc).__name__, where)


def _host_port(entry) -> Optional[int]:
    """Host port of one compose ``ports:`` entry, or None (unpublished/unparseable)."""
    if isinstance(entry, dict):
        published = entry.get("published")
        return int(published) if str(published or "").isdigit() else None
    text = _VAR.sub("", str(entry)).split("/")[0]       # drop ${BIND:-...} and /tcp
    parts = text.split(":")
    if len(parts) < 2:
        return None                                      # "8000": container port only
    host = parts[-2]
    return int(host) if host.isdigit() else None


def _device_ids(spec: Dict) -> List[str]:
    """GPU ids a service reserves: ``deploy.resources.reservations.devices[].device_ids``."""
    try:
        devices = spec["deploy"]["resources"]["reservations"]["devices"]
    except (KeyError, TypeError):
        return []
    ids: List[str] = []
    for d in devices if isinstance(devices, list) else []:
        for i in (d.get("device_ids") or []) if isinstance(d, dict) else []:
            ids.append(str(i))
    return ids


def _compose_file_services(path: Path) -> List[Dict]:
    """The catalog entries of one compose file."""
    data = _mapping(yaml.safe_load(path.read_text()))
    services: List[Dict] = []
    for name, spec in _mapping(data.get("services")).items():
        spec = _mapping(spec)
        ports = [p for p in (_host_port(e) for e in spec.get("ports") or []) if p]
        services.append({
            "name": name,
            "container": spec.get("container_name") or name,
            "compose_file": path.name,
            "ports": ports,
            "port": ports[0] if ports else None,
            "profiles": list(spec.get("profiles") or []),
            "device_ids": _device_ids(spec),
        })
    return services


def _read_catalog(compose_dir: Path) -> Tuple[List[Dict], List[str], bool]:
    """(services, names of the files that could not be read, whether reading
    again may work although no file changed)."""
    services: List[Dict] = []
    unreadable: List[str] = []
    retry = False
    for path in sorted(compose_dir.glob("compose.*.yml")):
        try:
            found = _compose_file_services(path)
        # ValueError: not UTF-8. TypeError: the wrong shape. KeyError: `!!bool x`,
        # and its text is the value.
        except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as e:
            _warn_unreadable(path, "its services are missing from the compose catalog", e)
            unreadable.append(path.name)
            retry = retry or isinstance(e, OSError)
        else:
            _warned.pop(str(path), None)
            services += found
    return services, unreadable, retry


def catalog_state() -> Tuple[List[Dict], List[str]]:
    """(every service defined in COMPOSE_DIR/compose.*.yml, in file order; the
    names of the compose files that could not be read, whose services are
    therefore missing).

    Cached on the files' names and stats so the polled endpoints do not parse a
    dozen YAML files per request. Not after an OSError (too many open files,
    say), which can pass without the file changing.
    """
    compose_dir = Path(secrets_api.COMPOSE_DIR)
    key = (str(compose_dir),
           tuple((p.name, _stamp(p)) for p in sorted(compose_dir.glob("compose.*.yml"))))
    cached = _catalog_cache["value"]
    if cached is None or cached[0] != key:
        services, unreadable, retry = _read_catalog(compose_dir)
        cached = _catalog_cache["value"] = (None if retry else key, services, unreadable)
    return [dict(s) for s in cached[1]], list(cached[2])


def compose_catalog() -> List[Dict]:
    """The services of ``catalog_state()``: only those of the files that could be read."""
    return catalog_state()[0]


def find_service(name: str) -> Optional[Dict]:
    """A catalog entry by container name, else by compose service name. Container
    names are unique; service names are not (``postgres`` is both the shared
    database in compose.storage.yml and Authentik's own in compose.auth.yml, whose
    container is ``authentik-postgres``), so a container name wins.

    None for a name no compose file has. Raises CatalogIncomplete when a file
    could not be read and no container has this name: it may be in that file,
    and a match by service name could then be the wrong service."""
    catalog, unreadable = catalog_state()
    match = next((s for s in catalog if s["container"] == name), None)
    if match is None:
        if unreadable:
            raise CatalogIncomplete()
        match = next((s for s in catalog if s["name"] == name), None)
    return match


def is_gpu_service(service: Dict) -> bool:
    """True if the loadout owns this service's GPUs: it is in a profile's
    ``gpu_assignment`` (profiles.yaml) or reserves specific GPUs in compose
    (``device_ids``). Same rule as the service start/stop gate (#151); such
    services are started and stopped by activating a loadout, never one by one.
    Matched by compose service name or container name."""
    if service.get("device_ids"):
        return True
    names = {service["name"], service["container"]}
    return any(names & set(p.get("gpu_assignment") or {}) for p in load_profiles().values())


def _connect_error(message: str, kind: str):
    """The DockerException of a failed attempt to connect; ``kind``: what
    _failure_kind said of the original."""
    error = _DockerException(message)
    error.failure_kind = kind
    return error


def _new_client(**options):
    """docker.from_env(). A failure is raised as a new error that has the words of
    the original and nothing else: the original's traceback holds the half-built
    client, and with it an open socket, for as long as anything holds it."""
    try:
        return docker.from_env(**options)
    except Exception as e:
        message, kind = str(e) or type(e).__name__, _failure_kind(e)
    raise _connect_error(message, kind)     # out here, so that it is not chained to e


def _attempt():
    """_new_client() with the reads' limit, its outcome noted for the next caller."""
    global _connect_failed
    try:
        client = _new_client(timeout=READ_TIMEOUT_S)
    except _DockerException as e:
        _connect_failed = (time.monotonic(), str(e), e.failure_kind)
        raise
    _connect_failed = None
    return client


def _connect():
    """A client whose requests each have READ_TIMEOUT_S, also the one docker-py
    makes here (the API version). Raises docker's DockerException. Blocking.

    While the daemon did not answer the last attempt, one caller at a time tries
    again, CONNECT_RETRY_S after it at the soonest. The others wait RETRY_WAIT_S
    at most for what it finds: a hung daemon would otherwise hold a worker thread
    for READ_TIMEOUT_S for every request."""
    if _connect_failed is not None:
        mine = _retry_lock.acquire(timeout=RETRY_WAIT_S)
        try:
            failed = _connect_failed        # None: it answered while we waited
            if failed is not None:
                if mine and time.monotonic() - failed[0] >= CONNECT_RETRY_S:
                    return _attempt()
                raise _connect_error(*failed[1:])
        finally:
            if mine:
                _retry_lock.release()
    return _attempt()       # it answers, or was never asked: each its own client


def _prepare_shared(client) -> None:
    """Give what changes something (POST, DELETE) ACTION_TIMEOUT_S and leave
    reads (GET) at READ_TIMEOUT_S. On the one client, not a second one: the
    containers it hands out are both read and stopped. An answer on it also ends
    what an earlier failed attempt to connect left (_connect)."""
    api = client.api            # a requests.Session
    request = api.request

    def limited(method, url, **kwargs):
        global _connect_failed
        if method == "GET" and kwargs.get("timeout") is not None:   # None: a stream
            kwargs["timeout"] = READ_TIMEOUT_S
        response = request(method, url, **kwargs)
        if response.status_code < 500:
            _connect_failed = None
        return response

    api.request = limited
    api.timeout = ACTION_TIMEOUT_S


def shared_client():
    """The client of the service and stack endpoints (services.get_client), made
    on first use and kept. While Docker does not answer there is none, and a
    later call tries again. Raises docker's DockerException. Blocking."""
    global _shared_client
    if _shared_client is None:
        # One attempt for all who arrive. Before Docker has answered or failed
        # there is nothing to tell them, so they wait it out; after a failure,
        # RETRY_WAIT_S at most.
        mine = _shared_lock.acquire(timeout=-1 if _connect_failed is None else RETRY_WAIT_S)
        try:
            if _shared_client is None:
                failed = _connect_failed
                if not mine and failed is not None:
                    raise _connect_error(*failed[1:])
                client = _connect()
                _prepare_shared(client)
                _shared_client = client
        finally:
            if mine:
                _shared_lock.release()
    return _shared_client


def _client(**options):
    """A client of the caller's own, to close after use. With ``options``, for
    the callers that poll at their own pace and set their own limit."""
    try:
        return _new_client(**options) if options else _connect()
    except Exception as e:
        raise _unavailable("cannot connect to Docker", e)


def listed_name(c) -> str:
    """A container's name, also from a sparse list entry: that has ``Names``
    (``["/x"]``) and no ``Name``, so docker-py's ``name`` is None there."""
    names = (getattr(c, "attrs", None) or {}).get("Names") or []
    if names:
        return names[0].lstrip("/")
    return (getattr(c, "name", None) or "").lstrip("/")


def list_inspected(client, wanted: Callable[[str, object], bool]) -> List:
    """``client.containers.list(all=True)``, inspecting only the containers for
    which ``wanted(name, entry)`` is true (``entry``: the sparse list entry,
    with ``status`` and ``id``). docker-py's plain list(all=True) inspects every
    container on the host, one API call each, on every poll; this makes one
    list call plus one per wanted container. A container removed between the
    two is left out. Blocking."""
    out = []
    for entry in client.containers.list(all=True, sparse=True):
        if not wanted(listed_name(entry), entry):
            continue
        try:
            out.append(client.containers.get(entry.id))
        except _NotFound:
            continue
    return out


def running_names(timeout: float) -> Set[str]:
    """Names of the running containers, those ``docker ps --filter
    status=running`` lists: one list call, nothing inspected, no CLI process.
    ``timeout``: seconds Docker may take to answer each request. Raises
    DockerUnavailable. Blocking.

    A client of its own on each call, so that nothing is left over from a daemon
    that has since restarted or been upgraded, and threads share no session."""
    client = _client(timeout=timeout)
    try:
        return {listed_name(c) for c in
                client.containers.list(sparse=True, filters={"status": "running"})}
    except Exception as e:
        raise _unavailable("cannot list containers", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


def container_statuses() -> Dict[str, str]:
    """{container name: status} of every container, running or not: one list
    call, nothing inspected. Raises DockerUnavailable. Blocking."""
    client = _client()
    try:
        return {listed_name(c): c.status
                for c in client.containers.list(all=True, sparse=True)}
    except Exception as e:
        raise _unavailable("cannot list containers", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


def inspected(names: Set[str]) -> Dict[str, object]:
    """{container name: container} of those in ``names`` that exist, running or
    not, each inspected. Raises DockerUnavailable. Blocking."""
    client = _client()
    try:
        return {listed_name(c): c for c in
                list_inspected(client, lambda name, _entry: name in names)}
    except Exception as e:
        raise _unavailable("cannot list containers", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


def restart_counts(timeout: float) -> Dict[str, Optional[int]]:
    """{container name: Docker's RestartCount, None if Docker did not say} for
    every container on the host. ``timeout``: seconds Docker may take to answer
    each request. Raises DockerUnavailable. Blocking.

    One removed between the list and its inspect is left out, not an error:
    loadout switches remove containers while this is read."""
    client = _client(timeout=timeout)
    try:
        counts: Dict[str, Optional[int]] = {}
        for c in list_inspected(client, lambda _name, _entry: True):
            restarts = (getattr(c, "attrs", None) or {}).get("RestartCount")
            counts[listed_name(c)] = restarts if isinstance(restarts, int) else None
        return counts
    except Exception as e:
        raise DockerUnavailable(f"cannot list containers: {e or type(e).__name__}")
    finally:
        try:
            client.close()
        except Exception:
            pass


def oom_event_stream(since: Optional[int], timeout: float) -> Tuple:
    """(client, stream) of the daemon's container ``oom`` events: a blocking
    iterator of event dicts, silent until something is killed (no read timeout).
    ``stream.close()`` ends it, also from another thread; then close the client.
    ``since`` (epoch seconds) first replays what the daemon still has from then
    on. ``timeout`` is for the other requests. Raises DockerUnavailable."""
    client = _client(timeout=timeout)
    try:
        return client, client.events(since=since, decode=True,
                                     filters={"type": "container", "event": "oom"})
    except Exception as e:
        try:
            client.close()
        except Exception:
            pass
        raise DockerUnavailable(f"cannot follow Docker events: {e or type(e).__name__}")


def _container_states_sync(names: Optional[Set[str]] = None) -> Dict[str, Dict]:
    client = _client()
    try:
        states: Dict[str, Dict] = {}
        if names is None:
            containers = client.containers.list(all=True)
        else:
            containers = list_inspected(client, lambda name, _entry: name in names)
        for c in containers:
            state = (getattr(c, "attrs", None) or {}).get("State") or {}
            attrs = getattr(c, "attrs", None) or {}
            restarts = attrs.get("RestartCount")
            oom = state.get("OOMKilled")
            states[c.name] = {"status": c.status,
                              "health": (state.get("Health") or {}).get("Status"),
                              # None when Docker did not say (never guessed as 0 / False)
                              "restarts": restarts if isinstance(restarts, int) else None,
                              "oom_killed": oom if isinstance(oom, bool) else None}
        return states
    except DockerUnavailable:
        raise
    except Exception as e:
        raise _unavailable("cannot list containers", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


async def container_states(names: Optional[Set[str]] = None) -> Dict[str, Dict]:
    """{container name: {"status": docker status, "health": str|None,
    "restarts": int|None, "oom_killed": bool|None}} for every
    container on the host, or only for those in ``names`` (the others are not
    inspected). Raises DockerUnavailable."""
    return await asyncio.to_thread(_container_states_sync, names)


def service_status(service: Dict, states: Dict[str, Dict]) -> Dict:
    """``status`` (and ``health`` when Docker reports one) of one catalog entry."""
    st = states.get(service["container"])
    if st is None:
        return {"status": NOT_DEPLOYED}
    out = {"status": st["status"]}
    if st.get("health"):
        out["health"] = st["health"]
    return out


def _container_logs_sync(container: str, tail: int) -> Optional[bytes]:
    """Raw ``docker logs --timestamps --tail`` output, None if no such container."""
    client = _client()
    try:
        try:
            c = client.containers.get(container)
        except docker.errors.NotFound:
            return None
        return c.logs(tail=tail, timestamps=True, stdout=True, stderr=True)
    except DockerUnavailable:
        raise
    except Exception as e:
        raise _unavailable(f"cannot read logs of {container}", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


async def container_logs(container: str, tail: int) -> Optional[bytes]:
    return await asyncio.to_thread(_container_logs_sync, container, tail)


def _docker_version_sync() -> str:
    client = _client()
    try:
        return str(client.version().get("Version") or "unknown version")
    except Exception as e:
        raise _unavailable("Docker did not answer", e)
    finally:
        try:
            client.close()
        except Exception:
            pass


async def docker_version() -> str:
    return await asyncio.to_thread(_docker_version_sync)


# loadout-manager/profiles.yaml, next to main.py (the loadouts POST /activate/{name} applies).
PROFILES_PATH = Path(__file__).resolve().parent.parent / "profiles.yaml"


_profiles_cache = FileCache()


def _read_profiles() -> Dict[str, Dict]:
    try:
        data = _mapping(yaml.safe_load(PROFILES_PATH.read_text()))
        profiles = _mapping(data.get("profiles"))
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as e:
        _warn_unreadable(PROFILES_PATH, "no loadouts are read from it", e)
        return profiles_file.Builtins()
    _warned.pop(str(PROFILES_PATH), None)
    return profiles_file.check(profiles)


def load_profiles() -> Dict[str, Dict]:
    """The usable loadouts of profiles.yaml (``.unusable`` names the others);
    none if the file cannot be read.

    Parsed again only when the file changes: is_gpu_service() calls this once
    per catalog entry (#274). Returns a copy the caller may modify."""
    return copy.deepcopy(_profiles_cache.get([PROFILES_PATH], _read_profiles))
