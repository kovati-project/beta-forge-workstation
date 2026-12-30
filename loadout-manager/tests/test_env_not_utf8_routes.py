"""
A docker/.env with a byte that is not UTF-8, in a value or in a comment.

The routes that read the whole file (settings, secrets, MCP) answer with the
503 the setup routes give for it: fixed text, nothing from the file in the
answer or the log (a UnicodeDecodeError's text quotes the bytes), and the
routes that write (PATCH /api/config/{key}, rotation) leave the file as it is.
Readers of one setting that go on without the file when it cannot be read do
so here too, instead of failing.
"""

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
