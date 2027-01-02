"""
The fields of the answers the UI uses most, as the real app sends them.

ui/tests/apiShapes.json lists every field of these answers. This test asks the
app for each one (fakes for Docker, NVML, Prometheus, ...), with every optional
part filled in, and compares. ui/tests/mockApiShapes.test.mjs checks against the
same file that the UI's mock API sends no field that is not in it: such a field
hides from the UI tests that the UI reads something the API never sends (#705).
test_ui_api_contract.py checks the routes.

After a change to one of these answers:

    UPDATE_UI_SHAPES=1 python -m pytest tests/test_ui_api_shapes.py   (in loadout-manager/)
    npm run test:node                                                 (in ui/)

The second names the fields the mock API still sends. Search ui/src for them too.

A shape is an object {field: shape}, a list [shape of its elements] or "value"
(anything without fields). "*" is the key of a map keyed by names (MAPS).

Not proven: GET /api/traces passes Langfuse's trace objects through, so their
fields are only as true as LANGFUSE_TRACE below, which is copied from one
Langfuse version's source (LANGFUSE_VERSION), not recorded from a running one.
"""

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parents[2]
SHAPES_FILE = REPO / "ui" / "tests" / "apiShapes.json"
GIB = 1024 ** 3

# Where the keys of an object are names, not fields: {route: {path: key regex}}.
MAPS = {
    "GET /loadouts": {"": ".*"},
    "GET /api/services": {"": ".*"},
    "GET /api/metrics/gpu": {"": r"GPU\d+"},          # becomes "GPU*"
    "GET /api/storage/summary": {"errors": ".*"},
    "GET /api/traces": {"filters": ".*", "traces[].metadata": ".*"},
}

# GET /api/public/traces of Langfuse: a trace with the fields of its API
# definition and of its query (web/src/pages/api/public/traces/index.ts) in
# Langfuse 2.95.11. There is no model or status, and scores are ids. These files
# copy it; on an upgrade, check them against the new version's definition.
LANGFUSE_VERSION = "2.95.11"
LANGFUSE_COPIES = (
    "loadout-manager/tests/test_ui_api_shapes.py",
    "ui/tools/mock-api/data.js",
    "ui/tests/ui/llm-traces.test.jsx",
)
LANGFUSE_TRACE = {
    "id": "t1", "timestamp": "2026-01-01T00:00:00.000Z", "name": "chat", "latency": 1.5,
    "totalCost": 0.0, "input": "question", "output": "answer", "metadata": {"user": "u"},
    "sessionId": "s1", "userId": "u1", "release": "1", "version": "1", "tags": ["a"],
    "public": False, "htmlPath": "/project/p/traces/t1",
    "createdAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z",
    "projectId": "p", "observations": ["o1"], "scores": ["s1"],
    "externalId": "e1", "bookmarked": False,
}

ALERTMANAGER_ALERT = {
    "labels": {"alertname": "GPUHighTemperature", "severity": "warning", "instance": "gpu:0"},
    "annotations": {"summary": "hot", "description": "GPU 0 is hot"},
    "startsAt": "2026-01-01T00:00:00Z",
}


def _ok(response):
    assert response.status_code == 200, f"{response.request.url}: {response.text}"
    return response.json()


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def world(lm, api, svc, symlinks, monkeypatch, tmp_path):
    """The app with something behind every part of these answers."""
    from api import metrics, models, setup, storage, switch_steps, traces
    from api.envfile import EnvPendingError, PendingCopy

    state = SimpleNamespace(alertmanager=True, qdrant_info=True, trace_pages=None)

    def backends(request):
        path = request.url.path
        if path == "/api/v2/alerts":
            return (httpx.Response(200, json=[ALERTMANAGER_ALERT]) if state.alertmanager
                    else httpx.Response(500))
        if path == "/api/public/traces":
            meta = {"totalItems": 1}
            if state.trace_pages:
                meta["totalPages"] = state.trace_pages
            return httpx.Response(200, json={"data": [LANGFUSE_TRACE], "meta": meta})
        if path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [{"name": "docs"}]}})
        if path == "/collections/docs" and state.qdrant_info:
            return httpx.Response(200, json={"result": {
                "points_count": 3, "config": {"params": {"vectors": {"size": 8, "distance": "Cosine"}}}}})
        raise httpx.ConnectError("no such backend", request=request)

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(backends))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)

    # Langfuse keys
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "sk")

    # GPUs: NVML as conftest fakes it, plus what the hardware probe asks
    import pynvml
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda handle: "RTX 3090", raising=False)
    monkeypatch.setattr(setup, "_detect_nvlink_pairs", lambda: [[0, 3]])

    # the host
    usage = SimpleNamespace(total=100 * GIB, used=40 * GIB, free=60 * GIB, percent=40.0)
    host = SimpleNamespace(
        virtual_memory=lambda: SimpleNamespace(used=GIB, total=8 * GIB),
        disk_usage=lambda path: usage,
        cpu_percent=lambda interval=None, percpu=False: [1.0, 2.0],
        cpu_count=lambda logical=True: 2,
        boot_time=lambda: 0.0,
        disk_partitions=lambda all=False: [SimpleNamespace(
            device="/dev/sda1", mountpoint=str(tmp_path), fstype="ext4")],
    )
    for module in (metrics, setup, storage):
        monkeypatch.setattr(module, "psutil", host, raising=False)
    monkeypatch.setattr(storage, "_have_psutil", True)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage)   # the data disk

    # storage sources
    bucket = SimpleNamespace(name="datasets", creation_date=datetime(2026, 1, 1))
    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(
        list_buckets=lambda: [bucket], list_objects=lambda name, recursive: [SimpleNamespace(size=1)]))
    cursor = SimpleNamespace(execute=lambda sql: None, fetchall=lambda: [("langfuse", 1)],
                             close=lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(
        connect=lambda **kw: SimpleNamespace(cursor=lambda: cursor, close=lambda: None)),
        raising=False)

    # models on disk: one for vLLM, one outside it (registered by a link), a partial download,
    # a folder without weights
    vllm, checkpoints = tmp_path / "models" / "vllm", tmp_path / "checkpoints"
    _write(vllm / "model-a" / "config.json", "{}")
    _write(vllm / "model-a" / "model.safetensors", "w")
    _write(vllm / "no-weights" / "config.json", "{}")
    _write(vllm / "partial" / models.DOWNLOADING_MARKER, "org/repo")
    _write(checkpoints / "run" / "config.json", "{}")
    (vllm / "run").symlink_to(checkpoints / "run", target_is_directory=True)
    for link in models.VLLM_SLOTS.values():
        (vllm / link).symlink_to(vllm / "model-a", target_is_directory=True)
    # skipped: a broken link in the vLLM folder, a folder the scan cannot list
    (vllm / "gone").symlink_to(tmp_path / "nowhere", target_is_directory=True)
    locked = checkpoints / "locked"
    locked.mkdir()
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == locked:
            raise PermissionError(13, "denied")
        return real_iterdir(self)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", vllm)
    monkeypatch.setattr(models, "MODELS_ROOT", tmp_path / "models")
    monkeypatch.setattr(models, "CHECKPOINTS_ROOT", checkpoints)

    pending = PendingCopy(*["x"] * len(PendingCopy._fields))

    def env_pending():
        raise EnvPendingError([pending])

    return SimpleNamespace(client=lm.client, lm=lm, svc=svc, state=state, monkeypatch=monkeypatch,
                           storage=storage, switch_steps=switch_steps,
                           env_pending=env_pending)


# ── the answers: each builder returns every variant worth a field ────────────

def _with_a_lost_gpu(w, path):
    import pynvml
    real = pynvml.nvmlDeviceGetMemoryInfo
    with w.monkeypatch.context() as m:
        m.setattr(pynvml, "nvmlDeviceGetMemoryInfo", lambda h: real(h) if h else 1 / 0)
        return _ok(w.client.get(path))


def status(w):
    w.lm.make_active("inference-4gpu")
    w.lm.main.state.update(phase="pulling", last_stopped="idle", last_error="boom",
                           last_error_at=1.0,
                           skipped_services=[{"service": "nothing-of-that-name", "reason": "r"}],
                           switch_interrupted={"from": "idle", "to": "inference-4gpu",
                                               "started": 1.0, "loadout": "inference-4gpu",
                                               "not_running": ["vllm-embed"],
                                               "boot_restore": "idle",
                                               "boot_services": ["vllm-4gpu"],
                                               "boot_unless_running": ["vllm-4gpu"]})
    from api import models, switch_outcome
    with w.monkeypatch.context() as m:
        m.setattr(switch_outcome, "_health",                                # health
                  ("inference-4gpu", "waiting", ("vllm-4gpu",)))
        m.setattr(w.switch_steps.secrets_api, "refuse_if_env_pending", w.env_pending)
        m.setattr(w.lm.main, "_maintenance", ["a stack update"])            # busy
        m.setattr(models, "_download_state", {"status": "running"})         # restart_stops
        m.setattr(w.lm.main, "_state_not_saved", "r")                      # state_not_saved
        m.setattr(w.lm.main, "_state_unread", True)                        # state_not_read
        annotated = _ok(w.client.get("/status"))
    one_lost = _with_a_lost_gpu(w, "/status")                              # unreadable
    w.lm.telemetry_down()
    blind = _ok(w.client.get("/status"))
    w.lm.nvml.reset()
    return [annotated, one_lost, blind]


def loadouts(w):
    profiles = w.lm.main.load_profiles()
    name = next(iter(profiles))
    with w.monkeypatch.context() as m:      # no shipped loadout has compatible_with
        m.setattr(w.lm.main.models_api, "slot_warnings", lambda services: ["no model"])
        m.setattr(w.lm.main, "load_profiles",
                  # a custom loadout has a version
                  lambda: {**profiles, name: dict(profiles[name], compatible_with=["idle"],
                                                  version="v")})
        return [_ok(w.client.get("/loadouts"))]


def services(w):
    w.lm.make_active("inference-4gpu")
    w.svc.install(FakeContainer("searxng", "running"), FakeContainer("vllm-4gpu", "running"))
    with w.svc.mod._ENV_FILE.open("a") as env:          # disabled_reason
        env.write("DISABLED_SERVICES=label-studio\n")
    from api import service_probe
    w.monkeypatch.setattr(service_probe, "verdict",                    # status_detail
                          lambda name: "probe failed" if name == "vllm-4gpu" else None)
    return [_ok(w.client.get("/api/services"))]


def gpu_metrics(w):
    up = _ok(w.client.get("/api/metrics/gpu"))
    one_lost = _with_a_lost_gpu(w, "/api/metrics/gpu")
    w.lm.telemetry_down()
    down = _ok(w.client.get("/api/metrics/gpu"))
    w.lm.nvml.reset()
    return [up, one_lost, down]


def system_metrics(w):
    return [_ok(w.client.get("/api/metrics/system"))]


def alerts(w):
    live = _ok(w.client.get("/api/alerts"))
    _ok(w.client.post("/api/alerts/webhook", json={"version": "4", "status": "firing", "alerts": [
        dict(ALERTMANAGER_ALERT, status="firing", fingerprint="f")]}))
    w.state.alertmanager = False
    recorded = _ok(w.client.get("/api/alerts"))
    return [live, recorded]


def vllm_models(w):
    return [_ok(w.client.get("/api/models/vllm/local"))]


def local_models(w):
    return [_ok(w.client.get("/api/models/local"))]


def storage_summary(w):
    whole = _ok(w.client.get("/api/storage/summary"))
    with w.monkeypatch.context() as m:
        m.setattr(w.storage, "_minio", lambda: None)
        partly = _ok(w.client.get("/api/storage/summary"))
    with w.monkeypatch.context() as m:      # a row that could only partly be read says why
        def unreadable(name, recursive):
            raise RuntimeError("no listing")
        m.setattr(w.storage, "_minio", lambda: SimpleNamespace(
            list_buckets=lambda: [SimpleNamespace(name="b", creation_date=None)],
            list_objects=unreadable))
        m.setattr(w.storage, "_dir_size", lambda path: (0, "incomplete"))
        w.state.qdrant_info = False
        rows = _ok(w.client.get("/api/storage/summary"))
    return [whole, partly, rows]


def traces(w):
    from api import traces as api
    named = _ok(w.client.get("/api/traces", params={"name": "chat"}))
    with w.monkeypatch.context() as m:      # a latency search stopped by its bound
        m.setattr(api, "MAX_SCAN_PAGES", 1)
        m.setattr(w.state, "trace_pages", 2)
        bounded = _ok(w.client.get("/api/traces", params={"min_latency": 1e9}))
    assert bounded["searched_only_newest"] == 1
    return [named, bounded]


def keys(w):
    _ok(w.client.post("/api/keys/generate", params={"name": "a", "scope": "read-only"}))
    _ok(w.client.post("/api/keys/a/touch"))
    return [_ok(w.client.get("/api/keys"))]


def security_policies(w):
    w.monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "172.20.0.0/16")
    admin = _ok(w.client.post("/api/keys/generate", params={"name": "p", "scope": "admin"}))["key"]
    with w.monkeypatch.context() as m:      # require_auth_source is null while it is off
        m.setenv("LOADOUT_REQUIRE_AUTH", "true")
        return [_ok(w.client.get("/api/admin/security-policies",
                                 headers={"Authorization": f"Bearer {admin}"}))]


def setup_probe(w):
    return [_ok(w.client.post("/api/setup/probe"))]


ANSWERS = {
    "GET /status": status,
    "GET /loadouts": loadouts,
    "GET /api/services": services,
    "GET /api/metrics/gpu": gpu_metrics,
    "GET /api/metrics/system": system_metrics,
    "GET /api/alerts": alerts,
    "GET /api/models/vllm/local": vllm_models,
    "GET /api/models/local": local_models,
    "GET /api/storage/summary": storage_summary,
    "GET /api/traces": traces,
    "GET /api/keys": keys,
    "GET /api/admin/security-policies": security_policies,
    "POST /api/setup/probe": setup_probe,
}


# ── from answers to shapes ───────────────────────────────────────────────────

def merge(a, b, where):
    """One shape for two values of the same field. None: nothing seen yet."""
    if a is None or b is None:
        return b if a is None else a
    if a == "value" or b == "value":       # a text in one case, an object in another
        return b if a == "value" else a
    assert type(a) is type(b), f"{where}: a list in one answer, an object in another"
    if isinstance(a, list):
        return [merge(a[0], b[0], where + "[]")]
    return {k: merge(a.get(k), b.get(k), f"{where}.{k}") for k in {*a, *b}}


def shape(value, maps, where=""):
    if value is None:
        return None
    if isinstance(value, list):
        item = None
        for element in value:
            item = merge(item, shape(element, maps, where + "[]"), where + "[]")
        return [item]
    if not isinstance(value, dict):
        return "value"
    out = {}
    for key, child in value.items():
        if where in maps and re.fullmatch(maps[where], key):
            fixed = re.match(r"[^\\.*]*", maps[where]).group(0)     # "GPU" of GPU\d+
            key = fixed + "*"
        path = f"{where}.{key}" if where else key
        out[key] = merge(out.get(key), shape(child, maps, path), path)
    return out


def paths(node, where=""):
    """{path: "value" / "list" / "object"} of every field of a shape."""
    if isinstance(node, list):
        return {where or "[]": "list", **paths(node[0], where + "[]")}
    if not isinstance(node, dict):
        return {where: node}
    out = {where: "object"} if where else {}
    for key, child in node.items():
        out.update(paths(child, f"{where}.{key}" if where else key))
    return out


def test_every_field_of_these_answers_is_in_the_shape_file(world):
    built, unfilled = {}, []
    for route, answer in ANSWERS.items():
        merged = None
        for body in answer(world):
            merged = merge(merged, shape(body, MAPS.get(route, {})), route)
        built[route] = merged
        # A part no fake fills in would let the UI read anything there.
        unfilled += [f"{route}: {p or '(the whole answer)'}" for p, kind in paths(merged).items()
                     if kind is None or (kind == "object" and not any(
                         q.startswith(p + ".") for q in paths(merged)))]
    assert not unfilled, ("no answer has anything in these, so their fields are unknown; "
                          "fill them in in the builders above: " + ", ".join(unfilled))

    if os.environ.get("UPDATE_UI_SHAPES"):
        SHAPES_FILE.write_text(json.dumps(built, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    listed = json.loads(SHAPES_FILE.read_text(encoding="utf-8"))

    wrong = []
    for route in sorted({*built, *listed}):
        now, then = paths(built.get(route, {})), paths(listed.get(route, {}))
        wrong += [f"{route}: the API no longer sends {p}" for p in sorted(then.keys() - now.keys())]
        wrong += [f"{route}: the API now sends {p}" for p in sorted(now.keys() - then.keys())]
        wrong += [f"{route}: {p} was {then[p]}, is {now[p]}"
                  for p in sorted(now.keys() & then.keys()) if now[p] != then[p]]
    assert not wrong, ("ui/tests/apiShapes.json is out of date:\n  " + "\n  ".join(wrong)
                       + "\nRun: UPDATE_UI_SHAPES=1 python -m pytest tests/test_ui_api_shapes.py, "
                         "then npm run test:node in ui/")


def test_the_trace_fields_are_those_of_the_deployed_langfuse():
    compose = yaml.safe_load((REPO / "docker/compose.storage.yml").read_text(encoding="utf-8"))
    image = compose["services"]["langfuse"]["image"].split("@")[0]
    assert image == f"langfuse/langfuse:{LANGFUSE_VERSION}", (
        f"docker/compose.storage.yml runs {image}, but the trace fields and filters were taken "
        f"from Langfuse {LANGFUSE_VERSION}. Check GET /api/public/traces of the new version "
        f"(its fields and query parameters) against api/traces.py and {', '.join(LANGFUSE_COPIES)}, "
        "then change LANGFUSE_VERSION and the version noted in those files.")
    stale = [f for f in LANGFUSE_COPIES
             if f"Langfuse {LANGFUSE_VERSION}" not in (REPO / f).read_text(encoding="utf-8")]
    assert not stale, f"these do not say they are from Langfuse {LANGFUSE_VERSION}: {stale}"


def test_a_change_of_a_field_is_seen():
    before = shape({"a": [{"b": 1, "c": None}], "m": {"x": {"y": 1}}}, {"m": ".*"})
    after = shape({"a": [{"renamed": 1, "c": None}], "m": {"z": {"y": 1}}}, {"m": ".*"})
    assert paths(before).keys() - paths(after).keys() == {"a[].b"}
    assert paths(after).keys() - paths(before).keys() == {"a[].renamed"}
    assert shape({"GPU0": 1, "GPU1": 2, "error": "e"}, {"": r"GPU\d+"}) == {"GPU*": "value", "error": "value"}
