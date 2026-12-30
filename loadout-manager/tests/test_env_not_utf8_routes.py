"""
A docker/.env with a byte that is not UTF-8, in a value or in a comment.

The routes that read the whole file (settings, secrets, MCP) answer with the
503 the setup routes give for it: fixed text, nothing from the file in the
answer or the log (a UnicodeDecodeError's text quotes the bytes), and the
routes that write (PATCH /api/config/{key}, rotation) leave the file as it is.
Readers of one setting that go on without the file when it cannot be read do
so here too, instead of failing.
"""

import asyncio
import json
import logging
from pathlib import Path

import pytest

UNREADABLE = ("docker/.env cannot be read, so nothing was changed. Fix the file on the host "
              "(permissions; it must be UTF-8 text), then try again.")
MARKER = b"fake-content-9c1e"       # in every file: must reach no answer or log
BROKEN = {
    "in a value": (b"GHCR_USER=octocat\nMINIO_ROOT_PASSWORD=" + MARKER + b"\xff\xfe-old\n"
                   b"MCP_AUTH_TOKEN=" + MARKER + b"-token\nAUTHENTIK_TOKEN=" + MARKER + b"\n"),
    "in a comment": (b"# " + MARKER + b" caf\xe9 \x80\nGHCR_USER=octocat\n"
                     b"MINIO_ROOT_PASSWORD=" + MARKER + b"-old\nMCP_AUTH_TOKEN=" + MARKER
                     + b"-token\nAUTHENTIK_TOKEN=" + MARKER + b"\n"),
}
# What a leaked exception text would show: the bytes and where they are.
LEAKS = (MARKER.decode(), "\\xff", "\\xe9", "\\x80", "0xff", "0xe9", "0x80", "position", "octocat")


@pytest.fixture(params=list(BROKEN))
def broken(api, monkeypatch, request):
    """docker/.env with a byte that is not UTF-8, for every module that reads it."""
    from api import access, mcp
    content = BROKEN[request.param]
    api.env_file.write_bytes(content)
    monkeypatch.setattr(mcp, "ENV_FILE", api.env_file)
    for var in ("MCP_AUTH_TOKEN", "GHCR_USER", "AUTHENTIK_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    # The access middleware reads the file too and has its own answer (#708);
    # this is about the routes, so it gets no settings from the file.
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    api.content = content
    return api


def _refused(api, r, caplog, logged="UnicodeDecodeError"):
    assert r.status_code == 503, r.text[:300]
    assert r.json() == {"detail": {"message": UNREADABLE}}
    for leak in LEAKS:
        assert leak not in r.text
        assert leak not in caplog.text
    assert f"Cannot read docker/.env ({logged})" in caplog.text
    assert api.env_file.read_bytes() == api.content


@pytest.mark.parametrize("method, url", [
    ("get", "/api/config"),
    ("get", "/api/secrets"),
    ("get", "/api/mcp/servers"),
    ("post", "/api/mcp/fetch/test"),
    ("get", "/api/mcp/servers/fetch/tools"),
])
def test_a_read_is_a_503_that_quotes_nothing(broken, caplog, method, url):
    with caplog.at_level(logging.DEBUG):
        r = getattr(broken.client, method)(url)
    _refused(broken, r, caplog)


@pytest.mark.parametrize("key, value", [("GHCR_USER", "someone"), ("HUGGINGFACE_TOKEN", "hf_new")])
def test_a_config_update_is_a_503_and_writes_nothing(broken, caplog, key, value):
    with caplog.at_level(logging.DEBUG):
        r = broken.client.patch(f"/api/config/{key}", json={"value": value})
    _refused(broken, r, caplog)
    assert value not in caplog.text
    assert sorted(p.name for p in broken.env_file.parent.iterdir()) == [".env"]
    assert not broken.exec.calls and not broken.docker.calls


@pytest.mark.parametrize("url", ["/api/secrets/MINIO_ROOT_PASSWORD/rotate",
                                 "/api/secrets/rotate-all"])
def test_a_rotation_is_a_503_and_changes_nothing(lm, broken, caplog, url):
    with caplog.at_level(logging.DEBUG):
        r = broken.client.post(url)
    _refused(broken, r, caplog)
    assert sorted(p.name for p in broken.env_file.parent.iterdir()) == [".env"]
    # Docker was asked whether it answers; no password changed, nothing recreated
    assert all(list(argv[:2]) == ["docker", "version"] for argv in broken.exec.calls), broken.exec.calls
    assert lm.main.state["rotating"] is False      # the claim was given back


# ── routes that run compose refuse before anything is claimed or stopped ────

def _nothing_ran(lm, broken):
    assert lm.state["switching"] is False and lm.state["phase"] is None
    assert lm.docker.calls == [] and broken.exec.calls == []


@pytest.mark.parametrize("method, url, body", [
    ("post", "/stop", None),
    ("post", "/activate/inference-4gpu", None),
    ("post", "/api/services/n8n/start", None),
    ("post", "/api/operations/restart-service", {"service": "grafana"}),
    ("post", "/api/stack/update", None),
])
def test_a_route_that_runs_compose_is_a_503_before_it_starts(lm, broken, monkeypatch, caplog,
                                                             method, url, body):
    from api import stack
    monkeypatch.setattr(stack, "get_client", lambda: object())     # Docker answers
    lm.state["active_profile"] = "inference-4gpu"
    lm.state["last_stopped"] = None
    with caplog.at_level(logging.DEBUG):
        r = getattr(broken.client, method)(url, **({"json": body} if body else {}))
    _refused(broken, r, caplog, logged="EnvUnreadableError")
    _nothing_ran(lm, broken)
    assert lm.state["active_profile"] == "inference-4gpu" and lm.state["last_stopped"] is None


def test_a_stop_that_finds_the_file_bad_fails_with_the_fixed_text(lm, broken, caplog):
    """The file can go bad after the request was accepted (or a scheduled switch)."""
    import asyncio
    lm.state.update(active_profile="inference-4gpu", switching=True, phase="stopping")
    with caplog.at_level(logging.DEBUG):
        asyncio.run(lm.main.do_stop())
    error = lm.state["last_error"]
    assert error.startswith("Stop failed: ") and UNREADABLE in error
    assert lm.state["active_profile"] == "inference-4gpu"       # not claimed to be stopped
    assert lm.docker.calls == []                                # no compose ran
    for leak in LEAKS:
        assert leak not in error and leak not in caplog.text
    assert "UnicodeDecodeError" not in caplog.text and "Traceback" not in caplog.text


# ── a switch or Stop that does not come in through /activate or /stop ────────

def _feed():
    from api import activity
    return [e["detail"] for e in reversed(activity.activity_log) if e["type"] == "loadout"]


@pytest.fixture
def proposing(lm, broken, monkeypatch):
    """``propose(action, name)``: a proposal the assistant made, waiting for Confirm."""
    from api import activity
    assistant = lm.main.assistant_api
    monkeypatch.setattr(assistant, "switch_refusal", lambda *_: None)    # it may switch
    assistant.clear_proposals()
    activity.activity_log.clear()
    lm.state.update(active_profile="inference-4gpu", last_stopped=None)
    yield lambda action, name=None: assistant.create_proposal(action, name, "x")["id"]
    assistant.clear_proposals()


@pytest.mark.parametrize("action, name", [("activate", "inference-4gpu"), ("stop", None)])
def test_a_confirmed_proposal_is_refused_as_the_route_is_and_kept(lm, broken, proposing, caplog,
                                                                  action, name):
    pid = proposing(action, name)
    for _ in range(2):      # the second time: still there to be retried
        with caplog.at_level(logging.DEBUG):
            r = broken.client.post("/api/assistant/confirm", json={"id": pid})
        _refused(broken, r, caplog, logged="EnvUnreadableError")
    _nothing_ran(lm, broken)
    assert lm.state["active_profile"] == "inference-4gpu" and lm.state["last_stopped"] is None
    assert _feed() == []        # no "user confirmed ..."


def test_a_confirmed_proposal_is_kept_when_a_write_is_unfinished_too(lm, broken, proposing):
    """The refusal is then the 409 of the unfinished write, which is no HTTPException."""
    (broken.env_file.parent / ".env.bak-write-1").write_text("GHCR_USER=octocat\n")
    pid = proposing("stop")
    for _ in range(2):
        r = broken.client.post("/api/assistant/confirm", json={"id": pid})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "env_write_pending", r.text
    _nothing_ran(lm, broken)
    assert lm.state["last_stopped"] is None


def test_a_scheduled_switch_is_refused_with_the_one_reason(lm, broken, monkeypatch, caplog):
    from api import activity
    activity.activity_log.clear()
    entry = {"id": "s1", "profile": "inference-4gpu", "time": "03:00", "days": None}
    monkeypatch.setattr(lm.main, "schedule", [entry])
    lm.state["active_profile"] = "inference-4gpu"
    with caplog.at_level(logging.DEBUG):
        asyncio.run(lm.main._run_due_entry(entry))
    assert entry["last_status"] == "failed" and entry["last_error"] == f"refused: {UNREADABLE}"
    assert _feed() == [f"scheduled switch to loadout 'inference-4gpu' was not started: {UNREADABLE}"]
    _nothing_ran(lm, broken)
    assert lm.state["active_profile"] == "inference-4gpu"
    for leak in LEAKS:
        assert leak not in caplog.text and leak not in json.dumps(entry)


def test_a_scheduled_switch_names_the_unfinished_write_when_there_is_one_too(lm, broken, monkeypatch):
    from api import activity
    activity.activity_log.clear()
    (broken.env_file.parent / ".env.bak-write-1").write_text("GHCR_USER=octocat\n")
    entry = {"id": "s1", "profile": "inference-4gpu", "time": "03:00", "days": None}
    monkeypatch.setattr(lm.main, "schedule", [entry])
    lm.state["active_profile"] = "inference-4gpu"
    asyncio.run(lm.main._run_due_entry(entry))
    assert entry["last_status"] == "failed"
    assert entry["last_error"].startswith("refused: A write of docker/.env did not finish")
    [line] = _feed()
    assert "was not started: A write of docker/.env did not finish" in line, line
    assert "an error" not in line
    _nothing_ran(lm, broken)
    assert lm.state["active_profile"] == "inference-4gpu"


def test_a_scheduled_switch_says_when_unfinished_writes_cannot_be_looked_for(lm, api, monkeypatch):
    """The file itself can be read: only whether a write is unfinished cannot be told."""
    from api import activity, envfile

    def cannot_look(_path):
        raise PermissionError(13, "Permission denied", str(api.env_file.parent))
    api.env_file.write_text("GHCR_USER=octocat\n")
    monkeypatch.setattr(envfile, "pending_copies", cannot_look)
    activity.activity_log.clear()
    entry = {"id": "s1", "profile": "inference-4gpu", "time": "03:00", "days": None}
    monkeypatch.setattr(lm.main, "schedule", [entry])
    lm.state["active_profile"] = "inference-4gpu"
    asyncio.run(lm.main._run_due_entry(entry))
    assert entry["last_status"] == "failed"
    assert entry["last_error"] == f"refused: {envfile.ENV_UNCHECKED}"
    assert _feed() == [
        f"scheduled switch to loadout 'inference-4gpu' was not started: {envfile.ENV_UNCHECKED}"]
    _nothing_ran(lm, api)
    assert lm.state["active_profile"] == "inference-4gpu" and not lm.state["switching"]


# ── an image update that finds the file bad while it runs ───────────────────

def _damage(api):
    api.env_file.write_bytes(b"# " + MARKER + b" \xff\n")


@pytest.mark.parametrize("during, unchecked", [
    ("pull", False),        # the next pull
    ("ps", False),          # the `up` after it
    ("config", False),      # the look at a database
    ("pull", True),         # its directory cannot be looked into (EnvUncheckedError)
])
def test_an_update_stops_and_says_that_the_file_cannot_be_read(
        api, monkeypatch, caplog, during, unchecked):
    from api import access, envfile, stack
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    monkeypatch.setattr(stack, "get_client", lambda: object())
    monkeypatch.setattr(stack, "_stack_lock", asyncio.Lock())
    api.env_file.write_text("X=1\n")
    seen = []

    def cannot_look(path):
        raise PermissionError(13, "denied")

    def go_bad(argv):
        if not seen:
            seen.append(len(api.exec.calls))
            if unchecked:
                monkeypatch.setattr(envfile, "pending_copies", cannot_look)
            else:
                _damage(api)

    api.exec.on(lambda a: during in a, lines=["c0ffee"], effect=go_bad)
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a),
                lines=["sha256:" + "a" * 64 + " some/image:1"])
    with caplog.at_level(logging.DEBUG):
        r = api.client.post("/api/stack/update")
    lines = [l[len("data: "):] for l in r.text.splitlines() if l.startswith("data: ")]
    assert seen
    assert f"ERROR: {stack.UPDATE_ENV_UNREADABLE}" in lines, lines
    assert lines[-1] == "Update finished with 1 error(s): docker/.env cannot be read"
    assert not [l for l in lines if "Could not run docker compose" in l or "unexpectedly" in l]
    assert not [c for c in api.exec.calls[seen[0]:] if "up" in c or "pull" in c]
    assert not stack._stack_lock.locked()
    for leak in LEAKS:
        assert leak not in r.text and leak not in caplog.text


# ── readers of one setting ──────────────────────────────────────────────────

def _readers(monkeypatch, env_file: Path, start_up: bool):
    from api import admin, models, operations, storage, traces
    monkeypatch.setenv("ENV_FILE", str(env_file))       # admin and storage read it per call
    monkeypatch.setattr(models, "ENV_FILE", env_file)
    for var in ("HF_TOKEN", "HUGGINGFACE_TOKEN", "WORKSTATION_HOST", "MINIO_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "from-start-up" if start_up else "")
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "pk" if start_up else "")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "sk" if start_up else "")
    return {
        "admin": admin._token,
        "traces": traces._langfuse_auth,
        "models": models._hf_token,
        "models, download": lambda: models._hf_token(strict=True),
        "operations": operations._workstation_host,
        "storage": lambda: storage._credential("MINIO_SECRET_KEY", "MINIO_ROOT_PASSWORD", "dflt"),
    }


# What each reader gives while the file cannot be read: the start-up value it
# falls back to, or "unreadable" (EnvUnreadableError, whose text is the fixed one).
FALLBACKS = {
    "admin": ("from-start-up", "unreadable"),
    "traces": (("pk", "sk"), "unreadable"),
    "models": (None, None),                    # a search works without a token
    "models, download": ("unreadable", "unreadable"),
    "operations": ("", ""),                    # the runbook shows a placeholder
    "storage": ("unreadable", "unreadable"),   # a default password would blame the backend
}


@pytest.mark.parametrize("start_up", [True, False], ids=["start-up value", "none"])
@pytest.mark.parametrize("reader", list(FALLBACKS))
def test_a_reader_of_one_setting_never_says_not_configured(broken, monkeypatch, caplog,
                                                           reader, start_up):
    from api import log_limit
    from api.envfile import EnvUnreadableError
    monkeypatch.setattr(log_limit, "_warned", {})
    read = _readers(monkeypatch, broken.env_file, start_up)[reader]
    want = FALLBACKS[reader][0 if start_up else 1]
    with caplog.at_level(logging.DEBUG):
        if want == "unreadable":
            with pytest.raises(EnvUnreadableError) as e:
                read()
            assert str(e.value) == UNREADABLE and e.value.__suppress_context__
        else:
            assert read() == want
    assert "Cannot read docker/.env (UnicodeDecodeError)" in caplog.text
    for leak in LEAKS:
        assert leak not in caplog.text


@pytest.mark.parametrize("url", ["/api/admin/users", "/api/traces", "/api/storage/buckets"])
def test_a_route_needing_a_credential_from_the_file_says_it_cannot_be_read(
        broken, monkeypatch, caplog, url):
    _readers(monkeypatch, broken.env_file, start_up=False)
    with caplog.at_level(logging.DEBUG):
        r = broken.client.get(url)
    assert r.status_code == 503, r.text[:300]
    assert r.json() == {"detail": {"message": UNREADABLE}}
    for leak in LEAKS:
        assert leak not in r.text and leak not in caplog.text


# ── rotate-all when the file goes bad half way ──────────────────────────────

def test_rotate_all_reports_what_was_written_when_the_file_goes_bad(api, monkeypatch, caplog):
    from conftest import ENV_SAMPLE
    from api import access, rotation_times
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])          # every consumer runs
    api.env_file.write_text(ENV_SAMPLE)
    real = rotation_times.record_rotated

    def then_damaged(key):
        # once MINIO_ROOT_PASSWORD is written: a byte that is not UTF-8 appears
        if key == "MINIO_ROOT_PASSWORD":
            api.env_file.write_bytes(b"# " + MARKER + b" \xff\n" + api.env_file.read_bytes())
        return real(key)

    monkeypatch.setattr(rotation_times, "record_rotated", then_damaged)
    with caplog.at_level(logging.DEBUG):
        r = api.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["status"] == "partial" and "MINIO_ROOT_PASSWORD" in body["rotated"]
    assert body["failed"] and all(f["detail"] == UNREADABLE for f in body["failed"])
    # the consumers of the written key are named, not silently left on the old value
    assert body["services"] and all(
        s["status"] == "held back" and "docker/.env cannot be read" in s["detail"]
        for s in body["services"])
    for leak in LEAKS:
        assert leak not in r.text and leak not in caplog.text


def test_a_job_that_finds_the_file_bad_ends_with_the_fixed_text(caplog):
    import asyncio
    from api import jobs
    from api.envfile import EnvUnreadableError

    async def work(job):
        try:
            b"\xff".decode("utf-8")
        except UnicodeError:
            raise EnvUnreadableError() from None

    async def run():
        job = jobs.Job()
        await jobs.launch(job, work)
        return job

    with caplog.at_level(logging.DEBUG):
        job = asyncio.run(run())
    assert job.status == "fail" and job.lines[-1] == f"✗ {UNREADABLE}"
    for leak in LEAKS:
        assert leak not in caplog.text
    assert "UnicodeDecodeError" not in caplog.text


# ── one rotation when the file goes bad while it runs ───────────────────────

@pytest.fixture
def rotating(api, monkeypatch):
    """docker/.env is readable when the rotation of WEBUI_SECRET_KEY starts, and
    ``api.damage(before_check)`` makes a byte that is not UTF-8 appear just before
    or just after the rotation's check of the file."""
    from api import access
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    api.env_file.write_bytes(b"WEBUI_SECRET_KEY=webui-old\n")
    real = api.secrets.check_env_values

    def damage(before_check):
        def check(path, keys):
            if before_check:
                path.write_bytes(b"# " + MARKER + b" \xff\n" + path.read_bytes())
            real(path, keys)
            if not before_check:
                path.write_bytes(b"# " + MARKER + b" \xff\n" + path.read_bytes())
        monkeypatch.setattr(api.secrets, "check_env_values", check)

    api.damage = damage
    return api


def test_a_rotation_that_finds_the_file_bad_at_its_check_is_the_503(rotating, caplog):
    rotating.damage(before_check=True)
    with caplog.at_level(logging.DEBUG):
        r = rotating.client.post("/api/secrets/WEBUI_SECRET_KEY/rotate")
    assert r.status_code == 503, r.text[:300]
    assert UNREADABLE in r.text
    for leak in LEAKS:
        assert leak not in r.text and leak not in caplog.text
    assert b"WEBUI_SECRET_KEY=webui-old\n" in rotating.env_file.read_bytes()


def test_a_rotation_whose_write_finds_the_file_bad_logs_only_the_error_type(rotating, caplog):
    rotating.damage(before_check=False)
    with caplog.at_level(logging.DEBUG):
        r = rotating.client.post("/api/secrets/WEBUI_SECRET_KEY/rotate")
    assert r.status_code >= 500, r.text[:300]
    # neither the log line of the failed write nor the logged traceback quotes the file
    assert "writing" in caplog.text and "failed: UnicodeDecodeError" in caplog.text
    for leak in LEAKS:
        assert leak not in r.text and leak not in caplog.text
    assert b"WEBUI_SECRET_KEY=webui-old\n" in rotating.env_file.read_bytes()
