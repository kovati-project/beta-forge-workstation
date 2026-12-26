"""
An ALTER ROLE that fails without saying what happened (a timeout, a lost
connection, a killed process) may still have changed the password, or still
change it: that role is set back too, and the response never says that nothing
was changed. A failure that proves the statement did not take effect is handled
as before.

psql goes to FakeExec (conftest). What this can NOT prove: that real psql and
Docker fail with these exit codes and messages.
"""

import asyncio
import logging

import pytest

from conftest import ENV_SAMPLE

KEY = "LANGFUSE_DB_PASSWORD"
NEW = "new-password-fake-0123456789"
OLD = "langfuse-db-old"


@pytest.fixture
def seeded(api, monkeypatch):
    api.env_file.write_text(ENV_SAMPLE)
    # every database container exists and is running (as in test_secrets_api.py)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    monkeypatch.setattr(api.secrets.secrets, "token_urlsafe", lambda n=32: NEW)
    return api


def _psql(argv, container):
    return "psql" in argv and argv[3] == container


def _alters(api):
    """(container, statement) of every ALTER ROLE that was sent."""
    return [(argv[3], proc.input.strip()) for argv, proc in api.exec.procs if "psql" in argv]


def _hang(api, monkeypatch, container, calls=(1,)):
    """The ``calls``-th psql runs in ``container`` never return, so that _run
    times out as it does for real."""
    fake = asyncio.create_subprocess_exec
    seen = []

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _psql(list(argv), container):
            seen.append(argv)
            if len(seen) in calls:
                async def never(input=None):
                    proc.input = input.decode()
                    await asyncio.Event().wait()
                proc.communicate = never
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(api.secrets, "COMMAND_TIMEOUT", 0.1)


def _rotate(api, caplog, key=KEY):
    """Rotate ``key``, expecting a failure that leaves docker/.env and every
    service alone and shows no password. Returns the response's message."""
    before = api.env_file.read_text()
    with caplog.at_level(logging.DEBUG):
        r = api.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 502, r.text
    assert api.env_file.read_text() == before
    assert api.exec.find("up") == []
    for password in (NEW, OLD, "dify-db-old"):
        assert password not in r.text and password not in caplog.text
    return r.json()["detail"]["message"]


def _says_uncertain(message):
    assert "uncertain for a database role" in message
    assert "nothing was changed" not in message and "nothing changed" not in message


def test_a_timed_out_role_is_set_back_and_reported_as_uncertain(seeded, monkeypatch, caplog):
    _hang(seeded, monkeypatch, "postgres")
    message = _rotate(seeded, caplog)
    assert message == seeded.secrets.ROTATION_UNCERTAIN
    _says_uncertain(message)
    assert _alters(seeded) == [
        ("postgres", f"ALTER ROLE \"langfuse\" WITH PASSWORD '{NEW}';"),
        ("postgres", f"ALTER ROLE \"langfuse\" WITH PASSWORD '{OLD}';")]
    assert "ALTER ROLE langfuse in postgres failed" in caplog.text
    assert "outcome unknown" in caplog.text


def test_a_timeout_on_the_second_instance_sets_both_back(seeded, monkeypatch, caplog):
    _hang(seeded, monkeypatch, "dify-db")
    assert _rotate(seeded, caplog, "DIFY_DB_PASSWORD") == seeded.secrets.ROTATION_UNCERTAIN
    statements = _alters(seeded)
    # the one known to have changed first: the other may hang again
    assert [c for c, _ in statements] == ["postgres", "dify-db", "postgres", "dify-db"]
    assert all("'dify-db-old'" in sql for _, sql in statements[2:])


def test_a_restore_that_times_out_too_is_reported(seeded, monkeypatch, caplog):
    _hang(seeded, monkeypatch, "postgres", calls=(1, 2))
    message = _rotate(seeded, caplog)
    assert message == seeded.secrets.ROTATION_UNCERTAIN_NOT_ROLLED_BACK
    _says_uncertain(message)
    assert "could NOT restore role langfuse in postgres" in caplog.text


def test_another_role_that_cannot_be_set_back_is_reported(seeded, monkeypatch, caplog):
    _hang(seeded, monkeypatch, "dify-db")
    shared = []
    seeded.exec.on(lambda a: _psql(a, "postgres") and (shared.append(a) or len(shared) > 1), rc=3)
    message = _rotate(seeded, caplog, "DIFY_DB_PASSWORD")
    assert message == seeded.secrets.ROTATION_UNCERTAIN_NOT_ROLLED_BACK
    assert "could NOT restore role dify in postgres" in caplog.text
    assert "could NOT restore role dify in dify-db" not in caplog.text


def test_with_no_old_password_an_uncertain_role_cannot_be_set_back(seeded, caplog):
    seeded.env_file.write_text(ENV_SAMPLE.replace(f"{KEY}={OLD}", f"{KEY}="))
    seeded.exec.on(lambda a: "psql" in a, rc=137)
    message = _rotate(seeded, caplog)
    assert message == seeded.secrets.ROTATION_UNCERTAIN_NOT_ROLLED_BACK
    assert len(_alters(seeded)) == 1
    assert "could NOT restore role langfuse in postgres" in caplog.text


@pytest.mark.parametrize("rc, lines", [
    (2, ["server closed the connection unexpectedly", "connection to server was lost"]),
    (2, ["psql: error: connection to server was lost"]),
    (2, ["FATAL:  terminating connection due to administrator command"]),
    (1, ["error during connect: unexpected EOF"]),
    (137, []),
    (-9, []),
])
def test_other_failures_with_an_unknown_outcome(seeded, caplog, rc, lines):
    first = []
    seeded.exec.on(lambda a: "psql" in a and not first and not first.append(a), rc=rc, lines=lines)
    assert _rotate(seeded, caplog) == seeded.secrets.ROTATION_UNCERTAIN
    assert [f"'{OLD}'" in sql for _, sql in _alters(seeded)] == [False, True]


@pytest.mark.parametrize("rc, lines", [
    (3, ['ERROR:  role "langfuse" does not exist']),
    (126, ["OCI runtime exec failed: permission denied"]),
    (127, ['OCI runtime exec failed: exec: "psql": executable file not found in $PATH']),
    (2, ['psql: error: connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" '
         "failed: FATAL:  the database system is starting up"]),
    (2, ['psql: error: connection to server at "localhost" (127.0.0.1), port 5432 failed: '
         "Connection refused"]),
    (1, ["Error response from daemon: Container 0f1e is restarting, wait until the container "
         "is running"]),
    (1, ["Error response from daemon: container 0f1e is not running"]),
    (1, ["Error response from daemon: No such container: postgres"]),
])
def test_a_failure_that_changed_nothing_is_reported_as_before(seeded, caplog, rc, lines):
    seeded.exec.on(lambda a: "psql" in a, rc=rc, lines=lines)
    assert _rotate(seeded, caplog) == seeded.secrets.ROTATION_ROLLED_BACK
    assert len(_alters(seeded)) == 1                        # nothing to set back


def test_rotate_all_reports_the_uncertain_key(seeded, monkeypatch):
    _hang(seeded, monkeypatch, "postgres")          # the first ALTER ROLE only
    body = seeded.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "partial"
    (failed,) = body["failed"]
    assert failed["detail"] == seeded.secrets.ROTATION_UNCERTAIN
    assert failed["key"] not in body["rotated"] and NEW not in str(body)
