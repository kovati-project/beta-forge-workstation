"""#467: vLLM and Piper get a functional probe like whisper's (#246, #403). A
service that runs but cannot do its job shows "degraded" with a status_detail
and loadout_service_degraded{service} = 1 (LoadoutServiceDegraded).

httpx goes to a MockTransport and the containers are stubs: no network, no
Docker. The expected served names come from the repo's compose.inference.yml.
Not proven here: what a real vLLM or piper-openai answers (host check; see the PR).
"""

import asyncio
import io
import wave

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401


def _wav(frames: int = 160) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _models(*names):
    return httpx.Response(200, json={"object": "list", "data": [{"id": n} for n in names]})


SPEECH_OK = httpx.Response(200, content=_wav(), headers={"content-type": "audio/wav"})


@pytest.fixture
def watch(lm, api, monkeypatch):
    from api import access, service_probe, services
    monkeypatch.setattr(access, "ENV_FILE", api.env_file)
    monkeypatch.delenv(service_probe.COMPLETION_SETTING, raising=False)
    monkeypatch.setattr(service_probe, "_state", {})
    monkeypatch.setattr(service_probe, "VLLM_URLS", {
        **service_probe.VLLM_URLS,
        "vllm-4gpu": "http://vllm-4gpu.test", "vllm-embed": "http://vllm-embed.test"})
    monkeypatch.setattr(service_probe.voice, "PIPER_URL", "http://piper.test")
    clock = {"t": 1000.0}
    monkeypatch.setattr(service_probe, "_now", lambda: clock["t"])

    calls = []
    # (host, path) -> Response | Exception
    routes = {("vllm-4gpu.test", "/v1/models"): _models("qwen3.8-27b"),
              ("vllm-embed.test", "/v1/models"): _models("nomic-embed-text"),
              ("vllm-4gpu.test", "/v1/completions"): httpx.Response(200, json={"choices": []}),
              ("piper.test", "/v1/audio/speech"): SPEECH_OK}
    real = httpx.AsyncClient

    async def handler(request):
        calls.append(request)
        r = routes[(request.url.host, request.url.path)]
        if isinstance(r, Exception):
            raise r
        return r

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(service_probe.httpx, "AsyncClient", factory)

    containers = {n: FakeContainer(n, "running") for n in ("vllm-4gpu", "vllm-embed", "whisper", "piper")}
    monkeypatch.setattr(services, "_sdk_find", lambda name: containers.get(name))
    lm.make_active("inference-4gpu")

    class W:
        def run(self, passes=1):
            for i in range(passes):
                if i:
                    clock["t"] += service_probe.WATCH_INTERVAL_SECONDS
                asyncio.run(service_probe.check_once())

        def metric(self):
            return sorted(l for l in lm.client.get("/metrics").text.splitlines()
                          if l.startswith("loadout_service_degraded{"))

        def hits(self, host, path):
            return [c for c in calls if c.url.host == host and c.url.path == path]

    w = W()
    w.mod, w.lm, w.routes, w.calls, w.clock, w.containers = (
        service_probe, lm, routes, calls, clock, containers)
    return w


def _status(svc, name):
    svc.install(*[c for c in svc.watch.containers.values()])
    return svc.api.client.get("/api/services").json()[name]


@pytest.fixture
def listing(watch, svc, monkeypatch):
    # The list also covers whisper-stt, whose probe (#246) does run from the
    # request and is cached in api/voice.py for CHECK_TTL_SECONDS. It is not
    # under test here (test_whisper_health_probe.py has it). Left in place it
    # reached this file's MockTransport whenever that cache was cold or old, so
    # watch.calls depended on which tests had run before.
    async def whisper_ok():
        return True, ""

    monkeypatch.setattr(watch.mod.voice, "probe_whisper", whisper_ok)
    svc.watch = watch
    return lambda name: _status(svc, name)


HEALTHY = ['loadout_service_degraded{service="piper"} 0',
           'loadout_service_degraded{service="vllm-4gpu"} 0',
           'loadout_service_degraded{service="vllm-embed"} 0']


# -- vLLM --------------------------------------------------------------------

def test_healthy_services_export_zero_and_stay_running(watch, listing):
    watch.run()
    assert watch.metric() == HEALTHY
    body = listing("vllm-4gpu")
    assert body["status"] == "running" and body["status_detail"] is None


def test_served_names_are_read_from_the_compose_command():
    from api import service_probe
    assert service_probe.served_names(
        "/models/current --served-model-name huihui-x current-model --port 8000") == [
        "huihui-x", "current-model"]
    assert service_probe.served_names(["m", "--served-model-name", "a", "--x"]) == ["a"]
    assert service_probe.served_names("m --served-model-name ${NAME} --x") == []
    assert service_probe.served_names("m --port 8000") == []


def test_wrong_model_is_degraded_after_two_passes(watch, listing):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = _models("some-other-model")
    watch.run()
    assert 'loadout_service_degraded{service="vllm-4gpu"} 1' not in watch.metric()
    watch.run()
    assert 'loadout_service_degraded{service="vllm-4gpu"} 1' in watch.metric()
    body = listing("vllm-4gpu")
    assert body["status"] == "degraded"
    assert "some-other-model" in body["status_detail"] and "qwen3.8-27b" in body["status_detail"]
    assert listing("vllm-embed")["status"] == "running"


@pytest.mark.parametrize("answer,detail", [
    (httpx.ConnectError("refused"), "did not answer"),
    (httpx.ReadTimeout("slow"), "did not answer"),
    (httpx.Response(500, text="boom"), "HTTP 500"),
    (_models(), "serves no model"),
    (httpx.Response(200, text="not json"), "invalid JSON"),
])
def test_vllm_failures_are_degraded(watch, listing, answer, detail):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = answer
    watch.run(2)
    body = listing("vllm-4gpu")
    assert body["status"] == "degraded" and detail in body["status_detail"]


def test_one_success_clears_degraded(watch, listing):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.run(2)
    watch.routes[("vllm-4gpu.test", "/v1/models")] = _models("qwen3.8-27b")
    watch.run()
    assert watch.metric() == HEALTHY
    assert listing("vllm-4gpu")["status"] == "running"


def test_a_vllm_still_starting_is_not_probed(watch):
    watch.containers["vllm-4gpu"].attrs["State"]["Health"] = {"Status": "starting"}
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.run(3)
    assert watch.hits("vllm-4gpu.test", "/v1/models") == []
    assert not any("vllm-4gpu" in l for l in watch.metric())


def test_a_stopped_vllm_is_not_probed_and_loses_its_series(watch):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.run(2)
    watch.containers["vllm-4gpu"].status = "exited"
    n = len(watch.hits("vllm-4gpu.test", "/v1/models"))
    watch.run()
    assert len(watch.hits("vllm-4gpu.test", "/v1/models")) == n
    assert not any("vllm-4gpu" in l for l in watch.metric())


def test_vllm_outside_the_active_loadout_is_never_probed(watch):
    watch.mod.VLLM_URLS["vllm-pair-a"] = "http://vllm-pair-a.test"
    watch.containers["vllm-pair-a"] = FakeContainer("vllm-pair-a", "running")
    watch.run()
    assert watch.hits("vllm-pair-a.test", "/v1/models") == []


def test_no_completion_by_default(watch):
    watch.run(40)
    assert watch.hits("vllm-4gpu.test", "/v1/completions") == []
    assert [c for c in watch.calls if c.method == "POST" and c.url.host != "piper.test"] == []


def test_completion_probe_behind_a_flag(watch, listing, monkeypatch):
    monkeypatch.setenv(watch.mod.COMPLETION_SETTING, "true")
    watch.run()
    (req,) = watch.hits("vllm-4gpu.test", "/v1/completions")
    assert b'"max_tokens":1' in req.content.replace(b" ", b"")
    assert watch.hits("vllm-embed.test", "/v1/completions") == []   # pooling server
    watch.run(int(watch.mod.PROBE_TTL_SECONDS // watch.mod.WATCH_INTERVAL_SECONDS) - 1)
    assert len(watch.hits("vllm-4gpu.test", "/v1/completions")) == 1     # cached
    watch.routes[("vllm-4gpu.test", "/v1/completions")] = httpx.Response(500, text="CUDA error")
    watch.run(3)
    assert len(watch.hits("vllm-4gpu.test", "/v1/completions")) == 2
    # one failed completion is not enough, and /v1/models answering does not clear it
    assert listing("vllm-4gpu")["status"] == "running"
    assert watch.mod._state["vllm-4gpu"]["fails"] == 1
    watch.run(int(watch.mod.PROBE_RETRY_SECONDS // watch.mod.WATCH_INTERVAL_SECONDS) + 1)
    assert len(watch.hits("vllm-4gpu.test", "/v1/completions")) == 3
    body = listing("vllm-4gpu")
    assert body["status"] == "degraded" and "completion" in body["status_detail"]
    watch.routes[("vllm-4gpu.test", "/v1/completions")] = httpx.Response(200, json={})
    watch.run(int(watch.mod.PROBE_RETRY_SECONDS // watch.mod.WATCH_INTERVAL_SECONDS) + 1)
    assert listing("vllm-4gpu")["status"] == "running"


# -- Piper -------------------------------------------------------------------

def test_piper_synthesises_valid_audio(watch, listing):
    watch.run()
    (req,) = watch.hits("piper.test", "/v1/audio/speech")
    assert b'"response_format"' in req.content
    assert listing("piper-tts")["status"] == "running"


def test_piper_probe_is_cached(watch):
    watch.run(int(watch.mod.PROBE_TTL_SECONDS // watch.mod.WATCH_INTERVAL_SECONDS))
    assert len(watch.hits("piper.test", "/v1/audio/speech")) == 1
    watch.run(2)
    assert len(watch.hits("piper.test", "/v1/audio/speech")) == 2


@pytest.mark.parametrize("answer,detail", [
    (httpx.Response(200, content=b""), "no audio"),
    (httpx.Response(200, content=b"RIFF....garbage"), "not a valid WAV"),
    (httpx.Response(200, content=_wav(0)), "empty audio"),
    (httpx.Response(502, text="piper down"), "HTTP 502"),
    (httpx.ConnectError("refused"), "did not answer"),
])
def test_piper_failures_are_degraded(watch, listing, answer, detail):
    watch.routes[("piper.test", "/v1/audio/speech")] = answer
    watch.run()
    assert listing("piper-tts")["status"] == "running"        # one failure is not enough
    watch.clock["t"] += watch.mod.PROBE_RETRY_SECONDS
    watch.run()
    body = listing("piper-tts")
    assert body["status"] == "degraded" and detail in body["status_detail"]
    assert 'loadout_service_degraded{service="piper"} 1' in watch.metric()


def test_piper_is_probed_without_an_active_loadout(watch):
    watch.lm.main.state.update(active_profile=None, running_services=[])
    watch.run()
    assert len(watch.hits("piper.test", "/v1/audio/speech")) == 1
    assert watch.metric() == ['loadout_service_degraded{service="piper"} 0']


# -- switches, maintenance, the services list --------------------------------

def test_nothing_is_probed_during_a_switch_and_verdicts_are_dropped(watch):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.run(2)
    watch.lm.main.state["switching"] = True
    n = len(watch.calls)
    watch.run(3)
    assert len(watch.calls) == n and watch.mod.degraded() == {}


def test_nothing_is_probed_during_maintenance_and_verdicts_stand(watch):
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.run(2)
    watch.lm.main._maintenance.append("a secret rotation")
    n = len(watch.calls)
    watch.run(3)
    assert len(watch.calls) == n and watch.mod.degraded()["vllm-4gpu"] == 1


def test_services_list_never_probes(watch, listing):
    assert listing("vllm-4gpu")["status"] == "running"
    assert listing("piper-tts")["status"] == "running"
    assert watch.calls == []


def test_nothing_is_ever_restarted(watch):
    for c in watch.containers.values():
        c.restart = lambda *a, **k: pytest.fail("restarted")
        c.stop = lambda *a, **k: pytest.fail("stopped")
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.ConnectError("refused")
    watch.routes[("piper.test", "/v1/audio/speech")] = httpx.ConnectError("refused")
    watch.run(10)
    assert watch.mod.degraded()["vllm-4gpu"] == 1


# -- settings and answers the watch must take as they come --------------------

def test_a_served_name_left_to_compose_is_not_expected():
    from api import service_probe
    command = "--served-model-name qwen $MODEL ${OTHER} --port 8000"
    assert service_probe.served_names(command) == ["qwen"]


@pytest.mark.parametrize("value", ["1", "yes", "on"])
def test_each_way_of_saying_yes_turns_the_completion_probe_on(watch, api, value):
    api.env_file.write_text(f"{watch.mod.COMPLETION_SETTING}={value}\n")
    watch.run()
    assert len(watch.hits("vllm-4gpu.test", "/v1/completions")) == 1


def test_a_vllm_that_answers_again_is_cleared_before_the_next_completion(watch, api):
    api.env_file.write_text(f"{watch.mod.COMPLETION_SETTING}=true\n")
    models = ("vllm-4gpu.test", "/v1/models")
    good = watch.routes[models]
    watch.run()
    watch.routes[models] = httpx.Response(503)
    watch.run(2)
    assert watch.mod.degraded()["vllm-4gpu"] == 1
    watch.routes[models] = good
    watch.run()
    assert watch.mod.degraded()["vllm-4gpu"] == 0


def test_a_piper_that_is_not_running_is_not_asked(watch):
    watch.containers["piper"].status = "exited"
    watch.run()
    assert watch.hits("piper.test", "/v1/audio/speech") == []
    assert "piper" not in watch.mod.degraded()


@pytest.mark.parametrize("where, answer, service", [
    (("piper.test", "/v1/audio/speech"), httpx.Response(200, content=b"RIFF"), "piper"),
    (("vllm-4gpu.test", "/v1/models"), httpx.Response(200, json=["x"]), "vllm-4gpu"),
], ids=["audio cut short", "model list is a list"])
def test_an_answer_of_the_wrong_shape_degrades(watch, where, answer, service):
    watch.routes[where] = answer
    watch.run()
    watch.clock["t"] += watch.mod.PROBE_TTL_SECONDS    # past piper's retry time too
    watch.run()
    assert watch.mod.degraded()[service] == 1


def test_nothing_is_probed_while_a_secret_is_rotated(watch):
    watch.run()
    sent, before = len(watch.calls), watch.mod.degraded()
    watch.lm.main.state["rotating"] = True
    watch.routes[("vllm-4gpu.test", "/v1/models")] = httpx.Response(503)
    watch.run(2)
    assert len(watch.calls) == sent and watch.mod.degraded() == before


@pytest.mark.parametrize("text", ["", "services:\n  vllm-4gpu:\n", "services:\n"],
                         ids=["empty file", "empty service", "no services"])
def test_a_compose_file_with_nothing_in_it_does_not_end_the_pass(watch, monkeypatch, tmp_path, text):
    (tmp_path / "compose.inference.yml").write_text(text)
    monkeypatch.setattr(watch.mod.secrets_api, "COMPOSE_DIR", tmp_path)
    monkeypatch.setattr(watch.mod, "_expected_cache", {"key": None, "names": {}})
    watch.run()
    assert watch.mod.degraded()["vllm-4gpu"] == 0
