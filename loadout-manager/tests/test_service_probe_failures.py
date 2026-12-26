"""
The functional probe watch (api/service_probe.py, #467) when a pass cannot go as
usual (#682): a container that is not there, a completion that never answers,
unreadable loadouts, and the background task itself.

Same stand-ins as test_service_probe_467.py. Not proven here: how a real vLLM
behaves when it hangs.
"""

import asyncio

import httpx

from test_service_gates_and_storage_delete import svc  # noqa: F401
from test_service_probe_467 import watch  # noqa: F401  (watch is a fixture)


def test_a_container_that_does_not_exist_is_not_probed(watch):
    del watch.containers["vllm-4gpu"]

    watch.run(passes=2)

    assert watch.hits("vllm-4gpu.test", "/v1/models") == []
    assert "vllm-4gpu" not in watch.mod.degraded()


def test_a_completion_that_never_answers_degrades_the_service(watch, monkeypatch):
    monkeypatch.setenv(watch.mod.COMPLETION_SETTING, "true")
    watch.routes[("vllm-4gpu.test", "/v1/completions")] = httpx.ReadTimeout("hung")

    watch.run()
    watch.clock["t"] += watch.mod.PROBE_RETRY_SECONDS
    watch.run()

    assert watch.mod.degraded()["vllm-4gpu"] == 1
    assert "completion probe failed (ReadTimeout)" in watch.mod.verdict("vllm-4gpu")


def test_piper_is_still_probed_when_the_loadouts_cannot_be_read(watch, monkeypatch, caplog):
    def broken():
        raise ValueError("bad yaml")
    monkeypatch.setattr(watch.lm.main, "load_profiles", broken)

    watch.run()

    assert len(watch.hits("piper.test", "/v1/audio/speech")) == 1
    assert "cannot read profiles" in caplog.text


def test_the_watch_outlives_a_failed_pass_and_stops_when_told(watch, monkeypatch, caplog):
    mod = watch.mod
    monkeypatch.setattr(mod, "WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(mod, "_task", None)

    async def scenario():
        passes, second = [], asyncio.Event()

        async def check():
            passes.append(True)
            if len(passes) == 1:
                raise RuntimeError("one bad pass")
            second.set()

        monkeypatch.setattr(mod, "check_once", check)
        mod.start()
        await asyncio.wait_for(second.wait(), 10)
        await mod.stop()
        return mod._task.cancelled()

    assert asyncio.run(scenario()) is True
    assert "service probe failed" in caplog.text
