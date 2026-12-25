"""#403: a failed whisper model load must not read as healthy, the GPU memory it
leaves must be noticed, and the restart that frees it must stay inside the
active loadout, never run during a switch and never loop.

httpx goes to a MockTransport, `docker exec ... nvidia-smi` to FakeExec, and the
container is a stub. Not proven here: nvidia-smi in the real whisper container,
or how much memory a failed load holds there (host check; see the PR).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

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
    for key in list(whisper_watch._seen):
        monkeypatch.setitem(whisper_watch._seen, key, None)
    whisper_watch._forget()                    # the state of a manager just started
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
    assert watch.metric() == [] and len(watch.probe.posts()) == 1     # unknown, no alert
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
    assert watch.probe.posts() == [] and watch.queries() == [] and watch.metric() == []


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
    assert watch.container.restarts == 0 and watch.metric() == HEALTHY
    assert len(watch.queries()) == 1     # only to see that nvidia-smi can see it (#445)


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


# -- follow-ups of the review (#445) -----------------------------------------

def _with_vllm(watch, monkeypatch, health="unhealthy"):
    """A second loadout service whose health the test can change."""
    from api import services
    vllm = Whisper()
    vllm.attrs = {"State": {"Health": {"Status": health}}}
    monkeypatch.setattr(services, "_sdk_find",
                        lambda name: watch.container if name == "whisper" else vllm)
    return vllm


def _healthy(vllm):
    vllm.attrs = {"State": {"Health": {"Status": "healthy"}}}


def _new_start(watch, at="2026-05-05T00:00:00Z"):
    watch.container.attrs = {"State": {"StartedAt": at}}


def test_nothing_reads_healthy_before_the_load_was_checked(watch, monkeypatch):
    """A wrong WHISPER_MODEL used to show healthy for as long as another
    service of the loadout stayed unhealthy."""
    vllm = _with_vllm(watch, monkeypatch)
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run(1800)
    assert watch.metric() == [] and watch.probe.posts() == []
    _healthy(vllm)
    watch.run()
    assert watch.metric() == DEGRADED


def test_degraded_outlasts_a_restart_until_the_load_was_checked(watch, monkeypatch):
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run()
    assert watch.metric() == DEGRADED
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
    watch.run(2 * watch.probe.voice.PROBE_TTL_SECONDS)   # past every cached outcome
    assert watch.metric() == DEGRADED
    _healthy(vllm)
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    watch.run()
    assert watch.metric() == HEALTHY


def test_a_loaded_model_is_proof_enough(watch, monkeypatch):
    _with_vllm(watch, monkeypatch)
    watch.probe.routes["/api/ps"] = LOADED
    watch.run()
    assert watch.metric() == HEALTHY


def test_an_unfinished_load_check_does_not_clear_a_fault(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run()
    _new_start(watch)
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    watch.later(60)
    watch.run(60)
    assert watch.metric() == DEGRADED
    watch.probe.routes["/api/ps"] = LOADED              # it did load after all
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)    # past the old failed outcome
    assert watch.metric() == HEALTHY
    posts = len(watch.probe.posts())
    watch.probe.routes["/api/ps"] = IDLE
    watch.later(2 * watch.probe.voice.PROBE_TTL_SECONDS)
    assert len(watch.probe.posts()) == posts and watch.metric() == HEALTHY


def _not_restarted(caplog):
    return [r.getMessage() for r in caplog.records
            if "degraded but not restarted" in r.getMessage()]


def test_a_restart_the_limit_suppresses_is_logged_once(watch, caplog):
    watch.memory["out"] = [LEAKED]
    with caplog.at_level(logging.WARNING):
        watch.run(3000)
    assert watch.container.restarts == 1
    (line,) = _not_restarted(caplog)
    assert "less than 60 minutes ago" in line
    watch.run(900)                                      # the second restart
    watch.run(3600)                                     # the third
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        watch.run(3 * 3600)
    assert watch.container.restarts == 3
    (line,) = _not_restarted(caplog)
    assert "3 times in the last 24 hours" in line


def _hold(watch, what):
    if what == "rotation":
        watch.lm.state["rotating"] = True
    else:
        watch.lm.main._maintenance.append(what)


def _free(watch):
    watch.lm.state["rotating"] = False
    watch.lm.main._maintenance.clear()


@pytest.mark.parametrize("what,says", [("rotation", "a secret rotation is running"),
                                       ("a config update", "a config update is running")])
def test_no_restart_during_maintenance_or_rotation(watch, caplog, what, says):
    _hold(watch, what)
    watch.memory["out"] = [LEAKED]
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    (line,) = _not_restarted(caplog)
    assert says in line
    _free(watch)
    watch.later(30)
    assert watch.container.restarts == 1


def _during_the_last_check(watch, monkeypatch, act):
    """Run `act` while the restart, its claim held, asks whisper once more."""
    real = watch.module._models

    async def models():
        result = await real()
        if "a whisper restart" in watch.lm.main._maintenance:
            act()
        return result
    monkeypatch.setattr(watch.module, "_models", models)


@pytest.mark.parametrize("act", [
    lambda w: setattr(w.container, "status", "exited"),           # the operator stops it
    lambda w: _new_start(w),                                      # or recreates it
    lambda w: w.lm.main._maintenance.append("stopping whisper-stt"),
    lambda w: w.lm.state.update(rotating=True),
], ids=["stopped", "recreated", "maintenance", "rotation"])
def test_what_changes_right_before_the_restart_stops_it(watch, monkeypatch, act):
    _during_the_last_check(watch, monkeypatch, lambda: act(watch))
    watch.memory["out"] = [LEAKED]
    watch.run(150)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    assert "a whisper restart" not in watch.lm.main._maintenance


@pytest.mark.parametrize("out,rc,asked", [([], 0, 1), (["[N/A]"], 0, 3), (["not found"], 127, 3)])
def test_a_memory_check_that_sees_nothing_is_logged_once(watch, caplog, out, rc, asked):
    watch.probe.routes["/api/ps"] = LOADED
    watch.memory.update(out=out, rc=rc)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    lines = [r for r in caplog.records if "while a model is loaded" in r.getMessage()]
    assert len(lines) == 1 and len(watch.queries()) == asked


def test_a_memory_check_that_sees_the_model_is_quiet(watch, caplog):
    watch.probe.routes["/api/ps"] = LOADED
    watch.memory["out"] = ["1900"]
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    assert "while a model is loaded" not in caplog.text


# -- findings of the re-review of #450 ---------------------------------------

def test_a_new_start_does_not_inherit_healthy(watch, monkeypatch):
    """Healthy, then recreated with a wrong WHISPER_MODEL while vLLM is
    unhealthy: the old 0 must not stand for the unchecked new container."""
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    watch.run()
    assert watch.metric() == HEALTHY
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
    watch.probe.routes["/v1/audio/transcriptions"] = FAILED
    watch.run(1800)
    assert watch.metric() == []
    _healthy(vllm)
    watch.run()
    assert watch.metric() == DEGRADED


def test_a_slow_first_load_is_unknown_until_it_finishes(watch):
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    for _ in range(10):
        watch.later(30)
        assert watch.metric() == []                     # neither healthy nor an alert
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == HEALTHY


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.Response(500, text="boom")])
def test_a_passing_ps_error_does_not_stick_after_an_unfinished_check(watch, error):
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    watch.run()
    watch.probe.routes["/api/ps"] = error
    watch.later(30)
    assert watch.metric() == DEGRADED                   # reported while it lasts
    watch.probe.routes["/api/ps"] = IDLE
    watch.later(30)
    assert watch.metric() == []


def test_a_cached_ps_error_does_not_stick_either(watch):
    """The services list asked during the outage; the watch gets that answer
    from the cache although /api/ps answers again."""
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    watch.run()
    watch.probe.clock["t"] += 30
    watch.probe.routes["/api/ps"] = httpx.ConnectError("refused")
    asyncio.run(watch.probe.voice.probe_whisper())
    watch.probe.routes["/api/ps"] = IDLE
    watch.run()
    watch.later(30)
    assert watch.metric() == []


def test_an_unanswered_ps_is_not_carried_to_the_next_start(watch, monkeypatch):
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    watch.run()
    watch.probe.routes["/api/ps"] = httpx.ConnectError("refused")
    watch.later(30)
    assert watch.metric() == DEGRADED
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "starting"}}}
    watch.probe.routes["/api/ps"] = IDLE
    watch.run(900)
    assert watch.metric() == []


def test_an_unanswered_ps_clears_when_whisper_answers_again(watch):
    watch.run()
    watch.probe.routes["/api/ps"] = httpx.ConnectError("refused")
    watch.run(600)
    assert watch.metric() == DEGRADED
    watch.probe.routes["/api/ps"] = IDLE
    watch.later(30)
    assert watch.metric() == HEALTHY


def test_a_second_leak_on_the_same_start_is_logged_again(watch, caplog):
    watch.lm.state["rotating"] = True
    watch.memory["out"] = [LEAKED]
    with caplog.at_level(logging.WARNING):
        watch.run(600)
        watch.memory["out"] = [CONTEXT_ONLY]
        watch.later(30)
        watch.memory["out"] = [LEAKED]
        watch.run(600)
    assert len(_not_restarted(caplog)) == 2


def test_one_failed_memory_query_does_not_use_up_the_check(watch, caplog):
    watch.probe.routes["/api/ps"] = LOADED
    watch.memory.update(out=["Error response from daemon"], rc=1)
    with caplog.at_level(logging.WARNING):
        watch.run()
        watch.memory.update(out=["1900"], rc=0)
        watch.run(600)
    assert "while a model is loaded" not in caplog.text and len(watch.queries()) == 2


# -- gaps of #456 ------------------------------------------------------------

def _young(watch, age):
    """A container start `age` seconds ago, so inside the grace time."""
    at = datetime.now(timezone.utc) - timedelta(seconds=age)
    watch.container.attrs = {"State": {"StartedAt": at.isoformat()}}


def _lines(caplog, part):
    return [r.getMessage() for r in caplog.records if part in r.getMessage()]


def test_a_crash_loop_that_never_answers_reads_degraded_without_gaps(watch):
    """Restarted every few minutes and never seen as "restarting": each new
    grace time used to drop the series and reset the alert's 5 minutes."""
    watch.probe.routes["/api/ps"] = httpx.ConnectError("refused")
    watch.run(150)
    assert watch.metric() == DEGRADED
    for life in range(3):
        _young(watch, 10 + life)
        watch.later(30)
        assert watch.metric() == DEGRADED              # in the new grace time
        _new_start(watch, f"2026-05-0{life + 1}T00:00:00Z")
        watch.later(30)
        watch.run(150)
        assert watch.metric() == DEGRADED
    assert watch.probe.posts() == [] and watch.queries() == [] and watch.container.restarts == 0
    _young(watch, 5)
    watch.probe.routes["/api/ps"] = IDLE               # one that does come up
    watch.later(30)
    assert watch.metric() == []


def test_a_crash_loop_shorter_than_the_grace_time_is_degraded(watch):
    """No start ever gets old enough to be asked after its grace time."""
    watch.probe.routes["/api/ps"] = httpx.ConnectError("refused")
    seen = []
    for life in range(8):
        _young(watch, 20 + life / 10)
        watch.later(30)
        seen.append(watch.metric())
    # the first minute of silence is an ordinary start
    assert seen[:2] == [[], []] and seen[2:] == [DEGRADED] * 6
    assert watch.probe.posts() == [] and watch.queries() == []


DROPS = [httpx.ConnectError("refused"), httpx.ReadError("reset"),
         httpx.RemoteProtocolError("Server disconnected")]


@pytest.mark.parametrize("error", DROPS, ids=lambda e: type(e).__name__)
def test_one_dropped_load_check_is_not_a_failed_model(watch, error):
    watch.probe.routes["/v1/audio/transcriptions"] = error
    watch.run(300)
    assert watch.metric() == [] and watch.probe.voice.fault("load") is None
    assert len(watch.probe.posts()) == 1               # not repeated back to back
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert len(watch.probe.posts()) == 2 and watch.metric() == HEALTHY


@pytest.mark.parametrize("crashed", [False, True], ids=["same start", "container restarted"])
def test_a_load_check_that_drops_twice_is_a_failed_model(watch, crashed):
    """A crash during the load: the restarted container drops the check again."""
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.RemoteProtocolError("disconnected")
    watch.run()
    assert watch.metric() == []
    if crashed:
        _new_start(watch)
        watch.later(30)
    else:
        watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == DEGRADED and len(watch.probe.posts()) == 2
    _new_start(watch, "2026-06-06T00:00:00Z")
    watch.later(30)
    assert watch.metric() == DEGRADED


@pytest.mark.parametrize("proof", ["loaded", "checked"])
def test_a_working_model_forgets_an_earlier_drop(watch, proof):
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadError("reset")
    watch.run()
    assert watch.metric() == []
    watch.probe.routes["/v1/audio/transcriptions"] = OK
    if proof == "loaded":
        watch.probe.routes["/api/ps"] = LOADED
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == HEALTHY
    watch.probe.routes["/api/ps"] = IDLE
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadError("reset")
    _new_start(watch)
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == [] and watch.probe.voice.fault("load") is None


def test_load_checks_that_never_finish_are_logged_once(watch, caplog):
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    ttl = watch.probe.voice.PROBE_TTL_SECONDS
    with caplog.at_level(logging.WARNING):
        watch.run(ttl)                                  # two checks: still ordinary
        assert _lines(caplog, "ran out of time") == []
        watch.run(10 * ttl)
    assert len(watch.probe.posts()) > 5 and len(_lines(caplog, "ran out of time")) == 1
    assert watch.metric() == []                         # a log line, not an alert


def test_a_load_that_stops_whisper_answering_is_logged_and_no_alert(watch, caplog):
    """The check runs out of time and /api/ps times out from then on: no second
    check ever runs, and without a healthy verdict there is no series."""
    watch.probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    watch.run()
    watch.probe.routes["/api/ps"] = httpx.ReadTimeout("busy")
    with caplog.at_level(logging.WARNING):
        for _ in range(120):                            # an hour
            watch.later(30)
            assert watch.metric() == []
    assert len(_lines(caplog, "has not answered /api/ps")) == 1


def test_a_hang_after_a_healthy_check_reads_degraded(watch):
    hang = watch.module.HANG_SECONDS
    watch.run()
    assert watch.metric() == HEALTHY
    watch.memory["out"] = [LEAKED]
    watch.probe.routes["/api/ps"] = httpx.ReadTimeout("hung")
    watch.later(30)
    watch.run(hang - 30)
    assert watch.metric() == HEALTHY                    # could be busy
    watch.later(30)
    assert watch.metric() == DEGRADED
    watch.run(3600)
    assert watch.metric() == DEGRADED and watch.container.restarts == 0
    watch.probe.routes["/api/ps"] = IDLE                # one answer ends it
    watch.memory["out"] = []
    watch.later(30)
    assert watch.metric() == HEALTHY
    watch.probe.routes["/api/ps"] = httpx.ReadTimeout("hung")
    watch.later(30)
    watch.run(hang - 60)                                # counted from that answer
    assert watch.metric() == HEALTHY
