"""
GET /api/metrics/containers (#198 follow-up): memory and CPU from Prometheus
(cAdvisor), restart count and OOM state from Docker; a value that no source gave is
null, never 0 / false (the page used to show those defaults as facts).

Prometheus is an httpx.MockTransport, Docker a stub client. This can NOT prove that
cAdvisor labels containers with `name` as the fake does, or that the live Docker API
reports RestartCount / State.OOMKilled in the shape assumed here.
"""

import asyncio
import time
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

import docker_fakes


class FakeProm:
    def __init__(self):
        self.memory = {"vllm-4gpu": 8 * 1024 ** 3, "grafana": 200 * 1024 ** 2}
        self.cpu = {"vllm-4gpu": 153.456, "grafana": 0.0}
        self.fail = None
        self.cpu_fails = False
        self.queries = []
        self.answer = None      # answers instead of handler()

    def handler(self, request):
        if self.fail:
            raise self.fail
        q = parse_qs(request.url.query.decode())["query"][0]
        self.queries.append(q)
        if "container_cpu" in q:
            if self.cpu_fails:
                return httpx.Response(200, json={"status": "error", "errorType": "timeout"})
            data = self.cpu
        else:
            data = self.memory
        result = [{"metric": {"name": n}, "value": [1, str(v)]} for n, v in data.items()]
        return httpx.Response(200, json={"status": "success",
                                         "data": {"resultType": "vector", "result": result}})


class FakeContainer:
    def __init__(self, name, restarts, oom, state_extra=None):
        self.name = name
        self.status = "running"
        self.attrs = {"RestartCount": restarts, "State": {"OOMKilled": oom, **(state_extra or {})}}


@pytest.fixture
def cm(lm, monkeypatch):
    from api import metrics, runtime
    prom = FakeProm()
    real = httpx.AsyncClient
    monkeypatch.setattr(metrics.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(
                            lambda request: (prom.answer or prom.handler)(request)), **kw))
    docker = SimpleNamespace(error=None, lists=[], gets=[], containers=[
        FakeContainer("vllm-4gpu", 3, True), FakeContainer("grafana", 0, False)])

    def from_env(**options):
        if docker.error:
            raise docker.error
        def listed(all=False, sparse=False):
            docker.lists.append(sparse)
            return docker_fakes.listed(docker.containers, all, sparse)

        def get(cid):
            docker.gets.append(cid)
            return docker_fakes.by_id(docker.containers, cid)
        return SimpleNamespace(containers=SimpleNamespace(list=listed, get=get), close=lambda: None)

    monkeypatch.setattr(runtime, "docker", SimpleNamespace(from_env=from_env))
    prom.docker = docker
    prom.module = metrics
    prom.client = lm.client
    return prom


def _by_name(body):
    assert body["available"] is True
    return {c["name"]: c for c in body["containers"]}


def test_real_values_from_prometheus_and_docker(cm):
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert c["vllm-4gpu"] == {"name": "vllm-4gpu", "memory_mb": 8192.0, "cpu_percent": 153.5,
                              "restarts": 3, "oom_killed": True}
    assert c["grafana"]["restarts"] == 0 and c["grafana"]["oom_killed"] is False
    assert c["grafana"]["cpu_percent"] == 0.0           # measured zero, not a default


def test_docker_unreachable_gives_null_restarts_not_zero(cm):
    cm.docker.error = RuntimeError("no socket")
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    for row in c.values():
        assert row["restarts"] is None and row["oom_killed"] is None
        assert row["memory_mb"] > 0 and row["cpu_percent"] is not None


def test_container_unknown_to_docker_is_null(cm):
    cm.docker.containers = [FakeContainer("grafana", 1, False)]
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert c["vllm-4gpu"]["restarts"] is None and c["vllm-4gpu"]["oom_killed"] is None
    assert c["grafana"]["restarts"] == 1


def test_missing_docker_fields_are_null(cm):
    cm.docker.containers = [SimpleNamespace(name="grafana", status="running", attrs={"State": {}})]
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert c["grafana"]["restarts"] is None and c["grafana"]["oom_killed"] is None


def test_cpu_query_failure_nulls_cpu_only(cm):
    cm.cpu_fails = True
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert all(row["cpu_percent"] is None for row in c.values())
    assert c["vllm-4gpu"]["memory_mb"] == 8192.0 and c["vllm-4gpu"]["restarts"] == 3


def test_a_container_without_a_cpu_sample_is_null(cm):
    del cm.cpu["grafana"]
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert c["grafana"]["cpu_percent"] is None and c["vllm-4gpu"]["cpu_percent"] == 153.5


def test_prometheus_down_is_unavailable_not_an_empty_list(cm):
    cm.fail = httpx.ConnectError("refused")
    r = cm.client.get("/api/metrics/containers")
    assert r.status_code == 503             # #289: was 200 {"available": false}
    assert r.json() == {"detail": {
        "message": "Prometheus is unreachable; check that the prometheus container is running"}}


@pytest.mark.parametrize("status,reason", [
    (502, "Prometheus returned HTTP 502; it may still be starting"),
    (503, "Prometheus returned HTTP 503; it may still be starting"),
    (504, "Prometheus returned HTTP 504; it may still be starting"),
    (429, "Prometheus is busy (HTTP 429); try again in a moment"),
    (404, "Prometheus returned HTTP 404; check its address (PROMETHEUS_URL)"),
    (302, "Prometheus returned HTTP 302; check its address (PROMETHEUS_URL)"),
    (500, "Prometheus returned HTTP 500"),
])
def test_a_status_is_named_with_what_to_do(cm, status, reason):
    cm.answer = lambda request: httpx.Response(status, text="<html>secret</html>")
    r = cm.client.get("/api/metrics/containers")
    assert (r.status_code, r.json()["detail"]["message"]) == (503, reason)


@pytest.mark.parametrize("body,reason", [
    ({"status": "error", "errorType": "timeout", "error": "secret"}, "Prometheus timed out"),
    ({"status": "error", "errorType": "unavailable"}, "Prometheus is not ready; it may still be starting"),
    ({"status": "error", "errorType": "bad_data"}, "Prometheus query failed (bad_data)"),
    ({"status": "error", "errorType": "http://secret <b>"}, "Prometheus query failed"),
    ({"status": "error"}, "Prometheus query failed"),
    ({"status": "success", "data": {"resultType": "vector", "result": "x"}},
     "Prometheus returned an unexpected response"),
    ({"status": "success", "data": {"resultType": "matrix", "result": []}},
     "Prometheus returned an unexpected response"),
    ({"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": []}]}},
     "Prometheus returned an unexpected response"),
    (["x"], "Prometheus returned an unexpected response"),
])
def test_an_odd_answer_is_not_named_after_a_python_error(cm, body, reason):
    cm.answer = lambda request: httpx.Response(200, json=body)
    assert cm.client.get("/api/metrics/containers").json()["detail"]["message"] == reason


class Trickle(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(200):
            await asyncio.sleep(0.05)
            yield b" "


def test_an_answer_that_trickles_in_is_cut_off(cm, monkeypatch):
    monkeypatch.setattr(cm.module, "_CONTAINERS_QUERY_SECONDS", 0.3)
    cm.answer = lambda request: httpx.Response(200, stream=Trickle())
    began = time.monotonic()
    assert cm.client.get("/api/metrics/containers").json()["detail"]["message"] == "Prometheus timed out"
    assert time.monotonic() - began < 5         # 10 s without the limit


# ── one reading for all clients ──────────────────────────────────────────────

def _together(cm, count, leave=0):
    """`count` calls at the same time; the first `leave` are cancelled while they wait."""
    async def run():
        calls = [asyncio.ensure_future(cm.module._containers()) for _ in range(count)]
        await asyncio.sleep(0.05)
        for call in calls[:leave]:
            call.cancel()
        return await asyncio.gather(*calls[leave:])
    return asyncio.run(run())


@pytest.mark.parametrize("fails", [False, True])
def test_calls_at_the_same_time_share_one_reading(cm, fails):
    asked = []

    async def slow(request):
        asked.append(1)
        await asyncio.sleep(0.2)
        return httpx.Response(503) if fails else cm.handler(request)
    cm.answer = slow
    answers = _together(cm, 50, leave=1)        # the one that started it leaves
    assert len(asked) == 2                      # memory and CPU, once each
    assert len(answers) == 49 and all(a == answers[0] for a in answers)
    assert bool(answers[0][1]) is fails


def test_a_reading_that_broke_is_not_handed_out_again(cm, monkeypatch):
    async def broken(names):
        raise RuntimeError("bug")

    async def run():
        with monkeypatch.context() as m:
            m.setattr(cm.module.runtime, "container_states", broken)
            with pytest.raises(RuntimeError):
                await cm.module._containers()
        return await cm.module._containers()
    assert asyncio.run(run())[1] is None


def test_a_reading_is_handed_out_again_until_it_is_too_old(cm, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cm.module.time, "monotonic", lambda: now[0])

    async def run():
        for step in (0, 4.9, 0.2):
            now[0] += step
            await cm.module._containers()
            seen.append(len(cm.queries))
    seen = []
    asyncio.run(run())
    assert seen == [2, 2, 4]


def test_no_containers_reported_is_available_and_empty(cm):
    cm.memory = {}
    assert cm.client.get("/api/metrics/containers").json() == {"available": True, "containers": []}


def test_only_the_containers_prometheus_reported_are_inspected(cm):
    """One sparse list, then one inspect per container in the answer: a stopped
    container (no memory series) or one cAdvisor does not report is not
    inspected. docker-py's plain list(all=True) inspected every container on the
    host, one Docker API call each, on every 15 s poll."""
    cm.docker.containers += [FakeContainer(f"stopped-{i}", 0, False) for i in range(20)]
    c = _by_name(cm.client.get("/api/metrics/containers").json())
    assert c["vllm-4gpu"]["restarts"] == 3 and c["grafana"]["restarts"] == 0
    assert cm.docker.lists == [True]
    assert sorted(cm.docker.gets) == ["grafana", "vllm-4gpu"]
