"""
GET /api/services, polled every 10 s by every open UI, asks Docker once for the
container list and inspects only what that list does not say: a running
managed container (its uptime needs State.StartedAt) and a managed one whose
image (Config.Image) has not been seen. docker-py's plain list(all=True)
inspected every container on the host, one API call each, on every poll.

The image of a stopped container is remembered by container ID: a container's
config never changes, and a recreate makes a new ID.

Docker is a counting fake (tests/docker_fakes.py). What this can NOT prove: the
latency of the real Engine API.

The clock services.py reads uptime from is frozen (NOW), so two polls give the
same uptime_seconds: a real clock could tick between them.
"""

from datetime import datetime, timedelta, timezone

import pytest

import docker_fakes
from config import SERVICE_MAP

RUNNING = ["grafana", "searxng", "qdrant"]          # container names
STOPPED = ["minio", "comfyui"]
OTHERS = ["buildkit", "someone-elses-db", "portainer"]

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class Container:
    def __init__(self, name, status, image=None, cid=None, started="2026-01-01T00:00:00Z"):
        self.name = name
        self.id = cid or f"{name}-1"
        self.status = status
        self.attrs = {"Config": {"Image": image or f"img/{name}:1"},
                      "State": {"StartedAt": started}}


class CountingDocker:
    def __init__(self, *containers):
        self.cs = list(containers)
        self.containers = self
        self.lists = []
        self.gets = []

    def list(self, all=False, filters=None, sparse=False):
        self.lists.append({"all": all, "sparse": sparse})
        return docker_fakes.listed(self.cs, all, sparse, filters)

    def get(self, cid):
        self.gets.append(cid)
        return docker_fakes.by_id(self.cs, cid)

    def find(self, name):
        return next(c for c in self.cs if c.name == name)

    def reset(self):
        self.lists.clear()
        self.gets.clear()


@pytest.fixture
def host(lm, monkeypatch):
    from api import services
    assert set(RUNNING + STOPPED) <= set(SERVICE_MAP.values())
    assert not set(OTHERS) & set(SERVICE_MAP.values())
    d = CountingDocker(*[Container(n, "running") for n in RUNNING],
                       *[Container(n, "exited") for n in STOPPED],
                       *[Container(n, "running") for n in OTHERS])
    monkeypatch.setattr(services, "docker_client", d)
    monkeypatch.setattr(services, "datetime", _FrozenDatetime)
    d.get_services = lambda: _services(lm)
    return d


def _services(lm):
    r = lm.client.get("/api/services")
    assert r.status_code == 200, r.text
    return r.json()


def _by_container(body):
    return {s["container"]: s for s in body.values()}


def test_one_list_and_no_inspect_of_unmanaged_containers(host):
    host.get_services()
    assert host.lists == [{"all": True, "sparse": True}]
    assert sorted(host.gets) == sorted(f"{n}-1" for n in RUNNING + STOPPED)
    assert not {f"{n}-1" for n in OTHERS} & set(host.gets)


def test_a_stopped_container_is_inspected_once_then_its_image_is_remembered(host, monkeypatch):
    from api import services

    class Clock(datetime):      # uptime is in whole seconds: hold it between the two polls
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 1, tzinfo=tz)

    monkeypatch.setattr(services, "datetime", Clock)
    first = host.get_services()
    assert _by_container(first)["grafana"]["uptime_seconds"] > 0
    host.reset()
    second = host.get_services()
    assert host.lists == [{"all": True, "sparse": True}]
    assert sorted(host.gets) == sorted(f"{n}-1" for n in RUNNING)     # running ones only
    assert second == first                                              # same answer, same shape


def test_the_answer_is_what_inspecting_every_container_gives(host):
    """status, image and uptime as the full inspect reported them (#165: the
    image is the reference the container was started with)."""
    body = _by_container(host.get_services())
    for _ in range(2):
        for n in RUNNING:
            assert body[n]["status"] == "running" and body[n]["image"] == f"img/{n}:1"
            assert body[n]["uptime_seconds"] > 0
        for n in STOPPED:
            assert body[n]["status"] == "stopped" and body[n]["image"] == f"img/{n}:1"
            assert body[n]["uptime_seconds"] == 0
        body = _by_container(host.get_services())
    missing = next(c for c in SERVICE_MAP.values() if c not in RUNNING + STOPPED)
    assert body[missing]["status"] == "stopped" and body[missing]["image"] is None


def test_a_recreated_container_shows_its_new_image_at_the_next_poll(host):
    host.get_services()
    minio = host.find("minio")
    host.cs[host.cs.index(minio)] = Container("minio", "exited", image="img/minio:2", cid="minio-2")
    host.reset()
    assert _by_container(host.get_services())["minio"]["image"] == "img/minio:2"
    assert "minio-2" in host.gets


def test_a_container_that_starts_is_inspected_and_shows_its_uptime(host):
    host.get_services()
    host.find("minio").status = "running"
    host.reset()
    body = _by_container(host.get_services())
    assert body["minio"]["status"] == "running" and body["minio"]["uptime_seconds"] > 0
    assert "minio-1" in host.gets


def test_a_restarted_container_shows_its_new_start_time(host):
    """A running container is inspected on every poll, so a `docker restart`
    (same ID, same listed status) is never hidden by the image cache."""
    before = _by_container(host.get_services())["grafana"]["uptime_seconds"]
    just_now = NOW - timedelta(seconds=5)
    host.find("grafana").attrs["State"]["StartedAt"] = just_now.isoformat().replace("+00:00", "Z")
    after = _by_container(host.get_services())["grafana"]["uptime_seconds"]
    assert before > 3600 and after == 5


def test_a_removed_container_is_forgotten(host):
    from api import services
    host.get_services()
    assert "minio-1" in services._image_by_id
    host.cs.remove(host.find("minio"))
    body = _by_container(host.get_services())
    assert body["minio"]["image"] is None and body["minio"]["status"] == "stopped"
    assert "minio-1" not in services._image_by_id


def test_a_container_removed_between_list_and_inspect_is_left_out(host):
    real = host.get

    def gone(cid):
        if cid == "grafana-1":
            from docker.errors import NotFound
            raise NotFound(cid)
        return real(cid)
    host.get = gone
    body = _by_container(host.get_services())
    assert body["grafana"]["status"] == "stopped" and body["grafana"]["image"] is None
