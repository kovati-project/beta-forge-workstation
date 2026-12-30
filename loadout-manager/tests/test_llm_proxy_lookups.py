"""
The model-list lookups of the stable LLM address (api/llm_proxy.py): one at a time
per server, each on a client of its own, kept for a while, and never waited for
longer than needed.

The model servers are small servers on loopback, reached with the real httpx
transport. They answer at once, or when the test says so.
"""

import asyncio
import contextlib
import logging
from types import SimpleNamespace

import httpx
import pytest

from test_llm_proxy_disconnect import DEADLINE, _ended, _run, _until

# Imported through the session's main_module, never at collection time (see
# test_llm_proxy_290.py).
llm_proxy = None

FIRST, SECOND = "vllm-4gpu", "vllm-embed"       # in the profile's order


@pytest.fixture(autouse=True)
def _proxy_state(main_module, monkeypatch):
    global llm_proxy
    llm_proxy = main_module.llm_proxy
    host = SimpleNamespace(
        state={"active_profile": "inference-4gpu", "switching": False, "last_switched": "t1",
               "running_services": [FIRST, SECOND]},
        load_profiles=lambda: {"inference-4gpu": {"services": [FIRST, SECOND]}})
    monkeypatch.setattr(llm_proxy, "_host", host)
    monkeypatch.setattr(llm_proxy, "TRANSPORT", None)
    monkeypatch.setattr(llm_proxy, "_models_cache", {})
    monkeypatch.setattr(llm_proxy, "_lookups", {})
    # no limit of its own may end a lookup or a wait unless a test asks for that
    for name in ("MODELS_TIMEOUT_S", "MODELS_DEADLINE_S", "MODELS_EXTRA_WAIT_S"):
        monkeypatch.setattr(llm_proxy, name, 3 * DEADLINE)
    for var in ("LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return host


@pytest.fixture
def clock(monkeypatch):
    """The time the lists are kept by; not time.monotonic itself: the event loop goes by it."""
    now = [100.0]
    monkeypatch.setattr(llm_proxy, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _switch(host, mark="t2"):
    host.state["last_switched"] = mark


def _ids(models):
    return None if models is None else [m["id"] for m in models]


class Lookup:
    """One GET /v1/models, waiting for its answer."""

    def __init__(self, writer):
        self.writer = writer

    def _send(self, status: bytes, body: bytes):
        self.writer.write(b"HTTP/1.1 %s\r\nContent-Length: %d\r\n\r\n%s" % (status, len(body), body))

    def answer(self, *names):
        data = ",".join('{"id": "%s"}' % n for n in names)
        self._send(b"200 OK", b'{"data": [%s]}' % data.encode())

    def refuse(self):
        self._send(b"503 Service Unavailable", b"loading")


class ModelServer:
    def __init__(self):
        self.names = None       # set: answered at once with these; None: by the test
        self.asked = []         # every Lookup that arrived
        self.open = set()       # connections the proxy has not closed
        self.tasks = set()

    async def serve(self, reader, writer):
        self.tasks.add(asyncio.current_task())
        self.open.add(writer)
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            await reader.readuntil(b"\r\n\r\n")
            lookup = Lookup(writer)
            self.asked.append(lookup)
            if self.names is not None:
                lookup.answer(*self.names)
            await reader.read()         # keep-alive: open until the proxy closes
        self.open.discard(writer)
        writer.close()

    async def lookup(self, number=0) -> Lookup:
        await _until(lambda: len(self.asked) > number)
        return self.asked[number]


@contextlib.asynccontextmanager
async def _servers(monkeypatch, *services):
    """A ModelServer for each service, all closed again at the end."""
    made, listening = [], []
    try:
        for service in services:
            server = ModelServer()
            listener = await asyncio.start_server(server.serve, "127.0.0.1", 0)
            listening.append(listener)
            made.append(server)
            server.url = "http://127.0.0.1:%d" % listener.sockets[0].getsockname()[1]
            monkeypatch.setitem(llm_proxy.VLLM_URLS, service, server.url)
        yield made
    finally:
        await llm_proxy.close_client()      # ends the lookups a test left unanswered
        for server, listener in zip(made, listening):
            for task in server.tasks:
                task.cancel()
            listener.close()


def _ask(server, service=FIRST):
    return asyncio.create_task(llm_proxy.served_models(service, server.url))


async def _all_over(server):
    """No lookup runs any more and no connection to the server is open."""
    await _until(lambda: not llm_proxy._lookups and not server.open)


# ── one lookup, shared ─────────────────────────────────────────────────────────

def test_callers_share_one_lookup_and_its_connection_is_closed(monkeypatch, _proxy_state):
    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            server.names = ["qwen3.8-27b"]
            answers = await asyncio.wait_for(
                asyncio.gather(*(llm_proxy.served_models(FIRST, server.url) for _ in range(5))),
                DEADLINE)
            assert [_ids(a) for a in answers] == [["qwen3.8-27b"]] * 5
            assert len(server.asked) == 1
            await _all_over(server)         # nothing is kept open for a later lookup

            _switch(_proxy_state)           # so that the server is asked again
            assert _ids(await asyncio.wait_for(_ask(server), DEADLINE)) == ["qwen3.8-27b"]
            assert len(server.asked) == 2
            await _all_over(server)

    _run(run)


def test_callers_share_one_failure_and_one_log_line(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=llm_proxy.logger.name)

    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            asking = [_ask(server) for _ in range(3)]
            (await server.lookup()).refuse()
            for task in asking:
                await _ended(task)
            assert [task.result() for task in asking] == [None] * 3
            assert len(server.asked) == 1
            await _all_over(server)

    _run(run)
    assert caplog.text.count("vllm-4gpu /v1/models not answering: HTTPStatusError") == 1


def test_a_caller_that_gives_up_leaves_the_lookup_to_the_others(monkeypatch):
    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            first, second = _ask(server), _ask(server)
            lookup = await server.lookup()
            first.cancel()          # the one that started the lookup
            await _ended(first)
            assert first.cancelled()
            lookup.answer("qwen3.8-27b")
            await _ended(second)
            assert _ids(second.result()) == ["qwen3.8-27b"]
            assert len(server.asked) == 1
            await _all_over(server)

    _run(run)


@pytest.mark.parametrize("outcome", ["answer", "refuse"])
def test_a_lookup_that_every_caller_left_still_ends_in_order(monkeypatch, outcome):
    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            asking = [_ask(server) for _ in range(3)]
            lookup = await server.lookup()
            for task in asking:
                task.cancel()
            for task in asking:
                await _ended(task)
            lookup.answer("qwen3.8-27b") if outcome == "answer" else lookup.refuse()
            await _all_over(server)
            kept = await asyncio.wait_for(_ask(server), DEADLINE)
            assert _ids(kept) == (["qwen3.8-27b"] if outcome == "answer" else None)
            assert len(server.asked) == 1

    _run(run)


def test_a_lookup_of_another_event_loop_is_not_waited_for(monkeypatch):
    """The listener can be started again on a new loop."""
    async def never(request):
        await asyncio.Event().wait()

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(never))
    url = "http://vllm-4gpu:8000"
    before = asyncio.new_event_loop()
    try:
        left = before.create_task(llm_proxy.served_models(FIRST, url))
        before.run_until_complete(asyncio.wait({left}, timeout=0.01))
        assert llm_proxy._lookups

        monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": [{"id": "qwen3.8-27b"}]})))

        async def again():
            assert _ids(await asyncio.wait_for(llm_proxy.served_models(FIRST, url), DEADLINE)) \
                == ["qwen3.8-27b"]
            await llm_proxy.close_client()      # leaves the other loop's lookup alone

        _run(again)
    finally:
        pending = asyncio.all_tasks(before)
        for task in pending:
            task.cancel()
        before.run_until_complete(asyncio.wait(pending))
        before.close()


def test_a_lookup_that_ends_late_leaves_the_newer_one_in_place(monkeypatch):
    asked = []

    async def never(request):
        asked.append(request)
        await asyncio.Event().wait()

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(never))
    loops = asyncio.new_event_loop(), asyncio.new_event_loop()

    async def turns():
        for _ in range(20):
            await asyncio.sleep(0)

    def ask(loop):
        loop.create_task(llm_proxy.served_models(FIRST, "http://vllm-4gpu:8000"))
        loop.run_until_complete(turns())

    def end(loop):
        if loop.is_closed():
            return
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.wait(pending))
        loop.close()

    older, newer = loops
    try:
        ask(older)
        ask(newer)              # one of its own, in the older one's place
        end(older)              # the older one ends only now
        ask(newer)
        assert len(asked) == 2  # joined the newer one
    finally:
        for loop in loops:
            end(loop)


@pytest.mark.parametrize("closing", ["raises", "does not end"])
def test_closing_a_client_neither_spoils_nor_holds_up_the_answer(monkeypatch, caplog, closing):
    caplog.set_level(logging.INFO, logger=llm_proxy.logger.name)
    monkeypatch.setattr(llm_proxy, "MODELS_CLOSE_WAIT_S", 0.05)

    async def run():
        may_close, closed = asyncio.Event(), []

        class BadClose(httpx.MockTransport):
            async def aclose(self):
                if closing == "raises":
                    raise OSError("close failed")
                await may_close.wait()
                closed.append(True)

        monkeypatch.setattr(llm_proxy, "TRANSPORT", BadClose(
            lambda request: httpx.Response(200, json={"data": [{"id": "qwen3.8-27b"}]})))
        try:
            answer = await asyncio.wait_for(
                llm_proxy.served_models(FIRST, "http://vllm-4gpu:8000"), DEADLINE)
            assert _ids(answer) == ["qwen3.8-27b"] and not closed
        finally:
            may_close.set()
        if closing == "does not end":
            await _until(lambda: closed)        # it went on: nothing cancelled it
        await _until(lambda: not llm_proxy._closing)

    _run(run)
    assert ("closing after the lookup failed: OSError" in caplog.text) == (closing == "raises")


# ── how long an answer is kept ───────────────────────────────────────────────

def test_a_failure_is_kept_briefly_and_then_the_server_is_asked_again(monkeypatch, clock):
    assert llm_proxy.MODELS_FAILED_TTL_S <= 2

    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            asking = _ask(server)
            (await server.lookup()).refuse()
            await _ended(asking)
            clock[0] += llm_proxy.MODELS_FAILED_TTL_S - 0.1
            assert await asyncio.wait_for(_ask(server), DEADLINE) is None
            assert len(server.asked) == 1

            clock[0] += 0.2
            server.names = ["qwen3.8-27b"]          # it has finished loading
            assert _ids(await asyncio.wait_for(_ask(server), DEADLINE)) == ["qwen3.8-27b"]
            assert len(server.asked) == 2

    _run(run)


def test_a_list_that_ran_out_is_not_used_while_the_server_hangs(monkeypatch, clock, caplog):
    caplog.set_level(logging.INFO, logger=llm_proxy.logger.name)

    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            server.names = ["qwen3.8-27b"]
            assert _ids(await asyncio.wait_for(_ask(server), DEADLINE)) == ["qwen3.8-27b"]
            server.names = None                     # now it says nothing
            clock[0] += llm_proxy.MODELS_TTL_S + 1
            monkeypatch.setattr(llm_proxy, "MODELS_TIMEOUT_S", 0.2)
            assert await asyncio.wait_for(_ask(server), DEADLINE) is None
            assert await asyncio.wait_for(_ask(server), DEADLINE) is None     # kept, not asked
            assert len(server.asked) == 2
            await _all_over(server)

    _run(run)
    assert "not answering: ReadTimeout" in caplog.text


@pytest.mark.parametrize("outcome", ["answer", "refuse"])
def test_a_switch_voids_what_was_kept(monkeypatch, _proxy_state, outcome):
    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            asking = _ask(server)
            lookup = await server.lookup()
            lookup.answer("old") if outcome == "answer" else lookup.refuse()
            await _ended(asking)
            _switch(_proxy_state)
            server.names = ["new"]
            assert _ids(await asyncio.wait_for(_ask(server), DEADLINE)) == ["new"]

    _run(run)


@pytest.mark.parametrize("first_to_end", ["the old lookup", "the new lookup"])
def test_a_lookup_from_before_a_switch_answers_nobody_after_it(monkeypatch, _proxy_state,
                                                               first_to_end):
    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            before = _ask(server)
            old = await server.lookup(0)
            _switch(_proxy_state)
            after = _ask(server)
            new = await server.lookup(1)        # its own, not the one already running
            if first_to_end == "the old lookup":
                old.answer("old")
                await _ended(before)
                assert not llm_proxy._models_cache and not after.done()
                new.answer("new")
            else:
                new.answer("new")
                await _ended(after)
                old.answer("old")
            await _ended(before)
            await _ended(after)
            assert before.result() is None and _ids(after.result()) == ["new"]
            assert _ids(await asyncio.wait_for(_ask(server), DEADLINE)) == ["new"]
            assert len(server.asked) == 2

    _run(run)


def test_the_whole_lookup_has_a_time_limit(monkeypatch, caplog):
    """httpx's timeout is for each step: an answer that trickles in never reaches it."""
    caplog.set_level(logging.INFO, logger=llm_proxy.logger.name)
    monkeypatch.setattr(llm_proxy, "MODELS_DEADLINE_S", 0.3)

    async def run():
        async with _servers(monkeypatch, FIRST) as (server,):
            asking = _ask(server)
            lookup = await server.lookup()
            lookup.writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")

            async def trickle():
                while True:
                    lookup.writer.write(b" ")
                    await asyncio.sleep(0.02)

            trickling = asyncio.create_task(trickle())
            try:
                await _ended(asking)
                assert asking.result() is None
                await _all_over(server)
            finally:
                trickling.cancel()

    _run(run)
    assert "not answering: TimeoutError" in caplog.text


# ── who waits for which server ───────────────────────────────────────────────

def _resolve(model):
    return asyncio.create_task(llm_proxy.resolve(model))


def test_a_real_name_does_not_wait_for_a_later_server(monkeypatch):
    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second):
            first.names = ["qwen3.8-27b"]                       # second: says nothing
            asking = _resolve("qwen3.8-27b")
            await _ended(asking)
            assert asking.result() == (FIRST, first.url, "qwen3.8-27b")
            await second.lookup()
            assert llm_proxy._lookups                           # goes on for the others

    _run(run)


def test_a_real_name_waits_only_a_moment_for_an_earlier_server(monkeypatch):
    monkeypatch.setattr(llm_proxy, "MODELS_EXTRA_WAIT_S", 0.05)

    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second):
            second.names = ["nomic-embed-text"]                 # first: says nothing
            asking = _resolve("nomic-embed-text")
            await _ended(asking)
            assert asking.result() == (SECOND, second.url, "nomic-embed-text")
            await first.lookup()
            assert llm_proxy._lookups

    _run(run)


def test_of_two_servers_with_a_name_the_earlier_one_is_taken(monkeypatch):
    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second):
            second.names = ["both"]
            asking = _resolve("both")
            slower = await first.lookup()
            await _until(lambda: SECOND in llm_proxy._models_cache)     # answered first
            slower.answer("both")
            await _ended(asking)
            assert asking.result() == (FIRST, first.url, "both")

    _run(run)


@pytest.mark.parametrize("last, expected", [("has it", 200), ("does not", 404), ("refuses", 503)])
def test_a_name_not_found_yet_waits_for_every_server(monkeypatch, last, expected):
    monkeypatch.setattr(llm_proxy, "MODELS_EXTRA_WAIT_S", 0.05)

    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second):
            first.names = ["qwen3.8-27b"]
            asking = _resolve("nomic-embed-text")
            lookup = await second.lookup()
            await asyncio.wait({asking}, timeout=0.15)          # longer than the extra wait
            assert not asking.done()
            if last == "refuses":
                lookup.refuse()
            else:
                lookup.answer("nomic-embed-text" if last == "has it" else "other")
            await _ended(asking)
            if expected == 200:
                assert asking.result() == (SECOND, second.url, "nomic-embed-text")
            else:
                assert asking.exception().response.status_code == expected

    _run(run)


def test_the_model_list_does_not_wait_long_for_another_server(monkeypatch):
    monkeypatch.setattr(llm_proxy, "MODELS_EXTRA_WAIT_S", 0.05)

    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second), _app() as client:
            first.names = ["qwen3.8-27b"]                       # second: says nothing

            async def listed():
                r = await asyncio.wait_for(client.get("/v1/models"), DEADLINE)
                assert r.status_code == 200, r.text
                return [m["id"] for m in r.json()["data"]]

            assert await listed() == ["kovati-chat", "qwen3.8-27b"]
            assert await listed() == ["kovati-chat", "qwen3.8-27b"]
            assert len(second.asked) == 1                       # the same lookup, still running
            (await second.lookup()).answer("nomic-embed-text")
            await _until(lambda: not llm_proxy._lookups)
            assert await listed() == ["kovati-chat", "qwen3.8-27b", "nomic-embed-text"]

    _run(run)


@contextlib.asynccontextmanager
async def _app():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=llm_proxy.app),
                                 base_url="http://loadout-manager:8801", timeout=DEADLINE) as client:
        yield client


@pytest.mark.parametrize("last, expected", [("has it", 200), ("does not", 404), ("refuses", 404)])
def test_one_model_by_id_waits_for_a_slower_server(monkeypatch, last, expected):
    """Unlike the list: "no such model" is only said once every lookup has ended."""
    monkeypatch.setattr(llm_proxy, "MODELS_EXTRA_WAIT_S", 0.05)

    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second), _app() as client:
            first.names = ["qwen3.8-27b"]
            asking = asyncio.create_task(client.get("/v1/models/nomic-embed-text"))
            lookup = await second.lookup()
            await asyncio.wait({asking}, timeout=0.15)          # longer than the extra wait
            assert not asking.done()
            if last == "refuses":
                lookup.refuse()
            else:
                lookup.answer("nomic-embed-text" if last == "has it" else "other")
            await _ended(asking)
            r = asking.result()
            assert r.status_code == expected, r.text
            if expected == 200:
                assert r.json()["id"] == "nomic-embed-text"
            else:
                assert r.json()["error"]["code"] == "model_not_found"

    _run(run)


@pytest.mark.parametrize("asked, status", [("nomic-embed-text", 200), ("kovati-chat", 503),
                                           ("no-such", 503)])
def test_one_model_by_id_while_the_chat_server_is_not_ready(monkeypatch, asked, status):
    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second), _app() as client:
            second.names = ["nomic-embed-text"]
            asking = asyncio.create_task(client.get(f"/v1/models/{asked}"))
            (await first.lookup()).refuse()
            await _ended(asking)
            r = asking.result()
            assert r.status_code == status, r.text
            if status == 503:
                assert r.json()["error"]["code"] == "model_not_ready"

    _run(run)


def test_a_caller_that_gives_up_while_waiting_for_several_servers(monkeypatch):
    async def run():
        async with _servers(monkeypatch, FIRST, SECOND) as (first, second):
            asking = _resolve("nomic-embed-text")
            one, two = await first.lookup(), await second.lookup()
            asking.cancel()
            await _ended(asking)
            assert asking.cancelled()
            # nothing of the caller's is left, only the two lookups
            await _until(lambda: len(llm_proxy._lookups) == 2 and not [
                t for t in asyncio.all_tasks() - first.tasks - second.tasks
                if t is not asyncio.current_task() and t not in llm_proxy._lookups.values()])
            one.answer("qwen3.8-27b")
            two.answer("nomic-embed-text")
            await _all_over(first)
            await _all_over(second)

    _run(run)
