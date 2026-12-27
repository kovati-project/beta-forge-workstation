"""#403: a failed whisper model load must not read as healthy, the GPU memory it
leaves must be noticed, and the restart that frees it must stay inside the
active loadout, never run during a switch and never loop.

httpx goes to a MockTransport in front of FakeWhisper (the server's model manager
as read from its source: listed is not loaded, #463), `docker exec ...
nvidia-smi` to FakeExec, which reports what that server holds, and the container
is a stub that restarts it. Not proven here: any of this in the real whisper
container, or how much memory a failed load holds there (host check).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import svc  # noqa: F401
from tests.fake_whisper import MODEL
from tests.test_whisper_health_probe import probe  # noqa: F401

LEAKED, CONTEXT_ONLY = "1434", "386"  # MiB, as nvidia-smi prints them


class Whisper:
    name = "whisper"

    def __init__(self):
        self.status = "running"
        self.attrs = {"State": {"StartedAt": "2026-01-01T00:00:00Z"}}
        self.restarts = 0
        self.during_restart = None
        self.server = None

    def restart(self, timeout=None):
        self.restarts += 1
        self.restart_timeout = timeout
        if self.during_restart:
            self.during_restart()
        if self.server:
            self.server.restart()
        self.attrs = {"State": {"StartedAt": f"2026-01-01T00:00:{self.restarts:02d}Z"}}


class _VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock stands still while there is work to do. When
    nothing is ready and no thread (asyncio.to_thread) is still running, it jumps
    to the next timer. So a wait_for() runs out only for a probe that can no longer
    finish, such as a hanging load, never because a slow machine took longer than
    a real-time limit (#558)."""

    def __init__(self):
        super().__init__()
        self._virtual = 0.0
        self._in_threads = 0

    def time(self):
        return self._virtual

    def run_in_executor(self, executor, func, *args):
        future = super().run_in_executor(executor, func, *args)
        self._in_threads += 1

        def returned(_):
            self._in_threads -= 1
        future.add_done_callback(returned)
        return future

    def _run_once(self):
        if not self._ready and self._scheduled and not self._in_threads:
            self._virtual = max(self._virtual, self._scheduled[0]._when)
        super()._run_once()


@pytest.fixture
def watch(api, lm, probe, monkeypatch):
    from api import access, services, whisper_watch
    monkeypatch.setattr(access, "ENV_FILE", api.env_file)  # in the container both are /compose/.env
    for key in ("load", "memory"):
        monkeypatch.setitem(probe.voice._fault, key, None)
    for key in list(whisper_watch._seen):
        monkeypatch.setitem(whisper_watch._seen, key, None)
    whisper_watch._forget()                    # the state of a manager just started
    if "alive_at" in whisper_watch._seen:
        whisper_watch._seen["alive_at"] = 0.0
    monkeypatch.setattr(whisper_watch, "_restarts", [])
    monkeypatch.setattr(whisper_watch, "_now", lambda: probe.clock["t"])
    monkeypatch.delenv("LOADOUT_WHISPER_AUTORESTART", raising=False)
    monkeypatch.delenv("LOADOUT_WHISPER_LEAK_GB", raising=False)
    # how long a pass waits for a load that hangs, on the loop's virtual clock
    # (_VirtualTimeLoop): it runs out only once nothing else can happen, so the
    # value only has to stay below BLOCK_BUDGET_SECONDS, as 0.02 s did (#558)
    monkeypatch.setattr(whisper_watch, "LOAD_PROBE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(probe.voice, "PROBE_TIMEOUT_SECONDS", 1.0)
    server = probe.server                       # a container that just started
    server.listed = server.loaded = False
    server.ttl = 300
    container = Whisper()
    container.server = server
    monkeypatch.setattr(services, "_sdk_find", lambda name: container)
    memory = {"out": None, "rc": 0}             # out None: what the server holds
    api.exec.rules.insert(0, lambda argv: (memory["rc"], memory["out"] if memory["out"] is not None
                                           else [str(server.held_mib())])
                          if argv[:3] == ["docker", "exec", "whisper"] else None)
    # one loop for all passes, as in the manager: a probe outlives its pass
    loop = _VirtualTimeLoop()
    server.loop = loop

    class W:
        def run(self, seconds=0):
            """Passes every 30 s for `seconds` (always at least one)."""
            for i in range(int(seconds // 30) + 1):
                if i:
                    probe.clock["t"] += 30
                loop.run_until_complete(whisper_watch.check_once())

        def later(self, seconds):
            probe.clock["t"] += seconds
            self.run()

        def metric(self):
            return [l for l in lm.client.get("/metrics").text.splitlines()
                    if l.startswith("loadout_service_degraded{")]

        def queries(self):
            return [c for c in api.exec.calls if c[:2] == ["docker", "exec"]]

        def services_list(self):
            """What the UI's polling does with the same probe."""
            async def poll():
                result = await probe.voice.probe_whisper()
                for _ in range(5):
                    await asyncio.sleep(0)
                return result
            return loop.run_until_complete(poll())

    w = W()
    w.module, w.container, w.memory, w.probe, w.api, w.lm = whisper_watch, container, memory, probe, api, lm
    w.server, w.loop = server, loop
    yield w
    pending = asyncio.all_tasks(loop)
    for task in pending:
        task.cancel()
    if pending:
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
    loop.close()


HEALTHY = ['loadout_service_degraded{service="whisper"} 0']
DEGRADED = ['loadout_service_degraded{service="whisper"} 1']


def _broken(watch, leaves=None):
    """Every load fails from now on."""
    watch.server.load = "fail"
    if leaves is not None:
        watch.server.leaves = leaves


def _in_use(watch):
    """A client loads the model and keeps using it (no idle unload)."""
    watch.server.load, watch.server.ttl = "ok", float("inf")
    watch.server.client()


def _ps(watch, error=None):
    """/api/ps goes wrong on the way, or (None) answers again."""
    if error is None:
        watch.probe.routes.pop("/api/ps", None)
    else:
        watch.probe.routes["/api/ps"] = error


# -- failed model load -------------------------------------------------------

def test_a_model_that_cannot_load_is_degraded_and_stays_so(watch, svc):
    """#246's Verify case (wrong model name): nobody calls /voice/transcribe, and
    /api/ps lists the model although it never loaded."""
    _broken(watch, leaves=0)
    watch.run()
    assert watch.metric() == DEGRADED and watch.server.models() == [MODEL]
    svc.install(watch.container)
    watch.probe.clock["t"] += watch.probe.voice.PROBE_RETRY_SECONDS + 60
    body = svc.api.client.get("/api/services").json()["whisper-stt"]
    assert body["status"] == "degraded" and "failed to load" in body["status_detail"]
    r = svc.api.client.get("/api/voice/status")
    assert r.status_code == 503 and "failed to load" in r.json()["detail"]["whisper"]
    watch.run(3600)
    assert watch.container.restarts == 0      # no memory held: a restart would not fix it


def test_the_load_is_probed_once_per_container_start(watch):
    watch.run(1800)
    assert len(watch.probe.posts()) == 1 and watch.metric() == HEALTHY
    _new_start(watch, "2026-02-02T00:00:00Z")
    watch.run()
    assert len(watch.probe.posts()) == 2


def test_a_failed_load_is_rechecked_after_the_long_ttl(watch):
    _broken(watch, leaves=0)
    watch.run(watch.probe.voice.PROBE_TTL_SECONDS - 30)
    assert len(watch.probe.posts()) == 1
    watch.server.load = "ok"
    watch.run(60)
    assert len(watch.probe.posts()) == 2 and watch.metric() == HEALTHY


def test_a_real_transcription_clears_the_fault(watch):
    _broken(watch, leaves=0)
    watch.run()
    _in_use(watch)
    watch.probe.voice.record_transcription(True)
    watch.later(60)
    assert watch.metric() == HEALTHY


def test_a_load_that_is_still_running_is_not_a_failure_nor_asked_again(watch):
    watch.server.load = "hang"
    watch.run(3 * watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == [] and len(watch.probe.posts()) == 1     # unknown, no alert
    assert watch.container.restarts == 0 and watch.server.peak == 1
    watch.server.finish_load()
    watch.run(60)
    assert watch.metric() == HEALTHY and len(watch.probe.posts()) == 1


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

def test_memory_left_by_a_failed_load_restarts_after_a_while(watch):
    _broken(watch)
    watch.run(90)
    assert watch.metric() == DEGRADED and watch.container.restarts == 0  # held too briefly
    watch.run(60)
    assert watch.container.restarts == 1
    assert len(watch.probe.posts()) == 2       # the check, and one more before the restart
    watch.server.load = "ok"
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


def test_a_malformed_ps_answer_neither_clears_a_failure_nor_restarts(watch):
    _broken(watch)
    watch.run(90)
    assert watch.metric() == DEGRADED
    _ps(watch, httpx.Response(200, json={"models": "abc"}))
    watch.run(3600)
    assert watch.metric() == DEGRADED and watch.container.restarts == 0
    assert len(watch.probe.posts()) == 1       # no transcription on such an answer


def test_malformed_ps_answers_never_read_healthy(watch):
    _ps(watch, httpx.Response(200, json=["abc"]))
    watch.run(1800)
    assert watch.metric() == [] and watch.probe.posts() == [] and watch.queries() == []


MALFORMED = httpx.Response(200, json={"models": "abc"})


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("hung")],
                         ids=["unreachable", "hung"])
def test_a_malformed_ps_answer_is_no_recovery_from_an_outage(watch, error):
    watch.run()
    assert watch.metric() == HEALTHY
    _ps(watch, error)
    watch.run(watch.module.HANG_SECONDS + 30)
    assert watch.metric() == DEGRADED
    _ps(watch, MALFORMED)
    watch.run(600)
    assert watch.metric() == DEGRADED
    _ps(watch, error)                                   # and gone again: no gap
    watch.later(30)
    assert watch.metric() == DEGRADED
    _ps(watch)
    watch.later(30)
    assert watch.metric() == HEALTHY


def test_a_malformed_ps_answer_ends_the_silence(watch, caplog):
    """It is no recovery, but whisper did answer: the next hang is counted and
    logged anew."""
    hang = watch.module.HANG_SECONDS
    watch.run()
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            _ps(watch, httpx.ReadTimeout("hung"))
            watch.later(30)
            watch.run(hang - 60)                        # short of HANG_SECONDS
            _ps(watch, MALFORMED)
            watch.later(30)
        assert watch.metric() == HEALTHY
        assert _lines(caplog, "has not answered /api/ps") == []
        for _ in range(2):
            _ps(watch, httpx.ReadTimeout("hung"))
            watch.later(30)
            watch.run(hang)
            _ps(watch, MALFORMED)
            watch.later(30)
    assert len(_lines(caplog, "has not answered /api/ps")) == 2


@pytest.mark.parametrize("status", [404, 405])
def test_a_whisper_without_ps_that_answers_again_clears_the_outage(watch, status):
    watch.run()
    _ps(watch, httpx.ConnectError("refused"))
    watch.run(600)
    assert watch.metric() == DEGRADED
    _ps(watch, httpx.Response(status))
    watch.later(30)
    assert watch.metric() == HEALTHY


@pytest.mark.parametrize("configured,sent", [(None, 10), (60, 60)])
def test_the_restart_keeps_the_containers_stop_grace_period(watch, configured, sent):
    if configured is not None:
        watch.container.attrs["Config"] = {"StopTimeout": configured}
    _broken(watch)
    watch.run(150)
    assert watch.container.restarts == 1 and watch.container.restart_timeout == sent


def test_no_restart_while_a_docker_env_write_is_unfinished(watch, caplog):
    """A restart is a start: refused like every other (test_env_pending.py)."""
    from api import secrets
    _broken(watch)
    secrets.ENV_FILE.write_text("X=fake-cut")
    copy = secrets.ENV_FILE.parent / ".env.bak-write-abc123"
    copy.write_text("X=fake-whole\n")
    watch.run(150)
    assert watch.container.restarts == 0
    assert "a write of docker/.env did not finish" in caplog.text
    assert not watch.lm.main._maintenance      # claim released
    copy.unlink()
    watch.later(30)
    assert watch.container.restarts == 1


def test_restarts_are_rate_limited_and_capped_per_day(watch):
    _broken(watch)                             # comes back after every restart
    watch.run(3000)
    assert watch.container.restarts == 1 and watch.metric() == DEGRADED
    watch.run(900)
    assert watch.container.restarts == 2
    watch.run(6 * 3600)
    assert watch.container.restarts == watch.module.RESTARTS_PER_DAY == 3
    assert watch.metric() == DEGRADED
    watch.later(24 * 3600)                     # a day later they count no more
    watch.run(150)
    assert watch.container.restarts == 4


@pytest.mark.parametrize("out,rc", [
    ([CONTEXT_ONLY], 0),                       # an ordinary CUDA context
    ([], 0),                                   # nothing held
    (["[N/A]"], 0),                            # unknown
    (["OCI runtime exec failed: nvidia-smi: not found"], 127),
])
def test_no_restart_without_a_reading_above_the_threshold(watch, out, rc):
    _broken(watch)
    watch.memory.update(out=out, rc=rc)
    watch.run(3600)
    assert watch.container.restarts == 0 and watch.metric() == DEGRADED
    assert watch.probe.voice.fault("memory") is None


def test_memory_of_a_loaded_model_is_not_a_leak(watch):
    _in_use(watch)
    watch.run(3600)
    assert watch.container.restarts == 0 and watch.metric() == HEALTHY
    assert len(watch.queries()) == 1     # only to see that nvidia-smi can see it (#445)


def test_a_passing_hold_resets_the_clock(watch):
    _broken(watch)
    watch.memory["out"] = [LEAKED]
    watch.run(90)
    watch.memory["out"] = [CONTEXT_ONLY]
    watch.later(30)
    watch.memory["out"] = [LEAKED]
    watch.later(30)
    watch.run(90)
    assert watch.container.restarts == 0


@pytest.mark.parametrize("setting", ["LOADOUT_WHISPER_AUTORESTART=false", "LOADOUT_WHISPER_LEAK_GB=2",
                                     "LOADOUT_WHISPER_AUTORESTART=Off",
                                     "LOADOUT_WHISPER_LEAK_GB=0"])
def test_settings_in_env_file_turn_the_restart_off(watch, setting):
    watch.api.env_file.write_text(setting + "\n")
    _broken(watch)
    watch.run(570)
    assert watch.container.restarts == 0 and watch.metric() == DEGRADED
    assert len(watch.probe.posts()) == 1      # nothing is asked for a restart that is off


# -- loadout and switch ------------------------------------------------------

@pytest.mark.parametrize("state", [{"active_profile": "inference-pair-a"}, {"active_profile": None},
                                   {"switching": True}])
def test_outside_its_loadout_or_during_a_switch_nothing_happens(watch, state):
    _broken(watch)
    watch.lm.state.update(state)
    watch.run(600)
    assert watch.probe.calls == [] and watch.queries() == []
    assert watch.container.restarts == 0 and watch.metric() == []


def test_a_switch_starting_after_the_confirmation_blocks_the_restart(watch, monkeypatch):
    _broken(watch)
    watch.run(120)                             # held, not yet long enough
    real = watch.module._check_memory

    async def then():
        await real()
        watch.lm.state["switching"] = True     # between the verdict and the restart
    monkeypatch.setattr(watch.module, "_check_memory", then)
    watch.later(30)
    assert watch.module._seen["leak_since"] is not None and watch.container.restarts == 0


def test_no_switch_can_start_while_the_restart_runs(watch):
    claims = []
    watch.container.during_restart = lambda: claims.append(watch.lm.main._claim_switch())
    _broken(watch)
    watch.run(150)
    assert claims == [False]
    assert watch.lm.main._claim_switch() is True
    watch.lm.state["switching"] = False


def test_a_model_that_loaded_meanwhile_is_not_restarted(watch, monkeypatch):
    _broken(watch)
    watch.run(120)                             # held, not yet long enough
    real = watch.module._check_memory

    async def then():
        await real()
        watch.server.load = "ok"   # the card has room again: the next load works
    monkeypatch.setattr(watch.module, "_check_memory", then)
    watch.later(30)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    watch.later(30)
    assert watch.metric() == HEALTHY


def test_a_container_replaced_during_the_pass_is_not_restarted(watch, monkeypatch):
    """A switch can run from end to end while a pass is waiting."""
    _broken(watch)
    watch.run(120)                             # held, not yet long enough
    real = watch.module._check_memory

    async def then():
        await real()
        watch.container.attrs = {"State": {"StartedAt": "2026-04-04T00:00:00Z"}}
    monkeypatch.setattr(watch.module, "_check_memory", then)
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
    _broken(watch)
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
    """Another container start: a new server process."""
    watch.server.restart()
    watch.container.attrs = {"State": {"StartedAt": at}}


def test_nothing_reads_healthy_before_the_load_was_checked(watch, monkeypatch):
    """A wrong WHISPER_MODEL used to show healthy for as long as another
    service of the loadout stayed unhealthy."""
    vllm = _with_vllm(watch, monkeypatch)
    _broken(watch, leaves=0)
    watch.run(1800)
    assert watch.metric() == [] and watch.probe.posts() == []
    _healthy(vllm)
    watch.run()
    assert watch.metric() == DEGRADED


def test_degraded_outlasts_a_restart_until_the_load_was_checked(watch, monkeypatch):
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    _broken(watch, leaves=0)
    watch.run()
    assert watch.metric() == DEGRADED
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
    watch.run(2 * watch.probe.voice.PROBE_TTL_SECONDS)   # past every cached outcome
    assert watch.metric() == DEGRADED
    _healthy(vllm)
    watch.server.load = "ok"
    watch.run()
    assert watch.metric() == HEALTHY


def test_a_listed_model_is_checked_without_waiting_for_the_others(watch, monkeypatch):
    """A client asked for the model: the check adds no load, and it may be the
    failed one whose memory keeps another service from starting."""
    _with_vllm(watch, monkeypatch)
    _in_use(watch)
    watch.run()
    assert watch.metric() == HEALTHY and len(watch.probe.posts()) == 1


def test_an_unfinished_load_check_does_not_clear_a_fault(watch):
    _broken(watch, leaves=0)
    watch.run()
    _new_start(watch)
    watch.server.load = "hang"
    watch.later(60)
    watch.run(60)
    assert watch.metric() == DEGRADED
    watch.server.finish_load()                          # it did load after all
    watch.run(30)
    assert watch.metric() == HEALTHY
    posts = len(watch.probe.posts())
    watch.later(2 * watch.probe.voice.PROBE_TTL_SECONDS)   # idle, unloaded
    assert len(watch.probe.posts()) == posts and watch.metric() == HEALTHY


def _not_restarted(caplog):
    return [r.getMessage() for r in caplog.records
            if "degraded but not restarted" in r.getMessage()]


def test_a_restart_the_limit_suppresses_is_logged_once(watch, caplog):
    _broken(watch)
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
    _broken(watch)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    (line,) = _not_restarted(caplog)
    assert says in line
    _free(watch)
    watch.later(30)
    assert watch.container.restarts == 1


def test_no_restart_while_an_action_on_whisper_runs(watch, caplog):
    from api import service_locks
    release = service_locks.claim("a stop", "whisper")
    try:
        _broken(watch)
        with caplog.at_level(logging.WARNING):
            watch.run(600)
        assert watch.container.restarts == 0 and watch.module._restarts == []
        (line,) = _not_restarted(caplog)
        assert "a stop is in progress on it" in line
        assert not watch.lm.main._maintenance
    finally:
        release()
    watch.later(30)
    assert watch.container.restarts == 1


def test_the_restart_holds_whisper_and_releases_it(watch):
    from api import service_locks
    claims = []
    watch.container.during_restart = lambda: claims.append(service_locks.current("whisper"))
    _broken(watch)
    watch.run(150)
    assert claims == ["an automatic restart"]
    assert service_locks.current("whisper") is None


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
    lambda w: w.probe.voice.record_transcription(True),           # a client's one worked
    lambda w: (setattr(w.server, "load", "hang"),                 # one is loading the model
               asyncio.get_running_loop().create_task(w.probe.voice.transcription_probe(1.0))),
], ids=["stopped", "recreated", "maintenance", "rotation", "worked", "loading"])
def test_what_changes_right_before_the_restart_stops_it(watch, monkeypatch, act):
    _during_the_last_check(watch, monkeypatch, lambda: act(watch))
    _broken(watch)
    watch.run(150)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    assert "a whisper restart" not in watch.lm.main._maintenance


@pytest.mark.parametrize("out,rc,asked", [([], 0, 1), (["[N/A]"], 0, 3), (["not found"], 127, 3)])
def test_a_memory_check_that_sees_nothing_is_logged_once(watch, caplog, out, rc, asked):
    _in_use(watch)
    watch.memory.update(out=out, rc=rc)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    lines = [r for r in caplog.records if "while a model is loaded" in r.getMessage()]
    assert len(lines) == 1 and len(watch.queries()) == asked


def test_a_memory_check_that_sees_the_model_is_quiet(watch, caplog):
    _in_use(watch)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    assert "while a model is loaded" not in caplog.text and len(watch.queries()) == 1


# -- findings of the re-review of #450 ---------------------------------------

def test_a_new_start_does_not_inherit_healthy(watch, monkeypatch):
    """Healthy, then recreated with a wrong WHISPER_MODEL while vLLM is
    unhealthy: the old 0 must not stand for the unchecked new container."""
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    watch.run()
    assert watch.metric() == HEALTHY
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
    _broken(watch, leaves=0)
    watch.run(1800)
    assert watch.metric() == []
    _healthy(vllm)
    watch.run()
    assert watch.metric() == DEGRADED


def test_a_slow_first_load_is_unknown_until_it_finishes(watch):
    watch.server.load = "hang"                          # listed, memory held, downloading
    for _ in range(100):
        watch.later(30)
        assert watch.metric() == []                     # neither healthy nor an alert
    assert watch.container.restarts == 0 and len(watch.probe.posts()) == 1
    watch.server.finish_load()
    watch.run(30)
    assert watch.metric() == HEALTHY


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.Response(500, text="boom")])
def test_a_passing_ps_error_does_not_stick_after_an_unfinished_check(watch, error):
    watch.server.load = "hang"
    watch.run()
    _ps(watch, error)
    watch.later(30)
    assert watch.metric() == DEGRADED                   # reported while it lasts
    _ps(watch)
    watch.later(30)
    assert watch.metric() == []


def test_a_cached_ps_error_does_not_stick_either(watch):
    """The services list asked during the outage; its cached answer must not
    count once /api/ps answers again."""
    watch.server.load = "hang"
    watch.run()
    watch.probe.clock["t"] += 30
    _ps(watch, httpx.ConnectError("refused"))
    watch.services_list()
    _ps(watch)
    watch.run()
    watch.later(30)
    assert watch.metric() == []


def test_an_unanswered_ps_is_not_carried_to_the_next_start(watch, monkeypatch):
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    watch.run()
    _ps(watch, httpx.ConnectError("refused"))
    watch.later(30)
    assert watch.metric() == DEGRADED
    _new_start(watch)
    vllm.attrs = {"State": {"Health": {"Status": "starting"}}}
    _ps(watch)
    watch.run(900)
    assert watch.metric() == []


def test_an_unanswered_ps_clears_when_whisper_answers_again(watch):
    watch.run()
    _ps(watch, httpx.ConnectError("refused"))
    watch.run(600)
    assert watch.metric() == DEGRADED
    _ps(watch)
    watch.later(30)
    assert watch.metric() == HEALTHY


def test_a_second_leak_on_the_same_start_is_logged_again(watch, caplog):
    watch.lm.state["rotating"] = True
    _broken(watch)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
        watch.memory["out"] = [CONTEXT_ONLY]
        watch.later(30)
        watch.memory["out"] = None
        watch.run(600)
    assert len(_not_restarted(caplog)) == 2


def test_one_failed_memory_query_does_not_use_up_the_check(watch, caplog):
    _in_use(watch)
    watch.memory.update(out=["Error response from daemon"], rc=1)
    with caplog.at_level(logging.WARNING):
        watch.run(30)                      # the load check, then one failed query
        watch.memory.update(out=None, rc=0)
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
    _ps(watch)                                         # one that does come up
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
    watch.server.drop = error
    watch.run(300)
    assert watch.metric() == [] and watch.probe.voice.fault("load") is None
    assert len(watch.probe.posts()) == 1               # not repeated back to back
    watch.server.drop = None
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert len(watch.probe.posts()) == 2 and watch.metric() == HEALTHY


@pytest.mark.parametrize("restarted", [False, True], ids=["same start", "container restarted"])
def test_a_load_check_that_drops_twice_is_a_failed_model(watch, restarted):
    watch.server.drop = httpx.RemoteProtocolError("disconnected")
    watch.run()
    assert watch.metric() == []
    if restarted:
        _new_start(watch)
        watch.later(30)
    else:
        watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == DEGRADED and len(watch.probe.posts()) == 2
    _new_start(watch, "2026-06-06T00:00:00Z")
    watch.later(30)
    assert watch.metric() == DEGRADED


def test_a_crash_during_each_load_is_a_failed_model(watch):
    """The process dies while the check waits for the load, and Docker starts another."""
    watch.server.load = "hang"
    watch.run()
    assert watch.metric() == []
    for start in ("2026-06-01T00:00:00Z", "2026-06-02T00:00:00Z"):
        _new_start(watch, start)
        watch.later(30)
    assert watch.metric() == DEGRADED


@pytest.mark.parametrize("proof", ["loaded", "checked"])
def test_a_working_model_forgets_an_earlier_drop(watch, proof):
    watch.server.drop = httpx.ReadError("reset")
    watch.run()
    assert watch.metric() == []
    watch.server.drop = None
    if proof == "loaded":
        _in_use(watch)
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == HEALTHY
    watch.server.drop = httpx.ReadError("reset")
    _new_start(watch)
    watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == [] and watch.probe.voice.fault("load") is None


def test_a_load_check_that_never_finishes_is_logged_once(watch, caplog):
    watch.server.load = "hang"
    slow = watch.module.SLOW_CHECK_SECONDS
    with caplog.at_level(logging.WARNING):
        watch.run(slow - 30)
        assert _lines(caplog, "has not finished") == []
        watch.run(10 * slow)
    assert len(_lines(caplog, "has not finished")) == 1
    assert len(watch.probe.posts()) == 1 and watch.metric() == []   # a log line, not an alert


def test_a_load_that_stops_whisper_answering_is_logged_and_no_alert(watch, caplog):
    """A load on the server's event loop (the websocket route) stops /api/ps too."""
    watch.server.load = "hang"
    watch.run()
    _ps(watch, httpx.ReadTimeout("busy"))
    with caplog.at_level(logging.WARNING):
        for _ in range(120):                            # an hour
            watch.later(30)
            assert watch.metric() == []
    assert len(_lines(caplog, "has not answered /api/ps")) == 1
    assert len(_lines(caplog, "has not finished")) == 1


def test_a_hang_after_a_healthy_check_reads_degraded(watch):
    hang = watch.module.HANG_SECONDS
    watch.run()
    assert watch.metric() == HEALTHY
    watch.memory["out"] = [LEAKED]
    _ps(watch, httpx.ReadTimeout("hung"))
    watch.later(30)
    watch.run(hang - 30)
    assert watch.metric() == HEALTHY                    # could be busy
    watch.later(30)
    assert watch.metric() == DEGRADED
    watch.run(3600)
    assert watch.metric() == DEGRADED and watch.container.restarts == 0
    _ps(watch)                                          # one answer ends it
    watch.memory["out"] = None
    watch.later(30)
    assert watch.metric() == HEALTHY
    _ps(watch, httpx.ReadTimeout("hung"))
    watch.later(30)
    watch.run(hang - 60)                                # counted from that answer
    assert watch.metric() == HEALTHY


# -- listed is not loaded (#463) -----------------------------------------------

def _fails_after_working(watch):
    """Healthy, idle unload, then a client's load fails and leaves memory behind."""
    watch.run(600)
    assert watch.metric() == HEALTHY and watch.server.models() == []
    _broken(watch)
    watch.server.client()
    assert watch.server.models() == [MODEL] and watch.server.held_mib() > int(LEAKED)


def test_a_client_load_that_fails_later_is_noticed_and_its_memory_freed(watch):
    _fails_after_working(watch)
    watch.run(60)
    assert watch.metric() == DEGRADED and watch.container.restarts == 0
    watch.container.during_restart = lambda: setattr(watch.server, "load", "ok")
    watch.run(150)
    assert watch.container.restarts == 1 and watch.server.leak == 0 and watch.metric() == HEALTHY


def test_an_idle_unload_is_no_leak(watch):
    """Nothing listed, and what an unload leaves (CTranslate2 and the context)."""
    watch.run(3600)
    assert watch.server.models() == [] and watch.server.held_mib() > 0
    assert watch.container.restarts == 0 and watch.metric() == HEALTHY
    assert watch.server.attempts == 1             # and nothing reloads it (#131)


def test_a_success_after_a_failed_load_is_not_restarted_after_its_unload(watch):
    watch.api.env_file.write_text("LOADOUT_WHISPER_AUTORESTART=false\n")
    _broken(watch)
    watch.run(300)
    watch.api.env_file.write_text("")
    watch.server.load, watch.server.leaves = "ok", 0
    watch.server.leak = 0
    watch.server.client()                          # works, then idles out
    watch.run(3600)
    assert watch.container.restarts == 0 and watch.metric() == HEALTHY


def test_memory_left_with_nothing_listed_still_restarts(watch):
    """As before #463: e.g. a failed load, then one that worked and unloaded."""
    watch.run(600)
    assert watch.server.models() == []
    watch.server.leak = int(LEAKED)
    watch.run(90)
    assert watch.container.restarts == 0 and len(watch.probe.posts()) == 1
    watch.later(30)
    assert watch.container.restarts == 1


def test_no_restart_while_the_first_load_is_under_way(watch):
    watch.server.load = "hang"
    watch.run(6 * 3600)
    watch.memory["out"] = ["3000"]
    watch.run(3600)
    assert watch.container.restarts == 0 and watch.metric() == []
    assert len(watch.probe.posts()) == 1


def test_no_restart_while_a_client_loads_again_after_a_failed_check(watch):
    """The check failed and left memory; then a client's request starts another
    load, which looks the same in /api/ps and in nvidia-smi."""
    _broken(watch)
    watch.run(60)
    watch.server.load = "hang"
    client = watch.server.client()
    watch.run(6 * 3600)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    assert len(watch.probe.posts()) == 2 and watch.server.peak == 2    # the client's and ours
    watch.server.finish_load()                                         # it works this time
    watch.run(60)
    assert client.done() and watch.container.restarts == 0 and watch.metric() == HEALTHY


def test_a_client_load_that_ends_in_failure_is_followed_by_the_restart(watch):
    _broken(watch)
    watch.run(60)
    watch.server.load = "hang"
    watch.server.client()
    watch.run(3600)
    assert watch.container.restarts == 0
    watch.server.finish_load("fail")
    watch.run(300)
    assert watch.container.restarts == 1


def test_no_restart_when_the_last_check_gets_no_answer(watch):
    """A dropped connection says nothing about a load."""
    _broken(watch)
    watch.run(60)
    watch.server.drop = httpx.ReadError("reset")
    watch.run(3600)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    # asked again only after another confirmation time each
    assert len(watch.probe.posts()) <= 2 + 3600 / watch.module.LEAK_CONFIRM_SECONDS + 6
    watch.server.drop = None
    watch.run(300)
    assert watch.container.restarts == 1


def test_no_restart_while_another_model_is_listed(watch, caplog):
    """The check only asks for the configured model: it cannot tell whether
    another one is loading."""
    _broken(watch)
    watch.server.others = ["Systran/faster-whisper-small"]
    with caplog.at_level(logging.WARNING):
        watch.run(3600)
    assert watch.container.restarts == 0 and watch.metric() == DEGRADED
    assert "another model is listed" in _not_restarted(caplog)[0] and len(_not_restarted(caplog)) == 1
    assert len(watch.probe.posts()) <= 1 + 3600 / watch.probe.voice.PROBE_TTL_SECONDS


@pytest.mark.parametrize("act,held_back", [
    (lambda w: w.lm.state.update(switching=True), False),
    (lambda w: w.lm.state.update(active_profile=None), False),
    (lambda w: w.lm.state.update(rotating=True), True),
    (lambda w: w.lm.main._maintenance.append("a config update"), True),
    (lambda w: setattr(w.container, "status", "exited"), False),
    (lambda w: setattr(w.container, "attrs", {"State": {"StartedAt": "2026-07-07T00:00:00Z"}}), False),
], ids=["switch", "loadout left", "rotation", "maintenance", "operator stop", "recreated"])
def test_what_happens_during_the_last_check_stops_the_restart(watch, monkeypatch, act, held_back):
    """That check can wait minutes for the load before it."""
    _broken(watch)
    real = watch.module._still_failing
    seen = []

    async def then():
        result = await real()
        seen.append(result)
        act(watch)
        return result
    monkeypatch.setattr(watch.module, "_still_failing", then)
    watch.run(150)
    assert seen == [True]
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_a_request_that_arrives_before_the_claim_stops_the_restart(watch, monkeypatch):
    """With nothing listed there is nothing to check; a request can still arrive."""
    watch.run(600)
    watch.server.leak = int(LEAKED)
    _during_the_last_check(watch, monkeypatch, lambda: None)
    real = watch.module._models

    async def models():
        if "a whisper restart" in watch.lm.main._maintenance:
            watch.server.listed = True
        return await real()
    monkeypatch.setattr(watch.module, "_models", models)
    watch.run(150)
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_one_probe_between_the_watch_and_the_services_list(watch):
    """However long the load takes: each extra one would hold a server thread
    until /api/ps stops answering (#463)."""
    watch.server.load = "hang"
    for _ in range(200):
        watch.later(watch.probe.voice.PROBE_RETRY_SECONDS)
        assert watch.services_list()[0] is None
    assert len(watch.probe.posts()) == 1 and watch.server.peak == 1


def test_a_probe_sent_by_the_services_list_is_the_only_one(watch):
    watch.server.load = "hang"
    watch.server.client()
    watch.services_list()
    watch.run(3600)
    assert len(watch.probe.posts()) == 1 and watch.server.peak == 2


def test_leaving_the_loadout_and_back_does_not_send_a_second_probe(watch):
    """The same container keeps the first one's thread."""
    watch.server.load = "hang"
    watch.run()
    for _ in range(3):
        watch.lm.state["switching"] = True
        watch.later(30)
        watch.lm.state["switching"] = False
        watch.later(watch.probe.voice.PROBE_TTL_SECONDS)
    assert len(watch.probe.posts()) == 1


def test_a_probe_to_a_server_that_is_gone_is_given_up(watch):
    """Also when its connection does not break by itself."""
    watch.server.load = "hang"
    watch.run(60)                  # the server still answers /api/ps after the send
    assert len(watch.probe.posts()) == 1
    watch.container.attrs = {"State": {"StartedAt": "2026-05-05T00:00:00Z"}}
    watch.server.load = "ok"
    watch.later(30)
    assert len(watch.probe.posts()) == 2


def test_a_probe_already_at_the_new_server_is_not_sent_again(watch):
    """The services list can reach the new process before the watch sees it."""
    watch.run(30)
    _new_start(watch)
    watch.probe.clock["t"] += 700              # past the cached success
    watch.server.load = "hang"
    watch.server.client()
    watch.services_list()
    sent = len(watch.probe.posts())
    watch.run(600)
    assert len(watch.probe.posts()) == sent == 2 and watch.server.peak == 2


def test_a_failed_load_is_not_retried_by_the_watch_between_its_checks(watch):
    _broken(watch, leaves=0)
    watch.run(3600)
    assert watch.server.attempts <= 1 + 3600 / watch.probe.voice.PROBE_TTL_SECONDS
    assert watch.metric() == DEGRADED


def test_a_load_that_fails_soon_after_an_unload_is_noticed_at_once(watch):
    """The success of minutes ago says nothing about the model listed now."""
    watch.run(330)                                  # healthy, then idle unload seen
    assert watch.metric() == HEALTHY and watch.server.models() == []
    _broken(watch)
    watch.server.client()
    watch.run(30)
    assert watch.metric() == DEGRADED
    assert watch.probe.clock["t"] - 1000 < watch.probe.voice.PROBE_TTL_SECONDS


# -- restart edge cases (#481) -------------------------------------------------

def test_a_request_during_the_last_memory_query_stops_the_restart(watch, monkeypatch):
    """Nothing listed: /api/ps shows a new request, so it is asked after the
    memory query, not before it."""
    watch.run(600)
    watch.server.leak = int(LEAKED)
    watch.run(90)                              # held, not yet long enough
    real = watch.module._held_gb
    reads = []

    async def held():
        result = await real()
        reads.append(result)
        if len(reads) == 2:                    # the restart's own query
            watch.server.listed = True
        return result
    monkeypatch.setattr(watch.module, "_held_gb", held)
    watch.later(30)
    assert len(reads) == 2
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_nothing_slow_comes_between_the_last_check_and_the_restart(watch, monkeypatch):
    """A failed model stays listed, so /api/ps cannot show a client's next load:
    the memory is read before the last check, not with a docker exec after it."""
    real = watch.module._still_failing
    at_check, at_restart = [], []

    async def then():
        result = await real()
        at_check.append(len(watch.queries()))
        return result
    monkeypatch.setattr(watch.module, "_still_failing", then)
    watch.container.during_restart = lambda: at_restart.append(len(watch.queries()))
    _broken(watch)
    watch.run(150)
    assert watch.container.restarts == 1 and at_check == at_restart


@pytest.fixture
def no_events():
    """The activity feed is per process: start with an empty one."""
    from api import activity
    activity.activity_log.clear()


def _restart_lines(watch, caplog):
    events = watch.lm.client.get("/api/activity").json()["events"]
    return (_lines(caplog, "Restarting whisper"),
            [e["detail"] for e in events if "whisper restarted" in e["detail"]])


def test_a_restart_of_a_model_that_had_worked_says_so(watch, caplog, no_events):
    """A loaded model that starts to answer errors looks like a failed load
    once its proof has expired."""
    _in_use(watch)
    watch.run()
    assert watch.metric() == HEALTHY
    watch.server.infer = httpx.Response(500, text="CUDA out of memory")
    watch.run(watch.probe.voice.PROBE_TTL_SECONDS)
    assert watch.metric() == DEGRADED
    assert "worked earlier" in watch.probe.voice.fault("load")
    with caplog.at_level(logging.WARNING):
        watch.run(150)
    assert watch.container.restarts == 1
    (line,), (event,) = _restart_lines(watch, caplog)
    assert "worked earlier" in line and "out of memory" in line and "is lost" in line
    assert "worked earlier" in event and "failed model load" not in event
    (held,) = set(_lines(caplog, "GiB of GPU memory"))
    assert "no model loaded" not in held


def test_a_restart_after_a_failed_load_says_that(watch, caplog, no_events):
    _fails_after_working(watch)                # worked, unloaded, then failed
    with caplog.at_level(logging.WARNING):
        watch.run(210)
    assert watch.container.restarts == 1
    (line,), (event,) = _restart_lines(watch, caplog)
    assert "failed model load" in line and "failed model load" in event
    assert "worked earlier" not in caplog.text


def _vllm_is(vllm, status, health):
    vllm.status = status
    vllm.attrs = {"State": {"Health": {"Status": health}} if health else {}}


def _leak_while_vllm_loads(watch, monkeypatch, status="running", health="starting"):
    """A failed load has left memory; then another service starts."""
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    _broken(watch)
    watch.run(60)
    _vllm_is(vllm, status, health)
    return vllm


@pytest.mark.parametrize("status,health", [("running", "starting"), ("restarting", None)])
def test_the_restart_waits_while_another_service_starts(watch, monkeypatch, caplog,
                                                        status, health):
    """Memory freed now can abort a vLLM that is measuring what is free."""
    vllm = _leak_while_vllm_loads(watch, monkeypatch, status, health)
    with caplog.at_level(logging.WARNING):
        watch.run(600)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    assert len(watch.probe.posts()) == 1       # nor is a load asked for meanwhile
    (line,) = _not_restarted(caplog)
    assert "another service of the loadout is starting" in line
    _vllm_is(vllm, "running", "healthy")
    watch.later(30)
    assert watch.container.restarts == 1


@pytest.mark.parametrize("states", [
    [("running", "starting")], [("restarting", None)],
    [("running", "starting"), ("restarting", None)],   # a crash loop
], ids=["starting", "restarting", "crash loop"])
def test_the_wait_for_another_service_is_limited(watch, monkeypatch, states):
    """The leak can be why vLLM cannot start."""
    wait = watch.module.START_WAIT_SECONDS
    vllm = _leak_while_vllm_loads(watch, monkeypatch, *states[0])
    for i in range(int(wait // 30)):
        _vllm_is(vllm, *states[i % len(states)])
        watch.later(30)
    assert watch.container.restarts == 0
    watch.run(150)
    assert watch.container.restarts == 1


@pytest.mark.parametrize("status,health", [("running", "unhealthy"), ("exited", None),
                                           ("running", None), ("exited", "starting")])
def test_a_service_that_is_not_starting_does_not_hold_the_restart(watch, monkeypatch,
                                                                  status, health):
    _leak_while_vllm_loads(watch, monkeypatch, status, health)
    watch.run(120)
    assert watch.container.restarts == 1


def test_a_service_that_starts_during_the_last_check_holds_the_restart(watch, monkeypatch):
    vllm = _with_vllm(watch, monkeypatch, "healthy")
    real = watch.module._still_failing

    async def then():
        result = await real()
        _vllm_is(vllm, "running", "starting")
        return result
    monkeypatch.setattr(watch.module, "_still_failing", then)
    _broken(watch)
    watch.run(150)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    assert "a whisper restart" not in watch.lm.main._maintenance


def test_a_later_start_of_another_service_gets_the_whole_wait(watch, monkeypatch):
    wait = watch.module.START_WAIT_SECONDS
    vllm = _leak_while_vllm_loads(watch, monkeypatch)
    watch.run(wait - 60)
    watch.server.others = ["Systran/faster-whisper-small"]   # something else holds it
    _vllm_is(vllm, "running", "healthy")                     # while vLLM gets up
    watch.later(30)
    watch.server.others = []
    _vllm_is(vllm, "running", "starting")                    # and starts again
    watch.later(30)
    watch.run(wait - 60)
    assert watch.container.restarts == 0
    watch.run(150)
    assert watch.container.restarts == 1


def test_a_leak_that_went_away_does_not_shorten_the_next_wait(watch, monkeypatch):
    """The memory is released with no restart and no successful transcription;
    much later a new leak meets a new start of the other service."""
    wait = watch.module.START_WAIT_SECONDS
    vllm = _leak_while_vllm_loads(watch, monkeypatch)
    watch.run(120)                                          # the restart is held
    assert watch.module._seen["waiting_since"] is not None
    watch.memory["out"] = [CONTEXT_ONLY]
    _vllm_is(vllm, "running", "healthy")
    watch.later(30)
    watch.run(wait)
    watch.memory["out"] = None                              # held again
    _vllm_is(vllm, "running", "starting")
    watch.later(30)
    watch.run(150)
    assert watch.container.restarts == 0 and watch.module._restarts == []
    watch.run(wait)
    assert watch.container.restarts == 1


def test_an_unreadable_memory_query_does_not_extend_the_wait(watch, monkeypatch):
    """It says nothing about the memory, so the wait goes on from where it was."""
    wait = watch.module.START_WAIT_SECONDS
    _leak_while_vllm_loads(watch, monkeypatch)
    watch.run(wait - 60)
    watch.memory.update(rc=1)
    watch.later(30)
    watch.memory.update(rc=0)
    watch.later(30)
    watch.run(150)
    assert watch.container.restarts == 1


# -- what one container start leaves to the next, and to /metrics ----------------

def test_a_crash_loop_stays_degraded_until_the_new_start_is_checked(watch):
    watch.container.status = "restarting"
    watch.run()
    watch.container.status = "running"
    watch.container.attrs = {"State": {"StartedAt": datetime.now(timezone.utc).isoformat()}}
    watch.run()                                # in its grace time, nothing checked yet
    assert watch.metric() == DEGRADED


def test_memory_of_an_earlier_start_is_not_held_against_the_new_one(watch):
    watch.api.env_file.write_text("LOADOUT_WHISPER_AUTORESTART=false\n")
    _broken(watch)
    watch.run(300)
    assert watch.probe.voice.fault("memory")
    _new_start(watch, datetime.now(timezone.utc).isoformat())
    watch.run()
    assert watch.probe.voice.fault("memory") is None


def test_a_stopped_whisper_loses_its_verdict(watch):
    _broken(watch)
    watch.run()
    assert watch.metric() == DEGRADED
    watch.container.status = "exited"
    watch.run()
    assert watch.metric() == [] and watch.probe.voice.fault("load") is None


def test_nothing_is_reported_once_a_switch_runs(watch):
    """/metrics does not wait for the next pass."""
    _broken(watch)
    watch.run()
    watch.lm.state["switching"] = True
    assert watch.metric() == []


def test_profiles_that_cannot_be_read_stop_the_watch_from_acting(watch, monkeypatch):
    _broken(watch)
    watch.run()

    def unreadable():
        raise OSError("profiles.yaml")
    monkeypatch.setattr(watch.lm.main, "load_profiles", unreadable)
    watch.run(600)
    assert watch.module.degraded() == {} and watch.container.restarts == 0


# -- what counts as left-over memory ---------------------------------------------

def test_memory_at_the_threshold_counts_once_it_has_stayed(watch):
    _broken(watch)
    watch.memory["out"] = ["1024"]             # exactly the default 1 GiB
    watch.run(60)
    assert watch.probe.voice.fault("memory") is None and watch.container.restarts == 0
    watch.run(150)
    assert watch.container.restarts == 1


def test_memory_released_just_before_the_restart_calls_it_off(watch, monkeypatch):
    _broken(watch)
    watch.run(120)                             # held, not yet long enough
    real = watch.module._check_memory

    async def then():
        await real()
        watch.memory["out"] = [CONTEXT_ONLY]
    monkeypatch.setattr(watch.module, "_check_memory", then)
    watch.later(30)
    assert watch.container.restarts == 0 and watch.module._restarts == []


def test_memory_a_load_under_way_holds_is_not_left_over(watch):
    """Also while /api/ps does not list the model yet."""
    watch.server.load = "hang"
    watch.run()
    watch.server.listed = False
    watch.memory["out"] = [LEAKED]
    watch.run(600)
    assert watch.probe.voice.fault("memory") is None and watch.module._restarts == []


# -- the other services, and the loop itself -------------------------------------

@pytest.mark.parametrize("others", ["no container", "stopped"])
def test_only_a_running_other_service_holds_the_first_check_back(watch, monkeypatch, others):
    """Nor does whisper's own health."""
    from api import services
    exited = Whisper()
    exited.status = "exited"
    exited.attrs = {"State": {"Health": {"Status": "unhealthy"}}}     # left from its last run
    other = {"no container": None, "stopped": exited}[others]
    watch.container.attrs["State"]["Health"] = {"Status": "unhealthy"}
    monkeypatch.setattr(services, "_sdk_find",
                        lambda name: watch.container if name == "whisper" else other)
    watch.run()
    assert len(watch.probe.posts()) == 1


def test_the_watch_outlives_a_failing_pass_and_ends_when_stopped(watch, monkeypatch):
    passes = []

    async def check_once():
        passes.append(1)
        if len(passes) > 1000:          # no wait between passes: end the loop, do not hang
            raise asyncio.CancelledError
        if len(passes) == 1:
            raise RuntimeError("one bad pass")
    monkeypatch.setattr(watch.module, "check_once", check_once)
    monkeypatch.setattr(watch.module, "WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(watch.module, "_task", None)

    async def turns():
        for _ in range(50):
            await asyncio.sleep(0)

    async def run_and_stop():
        watch.module.start()
        await turns()
        stopping = asyncio.ensure_future(watch.module.stop())
        await turns()
        assert stopping.done() and watch.module._task.done()
    watch.loop.run_until_complete(run_and_stop())
    assert 1 < len(passes) <= 1000
