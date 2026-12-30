"""
main.py starting and stopping the LLM listener, and the start-up hooks that must
never keep loadout-manager from starting (#682). The listener's own serving is in
test_llm_proxy_290.py.

The hooks are called directly: the app's lifespan is not run. The listener binds
a port the OS picks. Not proven here: shutdown under a real SIGTERM.
"""

import asyncio
import socket
from types import SimpleNamespace

import httpx
import pytest


@pytest.fixture
def listener(main_module, monkeypatch):
    main = main_module
    monkeypatch.setattr(main, "_llm_proxy_server", None)
    monkeypatch.setattr(main, "_llm_proxy_task", None)
    return main


def test_a_port_in_use_is_logged_and_start_up_goes_on(listener, monkeypatch, caplog):
    main = listener
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        monkeypatch.setattr(main.llm_proxy, "proxy_port", lambda: taken.getsockname()[1])

        asyncio.run(main._start_llm_proxy())

    assert main._llm_proxy_task is None
    assert "LLM endpoint not started" in caplog.text


def test_port_0_opens_no_listener(listener, monkeypatch):
    main = listener
    made = []
    monkeypatch.setattr(main.llm_proxy, "proxy_port", lambda: 0)
    monkeypatch.setattr(main.llm_proxy, "make_server", made.append)

    asyncio.run(main._start_llm_proxy())

    assert made == [] and main._llm_proxy_task is None


def test_shutdown_ends_the_listener_and_the_lookups_still_running(listener, monkeypatch):
    main = listener
    real = main.llm_proxy.make_server
    monkeypatch.setattr(main.llm_proxy, "proxy_port", lambda: 1)    # not 0: "on"
    monkeypatch.setattr(main.llm_proxy, "make_server", lambda port: real(0))

    monkeypatch.setattr(main.llm_proxy, "_host", SimpleNamespace(state={}))
    monkeypatch.setattr(main.llm_proxy, "_models_cache", {})
    asked, closed = [], []

    class Unanswered(httpx.MockTransport):
        def __init__(self):
            async def never(request):
                asked.append(request)
                await asyncio.Event().wait()
            super().__init__(never)

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(main.llm_proxy, "TRANSPORT", Unanswered())

    async def scenario():
        await main._start_llm_proxy()
        lookup = asyncio.create_task(main.llm_proxy.served_models("vllm-4gpu", "http://vllm-4gpu:8000"))
        for _ in range(1000):
            if main._llm_proxy_server.started and asked:
                break
            await asyncio.sleep(0.01)
        assert main._llm_proxy_server.started and asked and not closed
        await main._stop_llm_proxy()
        task = main._llm_proxy_task
        # over at once, not at the lookup's own time limit
        answer = await asyncio.wait_for(lookup, 1)
        # cancelled would mean it ignored the request to exit and was timed out
        return task.done() and not task.cancelled(), answer, closed

    assert asyncio.run(scenario()) == (True, None, [True])


def test_a_failed_wireguard_key_copy_does_not_stop_start_up(main_module, monkeypatch, caplog):
    from api import setup as setup_api

    def denied():
        raise PermissionError(13, "denied")
    monkeypatch.setattr(setup_api, "migrate_wireguard_key", denied)

    asyncio.run(main_module._save_wireguard_key())

    assert "WireGuard key migration skipped" in caplog.text
