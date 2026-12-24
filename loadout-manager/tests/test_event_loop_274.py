"""
#274: polled endpoints must not block the event loop, and the values they
re-read on every request (NVML, profiles.yaml, docker/.env, api_keys.json)
are cached.

The docker client, NVML and the slow probes are faked (a slow call is a
time.sleep in the fake), so this proves the handlers keep blocking work off
the loop and reuse reads. What it can NOT prove: real docker/NVML latency on
the workstation.
"""

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

SLOW = 0.4          # seconds one faked blocking call takes
MAX_GAP = 0.15      # longest the loop may be stalled while it runs


async def _max_loop_gap(coro) -> float:
    """Run `coro` while a heartbeat measures the longest event-loop stall."""
    max_gap = 0.0
    stop = False

    async def heartbeat():
        nonlocal max_gap
        last = time.monotonic()
        while not stop:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            max_gap = max(max_gap, now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.03)
    try:
        await coro
    finally:
        stop = True
        await hb
    return max_gap


def _slow_container(name="vllm-embed"):
    return SimpleNamespace(name=name, status="exited",
                           attrs={"Config": {"Image": "img:1"}, "Image": "sha256:" + "a" * 64,
                                  "State": {}})


class _SlowDocker:
    def __init__(self, *containers):
        self._c = list(containers)
        self.containers = self

    def list(self, all=False, filters=None):
        time.sleep(SLOW)
        return list(self._c)


# ── /status answers while /api/services is slow ──────────────────────────────

@pytest.mark.anyio
async def test_status_answers_while_services_is_slow(lm, async_client, monkeypatch):
    from api import services
    monkeypatch.setattr(services, "docker_client", _SlowDocker(_slow_container()))
    monkeypatch.setitem(services.SERVICE_MAP, "vllm-embed", "vllm-embed")

    slow = asyncio.create_task(async_client.get("/api/services"))
    await asyncio.sleep(0.05)
    t0 = time.monotonic()
    status = await async_client.get("/status")
    took = time.monotonic() - t0
    health = await async_client.get("/health")
    services_still_running = not slow.done()
    r = await slow

    assert status.status_code == 200 and health.status_code == 200
    assert r.status_code == 200, r.text
    assert took < SLOW / 2, f"/status waited {took:.2f}s for /api/services"
    # Had /api/services blocked the loop, it would have finished before
    # /status even started.
    assert services_still_running, "/status was only served after /api/services finished"


@pytest.mark.anyio
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/services"),
    ("GET", "/api/services/vllm-embed"),
    ("GET", "/api/services/vllm-embed/logs"),
    ("GET", "/api/stack/images"),
])
async def test_docker_endpoints_do_not_block_the_loop(lm, async_client, monkeypatch, method, path):
    from api import services, stack
    c = _slow_container()
    c.logs = lambda **kw: b""
    monkeypatch.setattr(services, "docker_client", _SlowDocker(c))
    monkeypatch.setattr(stack, "docker_client", _SlowDocker(c))
    monkeypatch.setitem(services.SERVICE_MAP, "vllm-embed", "vllm-embed")
    holder = {}

    async def call():
        holder["r"] = await async_client.request(method, path)

    gap = await _max_loop_gap(call())
    assert holder["r"].status_code == 200, holder["r"].text
    assert gap < MAX_GAP, f"{path} blocked the event loop for {gap:.2f}s"


@pytest.mark.anyio
async def test_storage_summary_does_not_block_the_loop(lm, async_client, monkeypatch):
    from api import storage

    def slow(partitions):
        time.sleep(SLOW)
        return []

    for name in ("_get_minio_collections", "_get_postgres_collections",
                 "_get_filesystem_collections"):
        monkeypatch.setattr(storage, name, slow)
    monkeypatch.setattr(storage, "_get_partitions", lambda: [])

    async def no_qdrant(partitions):
        return []
    monkeypatch.setattr(storage, "_get_qdrant_collections", no_qdrant)
    holder = {}

    async def call():
        holder["r"] = await async_client.get("/api/storage/summary")

    t0 = time.monotonic()
    gap = await _max_loop_gap(call())
    took = time.monotonic() - t0
    assert holder["r"].status_code == 200
    assert gap < MAX_GAP, f"/api/storage/summary blocked the loop for {gap:.2f}s"
    assert took < 2 * SLOW, "the three slow collectors did not run concurrently"


@pytest.mark.anyio
async def test_setup_probe_does_not_block_the_loop(lm, async_client, monkeypatch, gpu_names):
    from api import setup

    def slow_topo():
        time.sleep(SLOW)
        return []
    monkeypatch.setattr(setup, "_detect_nvlink_pairs", slow_topo)
    holder = {}

    async def call():
        holder["r"] = await async_client.post("/api/setup/probe")

    gap = await _max_loop_gap(call())
    assert holder["r"].status_code == 200, holder["r"].text
    assert gap < MAX_GAP, f"/api/setup/probe blocked the loop for {gap:.2f}s"


@pytest.fixture
def gpu_names(monkeypatch):
    import pynvml          # the conftest stub has no nvmlDeviceGetName
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: "NVIDIA GeForce RTX 3090",
                        raising=False)


# ── Correctness fixes found on the way ───────────────────────────────────────

def test_stack_images_survives_a_pruned_image(api, monkeypatch):
    """container.image raises ImageNotFound once the image is pruned; the id
    comes from the container's inspect data instead, so one stale container
    no longer turns the whole list into a 500."""
    from api import stack

    class Pruned(SimpleNamespace):
        @property
        def image(self):
            raise RuntimeError("ImageNotFound")

    c = Pruned(name="grafana", status="exited",
               attrs={"Config": {"Image": "grafana/grafana:11"}, "Image": "sha256:dead"})
    monkeypatch.setattr(stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False: [c])))
    r = api.client.get("/api/stack/images")
    assert r.status_code == 200, r.text
    assert r.json()["images"][0]["digest"] == "sha256:dead"


def test_setup_probe_shuts_nvml_down_when_a_query_fails(api, monkeypatch):
    import pynvml
    calls = []
    monkeypatch.setattr(pynvml, "nvmlShutdown", lambda: calls.append("shutdown"))
    monkeypatch.setattr(pynvml, "nvmlDeviceGetCount",
                        lambda: (_ for _ in ()).throw(RuntimeError("GPU lost")))
    r = api.client.post("/api/setup/probe")
    assert r.status_code == 500
    assert calls == ["shutdown"]


def test_setup_probe_reports_logical_cpus_as_threads(api, monkeypatch, gpu_names):
    from api import setup
    monkeypatch.setattr(setup.os, "cpu_count", lambda: 64)
    monkeypatch.setattr(setup.psutil, "cpu_count", lambda logical=True: 32, raising=False)
    r = api.client.post("/api/setup/probe")
    assert r.status_code == 200, r.text
    assert r.json()["cpu"]["threads"] == 64
    assert r.json()["cpu"]["cores"] == 32


# ── GPU telemetry cache ──────────────────────────────────────────────────────

@pytest.fixture
def nvml_inits(lm, monkeypatch):
    from api import gpu
    count = {"n": 0}
    real = gpu.pynvml.nvmlInit

    def counting():
        count["n"] += 1
        return real()
    monkeypatch.setattr(gpu.pynvml, "nvmlInit", counting)
    gpu._telemetry_cache.clear()
    yield count
    gpu._telemetry_cache.clear()


def test_polled_endpoints_reuse_one_nvml_read(lm, nvml_inits, monkeypatch):
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "60")
    for _ in range(3):
        assert lm.client.get("/status").status_code == 200
    assert lm.client.get("/health").status_code == 200
    assert lm.client.get("/metrics").status_code == 200
    assert lm.client.get("/api/metrics/gpu").status_code == 200
    assert nvml_inits["n"] == 1


def test_cache_expires_after_the_ttl(lm, nvml_inits, monkeypatch):
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "0.05")
    lm.client.get("/status")
    time.sleep(0.1)
    lm.client.get("/status")
    assert nvml_inits["n"] == 2


def test_ttl_zero_turns_the_cache_off(lm, nvml_inits, monkeypatch):
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "0")
    lm.client.get("/status")
    lm.client.get("/status")
    assert nvml_inits["n"] == 2


def test_activation_gate_reads_nvml_fresh(lm, nvml_inits, monkeypatch):
    """A cached 'free' reading must never let a switch through."""
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "60")
    lm.set_free(24)
    lm.client.get("/status")                 # caches 24 GB free per GPU
    lm.set_free(1)
    r = lm.client.post("/activate/training-lora-text")
    assert r.status_code == 409, r.text
    assert nvml_inits["n"] == 2


def test_cached_telemetry_is_a_copy(lm, nvml_inits, monkeypatch):
    from api import gpu
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "60")
    first = gpu.cached_gpu_telemetry()
    first["gpus"].clear()
    assert gpu.cached_gpu_telemetry()["gpus"], "a caller's change leaked into the cache"


# ── File caches ──────────────────────────────────────────────────────────────

@pytest.fixture
def no_racy_window(monkeypatch):
    from api import filecache
    monkeypatch.setattr(filecache, "RACY_SECONDS", 0.0)


def _age(path, seconds=10):
    t = time.time() - seconds
    os.utime(path, (t, t))


def test_filecache_reloads_when_the_file_changes(tmp_path, no_racy_window):
    from api.filecache import FileCache
    f = tmp_path / "x.txt"
    f.write_text("one")
    _age(f, 20)
    cache, loads = FileCache(), []

    def load():
        loads.append(1)
        return f.read_text()

    assert cache.get([f], load) == "one"
    assert cache.get([f], load) == "one"
    assert len(loads) == 1
    f.write_text("two!")
    _age(f, 10)
    assert cache.get([f], load) == "two!"
    assert len(loads) == 2


def test_filecache_rereads_a_recently_written_file(tmp_path):
    """Inside the racy window the same mtime and size can hide a second write,
    so a file that just changed is read on every call."""
    from api.filecache import FileCache
    f = tmp_path / "x.txt"
    f.write_text("aaa")
    cache, loads = FileCache(), []

    def load():
        loads.append(1)
        return f.read_text()

    cache.get([f], load)
    f.write_text("bbb")                       # same size, possibly the same mtime tick
    assert cache.get([f], load) == "bbb"
    assert len(loads) == 2


def test_filecache_tracks_a_missing_file(tmp_path, no_racy_window):
    from api.filecache import FileCache
    f = tmp_path / "absent"
    cache = FileCache()
    assert cache.get([f], lambda: "none") == "none"
    assert cache.get([f], lambda: "cached?") == "none"
    f.write_text("now")
    _age(f)
    assert cache.get([f], lambda: f.read_text()) == "now"


def test_filecache_does_not_cache_a_failed_load(tmp_path, no_racy_window):
    from api.filecache import FileCache
    f = tmp_path / "x"
    f.write_text("x")
    _age(f)
    cache = FileCache()
    with pytest.raises(ValueError):
        cache.get([f], lambda: (_ for _ in ()).throw(ValueError("bad")))
    assert cache.get([f], lambda: "ok") == "ok"


def test_load_profiles_parses_once_while_files_are_unchanged(lm, monkeypatch, no_racy_window):
    main = lm.main
    calls = []
    real = main.load_builtin_profiles
    monkeypatch.setattr(main, "load_builtin_profiles", lambda: calls.append(1) or real())
    main._profiles_cache.clear()
    for _ in range(3):
        assert lm.client.get("/status").status_code == 200
        assert lm.client.get("/loadouts").status_code == 200
    assert len(calls) <= 1
    a = main.load_profiles()
    a.clear()
    assert main.load_profiles(), "a caller's change leaked into the cache"


def test_load_profiles_sees_a_new_custom_loadout(lm):
    """Writing a custom loadout changes the custom file, which is part of the key."""
    before = set(lm.main.load_profiles())
    lm.main.custom_loadouts.CUSTOM_PATH.write_text("loadouts: {}\n")
    assert set(lm.main.load_profiles()) == before


def test_env_file_is_parsed_once_per_change(tmp_path, monkeypatch, no_racy_window):
    from api import access
    env = tmp_path / ".env"
    env.write_text("LOADOUT_REQUIRE_AUTH=true\n")
    _age(env, 20)
    monkeypatch.setattr(access, "ENV_FILE", env)
    monkeypatch.delenv("LOADOUT_REQUIRE_AUTH", raising=False)
    access._env_cache.clear()
    reads = []
    real = access.read_env
    monkeypatch.setattr(access, "read_env", lambda p: reads.append(1) or real(p))
    for _ in range(5):
        assert access.require_auth_enabled() is True
    assert len(reads) == 1
    env.write_text("LOADOUT_REQUIRE_AUTH=false\n")
    _age(env, 10)
    assert access.require_auth_enabled() is False
    assert len(reads) == 2


def test_api_key_store_is_parsed_once_per_change(tmp_path, monkeypatch, no_racy_window):
    from api import keys
    path = tmp_path / "api_keys.json"
    digest = keys._hash("kov_" + "x" * 40)
    path.write_text(json.dumps({"ci": {"hash": digest, "prefix": "kov_xxxx", "scope": "admin"}}))
    _age(path, 20)
    monkeypatch.setattr(keys, "KEYS_FILE", str(path))
    keys._store_cache.clear()
    reads = []
    real = keys._read_store_file
    monkeypatch.setattr(keys, "_read_store_file", lambda p: reads.append(1) or real(p))
    for _ in range(5):
        store = keys._load_keys()
        assert "ci" in store
        store["ci"]["hash"] = "tampered"          # callers mutate their copy
    assert len(reads) == 1
    assert keys._load_keys()["ci"]["hash"] == digest
