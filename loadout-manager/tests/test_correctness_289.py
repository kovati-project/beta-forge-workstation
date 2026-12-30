"""
#289: loadout-manager correctness, API consistency and test hermeticity.

Scheduler normalization, time zone and real outcome; per-key config checks and
the mask; a hung subprocess is reaped; capped voice uploads; /vectors/search
limits and status codes; alert fallback staleness; activity `n`; the custom
loadouts `skipped` race; partial model downloads; and that the test harness
itself does not read host paths.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from test_vram_gate import _run_one_scheduler_pass


# ── Scheduler ────────────────────────────────────────────────────────────────

def test_schedule_time_is_stored_normalized(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", tmp_path / "schedule.json")
    r = lm.client.post("/schedule", json={"profile": "idle", "time": "7:00"})
    assert r.status_code == 200, r.text
    assert r.json()["time"] == "07:00"   # "7:00" never matched strftime("%H:%M")


@pytest.mark.parametrize("bad", ["7", "24:00", "07:60", "07:00:00", " :00", "x7:00"])
def test_schedule_time_rejects_non_hhmm(lm, bad):
    r = lm.client.post("/schedule", json={"profile": "idle", "time": bad})
    assert r.status_code == 400


@pytest.mark.parametrize("days, status", [
    ([True], 422), ([False, 1], 422), ([1, "2"], 422), ([1.0], 422), ("0", 422), ({}, 422),
    ([7], 400), ([-1], 400)])
def test_schedule_days_rejects_booleans_and_non_ints(lm, days, status):
    r = lm.client.post("/schedule", json={"profile": "idle", "time": "07:00", "days": days})
    assert r.status_code == status, r.text


def test_schedule_days_are_deduplicated_and_sorted(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", tmp_path / "schedule.json")
    r = lm.client.post("/schedule", json={"profile": "idle", "time": "07:00", "days": [4, 0, 4]})
    assert r.status_code == 200 and r.json()["days"] == [0, 4]


def test_stored_unnormalized_time_is_fixed_on_load(lm, monkeypatch, tmp_path):
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps([{"id": "sch-1", "profile": "idle", "time": "7:05",
                                 "days": None, "enabled": True}]))
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", path)
    lm.main.load_schedule()
    assert lm.main.schedule[0]["time"] == "07:05"


def test_switch_cut_off_by_a_restart_is_not_left_running(lm, monkeypatch, tmp_path):
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps([{"id": "sch-1", "profile": "idle", "time": "07:05",
                                 "days": None, "enabled": True, "last_status": "running",
                                 "last_error": None}]))
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", path)
    lm.main.load_schedule()
    assert lm.main.schedule[0]["last_status"] == "failed"
    assert "restarted" in lm.main.schedule[0]["last_error"]


def test_get_schedule_reports_its_time_zone(lm):
    body = lm.client.get("/schedule").json()
    assert "UTC" in body["timezone"]          # e.g. "CET (UTC+01:00)"


def test_schedule_tz_setting_is_used(lm, monkeypatch):
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        zoneinfo.ZoneInfo("Asia/Tokyo")
    except Exception:
        pytest.skip("no IANA time zone database on this machine")
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Asia/Tokyo")
    now = lm.main._schedule_now()
    assert now.utcoffset() == timedelta(hours=9)
    assert lm.main._schedule_tz_label() == "Asia/Tokyo (UTC+09:00)"


def test_unknown_schedule_tz_falls_back_to_local_time(lm, monkeypatch):
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Not/AZone")
    assert lm.main._schedule_tz() is None
    assert lm.main._schedule_now().tzinfo is None


def test_compose_mounts_host_localtime():
    import yaml
    repo = Path(__file__).resolve().parents[2]
    svc = yaml.safe_load((repo / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    svc = svc["services"]["loadout-manager"]
    assert "/etc/localtime:/etc/localtime:ro" in svc["volumes"]
    assert any(e.startswith("LOADOUT_SCHEDULE_TZ=") for e in svc["environment"])


@pytest.mark.anyio
async def test_scheduled_switch_that_fails_is_recorded_as_failed(lm, monkeypatch):
    """`fired` used to be written before the switch ran; a switch whose `up`
    failed still read as fired."""
    lm.docker.rules.append(
        lambda c: subprocess.CompletedProcess(c.cmd, 1, "", "boom") if c.verb == "up" else None)
    await _run_one_scheduler_pass(lm, monkeypatch, "training-lora-text")
    await asyncio.sleep(0)
    entry = lm.main.schedule[0]
    assert entry["last_status"] == "failed"
    assert "compose.training.yml: exit 1" in entry["last_error"]


@pytest.mark.anyio
async def test_scheduled_switch_is_running_until_it_finishes(lm, monkeypatch):
    seen = []
    real = lm.main.do_switch

    async def spy(profile):
        seen.append(lm.main.schedule[0]["last_status"])
        await real(profile)

    monkeypatch.setattr(lm.main, "do_switch", spy)
    await _run_one_scheduler_pass(lm, monkeypatch, "training-lora-text")
    await asyncio.sleep(0)
    assert seen == ["running"]
    assert lm.main.schedule[0]["last_status"] == "fired"


# ── Config: per-key checks and the mask ──────────────────────────────────────

@pytest.mark.parametrize("key,value", [
    ("LOADOUT_REQUIRE_AUTH", "ture"),
    ("KOVATI_OS_MODE", "Appliance"),
    ("LOADOUT_TRUSTED_PROXIES", "10.0.0.0/8, not-a-cidr"),
])
def test_config_rejects_invalid_values_and_saves_nothing(api, key, value):
    api.env_file.write_text(f"{key}=\n")
    r = api.client.patch(f"/api/config/{key}", json={"value": value})
    assert r.status_code == 400, r.text
    assert api.env_file.read_text() == f"{key}=\n"


@pytest.mark.parametrize("key,value", [
    ("LOADOUT_REQUIRE_AUTH", "false"),
    ("KOVATI_OS_MODE", "workstation"),
    ("LOADOUT_TRUSTED_PROXIES", "10.0.0.0/8,172.29.250.254/32"),
])
def test_config_accepts_valid_values(api, key, value):
    r = api.client.patch(f"/api/config/{key}", json={"value": value})
    assert r.status_code == 200, r.text
    assert f"{key}={value}" in api.env_file.read_text()


def test_config_patch_with_the_mask_keeps_the_secret(api):
    from api import config as config_api
    api.env_file.write_text("WANDB_API_KEY=real-secret\n")
    shown = {c["key"]: c for c in api.client.get("/api/config").json()["config"]}
    assert shown["WANDB_API_KEY"]["current_value"] == config_api.MASKED
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": config_api.MASKED})
    assert r.status_code == 400
    assert api.env_file.read_text() == "WANDB_API_KEY=real-secret\n"


# ── A hung subprocess is killed and reaped ───────────────────────────────────

@pytest.mark.anyio
async def test_hung_command_is_killed_reaped_and_reported(main_module, monkeypatch):
    from api import secrets
    monkeypatch.setattr(secrets, "COMMAND_TIMEOUT", 0.5)
    procs = []
    real = asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        p = await real(*a, **kw)
        procs.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    rc, out = await secrets._run([sys.executable, "-c", "import time; time.sleep(60)"])
    assert rc == 124 and "may still complete" in out
    assert procs[0].returncode is not None      # waited for, not left running


@pytest.mark.anyio
async def test_command_output_that_is_not_utf8_is_still_returned(main_module):
    from api import secrets
    code = "import sys; sys.stdout.buffer.write(b'bad \\xff byte')"
    assert await secrets._run([sys.executable, "-c", code]) == (0, "bad \ufffd byte")


@pytest.mark.anyio
async def test_recreate_timeout_says_it_may_still_complete(main_module, monkeypatch):
    from api import secrets
    results = iter([(0, "abc123"), (124, "timed out")])

    async def fake_run(argv, stdin=None, env=None, timeout=None):
        return next(results)

    monkeypatch.setattr(secrets, "_run", fake_run)
    out = await secrets._recreate_if_running("compose.yml", "svc")
    assert out["status"] == "error" and "may still complete" in out["detail"]


# ── /voice/transcribe size cap ───────────────────────────────────────────────

@pytest.fixture
def whisper(lm, monkeypatch):
    from api import voice
    lm.make_active("inference-4gpu")
    seen = []
    real = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"text": "hi"})

    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    monkeypatch.setattr(voice.httpx, "AsyncClient",
                        lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    return types.SimpleNamespace(voice=voice, seen=seen)


def test_oversized_audio_is_413_and_not_forwarded(api, whisper, monkeypatch):
    monkeypatch.setattr(whisper.voice, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(whisper.voice, "_READ_CHUNK", 256)
    r = api.client.post("/api/voice/transcribe",
                        files={"file": ("a.wav", b"x" * 2048, "audio/wav")})
    assert r.status_code == 413
    assert whisper.seen == []


def test_audio_at_the_cap_is_forwarded_whole(api, whisper, monkeypatch):
    monkeypatch.setattr(whisper.voice, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(whisper.voice, "_READ_CHUNK", 100)
    r = api.client.post("/api/voice/transcribe",
                        files={"file": ("a.wav", b"y" * 1024, "audio/wav")})
    assert r.status_code == 200, r.text
    assert whisper.seen and b"y" * 1024 in whisper.seen[0].content


# ── /vectors/search ──────────────────────────────────────────────────────────

@pytest.fixture
def qdrant(api, monkeypatch):
    from api import vectors
    state = {"response": httpx.Response(200, json={"result": []}), "seen": []}
    real = httpx.AsyncClient

    def handler(request):
        state["seen"].append(request)
        return state["response"]

    def factory(*a, **kw):
        state["timeout"] = kw.get("timeout")
        return real(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(vectors.httpx, "AsyncClient", factory)
    return state


def _search(api, **params):
    return api.client.post("/api/vectors/search",
                           params={"collection": "docs", **params}, json=[0.1, 0.2])


@pytest.mark.parametrize("limit", [0, -1, 101, 100000])
def test_search_limit_out_of_range_is_refused(api, qdrant, limit):
    assert _search(api, limit=limit).status_code == 422
    assert qdrant["seen"] == []


def test_search_has_a_timeout_and_passes_the_limit(api, qdrant):
    r = _search(api, limit=100)
    assert r.status_code == 200
    assert json.loads(qdrant["seen"][0].content)["limit"] == 100
    assert qdrant["timeout"] is not None


def test_search_upstream_error_is_502(api, qdrant):
    qdrant["response"] = httpx.Response(500, text="internal")
    assert _search(api).status_code == 502


def test_search_unknown_collection_is_404(api, qdrant):
    qdrant["response"] = httpx.Response(404, json={"status": {"error": "Not found"}})
    assert _search(api).status_code == 404


# ── Alerts: the Alertmanager-down fallback ───────────────────────────────────

@pytest.fixture
def alerts_mod(main_module, monkeypatch, tmp_path):
    from api import alerts

    async def down():
        return None

    monkeypatch.setattr(alerts, "_fetch_alertmanager", down)
    monkeypatch.setattr(alerts, "ALERT_HISTORY_PATH", tmp_path / "alert-history.json")
    monkeypatch.setattr(alerts, "_history", {})
    monkeypatch.setattr(alerts, "_loaded", True)
    return alerts


def _rec(alerts, key, status, last_seen):
    alerts._history[key] = {
        "id": key, "fingerprint": key, "name": f"Alert-{key}", "status": status,
        "fired_at": alerts._iso(last_seen - timedelta(minutes=5)), "resolved_at": None,
        "duration": None, "severity": "warning", "component": "", "instance": "",
        "summary": "", "description": "", "receiver": "r", "generator_url": "",
        "last_seen": alerts._iso(last_seen)}


@pytest.mark.anyio
async def test_fallback_leaves_out_stale_firing_alerts_and_marks_its_source(alerts_mod):
    now = datetime.now(timezone.utc)
    _rec(alerts_mod, "fresh", "firing", now - timedelta(minutes=10))
    _rec(alerts_mod, "stale", "firing", now - timedelta(days=2))
    out = await alerts_mod.get_alerts()
    assert [a["name"] for a in out] == ["Alert-fresh"]
    assert out[0]["source"] == "history"


def test_firing_records_age_out_of_history(alerts_mod):
    now = datetime.now(timezone.utc)
    _rec(alerts_mod, "ancient", "firing", now - timedelta(days=alerts_mod.HISTORY_DAYS + 1))
    _rec(alerts_mod, "recent", "firing", now - timedelta(hours=1))
    alerts_mod._prune(now)
    assert set(alerts_mod._history) == {"recent"}


# ── Activity ─────────────────────────────────────────────────────────────────

def test_activity_n_is_clamped(lm, monkeypatch):
    from api import activity
    from collections import deque
    monkeypatch.setattr(activity, "activity_log", deque(maxlen=100))
    for i in range(5):
        activity.log_event("t", str(i))
    assert lm.client.get("/api/activity", params={"n": -2}).json()["events"] == []
    assert len(lm.client.get("/api/activity", params={"n": 10**9}).json()["events"]) == 5
    assert [e["detail"] for e in
            lm.client.get("/api/activity", params={"n": 2}).json()["events"]] == ["4", "3"]


# ── custom_loadouts.skipped() is never seen half-built ───────────────────────

def test_skipped_is_published_whole(main_module, monkeypatch, tmp_path):
    from api import custom_loadouts as cl

    def unreadable(path=None):
        raise ValueError("corrupt")

    monkeypatch.setattr(cl, "load_specs", unreadable)
    cl.merge({}, tmp_path, [])
    before = cl.skipped()
    assert before

    # While a second merge runs, another request still sees the last result,
    # not an emptied dict.
    seen = []

    def observing(path=None):
        seen.append(cl.skipped())
        raise ValueError("corrupt again")

    monkeypatch.setattr(cl, "load_specs", observing)
    cl.merge({}, tmp_path, [])
    assert seen == [before]
    assert cl.skipped()["(custom loadouts file)"] == cl.UNREADABLE_FILE


# ── Partial model downloads ──────────────────────────────────────────────────

@pytest.fixture
def dl(api, monkeypatch, tmp_path):
    from api import models
    vllm = tmp_path / "data" / "models" / "vllm"
    vllm.mkdir(parents=True)
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", vllm)
    monkeypatch.setattr(models, "MODELS_ROOT", tmp_path / "data" / "models")
    monkeypatch.setattr(models, "ENV_FILE", api.env_file)
    monkeypatch.setattr(models, "_download_state", {})
    started = []

    class FakeThread:
        def __init__(self, target=None, **kw):
            self.target = target

        def start(self):
            started.append(self.target)

    # Only models.py's view of threading: the real Thread is still needed by
    # asyncio.to_thread (GET /models/vllm/local).
    monkeypatch.setattr(models, "threading", types.SimpleNamespace(Thread=FakeThread))
    hub = types.ModuleType("huggingface_hub")
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    return types.SimpleNamespace(api=api, models=models, vllm=vllm, started=started, hub=hub,
                                 monkeypatch=monkeypatch)


def _start_download(dl, fetch):
    """Start a download whose file list is config.json and whose fetch_file is
    ``fetch`` (no network), and run the download thread body inline."""
    from api import hf_download
    dl.monkeypatch.setattr(hf_download, "list_files",
                           lambda repo_id, token, **_: [hf_download.RemoteFile("config.json", 2)])
    dl.monkeypatch.setattr(hf_download, "fetch_file", fetch)
    r = dl.api.client.post("/api/models/vllm/download",
                           json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"})
    assert r.status_code == 200, r.text
    dl.started[-1]()          # run the download thread body inline


def test_cut_off_download_is_not_listed_or_activatable(dl):
    def partial(http, repo_id, rf, dest, cancel, on_progress):
        (Path(dest) / "config.json").write_text("{}")
        raise OSError("connection reset")

    _start_download(dl, partial)
    assert dl.models._download_state["status"] == "error"
    assert (dl.vllm / "qwen3" / dl.models.DOWNLOADING_MARKER).exists()

    # As after a restart: the in-memory state is gone, the marker is not.
    dl.models._download_state.clear()
    local = dl.api.client.get("/api/models/vllm/local").json()
    assert [m["name"] for m in local["models"]] == []
    assert local["incomplete"] == ["qwen3"]
    r = dl.api.client.post("/api/models/vllm/activate", json={"slot": "pair-a", "model": "qwen3"})
    assert r.status_code == 409, r.text
    assert not (dl.vllm / "current").is_symlink()


def test_finished_download_drops_the_marker(dl):
    def complete(http, repo_id, rf, dest, cancel, on_progress):
        (Path(dest) / "config.json").write_text("{}")
        (Path(dest) / "model.safetensors").write_text("w")
        on_progress(2)

    _start_download(dl, complete)
    assert dl.models._download_state["status"] == "done"
    assert not (dl.vllm / "qwen3" / dl.models.DOWNLOADING_MARKER).exists()
    local = dl.api.client.get("/api/models/vllm/local").json()
    assert [m["name"] for m in local["models"]] == ["qwen3"] and local["incomplete"] == []


# ── Hermetic harness ─────────────────────────────────────────────────────────

def test_harness_does_not_read_host_compose_or_env(main_module):
    """Every path read at import time is the repo's docker/ (compose files, as
    in CI) or the session's scratch dir, whatever the host has at /compose (or
    D:\\compose) and whatever the shell exports."""
    from api import access, secrets, services
    docker = (Path(__file__).resolve().parents[2] / "docker").resolve()
    assert Path(secrets.COMPOSE_DIR).resolve() == docker
    assert Path(services._COMPOSE_DIR).resolve() == docker
    scratch = Path(tempfile.gettempdir()).resolve()
    from api import activity
    for p in (secrets.ENV_FILE, access.ENV_FILE, services._ENV_FILE,
              activity.ACTIVITY_LOG_PATH):
        assert scratch in Path(p).resolve().parents, p
    assert os.environ["ENV_FILE"] == str(secrets.ENV_FILE)


def test_harness_does_not_touch_host_data_paths(main_module):
    """Backups, models, checkpoints, the rollback record, the Alertmanager
    config, the setup flags, the WireGuard key and the storage browser's root
    all sit in the session's scratch dir, not at /data or /configs on the host
    (the paths without an env override are redirected after import)."""
    from api import backup, models, operations, rotation_times, setup, stack, storage
    scratch = Path(tempfile.gettempdir()).resolve()
    paths = (backup.BACKUP_ROOT, models.MODELS_ROOT, models.CHECKPOINTS_ROOT,
             models.VLLM_MODEL_DIR, stack.PREVIOUS_IMAGES_PATH, rotation_times.PATH,
             operations.ALERTMANAGER_CONFIG, storage.DATA_DIR, setup.DATA_DIR,
             setup.SETUP_COMPLETE_FLAG, setup.LEGACY_SETUP_COMPLETE_FLAG,
             setup.SETUP_RESET_FLAG, setup.WIREGUARD_DIR, setup.LEGACY_WIREGUARD_DIR)
    for p in paths:
        assert scratch in Path(p).resolve().parents, p


# ── Counts that were hard-coded ──────────────────────────────────────────────

def test_gpu_metrics_list_the_gpus_nvml_reports(lm):
    from conftest import NVML
    NVML.devices = [{"total_gb": 24.0, "free_gb": 24.0} for _ in range(5)]
    body = lm.client.get("/api/metrics/gpu").json()
    assert sorted(k for k in body if k.startswith("GPU")) == [f"GPU{i}" for i in range(5)]


def test_gpu_metrics_keep_placeholder_slots_when_nvml_is_down(lm):
    from conftest import NVML
    NVML.init_error = RuntimeError("no driver")
    body = lm.client.get("/api/metrics/gpu").json()
    slots = [k for k in body if k.startswith("GPU")]
    assert len(slots) == 4
    assert all(body[k]["vram_used_gb"] is None for k in slots)


@pytest.mark.anyio
async def test_teardown_failure_counts_the_managed_stacks(lm, monkeypatch):
    monkeypatch.setattr(lm.main.switch_steps, "MANAGED_COMPOSE_FILES",
                        ["compose.inference.yml", "compose.training.yml"])
    lm.make_active("inference-4gpu")
    lm.docker.rules.append(
        lambda c: subprocess.CompletedProcess(c.cmd, 1, "", "stuck")
        if c.verb == "down" and "compose.training.yml" in " ".join(c.cmd) else None)
    assert lm.main._claim_switch()
    await lm.main.do_switch("idle")
    assert "1 of 2 stacks stopped" in lm.state["last_error"]


# ── setup: a hung compose check is killed ────────────────────────────────────

@pytest.mark.anyio
async def test_hung_compose_check_is_killed_and_reported(main_module, monkeypatch):
    from api import setup
    procs = []
    real = asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        p = await real(*a, **kw)
        procs.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    monkeypatch.setattr(setup.secrets_api, "_compose",
                        lambda cf, profile=None: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(setup, "COMPOSE_CHECK_TIMEOUT_S", 0.5)
    [(label, ok, detail)] = await setup._check_stack("compose.core.yml")
    assert not ok and detail == "compose config failed: timed out after 0.5s"
    assert procs[0].returncode is not None


# ── test harness: no real docker ─────────────────────────────────────────────

@pytest.mark.anyio
async def test_harness_never_runs_the_real_docker_cli(lm):
    """With a writable ENV_FILE, POST /api/setup/provision in the auth-gate tests
    pulled the whole stack and filled the CI runner's disk."""
    rc, out = await lm.main.secrets_api._run(["docker", "version"])
    assert (rc, out) == (1, "no docker in tests")


def test_harness_env_file_is_per_test(lm, tmp_path):
    assert lm.main.secrets_api.ENV_FILE.is_relative_to(tmp_path)
