"""What is really deployed and running: the compose catalog plus live container state.

Shared by the endpoints that used to return hand-written service lists and
status strings (#124): /api/operations/{services,logs,diagnostics,runbook},
/api/network and /api/training/status.

* The catalog is read from the compose files in COMPOSE_DIR, so only services
  that exist in compose are ever listed, with the ports compose publishes.
* Container state comes from the Docker SDK (the socket loadout-manager already
  mounts). When Docker cannot be reached that is an error to report
  (``DockerUnavailable``), never a guess.
"""

import asyncio
import copy
import re
from pathlib import Path
from typing import Dict, List, Optional

import docker
import yaml

from . import secrets as secrets_api  # owns COMPOSE_DIR
from .filecache import FileCache

# One value per compose service that has no container: it was never created
# on this host (or was removed), which is different from "exited".
NOT_DEPLOYED = "not_deployed"

_VAR = re.compile(r"\$\{[^}]*\}")
_catalog_cache: Dict = {"key": None, "services": []}


class DockerUnavailable(Exception):
    """Docker could not be queried; str(exc) says why."""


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


def _read_catalog(compose_dir: Path) -> List[Dict]:
    services: List[Dict] = []
    for path in sorted(compose_dir.glob("compose.*.yml")):
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue                                     # an unreadable file lists nothing
        for name, spec in (data.get("services") or {}).items():
            spec = spec or {}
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


def compose_catalog() -> List[Dict]:
    """Every service defined in COMPOSE_DIR/compose.*.yml, in file order.

    Cached on the files' names and mtimes so the polled endpoints do not parse
    a dozen YAML files per request.
    """
    compose_dir = Path(secrets_api.COMPOSE_DIR)
    try:
        key = tuple((p.name, p.stat().st_mtime_ns) for p in sorted(compose_dir.glob("compose.*.yml")))
    except OSError:
        key = ()
    if _catalog_cache["key"] != (str(compose_dir), key):
        _catalog_cache["services"] = _read_catalog(compose_dir)
        _catalog_cache["key"] = (str(compose_dir), key)
    return [dict(s) for s in _catalog_cache["services"]]


def find_service(name: str) -> Optional[Dict]:
    """A catalog entry by container name, else by compose service name. Container
    names are unique; service names are not (``postgres`` is both the shared
    database in compose.storage.yml and Authentik's own in compose.auth.yml, whose
    container is ``authentik-postgres``), so a container name wins."""
    catalog = compose_catalog()
    return (next((s for s in catalog if s["container"] == name), None)
            or next((s for s in catalog if s["name"] == name), None))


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


def _client():
    try:
        return docker.from_env()
    except Exception as e:
        raise DockerUnavailable(f"cannot connect to Docker: {e or type(e).__name__}")


def _container_states_sync() -> Dict[str, Dict]:
    client = _client()
    try:
        states: Dict[str, Dict] = {}
        for c in client.containers.list(all=True):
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
        raise DockerUnavailable(f"cannot list containers: {e or type(e).__name__}")
    finally:
        try:
            client.close()
        except Exception:
            pass


async def container_states() -> Dict[str, Dict]:
    """{container name: {"status": docker status, "health": str|None,
    "restarts": int|None, "oom_killed": bool|None}} for every
    container on the host. Raises DockerUnavailable."""
    return await asyncio.to_thread(_container_states_sync)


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
        raise DockerUnavailable(f"cannot read logs of {container}: {e or type(e).__name__}")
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
        raise DockerUnavailable(f"Docker did not answer: {e or type(e).__name__}")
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
        return (yaml.safe_load(PROFILES_PATH.read_text()) or {}).get("profiles") or {}
    except (OSError, yaml.YAMLError):
        return {}


def load_profiles() -> Dict[str, Dict]:
    """The loadouts defined in profiles.yaml; {} if the file cannot be read.

    Parsed again only when the file changes: is_gpu_service() calls this once
    per catalog entry (#274). Returns a copy the caller may modify."""
    return copy.deepcopy(_profiles_cache.get([PROFILES_PATH], _read_profiles))
