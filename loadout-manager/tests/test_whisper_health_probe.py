"""#246: whisper-stt must report degraded when transcription fails, not just
container state, without loading a model or blocking the services list.
httpx is swapped for a MockTransport in front of FakeWhisper, which behaves like
the server's model manager; no network, no Docker. `routes` overrides it for a
request that goes wrong on the way."""

import asyncio

import httpx
import pytest

from tests.fake_whisper import FakeWhisper
from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401

CUDA = httpx.Response(500, text="CUDA error")


@pytest.fixture
def probe(main_module, monkeypatch):
    from api import voice
    calls = []
    # path -> Response | Exception | callable(request) -> Response
    routes = {}
    clock = {"t": 1000.0}
    server = FakeWhisper(clock)
    # as a client left it: a loaded model, kept in use (no idle unload)
    server.listed = server.loaded = True
    server.ttl = float("inf")
    real = httpx.AsyncClient

    async def handler(request):
        calls.append(request)
        if request.url.path not in routes:
            return await server.answer(request)
        r = routes[request.url.path]
        if callable(r):
            r = r(request)
            if asyncio.iscoroutine(r):
                r = await r
        if isinstance(r, Exception):
            raise r
        return r

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    monkeypatch.setattr(voice.httpx, "AsyncClient", factory)
    monkeypatch.setitem(voice._probe_cache, "result", None)
    monkeypatch.setitem(voice._transcription, "result", None)
    monkeypatch.setitem(voice._inflight, "task", None)
    for key in ("load", "memory"):
        monkeypatch.setitem(voice._fault, key, None)
    for key, value in (("task", None), ("checked", False), ("worked_at", None), ("dropped", False)):
        monkeypatch.setitem(voice._probe, key, value)
    # whisper is only probed while the active loadout includes it (#250)
    monkeypatch.setitem(main_module.state, "active_profile", "inference-4gpu")
    monkeypatch.setitem(main_module.state, "switching", False)
    monkeypatch.setattr(voice, "_now", lambda: clock["t"])

    def posts():
        return [c for c in calls if c.method == "POST"]

    def idle():
        """The idle unload: nothing listed."""
        server.ttl = 300
        server.unload()

    return type("P", (), {"calls": calls, "routes": routes, "clock": clock, "server": server,
                          "voice": voice, "posts": staticmethod(posts), "idle": staticmethod(idle)})


def _whisper(svc, status="running"):
    svc.install(FakeContainer("whisper", status))
    return svc.api.client.get("/api/services").json()["whisper-stt"]


def _advance(probe, seconds):
    probe.clock["t"] += seconds


# -- status ------------------------------------------------------------------

def test_loaded_model_that_transcribes_is_running(lm, svc, probe):
    body = _whisper(svc)
    assert body["status"] == "running" and body["status_detail"] is None
    (req,) = probe.posts()
    assert req.url.path == "/v1/audio/transcriptions" and b"RIFF" in req.content


def test_failing_transcription_is_degraded(lm, svc, probe):
    probe.server.infer = httpx.Response(500, text="CUDA failed with error out of memory")
    body = _whisper(svc)
    assert body["status"] == "degraded"
    assert "HTTP 500" in body["status_detail"] and "out of memory" not in body["status_detail"]


def test_unreachable_whisper_is_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    assert _whisper(svc)["status"] == "degraded"


def test_ps_error_is_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.Response(500, text="boom")
    assert _whisper(svc)["status"] == "degraded"


def test_missing_ps_endpoint_is_undecided_not_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.Response(404)
    assert _whisper(svc)["status"] == "running"
    assert probe.posts() == []


MALFORMED_PS = {
    "models is a text": b'{"models": "abc"}',
    "models is an object": b'{"models": {"a": 1}}',
    "models is a number": b'{"models": 3}',
    "models is a boolean": b'{"models": false}',
    "models is null": b'{"models": null}',
    "a list": b'["abc"]',
    "a text": b'"abc"',
    "a number": b"3",
    "null": b"null",
    "not JSON": b"<html>upstream-secret</html>",
    "too deep": b"[" * 100_000 + b"]" * 100_000,
}


@pytest.mark.parametrize("content", MALFORMED_PS.values(), ids=MALFORMED_PS)
def test_a_ps_answer_of_another_shape_is_undecided(lm, svc, probe, caplog, content):
    probe.routes["/api/ps"] = httpx.Response(200, content=content)
    probe.voice._probe["worked_at"] = probe.clock["t"]

    assert asyncio.run(probe.voice.probe_whisper()) == probe.voice.PS_INVALID

    assert probe.posts() == []                  # nothing is taken as loaded
    assert probe.voice.worked()                 # nor as unloaded
    assert "invalid response" in caplog.text and "upstream-secret" not in caplog.text
    assert _whisper(svc)["status"] == "running"


def test_a_ps_answer_without_a_model_list_lists_nothing(probe):
    probe.routes["/api/ps"] = httpx.Response(200, json={})
    ok, detail = asyncio.run(probe.voice.probe_whisper())
    assert ok is True and "not loaded" in detail and probe.posts() == []


# /api/ps answers, or does not, in a way that gives no verdict
NO_VERDICT_PS = {
    "malformed": httpx.Response(200, json={"models": "abc"}),
    "timed out": httpx.ReadTimeout("slow"),
    "no /api/ps (404)": httpx.Response(404),
    "no /api/ps (405)": httpx.Response(405),
}


@pytest.mark.parametrize("answer", NO_VERDICT_PS.values(), ids=NO_VERDICT_PS)
@pytest.mark.parametrize("known", ["a failed load", "leaked memory", "a failed transcription"])
def test_a_ps_answer_without_a_verdict_does_not_hide_a_known_failure(lm, svc, probe, known, answer):
    voice = probe.voice
    if known == "a failed transcription":
        voice.record_transcription(False, "CUDA failed with error out of memory")
    else:
        voice.set_fault("load" if known == "a failed load" else "memory", known)
    probe.routes["/api/ps"] = answer

    body = _whisper(svc)

    assert body["status"] == "degraded"
    assert ("GPU or model fault" if known == "a failed transcription" else known) in body["status_detail"]
    assert probe.posts() == []


def test_an_expired_failure_is_not_reported_on_a_ps_timeout(probe):
    probe.voice.record_transcription(False, "CUDA failed with error out of memory")
    probe.routes["/api/ps"] = httpx.ReadTimeout("slow")
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert asyncio.run(probe.voice.probe_whisper()) == probe.voice.PS_TIMED_OUT


@pytest.mark.parametrize("cached", [None, (True, "idle")], ids=["no result yet", "an old success"])
def test_a_check_still_waiting_for_ps_does_not_hide_a_known_failure(probe, monkeypatch, cached):
    """/api/ps may take PS_TIMEOUT_SECONDS, longer than a poll waits for the check."""
    voice = probe.voice
    assert voice.PS_TIMEOUT_SECONDS > voice.BLOCK_BUDGET_SECONDS
    monkeypatch.setattr(voice, "BLOCK_BUDGET_SECONDS", 0.05)
    voice.set_fault("load", "the model failed to load")
    voice._probe_cache.update(at=probe.clock["t"], result=cached)
    _advance(probe, voice.CHECK_TTL_SECONDS + 1)

    async def go():
        answer = asyncio.Event()

        async def slow(request):
            await answer.wait()
            raise httpx.ReadTimeout("busy", request=request)

        probe.routes["/api/ps"] = slow
        first = await voice.probe_whisper()
        answer.set()
        return first, await voice._inflight["task"]

    assert asyncio.run(go()) == ((False, "the model failed to load"),) * 2


@pytest.mark.parametrize("transcription", ["still under way", "timed out"])
def test_an_unanswered_transcription_does_not_hide_leaked_memory(lm, svc, probe, monkeypatch,
                                                                 transcription):
    """A model is listed and leaked memory is the only fault: no failed load."""
    voice = probe.voice
    if transcription == "timed out":
        probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    else:
        probe.server.loaded, probe.server.load = False, "hang"
        monkeypatch.setattr(voice, "PROBE_TIMEOUT_SECONDS", 0.05)
    voice.set_fault("memory", "leaked memory")

    body = _whisper(svc)

    assert body["status"] == "degraded" and body["status_detail"] == "leaked memory"
    assert len(probe.posts()) == 1 and voice.fault("load") is None


def test_slow_transcription_is_not_called_degraded(lm, svc, probe):
    probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    assert _whisper(svc)["status"] == "running"


def test_stopped_whisper_is_stopped_and_not_probed(lm, svc, probe):
    # also what a whisper left stopped outside its loadout (#261) looks like
    body = _whisper(svc, "exited")
    assert body["status"] == "stopped" and body["status_detail"] is None
    assert probe.calls == []


def test_missing_whisper_container_is_stopped_and_not_probed(lm, svc, probe):
    svc.install()
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "stopped"
    assert probe.calls == []


def test_young_container_is_not_degraded_while_it_loads(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    c = FakeContainer("whisper", "running")
    from datetime import datetime, timezone
    c.attrs["State"]["StartedAt"] = datetime.now(timezone.utc).isoformat()
    svc.install(c)
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "running"


def test_single_service_endpoint_reports_degraded_too(lm, svc, probe):
    probe.server.infer = httpx.Response(500, text="boom")
    svc.install(FakeContainer("whisper", "running"))
    body = svc.api.client.get("/api/services/whisper-stt").json()
    assert body["status"] == "degraded"


def test_other_services_are_never_probed(lm, svc, probe):
    svc.install(FakeContainer("vllm-huihui", "running"))
    assert svc.api.client.get("/api/services").json()["vllm-huihui"]["status"] == "running"
    assert probe.calls == []


# -- no model load -----------------------------------------------------------

def test_probe_never_transcribes_when_no_model_is_loaded(lm, svc, probe):
    probe.idle()
    body = _whisper(svc)
    assert body["status"] == "running"
    assert probe.posts() == []          # a transcription would load the model


def test_probe_cannot_keep_the_model_resident(lm, svc, probe):
    """Transcriptions are at least PROBE_TTL apart, which is longer than the
    5 min model TTL, and stop once the model has unloaded."""
    assert probe.voice.PROBE_TTL_SECONDS >= 300
    _whisper(svc)
    assert len(probe.posts()) == 1
    for _ in range(5):                   # polls inside the TTL: ps only
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        _whisper(svc)
    assert len(probe.posts()) == 1
    probe.idle()                         # model unloaded by faster-whisper-server
    _advance(probe, probe.voice.PROBE_TTL_SECONDS + 1)
    _whisper(svc)
    assert len(probe.posts()) == 1


def test_loaded_model_is_reprobed_after_the_long_ttl(lm, svc, probe):
    _whisper(svc)
    _advance(probe, probe.voice.PROBE_TTL_SECONDS + 1)
    probe.server.infer = CUDA
    assert _whisper(svc)["status"] == "degraded"
    assert len(probe.posts()) == 2


def test_real_cuda_failure_marks_degraded_without_loading(lm, svc, probe):
    probe.idle()
    probe.voice.record_transcription(False, "RuntimeError: CUDA failed with error out of memory")
    body = _whisper(svc)
    assert body["status"] == "degraded" and "GPU or model fault" in body["status_detail"]
    assert probe.posts() == []


def test_fault_verdict_expires_quickly_after_a_restart_fixes_it(lm, svc, probe):
    """Clients that bypass /voice/transcribe never clear a recorded fault, so it
    must age out on its own well before the 10 min success TTL."""
    probe.idle()
    probe.voice.record_transcription(False, "CUDA failed with error out of memory")
    assert _whisper(svc)["status"] == "degraded"
    assert probe.voice.PROBE_RETRY_SECONDS < probe.voice.PROBE_TTL_SECONDS
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert _whisper(svc)["status"] == "running"


def test_failed_probe_is_retried_after_the_short_ttl(lm, svc, probe):
    probe.server.infer = CUDA
    assert _whisper(svc)["status"] == "degraded"
    probe.server.infer = None                                # restart fixed it
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert _whisper(svc)["status"] == "running"
    assert len(probe.posts()) == 2


def test_success_verdict_keeps_the_long_ttl(lm, svc, probe):
    probe.voice.record_transcription(True)
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    _whisper(svc)
    assert probe.posts() == []


def test_bad_audio_failure_does_not_mark_degraded(lm, svc, probe):
    probe.idle()
    probe.voice.record_transcription(False, "Invalid data found when processing input")
    assert _whisper(svc)["status"] == "running"


def test_real_success_replaces_the_probe(lm, svc, probe):
    probe.voice.record_transcription(True)
    _whisper(svc)
    assert probe.posts() == []


def test_transcribe_endpoint_feeds_the_probe(lm, svc, probe, monkeypatch):
    # #261 refuses transcription outside a loadout with whisper; not under test here
    monkeypatch.setattr(probe.voice, "_require_whisper_loadout", lambda: None, raising=False)
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed")
    r = svc.api.client.post("/api/voice/transcribe", files={"file": ("a.wav", b"RIFF", "audio/wav")})
    assert r.status_code == 502
    probe.idle()
    assert _whisper(svc)["status"] == "degraded"


# -- caching, latency, single flight -----------------------------------------

def test_result_is_cached_then_rechecked(lm, svc, probe):
    _whisper(svc)
    _whisper(svc)
    assert len(probe.calls) == 2         # one ps + one transcription, not four
    _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
    _whisper(svc)
    assert len(probe.calls) == 3         # ps again, transcription still cached


@pytest.mark.parametrize("slow", ["/api/ps", "a load"])
def test_timeouts_are_cached_too(lm, svc, probe, monkeypatch, slow):
    if slow == "/api/ps":
        probe.routes[slow] = httpx.ReadTimeout("slow")
    else:   # a client's model still loading: the transcription waits behind it
        probe.server.loaded, probe.server.load = False, "hang"
        monkeypatch.setattr(probe.voice, "PROBE_TIMEOUT_SECONDS", 0.05)
    assert _whisper(svc)["status"] == "running"
    n = len(probe.calls)
    for _ in range(3):
        _whisper(svc)
    assert len(probe.calls) == n


def test_slow_whisper_does_not_block_the_services_list(probe, monkeypatch):
    voice = probe.voice
    monkeypatch.setattr(voice, "BLOCK_BUDGET_SECONDS", 0.05)
    waits = []                               # the timeout of every asyncio.wait_for
    wait_for = asyncio.wait_for

    async def recorded(aw, timeout):
        waits.append(timeout)
        return await wait_for(aw, timeout)

    monkeypatch.setattr(asyncio, "wait_for", recorded)

    async def go():
        answer = asyncio.Event()

        async def slow(request):
            await answer.wait()              # whisper does not answer until told to
            return httpx.Response(200, json={"models": []})

        probe.routes["/api/ps"] = slow
        # it comes back while the check is still waiting; 5 s only ends a broken run
        first = await wait_for(voice.probe_whisper(), 5)
        budget = waits[0]
        answer.set()
        await voice._inflight["task"]        # the background check finishes
        return first, budget, await voice.probe_whisper()

    first, budget, later = asyncio.run(go())
    assert first == voice.PENDING
    assert budget == 0.05                    # and it waited the budget, no longer
    assert later[0] is True


def test_concurrent_polls_share_one_check(probe):
    voice = probe.voice
    gate = {}

    async def ps(request):
        await gate.setdefault("e", asyncio.Event()).wait()
        return httpx.Response(200, json={"models": []})

    probe.routes["/api/ps"] = ps

    async def go():
        gate["e"] = asyncio.Event()
        polls = [asyncio.create_task(voice.probe_whisper()) for _ in range(10)]
        await asyncio.sleep(0.05)
        gate["e"].set()
        return await asyncio.gather(*polls)

    results = asyncio.run(go())
    assert len(probe.calls) == 1
    assert all(r[0] is True for r in results)


def test_probe_bug_is_contained(probe, monkeypatch):
    async def boom():
        raise ValueError("bug")

    monkeypatch.setattr(probe.voice, "_check", boom)
    ok, detail = asyncio.run(probe.voice.probe_whisper())
    assert ok is None and detail == "whisper probe error"


# -- not in the active loadout (#250) ----------------------------------------

@pytest.mark.parametrize("active", ["inference-pair-a", "training-unsloth", None])
def test_whisper_outside_the_active_loadout_is_never_probed_or_degraded(lm, svc, probe, main_module,
                                                                       monkeypatch, active):
    """A leftover whisper container (not a member of the loadout) is not a fault."""
    monkeypatch.setitem(main_module.state, "active_profile", active)
    probe.routes["/api/ps"] = httpx.ConnectError("refused")     # would be degraded if probed
    _advance(probe, 3600)
    body = _whisper(svc)
    assert body["status"] != "degraded" and body["status_detail"] is None
    assert probe.calls == []


# -- listed is not loaded (#463) ---------------------------------------------

def test_a_failed_load_stays_listed_and_reads_as_failed(lm, svc, probe):
    probe.server.loaded, probe.server.load = False, "fail"
    body = _whisper(svc)
    assert probe.server.models() and body["status"] == "degraded"
    assert "failed to load" in body["status_detail"]


def test_polls_never_queue_a_second_transcription(lm, probe, monkeypatch):
    """Every request waits behind the load and keeps a server thread, also after
    the caller gave up: 40 of them and /api/ps stops answering."""
    voice, server = probe.voice, probe.server
    server.loaded, server.load = False, "hang"
    monkeypatch.setattr(voice, "PROBE_TIMEOUT_SECONDS", 0.01)

    async def go():
        for _ in range(60):
            _advance(probe, voice.PROBE_RETRY_SECONDS + 1)
            assert (await voice.probe_whisper())[0] is None
        sent = len(probe.posts())
        server.finish_load()
        for _ in range(5):
            await asyncio.sleep(0)
        _advance(probe, voice.CHECK_TTL_SECONDS + 1)
        return sent, await voice.probe_whisper()

    sent, later = asyncio.run(go())
    assert sent == 1 and server.peak == 1 and server.attempts == 1 and later[0] is True


def test_giving_up_a_probe_does_not_break_who_waits_for_it(probe):
    """new_server() cancels it; the services list may be waiting right then."""
    voice = probe.voice
    probe.server.loaded, probe.server.load = False, "hang"

    async def go():
        waiter = asyncio.create_task(voice.transcription_probe(5))
        await asyncio.sleep(0.01)
        voice.new_server(float("inf"))
        first = await waiter
        cancelled = asyncio.create_task(voice.transcription_probe(5))
        await asyncio.sleep(0.01)
        cancelled.cancel()      # the caller goes away, the request does not
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        return first, voice.probe_age()

    first, age = asyncio.run(go())
    assert first is None and age is not None


# -- what is forgotten, and what is not --------------------------------------

def _ask(probe):
    return asyncio.run(probe.voice.probe_whisper())


@pytest.mark.parametrize("kind", ["memory", "load"])
def test_a_known_fault_with_nothing_listed_is_not_idle(probe, kind):
    probe.idle()
    probe.voice.set_fault(kind, "a made-up fault")
    assert _ask(probe) == (False, "a made-up fault")
    assert probe.posts() == []


def test_what_the_old_server_did_does_not_count_against_a_new_one(probe):
    voice = probe.voice
    voice.record_transcription(False, "CUDA failed with error out of memory")
    assert _ask(probe)[0] is False

    voice.new_server(probe.clock["t"])

    assert not voice.model_fault()
    assert _ask(probe)[0] is True


def test_a_probe_sent_to_the_old_server_is_given_up(probe):
    voice = probe.voice
    probe.server.loaded, probe.server.load = False, "hang"

    async def go():
        assert await voice.transcription_probe(0.01) is None
        task = voice._probe["task"]
        voice.new_server(probe.clock["t"])
        await asyncio.wait([task], timeout=5)
        return task.cancelled()

    assert asyncio.run(go())
    assert voice.probe_age() is None


@pytest.mark.parametrize("between", [
    lambda voice: voice.record_transcription(True),
    lambda voice: voice.forget_probe(),
], ids=["a success", "forgotten"])
def test_two_lost_connections_count_only_when_nothing_came_between(probe, between):
    """One network error says nothing about the model (#456)."""
    voice = probe.voice
    probe.routes["/v1/audio/transcriptions"] = httpx.ReadError("connection lost")
    assert asyncio.run(voice.transcription_probe(5))[0] is None
    between(voice)
    _advance(probe, voice.PROBE_TTL_SECONDS + 1)

    assert asyncio.run(voice.transcription_probe(5))[0] is None
    assert not voice.model_fault()
