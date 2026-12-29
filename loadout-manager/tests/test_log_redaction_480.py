"""
#480: container logs and command output in API responses have secret values
blanked, like the same output in the manager's own log.
"""

import logging

import pytest

from test_logs_and_storage_summary import (  # noqa: F401
    _no_leaked_stream_slots, _wait_streams_drained)
from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401
from test_stack_rollback import (  # noqa: F401
    _is, _labels, _record, _rollback, stack as rollback_api)

PASSWORD = "pw-Zq81-unmistakable"        # in docker/.env
URL_PASSWORD = "url-Hn42-unlisted"       # only the patterns can know these two
YAML_PASSWORD = "yaml-Kd17-unlisted"
SECRETS = (PASSWORD, URL_PASSWORD, YAML_PASSWORD)

LINES = [
    f"auth failed for admin with {PASSWORD}",
    f"cannot connect to postgresql://app:{URL_PASSWORD}@postgres:5432/app",
    f"  DB_PASSWORD: {YAML_PASSWORD}",
    "FATAL: REAL-REASON",
]
STAMPS = [f"2026-12-25T10:00:0{i}.123456789Z " for i in range(len(LINES))]
PLAIN = "".join(line + "\n" for line in LINES)
STAMPED = "".join(stamp + line + "\n" for stamp, line in zip(STAMPS, LINES))


@pytest.fixture
def env(api):
    api.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    return api


def _clean(text):
    assert "REAL-REASON" in text, "the reason must survive"
    for secret in SECRETS:
        assert secret not in text
    assert "***" in text


class LeakyContainer(FakeContainer):
    """Prints secrets; exits at once when started."""

    def __init__(self, name="postgres", status="exited"):
        super().__init__(name, status)

    def start(self):
        self.status = "exited"

    def logs(self, tail=200, timestamps=False, stream=False, **kw):
        text = STAMPED if timestamps else PLAIN
        if stream:
            return iter(line.encode() for line in text.splitlines(keepends=True))
        return text.encode()


@pytest.fixture
def leaky(env, monkeypatch):
    from api import services
    container = LeakyContainer()
    monkeypatch.setattr(services, "_get_container", lambda name: container)
    return env


# ── the routes that return container logs ────────────────────────────────────

def test_failed_start_returns_redacted_logs(env, svc):
    svc.install(LeakyContainer())
    r = env.client.post("/api/services/postgres/start")
    assert r.status_code == 500, r.text
    _clean(r.json()["detail"]["message"])


def test_logs(leaky):
    r = leaky.client.get("/api/services/postgres/logs")
    assert r.status_code == 200
    _clean(r.text)
    lines = r.json()["logs"]
    assert [line[:len(STAMPS[0])] for line in lines] == STAMPS
    # the whole-line rule works behind docker's timestamp
    assert lines[2] == STAMPS[2] + "  DB_PASSWORD: ***"


def test_logs_download(leaky):
    r = leaky.client.get("/api/services/postgres/logs", params={"download": 1})
    assert r.status_code == 200
    _clean(r.text)
    assert r.text.endswith(STAMPS[3] + LINES[3] + "\n")


def test_stream_sends_the_same_lines_as_the_logs_route(leaky):
    """The UI drops the replayed overlap by comparing the two."""
    plain = leaky.client.get("/api/services/postgres/logs").json()["logs"]
    with leaky.client.stream("GET", "/api/services/postgres/logs/stream") as r:
        body = "".join(r.iter_text())
    _wait_streams_drained()
    _clean(body)
    assert [e[len("data: "):] for e in body.split("\n\n") if e] == plain


def test_stream_keeps_the_timestamp_of_an_empty_line(env, monkeypatch):
    """Stripping "<timestamp> " lost the space the timestamp is recognised by, so a
    secret that matches timestamp text was blanked in the stream only."""
    from api import services

    class Quiet(FakeContainer):
        def logs(self, stream=False, **kw):
            chunks = [f"{STAMPS[0]}\n", f"{STAMPS[1]}  indented  \r\n", f"{STAMPS[2]}50%\r100%\n"]
            if stream:
                return iter(c.encode() for c in chunks)
            return "".join(chunks).encode()

    env.env_file.write_text("SMTP_PASSWORD=2026\n")
    monkeypatch.setattr(services, "_get_container", lambda name: Quiet("postgres"))
    plain = env.client.get("/api/services/postgres/logs").json()["logs"]
    assert plain == [STAMPS[0], f"{STAMPS[1]}  indented  ", f"{STAMPS[2]}100%"]
    with env.client.stream("GET", "/api/services/postgres/logs/stream") as r:
        body = "".join(r.iter_text())
    _wait_streams_drained()
    assert body == "".join(f"data: {line}\n\n" for line in plain)


def test_every_line_of_a_progress_bar_log_keeps_its_timestamp(env, monkeypatch):
    """The UI stops dropping the replayed overlap at the first line without a
    timestamp, so a "\\r" (tqdm) must not start a line, in GET or in the stream."""
    from api import services
    written = [
        ("Loading:  50%\rLoading: 100%\n", "Loading: 100%"),
        ("\rstep 1\rstep 2\r\n", "step 2"),
        (f"1%\rpassword is {PASSWORD}\r\n", "password is ***"),
        ("page\x0cbreak\u2028here\n", "page\x0cbreak\u2028here"),
        ("\r\n", ""),
    ]
    chunks = [stamp + text for stamp, (text, _) in zip(STAMPS * 2, written)]
    expected = [stamp + shown for stamp, (_, shown) in zip(STAMPS * 2, written)]
    chunks.append("\n")           # no timestamp, nothing on it: both send it
    expected.append("")

    class Progress(FakeContainer):
        def logs(self, stream=False, **kw):
            if stream:
                return iter(c.encode() for c in chunks)
            return "".join(chunks).encode()

    env.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    monkeypatch.setattr(services, "_get_container", lambda name: Progress("postgres"))
    assert env.client.get("/api/services/postgres/logs").json()["logs"] == expected
    with env.client.stream("GET", "/api/services/postgres/logs/stream") as r:
        body = r.read().decode()
    _wait_streams_drained()
    assert body == "".join(f"data: {line}\n\n" for line in expected)


def test_stream_error_does_not_carry_docker_text(env, monkeypatch, caplog):
    from api import services

    class Broken(FakeContainer):
        def logs(self, **kw):
            raise OSError(f"/var/lib/docker/containers/abc: {PASSWORD}")

    monkeypatch.setattr(services, "_get_container", lambda name: Broken("postgres"))
    with env.client.stream("GET", "/api/services/postgres/logs/stream") as r:
        body = "".join(r.iter_text())
    _wait_streams_drained()
    assert body.startswith("data: Error: could not read the logs of postgres")
    assert "/var/lib/docker" not in body and PASSWORD not in body


def test_operations_logs(env, monkeypatch):
    from api import operations

    async def logs(container, tail):
        return STAMPED.encode()

    monkeypatch.setattr(operations.runtime, "container_logs", logs)
    r = env.client.get("/api/operations/logs", params={"service": "postgres"})
    assert r.status_code == 200, r.text
    _clean(r.text)


# ── the routes that return command output ────────────────────────────────────

@pytest.mark.anyio
async def test_stack_update_output(env):
    from api import stack
    env.exec.on(lambda a: "pull" in a, rc=1, lines=LINES)
    result = {}
    lines = [l async for l in stack._stream_cmd(["docker", "compose", "pull"], result)]
    _clean("\n".join(lines))


@pytest.mark.parametrize("failing", ["ps", "up"])
@pytest.mark.anyio
async def test_stack_apply_failure_lines(env, failing):
    from api import stack
    env.exec.on(lambda a: failing in a, rc=1, lines=LINES)
    env.exec.on(lambda a: "ps" in a, rc=0, lines=["abc123"])
    messages, error = await stack._apply_service("postgres", "compose.storage.yml")
    assert error
    _clean("\n".join(messages))


def test_rollback_refusal_with_docker_output(rollback_api):
    rollback_api.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    _record(rollback_api)
    _labels(rollback_api)
    rollback_api.exec.on(_is("image", "inspect"), rc=1, lines=LINES)
    r = _rollback(rollback_api)
    assert r.status_code == 409, r.text
    message = r.json()["detail"]["message"]
    assert "REAL-REASON" in message
    assert not any(secret in message for secret in SECRETS)


def test_provision_output(env):
    # the job keeps the last line of a failed pull, cut to 200 characters; the
    # secret straddles the cut, which must therefore come after the redaction
    last = "REAL-REASON " + "x" * 180 + f" {PASSWORD}"
    env.exec.on(lambda a: "pull" in a, rc=1, lines=[last])
    stream = env.client.post("/api/setup/provision").text
    job = env.client.get("/api/setup/provision/job").text
    for text in (stream, job):
        assert "REAL-REASON" in text and PASSWORD[:6] not in text


@pytest.mark.parametrize("failing", ["config", "ps"])
@pytest.mark.anyio
async def test_setup_validate_output(env, monkeypatch, failing):
    async def compose(cf, args):
        if args[0] == failing:
            return 1, "", PLAIN
        return 0, "postgres\n", ""

    monkeypatch.setattr(env.setup, "_compose_output", compose)
    [(_, ok, detail)] = await env.setup._check_stack("compose.storage.yml")
    assert not ok and failing in detail
    assert not any(secret in detail for secret in SECRETS)


def test_backup_output(env):
    env.exec.on(lambda a: a[:2] == ["docker", "run"], rc=1, lines=LINES)
    stream = env.client.post("/api/backup/run").text
    _clean(stream)
    _clean(env.client.get("/api/backup/job").text)


@pytest.mark.anyio
async def test_network_failure_reasons(env, caplog):
    """The reasons of GET /api/network carry no output; the log has it, redacted."""
    from api import network
    env.exec.on(lambda a: "wg" in a or "wget" in a, rc=1, lines=LINES)
    with caplog.at_level(logging.WARNING, logger="api.network"):
        wg = await network._get_wireguard_status()
        routes = await network._caddy_routes(
            {"running": True, "status": "running", "reason": None})
    for reason in (wg["reason"], routes["reason"]):
        assert "exit 1" in reason and "REAL-REASON" not in reason
    said = [r.getMessage() for r in caplog.records if r.name == "api.network"]
    assert len(said) == 2
    for line in said:
        _clean(line)


@pytest.mark.anyio
async def test_a_hung_network_read_ends_before_the_page_gives_up(env, monkeypatch):
    """The Expose page waits 90 seconds; Docker's own limit takes up to 60 of them."""
    from api import network
    limits = []

    async def hung(argv, stdin=None, env=None, timeout=None):
        limits.append(timeout)
        return 124, "timed out"
    monkeypatch.setattr(network.secrets_api, "_run", hung)
    wg = await network._get_wireguard_status()
    routes = await network._caddy_routes(
        {"running": True, "status": "running", "reason": None})
    assert limits == [15, 15]
    for reason in (wg["reason"], routes["reason"]):
        assert "timed out after 15s" in reason


# ── the helper ───────────────────────────────────────────────────────────────

def test_a_numeric_secret_does_not_damage_timestamps(env):
    env.env_file.write_text("SMTP_PASSWORD=2026\n")
    out = env.secrets.redact_log(f"{STAMPS[0]}year 2026\r\n")
    assert out == f"{STAMPS[0]}year ***\r\n"


def test_a_changed_env_file_is_picked_up(env, monkeypatch):
    from api import filecache
    monkeypatch.setattr(filecache, "RACY_SECONDS", 0)      # cache at once
    assert env.secrets.redact_log(f"is {PASSWORD}") == "is ***"
    env.env_file.write_text("POSTGRES_ADMIN_PASSWORD=rotated-Pm55-longer-than-before\n")
    assert env.secrets.redact_log("is rotated-Pm55-longer-than-before") == "is ***"
