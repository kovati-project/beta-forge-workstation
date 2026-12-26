"""What the fake Docker clients share: ``containers.list(sparse=True)`` and
``containers.get(<full ID>)`` as docker-py has them.

GET /api/services and /api/metrics/containers list with ``sparse=True`` (one
API call) and inspect only the containers they need (api/runtime.py
list_inspected). A sparse entry carries the list endpoint's fields: ``Id``,
``Names`` (``["/name"]``) and ``State`` (the status string); docker-py's
``name`` is None for it. A fake container without an ``id`` uses its name.
"""

from types import SimpleNamespace

from docker.errors import NotFound


def container_id(c) -> str:
    return getattr(c, "id", None) or c.name.lstrip("/")


def sparse_entry(c) -> SimpleNamespace:
    cid = container_id(c)
    return SimpleNamespace(id=cid, name=None, status=c.status,
                           attrs={"Id": cid, "Names": ["/" + c.name.lstrip("/")], "State": c.status})


def listed(containers, all=False, sparse=False, filters=None):
    """containers.list as docker-py answers it, over fake containers."""
    out = [c for c in containers if all or c.status == "running"]
    if filters and "name" in filters:
        out = [c for c in out if filters["name"] in c.name]
    return [sparse_entry(c) for c in out] if sparse else out


def by_id(containers, cid):
    """containers.get with a full container ID (never a name or a prefix)."""
    for c in containers:
        if container_id(c) == cid:
            return c
    raise NotFound(f"No such container: {cid}")
