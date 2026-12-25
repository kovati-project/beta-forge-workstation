"""
Progress lines while rollback, Operations restart and a service start wait for a
database (follow-up to #519, which did it for the stack update).

A client that sends ``Accept: text/event-stream`` gets the wait as it happens and
the outcome as a last ``result`` event (api/progress.py). Everyone else, and every
action that does not wait, gets the JSON answer as before.

docker and docker compose are FakeExec, and the pauses are faked.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_db_gate import (DOCKER, HEALTHY, STARTING, STOPPED, _fake_sleep, _says, _ups,
                          never_created, stack)  # noqa: F401  (fixtures)
from test_operations_api import dk  # noqa: F401  (fixture)
from test_stack_rollback import OLD, _key, _labels, _record, _runs

STREAM = {"Accept": "text/event-stream, application/json"}
REF = "langfuse/langfuse:2"
WAITING = "Waiting for postgres to be healthy (up to 40 s)…"


@pytest.fixture(autouse=True)
def _waits(monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "40")
    _fake_sleep(monkeypatch)


def _events(text):
    """[(event name, data)] of a text/event-stream body."""
    events = []
    for block in filter(None, text.split("\n\n")):
        fields = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append((fields.get("event", "message"), fields["data"]))
    return events


def _streamed(response):
    """(progress lines, result) of an answer that must be a stream."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    *lines, (name, data) = _events(response.text)
    assert name == "result" and all(n == "message" for n, _ in lines)
    return [text for _, text in lines], json.loads(data)


def _json(response, status):
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/json"
    return response.json()


# Each action as (fixture, how to set it up for langfuse, how to call it).

def _rollback_case(request):
    api = request.getfixturevalue("stack")
    from api import stack as stack_mod
    api.record_path = Path(stack_mod.PREVIOUS_IMAGES_PATH)
    _record(api, "langfuse", image_id=OLD, ref=REF, key=_key("langfuse"))
    _labels(api, project=stack_mod._compose_project("compose.storage.yml"), service="langfuse")
    api.exec.on(lambda a: "ps" in a and a[-1] == "langfuse", lines=["c0ffee"])
    _runs(api, image_id=OLD, ref=REF)
    return api, lambda headers=None: api.client.post("/api/stack/rollback/langfuse", headers=headers)


def _restart_case(request):
    api = request.getfixturevalue("dk")
    api.host.add("langfuse", "running")
    return api, lambda headers=None: api.client.post(
        "/api/operations/restart-service", json={"service": "langfuse"}, headers=headers)


def _start_case(request):
    api = request.getfixturevalue("never_created")
    return api, lambda headers=None: api.client.post("/api/services/langfuse/start", headers=headers)


# action -> (setup, the line once the wait is over, what compose is then asked for)
ACTIONS = {
    "rollback": (_rollback_case, "What langfuse depends on is healthy; rolling it back…"),
    "restart": (_restart_case, "What langfuse depends on is healthy; recreating it…"),
    "start": (_start_case, "What langfuse depends on is healthy; starting it…"),
}


@pytest.fixture(params=list(ACTIONS))
def action(request):
    setup, after = ACTIONS[request.param]
    api, call = setup(request)
    return SimpleNamespace(api=api, call=call, after=after, name=request.param)


def test_the_wait_is_streamed_and_ends_with_the_usual_answer(action):
    _says(action.api.exec, "postgres", STARTING, STARTING, HEALTHY)
    lines, result = _streamed(action.call(STREAM))
    assert lines == [WAITING, action.after]
    assert result["status"] == 200 and result["body"]["service"] == "langfuse"
    assert _ups(action.api.exec) == ["langfuse"]


def test_a_long_wait_says_that_it_is_still_waiting(action):
    _says(action.api.exec, "postgres", STARTING)
    lines, result = _streamed(action.call(STREAM))
    assert lines == [
        WAITING,
        "Still waiting for postgres to be healthy (16 s of up to 40 s)…",
        "Still waiting for postgres to be healthy (32 s of up to 40 s)…",
    ]
    assert result["status"] == 409, result
    assert "docker logs postgres" in result["detail"]["message"]
    assert _ups(action.api.exec) == []


def test_a_client_that_did_not_ask_gets_the_same_json_after_the_wait(action):
    _says(action.api.exec, "postgres", STARTING, HEALTHY)
    body = _json(action.call(), 200)
    assert body["service"] == "langfuse" and _ups(action.api.exec) == ["langfuse"]


def test_a_refusal_after_a_wait_keeps_its_status_for_a_json_client(action):
    _says(action.api.exec, "postgres", STARTING)
    assert "docker logs postgres" in _json(action.call(), 409)["detail"]["message"]


def test_no_wait_no_stream(action):
    _says(action.api.exec, "postgres", HEALTHY)
    assert _json(action.call(STREAM), 200)["service"] == "langfuse"


def test_a_refusal_without_a_wait_keeps_its_status(action):
    _says(action.api.exec, "postgres", STOPPED)
    assert "docker logs postgres" in _json(action.call(STREAM), 409)["detail"]["message"]


def test_a_failure_after_the_wait_is_in_the_result(action):
    _says(action.api.exec, "postgres", STARTING, HEALTHY)
    action.api.exec.on(lambda a: "up" in a, rc=1, lines=["boom at /srv/private"])
    _lines, result = _streamed(action.call(STREAM))
    # the start path has always answered 500 for a failed `up`, the others 502
    assert result["status"] == (500 if action.name == "start" else 502), result
    assert result["detail"]["message"] and "boom" not in json.dumps(result)


def test_an_unexpected_error_after_the_wait_is_a_500_without_its_text(action, caplog):
    _says(action.api.exec, "postgres", STARTING, HEALTHY)

    def explode(argv):
        raise RuntimeError("secret path /srv/private")
    action.api.exec.on(lambda a: "up" in a, effect=explode)
    _lines, result = _streamed(action.call(STREAM))
    assert result == {"status": 500,
                      "detail": {"message": "Internal server error; see the loadout-manager log"}}
    # the type only: the text can quote compose or docker/.env
    assert "A streamed action failed: RuntimeError" in caplog.text
    assert "/srv/private" not in caplog.text


def test_start_of_a_stopped_container_streams_its_wait(never_created, monkeypatch):
    from api import services
    started = []
    container = SimpleNamespace(status="exited", start=lambda: started.append(True),
                                reload=lambda: None)
    monkeypatch.setattr(services, "_sdk_find", lambda name: container)
    monkeypatch.setattr(services, "BATCH_SERVICES", {"langfuse"})   # no 2 s liveness pause
    _says(never_created.exec, "postgres", STARTING, HEALTHY)
    lines, result = _streamed(
        never_created.client.post("/api/services/langfuse/start", headers=STREAM))
    assert lines[0] == WAITING and started == [True]
    assert result == {"status": 200, "body": {"status": "starting", "service": "langfuse"}}


def test_an_unknown_service_is_a_plain_404(stack):
    r = stack.client.post("/api/services/nope/start", headers=STREAM)
    assert "nope" in _json(r, 404)["detail"]["message"]


@pytest.mark.parametrize("leave", [False, True], ids=["finishes", "client leaves"])
def test_the_line_comes_before_the_wait_is_over_and_the_rollback_outlives_the_client(
        stack, monkeypatch, request, leave):
    """A client that goes away stops its stream only: the rollback goes on to the
    end and then releases the stack lock."""
    from api import db_gate, progress, stack as stack_mod
    _rollback_case(request)
    _says(stack.exec, "postgres", STARTING, HEALTHY)

    async def drive():
        release = asyncio.Event()

        async def sleep(_seconds):
            await release.wait()
        monkeypatch.setattr(db_gate, "_sleep", sleep)
        response = await stack_mod.rollback_service(
            "langfuse", request=SimpleNamespace(headers={"accept": "text/event-stream"}))
        body = response.body_iterator
        first = await body.__anext__()
        assert first == f"data: {WAITING}\n\n"
        assert _ups(stack.exec) == [] and stack_mod._stack_lock.locked()
        if leave:
            await body.aclose()
            release.set()
        else:
            release.set()
            rest = [chunk async for chunk in body]
            assert rest[-1].startswith("event: result\n")
        while progress._running:
            await asyncio.sleep(0.01)
        assert _ups(stack.exec) == ["langfuse"]
        assert not stack_mod._stack_lock.locked()

    asyncio.run(asyncio.wait_for(drive(), 10))


def test_a_second_rollback_during_the_wait_is_a_plain_409(stack, monkeypatch, request):
    from api import db_gate, stack as stack_mod
    _rollback_case(request)
    _says(stack.exec, "postgres", STARTING, HEALTHY)
    asking = SimpleNamespace(headers={"accept": "text/event-stream"})

    async def drive():
        release = asyncio.Event()

        async def sleep(_seconds):
            await release.wait()
        monkeypatch.setattr(db_gate, "_sleep", sleep)
        first = await stack_mod.rollback_service("langfuse", request=asking)
        with pytest.raises(stack_mod.HTTPException) as refused:
            await stack_mod.rollback_service("langfuse", request=asking)
        assert refused.value.status_code == 409 and "already running" in refused.value.detail["message"]
        assert refused.value.detail["code"] == "busy"
        release.set()
        assert [chunk async for chunk in first.body_iterator]

    asyncio.run(asyncio.wait_for(drive(), 10))


@pytest.mark.parametrize("name", ["start", "restart"])
def test_the_claim_on_the_service_lasts_as_long_as_the_streamed_action(name, request, monkeypatch):
    """api/service_locks.py: the service stays busy during the wait, also after the
    client has gone, so no second action overlaps the first."""
    from api import db_gate, operations, progress, service_locks, services
    api, _call = ACTIONS[name][0](request)
    _says(api.exec, "postgres", STARTING, HEALTHY)
    asking = SimpleNamespace(headers={"accept": "text/event-stream"})

    def act(req):
        if name == "start":
            return services.start_service("langfuse", request=req)
        return operations.restart_service(
            body=operations.RestartRequest(service="langfuse"), service=None, request=req)

    async def drive():
        release = asyncio.Event()

        async def sleep(_seconds):
            await release.wait()
        monkeypatch.setattr(db_gate, "_sleep", sleep)
        body = (await act(asking)).body_iterator
        assert await body.__anext__() == f"data: {WAITING}\n\n"
        await body.aclose()
        assert service_locks.current("langfuse") == f"a {name}"
        with pytest.raises(services.HTTPException) as refused:
            await act(asking)
        assert refused.value.status_code == 409 and "is busy" in refused.value.detail["message"]
        assert refused.value.detail["code"] == "busy"
        release.set()
        while progress._running:
            await asyncio.sleep(0.01)
        assert _ups(api.exec) == ["langfuse"]
        assert service_locks.current("langfuse") is None

    asyncio.run(asyncio.wait_for(drive(), 10))
