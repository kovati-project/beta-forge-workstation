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


def _refused(api, r, caplog):
    assert r.status_code == 503, r.text[:300]
    assert r.json() == {"detail": {"message": UNREADABLE}}
    for leak in LEAKS:
        assert leak not in r.text
        assert leak not in caplog.text
    assert "Cannot read docker/.env (UnicodeDecodeError)" in caplog.text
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


# ── readers of one setting go on without the file ───────────────────────────

def _fallbacks(monkeypatch, env_file: Path):
    from api import admin, models, operations, storage, traces
    monkeypatch.setenv("ENV_FILE", str(env_file))       # admin and storage read it per call
    monkeypatch.setattr(models, "ENV_FILE", env_file)
    for var in ("HF_TOKEN", "HUGGINGFACE_TOKEN", "WORKSTATION_HOST", "MINIO_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "from-start-up")
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "")
    return {
        "admin": (admin._token, "from-start-up"),
        "models": (models._hf_token, None),
        "operations": (operations._workstation_host, ""),
        "traces": (traces._langfuse_auth, None),
        "storage": (lambda: storage._credential("MINIO_SECRET_KEY", "MINIO_ROOT_PASSWORD", "dflt"),
                    "dflt"),
    }


@pytest.mark.parametrize("reader", ["admin", "models", "operations", "traces", "storage"])
def test_a_reader_of_one_setting_falls_back_and_quotes_nothing(broken, monkeypatch, caplog, reader):
    from api import log_limit
    monkeypatch.setattr(log_limit, "_warned", {})
    read, fallback = _fallbacks(monkeypatch, broken.env_file)[reader]
    with caplog.at_level(logging.DEBUG):
        assert read() == fallback
    assert "Cannot read docker/.env (UnicodeDecodeError)" in caplog.text
    for leak in LEAKS:
        assert leak not in caplog.text
