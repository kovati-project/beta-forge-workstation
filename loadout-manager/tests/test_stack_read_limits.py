"""
The read-only Docker calls of a stack update or rollback, and the `docker inspect`s
of db_gate, with a hung or a slow Docker (from #1019).

They get secrets.QUERY_TIMEOUT, not the COMMAND_TIMEOUT of a recreate: a hung
Docker holds an update or rollback for one short limit per read, not minutes. A
Docker that is slow but answers within that limit (17-50 s live, against 60 s)
still gets the whole update or rollback done. A read that times out never leaves
it reported as done: before anything changed it says nothing was changed; after
the recreate it says what was, and where the image tag is.

Docker is faked (FakeExec). A command that never answers stands for the hung
daemon, one that answers after 0.6x the limit for the slow one. The limits are
shrunk so that a wait of the wrong length shows as seconds, not minutes.
"""

import asyncio
import time

import pytest

from test_stack_rollback import (  # noqa: F401  (stack is a fixture)
    AK_REF, OLD, _ak_records, _ak_rollback_ready, _healthy_rollback, _key, _newer_command,
    _post_update, _record, _rollback, _stored, _tag_was_newer, _labels, stack,
)

QUERY = 0.5     # QUERY_TIMEOUT in these tests
COMMAND = 5.0   # COMMAND_TIMEOUT in these tests: what these reads used to get
SLOW = 0.6 * QUERY


@pytest.fixture
def limits(stack, monkeypatch):
    monkeypatch.setattr(stack.secrets, "QUERY_TIMEOUT", QUERY)
    monkeypatch.setattr(stack.secrets, "COMMAND_TIMEOUT", COMMAND)
    return stack


def _delay(api, monkeypatch, which, seconds=None, times=None):
    """Commands ``which`` (argv) picks answer after ``seconds``; None: never. Only
    the first ``times`` of them, when given."""
    fake = asyncio.create_subprocess_exec
    left = [times]

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if which([str(a) for a in argv]) and left[0] != 0:
            if left[0] is not None:
                left[0] -= 1
            answer = proc.communicate

            async def late(input=None):
                if seconds is None:
                    await asyncio.Event().wait()
                await asyncio.sleep(seconds)
                return await answer(input)

            proc.communicate = late
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)


def _ps_of(*services):
    return lambda a: a[:2] == ["docker", "compose"] and "ps" in a and a[-1] in services


def _state_of(api, container, after_up=False):
    """db_gate.wait_healthy's inspect of ``container``; with ``after_up``, only once a
    `docker compose up` has run."""
    from api import db_gate

    def which(a):
        return (a[:2] == ["docker", "inspect"] and a[-2] == db_gate.STATE_FORMAT
                and a[-1] == container
                and (not after_up or any("up" in c for c in api.exec.calls)))
    return which


def _timed(call):
    start = time.monotonic()
    r = call()
    return r, time.monotonic() - start


def _ups(api, service):
    return [c for c in api.exec.calls if "up" in c and c[-1] == service]


# ── update: is the service running ───────────────────────────────────────────

def test_update_with_a_hung_ps_says_the_service_was_not_applied(limits, monkeypatch):
    limits.exec.on(_ps_of("grafana"), lines=["c0ffee"])
    _delay(limits, monkeypatch, _ps_of("grafana"))
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    assert _ups(limits, "grafana") == []
    (line,) = [l for l in lines if l.startswith("ERROR: grafana")]
    assert line.startswith(f"ERROR: grafana: not applied, Docker did not answer `docker compose "
                           f"ps` within {QUERY}s")
    assert "run the update again" in line
    # and nothing after it is asked (test_update_stops_asking_docker_after_the_first_timeout)
    assert lines[-1].startswith("Update finished with 2 error(s)")
    assert "grafana: not applied, Docker did not answer" in lines[-1]


def test_update_with_a_slow_ps_applies_the_service(limits, monkeypatch):
    limits.exec.on(_ps_of("grafana"), lines=["c0ffee"])
    _delay(limits, monkeypatch, _ps_of("grafana"), SLOW)
    lines = _post_update(limits)
    assert len(_ups(limits, "grafana")) == 1
    assert "✓ grafana is up to date" in lines
    assert lines[-1] == "Update complete"


def test_update_with_a_hung_database_inspect_holds_the_service_back(limits, monkeypatch):
    # nothing is changed for it: held back before its `up`
    limits.exec.on(_ps_of("langfuse"), lines=["c0ffee"])
    _delay(limits, monkeypatch, _state_of(limits, "postgres"))
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    assert _ups(limits, "langfuse") == []
    (line,) = [l for l in lines if l.startswith("ERROR: langfuse: not applied")]
    # the true reason, not "not running and healthy" (db_gate.why_held)
    assert (f"because Docker did not answer `docker inspect` about postgres, which it depends "
            f"on, within {QUERY}s, so whether it is running and healthy is not known") in line
    assert "not running and healthy" not in line
    assert "run the update again once Docker answers" in line
    assert lines[-1].startswith("Update finished with 2 error(s)")
    assert "langfuse: held back, Docker did not answer about postgres" in lines[-1]


def test_update_with_a_slow_database_inspect_applies_the_service(limits, monkeypatch):
    limits.exec.on(_ps_of("langfuse"), lines=["c0ffee"])
    _delay(limits, monkeypatch, _state_of(limits, "postgres"), SLOW)
    lines = _post_update(limits)
    assert len(_ups(limits, "langfuse")) == 1
    assert lines[-1] == "Update complete"


# ── rollback: does the companion follow ──────────────────────────────────────

@pytest.mark.parametrize("hung", [True, False], ids=["hung", "failed"])
def test_rollback_that_cannot_tell_whether_the_worker_runs_changes_nothing(
        limits, monkeypatch, hung):
    _ak_records(limits)
    _ak_rollback_ready(limits)
    if hung:
        _delay(limits, monkeypatch, _ps_of("authentik-worker"))
    else:
        limits.exec.rules.insert(0, lambda a: (1, ["boom"]) if _ps_of("authentik-worker")(a)
                                 else None)
    r, took = _timed(lambda: _rollback(limits, "authentik"))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == (503 if hung else 502), r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("authentik was not rolled back: ")
    why = (f"Docker did not answer `docker compose ps` within {QUERY}s" if hung
           else "docker compose ps failed (exit 1)")
    assert why in message and "about authentik-worker" in message
    assert "Nothing was changed" in message
    # not taken for a stopped worker: the server is not rolled back alone
    assert not limits.exec.find("tag") and not [c for c in limits.exec.calls if "up" in c]
    assert len(_stored(limits)) == 2


def test_rollback_with_a_slow_worker_ps_rolls_both_back(limits, monkeypatch):
    _ak_records(limits)
    _ak_rollback_ready(limits)
    _delay(limits, monkeypatch, _ps_of("authentik-worker"), SLOW)
    r = _rollback(limits, "authentik")
    assert r.status_code == 200, r.text
    assert r.json()["also_rolled_back"] == ["authentik-worker"]
    assert ["docker", "tag", OLD, AK_REF] in limits.exec.calls


# ── rollback: is it running after the recreate ───────────────────────────────

def test_rollback_with_a_hung_ps_after_the_recreate_is_not_verified(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _tag_was_newer(limits)
    _delay(limits, monkeypatch, _ps_of("grafana"))
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    # what was changed, and where the tag is: on the previous image the container
    # was made from, with the command that brings the newer one back
    assert r.status_code == 502, r.text
    message = r.json()["detail"]["message"]
    assert "NOT verified" in message
    assert "now points at the previous image" in message
    assert message.endswith(_newer_command("grafana"))
    assert limits.exec.find("tag") == [["docker", "tag", OLD, "grafana/grafana:11.0"]]
    assert _key() in _stored(limits)


def test_rollback_with_a_slow_ps_after_the_recreate_is_rolled_back(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _ps_of("grafana"), SLOW)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["verified"] is True
    assert _stored(limits) == {}


# ── rollback: the look at what it recreated (db_gate.wait_healthy) ───────────

def test_one_hung_inspect_after_the_recreate_does_not_count_it_as_down(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _state_of(limits, "grafana", after_up=True), times=1)
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["verified"] is True


def test_a_slow_inspect_after_the_recreate_is_waited_for(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _state_of(limits, "grafana", after_up=True), SLOW)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["verified"] is True


def test_an_inspect_that_never_answers_after_the_recreate_is_not_success(limits, monkeypatch):
    # every look times out, and so does the last word on it: not confirmed, not down
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _state_of(limits, "grafana", after_up=True))
    monkeypatch.setattr(limits.stack, "_not_passed", _unknown)
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "not confirmed" and body["verified"] is False
    assert _key() in _stored(limits)


async def _unknown(_container):
    return "unknown"


# ── db_gate directly ─────────────────────────────────────────────────────────

def _run(coro):
    return asyncio.run(coro)


def test_wait_for_a_database_gives_a_hung_one_up_after_the_short_limit(limits, monkeypatch):
    from api import db_gate
    _delay(limits, monkeypatch, _state_of(limits, "postgres"))
    healthy, took = _timed(lambda: _run(db_gate.wait_healthy(["postgres"])))
    assert healthy == [False]
    assert took < COMMAND, f"the wait took {took:.1f}s"


def test_the_redis_password_check_with_docker_hung_cannot_tell(limits, monkeypatch):
    from api import db_gate
    limits.env_file.write_text("AUTHENTIK_REDIS_PASSWORD=x\n")
    _delay(limits, monkeypatch, lambda a: a[:2] == ["docker", "inspect"] and "Config.Env" in a[-2])
    answer, took = _timed(lambda: _run(db_gate._old_password("authentik-redis")))
    assert took < COMMAND, f"the check took {took:.1f}s"
    assert answer is None


def test_the_state_for_a_hint_with_docker_hung_is_unchecked(limits, monkeypatch):
    from api import db_gate
    _delay(limits, monkeypatch, lambda a: a[:3] == ["docker", "container", "inspect"])
    state, took = _timed(lambda: _run(db_gate._state_for_hint("authentik-redis", own=False)))
    assert took < COMMAND, f"the look took {took:.1f}s"
    assert state == db_gate._UNCHECKED


def test_every_read_uses_the_one_query_limit():
    """No second number: the limit sits between the daemon check and a recreate."""
    from api import secrets
    assert secrets.DAEMON_CHECK_TIMEOUT < secrets.QUERY_TIMEOUT < secrets.COMMAND_TIMEOUT
