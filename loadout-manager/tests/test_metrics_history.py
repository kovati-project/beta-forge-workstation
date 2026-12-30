"""
Monitor history endpoints (#198):

  GET /api/metrics/gpu/history?range=1h|4h|8h|12h|24h
  GET /api/metrics/system/history?range=...

Prometheus is replaced by an httpx.MockTransport behind api.metrics_history's
AsyncClient; nothing leaves the process. This proves the request we send (only
allow-listed queries, a bounded step per range), how the answer is reshaped, and
that every failure comes back as a 503 whose detail.message says why (#289)
instead of data that was not measured. It can NOT prove that a live Prometheus accepts
these PromQL expressions or that dcgm-exporter / node-exporter label their series
the way the fake does (`gpu`, `mountpoint`); see the PR's host checks.
"""

import re
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import yaml

from test_api_access import CADDY_IP, LAN_IP, _client, _make_key, access, enforce  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
NOW = 1_800_000_000
RANGE_TABLE = {"1h": 30, "4h": 60, "8h": 120, "12h": 180, "24h": 300}
SPAN = {"1h": 3600, "4h": 14400, "8h": 28800, "12h": 43200, "24h": 86400}


class FakePrometheus:
    """Answers /api/v1/query_range like Prometheus would, from `data`."""

    def __init__(self):
        self.requests = []      # (path, params dict)
        self.gpus = ["0", "1", "2", "3"]
        self.mounts = ["/", "/data"]
        self.fail = None        # exception raised by the transport
        self.status = 200
        self.body = None        # raw replacement body (dict) when set
        self.empty = set()      # substrings of queries that return no series
        self.extra = {}         # substring -> list of extra series (metric, values)
        self.mutate = None      # callable(query, series) to tamper with the answer

    def _matrix(self, series):
        return {"status": "success", "data": {"resultType": "matrix", "result": series}}

    def handler(self, request):
        if self.fail:
            raise self.fail
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.requests.append((request.url.path, q))
        if self.body is not None:
            return httpx.Response(self.status, json=self.body)
        if self.status != 200:
            return httpx.Response(self.status, text="upstream broke")
        start, end, step = int(q["start"]), int(q["end"]), int(q["step"])
        times = list(range(start, end + 1, step))
        query = q["query"]
        if any(s in query for s in self.empty):
            return httpx.Response(200, json=self._matrix([]))
        series = []
        if "DCGM_FI_DEV_FB_USED" in query:
            for g in self.gpus:                    # DCGM reports MiB
                series.append({"metric": {"gpu": g}, "values": [[t, "2048"] for t in times]})
        elif "DCGM" in query:
            base = {"GPU_UTIL": 50, "GPU_TEMP": 60, "POWER_USAGE": 120}
            key = next(k for k in base if k in query)
            for g in self.gpus:
                series.append({"metric": {"gpu": g},
                               "values": [[t, str(base[key] + int(g))] for t in times]})
        elif "node_filesystem" in query:
            for m in self.mounts:
                series.append({"metric": {"mountpoint": m}, "values": [[t, "41.5"] for t in times]})
        else:
            series.append({"metric": {}, "values": [[t, "12.345"] for t in times]})
        for needle, more in self.extra.items():
            if needle in query:
                series += more
        if self.mutate:
            self.mutate(query, series)
        return httpx.Response(200, json=self._matrix(series))


@pytest.fixture
def prom(lm, monkeypatch):
    from api import metrics_history
    fake = FakePrometheus()
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake.handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(metrics_history.httpx, "AsyncClient", factory)
    monkeypatch.setattr(metrics_history, "_now", lambda: NOW)
    monkeypatch.setattr(metrics_history, "PROMETHEUS_URL", "http://prom.internal:9090")
    fake.module = metrics_history
    fake.client = lm.client
    return fake


# ── GPU history ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rng,step", RANGE_TABLE.items())
def test_each_range_uses_its_step_and_stays_a_few_hundred_points(prom, rng, step):
    body = prom.client.get(f"/api/metrics/gpu/history?range={rng}").json()
    assert body["available"] is True
    assert (body["range"], body["step"]) == (rng, step)
    assert body["end"] == NOW and body["start"] == NOW - SPAN[rng]
    assert set(body["metrics"]) == {"utilization", "vram_used", "temperature", "power"}
    for m in body["metrics"].values():
        assert sorted(m["series"]) == ["0", "1", "2", "3"]
        for points in m["series"].values():
            assert 100 <= len(points) <= 300
            assert points[0][0] == NOW - SPAN[rng] and points[-1][0] <= NOW
    # four queries, all at the table's step, against Prometheus' query_range
    assert len(prom.requests) == 4
    for path, q in prom.requests:
        assert path == "/api/v1/query_range"
        assert (int(q["step"]), int(q["start"]), int(q["end"])) == (step, NOW - SPAN[rng], NOW)


def test_default_range_is_one_hour(prom):
    body = prom.client.get("/api/metrics/gpu/history").json()
    assert body["range"] == "1h" and body["step"] == 30


def test_metrics_are_reshaped_with_units_and_thresholds(prom):
    m = prom.client.get("/api/metrics/gpu/history?range=1h").json()["metrics"]
    assert m["vram_used"]["unit"] == "GiB"
    assert m["vram_used"]["series"]["0"][0][1] == 2.0           # 2048 MiB -> 2 GiB
    assert m["utilization"]["series"]["3"][0][1] == 53.0       # string values become numbers
    assert m["temperature"]["series"]["1"][0][1] == 61.0
    assert m["power"]["unit"] == "W" and m["power"]["series"]["2"][0][1] == 122.0
    assert [t["value"] for t in m["temperature"]["thresholds"]] == [83, 90]
    assert [t["value"] for t in m["power"]["thresholds"]] == [230]
    assert m["utilization"]["thresholds"] == [] and m["vram_used"]["thresholds"] == []


@pytest.mark.parametrize("limits,line", [
    ([300, 300, 300, 300], [300]),          # another card
    ([230, 300, 230, 300], []),             # mixed: no line is right for all
    ([300, 300, None, 300], []),            # one card reports none
    ([300, 300], []),                       # a charted GPU NVML does not list
    ([], []),                               # NVML lists nothing
])
def test_power_line_is_the_limit_the_charted_gpus_report(prom, lm, limits, line):
    lm.nvml.devices = [{"total_gb": 24.0, "free_gb": 24.0, "limit_w": w or 0} for w in limits]
    power = prom.client.get("/api/metrics/gpu/history").json()["metrics"]["power"]
    assert [t["value"] for t in power["thresholds"]] == line
    assert [t["label"] for t in power["thresholds"]] == [f"Power limit {w} W" for w in line]
    assert sorted(power["series"]) == ["0", "1", "2", "3"]      # the data stays


def test_only_allow_listed_queries_reach_prometheus(prom):
    """Nothing the caller sends can end up in PromQL."""
    prom.client.get("/api/metrics/gpu/history?range=1h&query=up&metric=x&step=1&start=0")
    queries = {q["query"] for _, q in prom.requests}
    assert queries == {
        "avg by (gpu) (avg_over_time(DCGM_FI_DEV_GPU_UTIL[30s]))",
        "max by (gpu) (max_over_time(DCGM_FI_DEV_FB_USED[30s]))",
        "max by (gpu) (max_over_time(DCGM_FI_DEV_GPU_TEMP[30s]))",
        "avg by (gpu) (avg_over_time(DCGM_FI_DEV_POWER_USAGE[30s]))",
    }
    assert all(q["step"] == "30" for _, q in prom.requests)


@pytest.mark.parametrize("bad", ["2h", "48h", "", "1h;up", "../x", "0", "999999999", "1H"])
def test_unknown_ranges_are_rejected_before_any_upstream_call(prom, bad):
    r = prom.client.get("/api/metrics/gpu/history", params={"range": bad})
    assert r.status_code == 422
    assert prom.requests == []


def test_nan_and_garbage_samples_are_dropped_not_zeroed(prom):
    def poison(query, series):
        if "GPU_UTIL" in query:
            vals = series[0]["values"]
            vals[0][1] = "NaN"
            vals[1][1] = "+Inf"
            vals[2] = [vals[2][0], "oops"]

    prom.mutate = poison
    body = prom.client.get("/api/metrics/gpu/history?range=1h").json()
    util0 = body["metrics"]["utilization"]["series"]["0"]
    assert len(util0) == 121 - 3
    assert all(isinstance(v, float) for _, v in util0)
    assert util0[0][0] == NOW - 3600 + 3 * 30            # the three bad samples are gaps


def test_series_with_unexpected_labels_are_ignored_and_bounded(prom):
    prom.extra["GPU_TEMP"] = [
        {"metric": {"gpu": "abc"}, "values": [[NOW, "1"]]},          # not an index
        {"metric": {}, "values": [[NOW, "1"]]},                       # no gpu label
        {"metric": {"gpu": "0"}, "values": [[NOW, "999"]]},           # duplicate of GPU 0
    ] + [{"metric": {"gpu": str(i)}, "values": [[NOW, "5"]]} for i in range(10, 30)]
    temp = prom.client.get("/api/metrics/gpu/history").json()["metrics"]["temperature"]["series"]
    assert "abc" not in temp
    assert temp["0"][0][1] == 60.0                                    # first one wins
    assert len(temp) <= 4                                             # one colour each
    assert list(temp)[:4] == ["0", "1", "2", "3"]                     # numeric order


def test_series_beyond_the_limit_are_named(prom):
    prom.gpus = ["0", "1", "2", "3", "4", "10"]
    metrics = prom.client.get("/api/metrics/gpu/history").json()["metrics"]
    assert {tuple(m["not_shown"]) for m in metrics.values()} == {("4", "10")}
    prom.gpus = ["0", "1", "2", "3"]
    metrics = prom.client.get("/api/metrics/gpu/history").json()["metrics"]
    assert all(m["not_shown"] == [] for m in metrics.values())


def test_gpu_label_with_a_trailing_newline_is_not_an_index():
    # MAX_SERIES would hide an extra series in a response, so check the label filter.
    from api import metrics_history as history_mod
    assert history_mod._series_key({"gpu": "0"}, "gpu") == "0"
    assert history_mod._series_key({"gpu": "0\n"}, "gpu") is None


def test_queries_aggregate_away_labels_that_change_when_dcgm_is_recreated(prom):
    """dcgm-exporter's Hostname label changes on recreate; the stub cannot run
    PromQL, so check the aggregation is in the query text (by (gpu) / by (mountpoint))."""
    prom.client.get("/api/metrics/gpu/history")
    prom.client.get("/api/metrics/system/history")
    for _, q in prom.requests:
        query = q["query"]
        assert "by (gpu)" in query or "by (mountpoint)" in query or query.startswith(
            ("100 * max(", "100 * (1 - sum(")), query


def test_two_series_for_one_gpu_are_joined_not_dropped(prom):
    """Guard for a Prometheus that still returns one series per label set."""
    def split(query, series):
        if "GPU_TEMP" in query:
            old = series[0]
            half = len(old["values"]) // 2
            series[:] = [
                {"metric": {"gpu": "0", "Hostname": "old"}, "values": old["values"][:half]},
                {"metric": {"gpu": "0", "Hostname": "new"}, "values": old["values"][half:]},
            ] + series[1:]

    prom.mutate = split
    temp = prom.client.get("/api/metrics/gpu/history").json()["metrics"]["temperature"]["series"]
    assert len(temp["0"]) == 121                       # both halves, no hole
    assert [p[0] for p in temp["0"]] == sorted(p[0] for p in temp["0"])
    assert sorted(temp) == ["0", "1", "2", "3"]


def test_partial_data_is_available_with_empty_series_for_the_gap(prom):
    prom.empty = {"GPU_TEMP"}
    body = prom.client.get("/api/metrics/gpu/history").json()
    assert body["available"] is True
    assert body["metrics"]["temperature"]["series"] == {}
    assert len(body["metrics"]["power"]["series"]) == 4


def _fail_only(prom, needle, how):
    """`how(request)` answers the queries that contain `needle`."""
    real = prom.handler

    async def handler(request):
        if needle in str(request.url):
            answer = how(request)
            return await answer if hasattr(answer, "__await__") else answer
        return real(request)
    prom.handler = handler


def _raise(error):
    raise error


async def _hang(_request):
    import asyncio
    await asyncio.sleep(5)


@pytest.mark.parametrize("how,reason", [
    (lambda r: httpx.Response(422, json={"status": "error", "errorType": "execution"}),
     "Prometheus query failed (execution)"),
    (lambda r: httpx.Response(503, text="<html>"), "Prometheus returned HTTP 503; it may still be starting"),
    (lambda r: _raise(httpx.ConnectError("prom.internal")), "Prometheus is unreachable; check that the prometheus container is running"),
    (lambda r: _raise(httpx.ConnectTimeout("prom.internal")), "Prometheus is unreachable; check that the prometheus container is running"),
    (lambda r: _raise(httpx.RemoteProtocolError("prom.internal")),
     "Prometheus closed the connection without a complete answer"),
    (lambda r: httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": ["x"]}}),
     "Prometheus returned an unexpected response"),
    (lambda r: _raise(RuntimeError("prom.internal")), "Prometheus query failed; see the loadout-manager log"),
    (_hang, "Prometheus timed out"),
])
def test_one_failed_query_leaves_the_other_graphs(prom, monkeypatch, how, reason):
    monkeypatch.setattr(prom.module, "REQUEST_TIMEOUT_S", 1.0)
    _fail_only(prom, "GPU_TEMP", how)
    r = prom.client.get("/api/metrics/gpu/history")
    assert r.status_code == 200, r.text
    metrics = r.json()["metrics"]
    assert metrics["temperature"]["error"] == reason and metrics["temperature"]["series"] == {}
    assert [t["value"] for t in metrics["temperature"]["thresholds"]] == [83, 90]
    for name in ("utilization", "vram_used", "power"):
        assert metrics[name]["error"] is None and len(metrics[name]["series"]) == 4, name


def test_a_failed_query_with_nothing_else_to_show_gives_its_reason(prom):
    prom.empty = {"DCGM_FI_DEV_FB_USED", "GPU_UTIL", "POWER_USAGE"}
    _fail_only(prom, "GPU_TEMP", lambda r: httpx.Response(500, text="x"))
    assert _unavailable(prom.client.get("/api/metrics/gpu/history")) == "Prometheus returned HTTP 500"


def test_a_gpu_that_is_missing_stays_missing(prom):
    prom.gpus = ["0", "3"]
    series = prom.client.get("/api/metrics/gpu/history").json()["metrics"]["power"]["series"]
    assert sorted(series) == ["0", "3"]


# ── Prometheus unavailable ───────────────────────────────────────────────────

def _unavailable(r):
    # #289: 503 with the error body (was 200 {"available": false, "reason": ...})
    assert r.status_code == 503
    body = r.json()
    assert set(body) == {"detail"} and set(body["detail"]) == {"message"}   # no half-filled data
    reason = body["detail"]["message"]
    assert reason
    assert "prom.internal" not in reason                 # no internal URLs to the browser
    return reason


@pytest.mark.parametrize("path", ["/api/metrics/gpu/history", "/api/metrics/system/history"])
def test_prometheus_unreachable(prom, path):
    prom.fail = httpx.ConnectError("name resolution failed")
    r = prom.client.get(path + "?range=4h")
    assert "unreachable" in _unavailable(r)


def test_no_http_client_is_a_503(prom, monkeypatch):
    def broken(**_kwargs):
        raise ValueError("bad proxy address")
    monkeypatch.setattr(httpx, "AsyncClient", broken)
    assert _unavailable(prom.client.get("/api/metrics/gpu/history")) == "Prometheus query failed; see the loadout-manager log"


def test_prometheus_timeout(prom):
    prom.fail = httpx.ReadTimeout("slow")
    assert "timed out" in _unavailable(prom.client.get("/api/metrics/gpu/history"))


def test_a_stalled_prometheus_is_cut_off_by_the_overall_timeout(prom, monkeypatch):
    import asyncio

    async def stall(request):
        await asyncio.sleep(5)
        return httpx.Response(200, json={})

    prom.handler = stall
    monkeypatch.setattr(prom.module, "REQUEST_TIMEOUT_S", 0.05)
    assert "timed out" in _unavailable(prom.client.get("/api/metrics/gpu/history"))


def test_prometheus_http_error_with_html_body(prom):
    prom.status = 503
    assert "503" in _unavailable(prom.client.get("/api/metrics/gpu/history"))


def test_prometheus_query_error_json(prom):
    prom.status = 422
    prom.body = {"status": "error", "errorType": "timeout", "error": "query timed out"}
    assert "timed out" in _unavailable(prom.client.get("/api/metrics/gpu/history"))


@pytest.mark.parametrize("body", [
    {"status": "success", "data": {"resultType": "vector", "result": []}},
    {"status": "success"},
    ["not", "an", "object"],
])
def test_unexpected_prometheus_shape(prom, body):
    prom.body = body
    _unavailable(prom.client.get("/api/metrics/gpu/history"))


def test_no_data_at_all_is_unavailable_not_empty_graphs(prom):
    prom.empty = {"DCGM"}
    reason = _unavailable(prom.client.get("/api/metrics/gpu/history?range=8h"))
    assert "no GPU data" in reason and "8h" in reason


# ── system history ───────────────────────────────────────────────────────────

def test_system_history_cpu_ram_storage(prom):
    body = prom.client.get("/api/metrics/system/history?range=24h").json()
    assert body["available"] is True and body["step"] == 300
    m = body["metrics"]
    assert set(m) == {"cpu", "ram", "storage"}
    assert list(m["cpu"]["series"]) == ["host"] and list(m["ram"]["series"]) == ["host"]
    assert m["cpu"]["series"]["host"][0][1] == 12.35
    assert sorted(m["storage"]["series"]) == ["/", "/data"]
    assert [t["value"] for t in m["storage"]["thresholds"]] == [90]
    assert m["cpu"]["unit"] == "%" == m["ram"]["unit"] == m["storage"]["unit"]
    for _, q in prom.requests:
        assert q["step"] == "300"
    queries = [q["query"] for _, q in prom.requests]
    assert any("node_cpu_seconds_total" in q and "[300s]" in q for q in queries)
    assert any("node_filesystem_avail_bytes{fstype=~\"ext4|xfs\"}" in q for q in queries)
    assert all("{step}" not in q and "{rate_window}" not in q for q in queries)


def test_system_cpu_rate_window_is_never_shorter_than_two_scrapes(prom):
    prom.client.get("/api/metrics/system/history?range=1h")      # step 30 s
    cpu = next(q["query"] for _, q in prom.requests if "node_cpu_seconds_total" in q["query"])
    assert "[60s]" in cpu


def test_promtool_runs_the_cpu_query_of_every_range(prom):
    """What it answers beside a gap is in configs/prometheus/tests/history_test.yml;
    promtool runs that in CI."""
    from api import metrics_history
    asked = set()
    for name in metrics_history.RANGES:
        prom.requests.clear()
        prom.client.get(f"/api/metrics/system/history?range={name}")
        asked |= {q["query"] for _, q in prom.requests if "node_cpu_seconds_total" in q["query"]}
    repo = Path(__file__).resolve().parents[2]
    doc = yaml.safe_load((repo / "configs/prometheus/tests/history_test.yml").read_text(encoding="utf-8"))
    tested = {c["expr"] for t in doc["tests"] for c in t["promql_expr_test"]}
    assert tested == {f"round({q}, 0.01)" for q in asked}
    assert "tests/history_test.yml" in (repo / ".github/workflows/tests.yml").read_text(encoding="utf-8")


# ── thresholds follow configs/prometheus/alerts.yml ──────────────────────────

def test_thresholds_match_the_alert_rules(prom):
    import yaml
    rules = {r["alert"]: r["expr"]
             for g in yaml.safe_load((REPO / "configs/prometheus/alerts.yml").read_text())["groups"]
             for r in g["rules"] if "alert" in r}
    mh = prom.module
    temp = {t["value"] for t in mh.GPU_THRESHOLDS["temperature"]}
    assert temp == {int(re.search(r"> (\d+)", rules[n]).group(1))
                    for n in ("GPUHighTemperature", "GPUCriticalTemperature")}
    assert mh.SYSTEM_THRESHOLDS["storage"][0]["value"] == 100 * float(
        re.search(r"> ([\d.]+)\s*$", rules["FilesystemCritical"].strip()).group(1))
    assert mh.SYSTEM_THRESHOLDS["ram"][0]["value"] == 100 - 100 * float(
        re.search(r"< ([\d.]+)\s*$", rules["SystemMemoryLow"].strip()).group(1))
    # alerts.yml has no power rule (the card sits at its power limit under load)
    assert not any("POWER" in e for e in rules.values())


def test_storage_chart_and_alert_count_the_same_space(prom):
    import yaml
    rule = next(r["expr"]
                for g in yaml.safe_load((REPO / "configs/prometheus/alerts.yml").read_text())["groups"]
                for r in g["rules"] if r.get("alert") == "FilesystemCritical")
    counted = lambda expr: set(re.findall(r"node_filesystem_\w+_bytes", expr))
    # avail, not free: otherwise the chart passes its line without an alert
    assert counted(rule) == counted(prom.module.SYSTEM_METRICS["storage"]["query"]) == {
        "node_filesystem_avail_bytes", "node_filesystem_size_bytes"}


def test_every_range_keeps_series_within_a_few_hundred_points(prom):
    for name, (span, step) in prom.module.RANGES.items():
        assert span // step + 1 <= 300, name


# ── access ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/metrics/gpu/history", "/api/metrics/system/history"])
def test_history_needs_credentials_when_enforcement_is_on(lm, prom, enforce, path):
    assert _client(lm, LAN_IP).get(path).status_code == 401
    assert prom.requests == []
    raw = _make_key(enforce)
    r = _client(lm, LAN_IP).get(path, headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200 and r.json()["available"] is True


# ── the live endpoints ───────────────────────────────────────────────────────

def test_live_gpu_endpoint_no_longer_carries_the_in_memory_history(lm):
    body = lm.client.get("/api/metrics/gpu").json()
    assert all("vram_history" not in body[f"GPU{i}"] for i in range(4))
    lm.telemetry_down()
    body = lm.client.get("/api/metrics/gpu").json()
    assert all("vram_history" not in body[f"GPU{i}"] for i in range(4))


def test_system_metrics_carry_per_core_load(lm, monkeypatch):
    from api import metrics
    monkeypatch.setattr(metrics.psutil, "cpu_percent",
                        lambda interval=None, percpu=False: [10.04, 30.0, 50.0, 90.0] if percpu else 0)
    body = lm.client.get("/api/metrics/system").json()
    assert body["cpu_cores"] == [10.0, 30.0, 50.0, 90.0]
    assert body["cpu_load_pct"] == 45.0


def test_system_metrics_sample_cpu_without_blocking(lm, monkeypatch):
    # interval=None is what keeps the async handler off a blocking sleep; the
    # first request starts its own sample and awaits it, so it still gets a
    # real value (test_cpu_load_shared.py).
    from api import metrics
    intervals = []

    def fake_cpu_percent(interval=None, percpu=False):
        intervals.append(interval)
        return [10.04, 30.0, 50.0, 90.0] if percpu else 0.0

    monkeypatch.setattr(metrics.psutil, "cpu_percent", fake_cpu_percent)
    body = lm.client.get("/api/metrics/system").json()
    assert intervals == [None, None]               # start and end of one sample, neither blocking
    assert body["cpu_cores"] == [10.0, 30.0, 50.0, 90.0]
    assert body["cpu_load_pct"] == 45.0


# ── answers with parts that cannot be charted ────────────────────────────────

def test_samples_that_are_no_numbers_are_left_out(prom):
    def spoil(query, series):
        if "node_memory" in query:
            series[0]["values"] = [[NOW - 90, "1"], [NOW - 60, None], [], ["NaN", "2"],
                                   [NOW - 30, "3"]]
    prom.mutate = spoil
    r = prom.client.get("/api/metrics/system/history")
    assert r.status_code == 200, r.text
    assert r.json()["metrics"]["ram"]["series"]["host"] == [[NOW - 90, 1], [NOW - 30, 3]]


def test_a_line_that_cannot_be_charted_does_not_take_the_others_with_it(prom):
    def spoil(query, series):
        if "node_filesystem" in query:
            series[:0] = [{"metric": {}, "values": [[NOW, "1"]]},
                          {"metric": {"mountpoint": "/empty"}, "values": []}]
    prom.mutate = spoil
    body = prom.client.get("/api/metrics/system/history").json()
    assert list(body["metrics"]["storage"]["series"]) == ["/", "/data"]


def test_the_charted_mounts_are_the_first_by_name_however_they_arrive(prom):
    prom.mounts = ["/z", "/data", "/b", "/", "/a"]
    body = prom.client.get("/api/metrics/system/history").json()
    assert list(body["metrics"]["storage"]["series"]) == ["/", "/a", "/b", "/data"]


def test_a_result_of_the_wrong_shape_is_503_not_500(prom):
    prom.body = {"status": "success", "data": {"resultType": "matrix", "result": ["x"]}}
    assert prom.client.get("/api/metrics/system/history").status_code == 503
