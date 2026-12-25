"""#403: a failed whisper model load must not read as healthy, the GPU memory it
leaves must be noticed, and the restart that frees it must stay inside the
active loadout, never run during a switch and never loop.

httpx goes to a MockTransport, `docker exec ... nvidia-smi` to FakeExec, and the
container is a stub. Not proven here: nvidia-smi in the real whisper container,
or how much memory a failed load holds there (host check; see the PR).
"""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import svc  # noqa: F401
from tests.test_whisper_health_probe import IDLE, LOADED, OK, probe  # noqa: F401

FAILED = httpx.Response(500, text="Internal Server Error")
LEAKED, CONTEXT_ONLY = "1434", "386"  # MiB, as nvidia-smi prints them


class Whisper:
    name = "whisper"

    def __init__(self):
        self.status = "running"
        self.attrs = {"State": {"StartedAt": "2026-01-01T00:00:00Z"}}
        self.restarts = 0
        self.during_restart = None

    def restart(self, timeout=None):
        self.restarts += 1
        if self.during_restart:
            self.during_restart()
        self.attrs = {"State": {"StartedAt": f"2026-01-01T00:00:{self.restarts:02d}Z"}}


@pytest.fixture
def watch(api, lm, probe, monkeypatch):
    from api import access, services, whisper_watch
    monkeypatch.setattr(access, "ENV_FILE", api.env_file)  # in the container both are /compose/.env
    for key in ("load", "memory"):
        monkeypatch.setitem(probe.voice._fault, key, None)
    for key in ("started", "load_tried", "undecided", "leak_since", "degraded"):
        monkeypatch.setitem(whisper_watch._seen, key, None)
    monkeypatch.setattr(whisper_watch, "_restarts", [])
    monkeypatch.setattr(whisper_watch, "_now", lambda: probe.clock["t"])
    monkeypatch.delenv("LOADOUT_WHISPER_AUTORESTART", raising=False)
    monkeypatch.delenv("LOADOUT_WHISPER_LEAK_GB", raising=False)
    container = Whisper()
    monkeypatch.setattr(services, "_sdk_find", lambda name: container)
    memory = {"out": [], "rc": 0}
    api.exec.rules.insert(0, lambda argv: (memory["rc"], memory["out"])
                          if argv[:3] == ["docker", "exec", "whisper"] else None)
    probe.routes["/api/ps"] = IDLE

    class W:
        def run(self, seconds=0):
            """Passes every 30 s for `seconds` (always at least one)."""
            for i in range(int(seconds // 30) + 1):
                if i:
                    probe.clock["t"] += 30
                asyncio.run(whisper_watch.check_once())

        def later(self, seconds):
            probe.clock["t"] += seconds
            self.run()

        def metric(self):
            return [l for l in lm.client.get("/metrics").text.splitlines()
                    if l.startswith("loadout_service_degraded{")]

        def queries(self):
            return [c for c in api.exec.calls if c[:2] == ["docker", "exec"]]

    w = W()
    w.module, w.container, w.memory, w.probe, w.api, w.lm = whisper_watch, container, memory, probe, api, lm
    return w


HEALTHY = ['loadout_service_degraded{service="whisper"} 0']
DEGRADED = ['loadout_service_degraded{service="whisper"} 1']


# -- failed model load -------------------------------------------------------

def test_a_model_that_cannot_load_is_degraded_and_stays_so(watch, svc):
    """#246's Verify case (wrong model name): nothing is loaded and nobody calls
    /voice/transcribe, which used to read as healthy-idle."""
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run()
    assert watch.metric() == DEGRADED
    svc.install(watch.container)
    watch.probe.clock["t"] += watch.probe.voice.PROBE_RETRY_SECONDS + 60
    body = svc.api.client.get("/api/services").json()["whisper-stt"]
    assert body["status"] == "degraded" and "failed to load" in body["status_detail"]
    r = svc.api.client.get("/api/voice/status")
    assert r.status_code == 503 and "failed to load" in r.json()["detail"]["whisper"]
    assert watch.container.restarts == 0      # a restart would not fix it


def test_the_load_is_probed_once_per_container_start(watch):
    watch.run(1800)
    assert len(watch.probe.posts()) == 1 and watch.metric() == HEALTHY
    watch.container.attrs = {"State": {"StartedAt": "2026-02-02T00:00:00Z"}}
    watch.run()
    assert len(watch.probe.posts()) == 2


def test_a_failed_load_is_rechecked_after_the_long_ttl(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run(watch.probe.voice.PROBE_TTL_SECONDS - 30)
    assert len(watch.probe.posts()) == 1
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    watch.run(60)
    assert len(watch.probe.posts()) == 2 and watch.metric() == HEALTHY


def test_a_real_transcription_clears_the_fault(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run()
    watch.probe.voice.record_transcription(True)
    watch.later(60)
    assert watch.metric() == HEALTHY


def test_a_load_that_is_still_running_is_not_a_failure_nor_retried_at_once(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    watch.run(watch.probe.voice.PROBE_TTL_SECONDS - 30)
    assert watch.metric() == HEALTHY and len(watch.probe.posts()) == 1
    watch.run(60)
    assert len(watch.probe.posts()) == 2


@pytest.mark.parametrize("status,health", [("running", "starting"), ("running", "unhealthy"),
                                           ("restarting", None)])
def test_the_load_probe_waits_for_the_rest_of_the_loadout(watch, monkeypatch, status, health):
    """A model loaded now would be released while vLLM is still measuring free memory."""
    from api import services
    vllm = Whisper()
    vllm.status = status
    vllm.attrs = {"State": {"Health": {"Status": health}} if health else {}}
    monkeypatch.setattr(services, "_sdk_find",
                        lambda name: watch.container if name == "whisper" else vllm)
    watch.run(600)
    assert watch.probe.posts() == []
    vllm.status, vllm.attrs = "running", {"State": {"Health": {"Status": "healthy"}}}
    watch.run()
    assert len(watch.probe.posts()) == 1


def test_a_starting_container_is_left_alone(watch):
    watch.container.attrs = {"State": {"StartedAt": datetime.now(timezone.utc).isoformat()}}
    watch.run()
    assert watch.probe.calls == [] and watch.metric() == []


# -- memory left behind ------------------------------------------------------

def test_memory_held_with_no_model_degrades_after_a_while_and_restarts(watch):
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    assert watch.metric() == HEALTHY and watch.container.restarts == 0  # could be a load
    watch.run(60)
    assert watch.container.restarts == 1
    watch.memory["out"] = []
    watch.container.attrs["State"]["StartedAt"] = datetime.now(timezone.utc).isoformat()
    watch.later(30)                            # new start, still in its grace time
    assert watch.metric() == DEGRADED          # not resolved by the restart alone
    watch.container.attrs = {"State": {"StartedAt": "2026-03-03T00:00:00Z"}}
    watch.run()
    assert watch.metric() == HEALTHY
    assert watch.queries()[0] == ["docker", "exec", "whisper", "nvidia-smi",
                                  "--query-compute-apps=used_memory",
                                  "--format=csv,noheader,nounits"]
    assert any("restarted" in e["detail"]
               for e in watch.lm.client.get("/api/activity").json()["events"])
    assert not watch.lm.main._maintenance      # claim released


def test_restarts_are_rate_limited_and_capped_per_day(watch):
    watch.memory["out"] = [LEAKED]             # comes back after every restart
    watch.run(3000)
    assert watch.container.restarts == 1 and watch.metric() == DEGRADED
    watch.run(900)
    assert watch.container.restarts == 2
    watch.run(6 * 3600)
    assert watch.container.restarts == watch.module.RESTARTS_PER_DAY == 3
    assert watch.metric() == DEGRADED


@pytest.mark.parametrize("out,rc", [
    ([CONTEXT_ONLY], 0),                       # an ordinary CUDA context
    ([], 0),                                   # nothing held
    (["[N/A]"], 0),                            # unknown
    (["OCI runtime exec failed: nvidia-smi: not found"], 127),
])
def test_no_restart_without_a_reading_above_the_threshold(watch, out, rc):
    watch.memory.update(out=out, rc=rc)
    watch.run(600)
    assert watch.container.restarts == 0 and watch.metric() == HEALTHY


def test_memory_of_a_loaded_model_is_not_a_leak(watch):
    watch.probe.routes["/api/ps"] = LOADED
    watch.memory["out"] = ["1900"]
    watch.run(600)
    assert watch.container.restarts == 0 and watch.queries() == [] and watch.metric() == HEALTHY


def test_a_passing_hold_resets_the_clock(watch):
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    watch.memory["out"] = [CONTEXT_ONLY]
    watch.later(30)
    watch.memory["out"] = [LEAKED]
    watch.later(30)
    watch.run(90)
    assert watch.container.restarts == 0


@pytest.mark.parametrize("setting", ["LOADOUT_WHISPER_AUTORESTART=false", "LOADOUT_WHISPER_LEAK_GB=2",
                                     "LOADOUT_WHISPER_LEAK_GB=0"])
def test_settings_in_env_file_turn_the_restart_off(watch, setting):
    watch.api.env_file.write_text(setting + "\n")
    watch.memory["out"] = [LEAKED]
    watch.run(600)
    assert watch.container.restarts == 0
    assert watch.metric() == (DEGRADED if "AUTORESTART" in setting else HEALTHY)


# -- loadout and switch ------------------------------------------------------

@pytest.mark.parametrize("state", [{"active_profile": "inference-pair-a"}, {"active_profile": None},
                                   {"switching": True}])
def test_outside_its_loadout_or_during_a_switch_nothing_happens(watch, state):
    watch.memory["out"] = [LEAKED]
    watch.lm.state.update(state)
    watch.run(600)
    assert watch.probe.calls == [] and watch.queries() == []
    assert watch.container.restarts == 0 and watch.metric() == []


def test_a_switch_starting_after_the_confirmation_blocks_the_restart(watch, monkeypatch):
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    real = watch.probe.voice.probe_whisper

    async def switch_begins():
        result = await real()
        watch.lm.state["switching"] = True     # between the verdict and the restart
        return result
    monkeypatch.setattr(watch.probe.voice, "probe_whisper", switch_begins)
    watch.later(30)
    assert watch.module._seen["leak_since"] is not None and watch.container.restarts == 0


def test_no_switch_can_start_while_the_restart_runs(watch):
    claims = []
    watch.container.during_restart = lambda: claims.append(watch.lm.main._claim_switch())
    watch.memory["out"] = [LEAKED]
    watch.run(150)
    assert claims == [False]
    assert watch.lm.main._claim_switch() is True
    watch.lm.state["switching"] = False


def test_a_model_that_loaded_meanwhile_is_not_restarted(watch, monkeypatch):
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    real = watch.module._check_memory

    async def then_a_request_loads_the_model():
        await real()
        watch.probe.routes["/api/ps"] = LOADED
    monkeypatch.setattr(watch.module, "_check_memory", then_a_request_loads_the_model)
    watch.later(30)
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_a_container_replaced_during_the_pass_is_not_restarted(watch, monkeypatch):
    """A switch can run from end to end while a pass is waiting."""
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    real = watch.probe.voice.probe_whisper

    async def switch_runs():
        result = await real()
        watch.container.attrs = {"State": {"StartedAt": "2026-04-04T00:00:00Z"}}
        return result
    monkeypatch.setattr(watch.probe.voice, "probe_whisper", switch_runs)
    watch.later(30)
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_stopped_whisper_is_neither_probed_nor_started(watch):
    watch.memory["out"] = [LEAKED]
    watch.container.status = "exited"
    watch.run(600)
    assert watch.probe.calls == [] and watch.container.restarts == 0 and watch.metric() == []


def test_a_crash_loop_is_degraded(watch):
    watch.container.status = "restarting"
    watch.run()
    assert watch.metric() == DEGRADED


def test_leaving_the_loadout_forgets_the_fault(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run()
    watch.lm.state["active_profile"] = None
    watch.run()
    assert watch.probe.voice.fault("load") is None and watch.module._seen["degraded"] is None
