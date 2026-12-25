"""
What an upstream says in an error is shown to the caller and may repeat what it
was sent: the path with a saved query, a header with the key. No provider passes
that on unmasked, and a saved query stays a query in the requests made from it.

All keys, passwords and tokens here are made up.
"""

import base64
import json
import logging

import httpx
import pytest

KEY = "sk-fake-api-key-0123456789"
SIG = "FAKESIG-q7Zw4"
PASSWORD = "FAKEPW+pa/ss"          # as the user types it
STORED_PASSWORD = "FAKEPW+pa%2Fss"  # as it sits in the saved URL
BASIC = base64.b64encode(f"svc-user:{PASSWORD}".encode()).decode()

CHAT = {"messages": [{"role": "user", "content": "hi"}]}


def _store(lm, provider, url, **extra):
    lm.main.assistant_api.CONFIG_PATH.write_text(json.dumps({
        "version": 2, "active": "old",
        "configs": {"old": {"provider": provider, "base_url": url, "model": "m",
                            "api_key": KEY, **extra}}}))


def _serve(monkeypatch, handler):
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(
        *a, transport=httpx.MockTransport(record), **k))
    return seen


def _errors(lm):
    """The error text of the chat route and of the Test button."""
    chat = lm.client.post("/api/assistant/chat", json=CHAT)
    assert chat.status_code == 502, chat.text
    test = lm.client.post("/api/assistant/test")
    assert test.status_code == 200, test.text
    return chat.json()["detail"]["message"], test.json()


def _cannot_post(request):
    """Express's 404, which repeats the request target."""
    return httpx.Response(404, text=f"Cannot {request.method} {request.url.raw_path.decode()}")


# ── Echoed secrets, per provider ─────────────────────────────────────────────

ECHOES = {
    "plain": lambda: f"denied for {KEY} ?sig={SIG} user svc-user:{STORED_PASSWORD}",
    "value alone": lambda: f"unknown signature {SIG}; bad password {PASSWORD}",
    "basic header": lambda: f"got Authorization: Basic {BASIC}",
    "json escaped": lambda: json.dumps({"got": PASSWORD}).replace("/", "\\/"),
    "percent encoded": lambda: "seen FAKEPW%2Bpa%2Fss",
}
LEAKS = (KEY, SIG, PASSWORD, STORED_PASSWORD, BASIC, "FAKEPW")


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("echo", ECHOES)
def test_an_echoed_secret_is_masked(lm, monkeypatch, provider, echo):
    _store(lm, provider, f"http://svc-user:{STORED_PASSWORD}@10.0.0.5:8000/v1?sig={SIG}")
    _serve(monkeypatch, lambda r: httpx.Response(500, text=ECHOES[echo]()))
    message, tested = _errors(lm)
    assert "HTTP 500" in message and "***" in message
    assert not [s for s in LEAKS if s in message], message
    if provider == "anthropic":             # its model list has the body too
        assert "HTTP 500" in tested["error"]
    assert not [s for s in LEAKS if s in json.dumps(tested)], tested


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_404_that_repeats_the_path_does_not_show_the_query(lm, monkeypatch, provider):
    _store(lm, provider, f"http://10.0.0.5:8000/v1?sig={SIG}")
    _serve(monkeypatch, _cannot_post)
    message, tested = _errors(lm)
    assert "Cannot POST" in message
    assert SIG not in message and SIG not in json.dumps(tested)


@pytest.mark.parametrize("query,secret", [
    ("FAKE-bare-token", "FAKE-bare-token"),
    ("a=1&code=FAKE%20code%2Fx", "FAKE%20code%2Fx"),
    ("a=1&code=FAKE%20code%2Fx", "FAKE code/x"),
    ("code=FAKE<code>'x", "FAKE&lt;code&gt;&#x27;x"),
    ("code=FAKE<code>'x", "FAKE%3Ccode%3E%27x"),
])
def test_query_values_are_masked_in_the_forms_they_come_back_in(lm, monkeypatch, query, secret):
    _store(lm, "openai", f"http://10.0.0.5:8000/v1?{query}")
    _serve(monkeypatch, lambda r: httpx.Response(400, text=f"<pre>bad {secret}</pre>"))
    message, _ = _errors(lm)
    assert secret not in message and "<pre>bad " in message, message


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_secret_is_not_left_in_half_by_the_length_limit(lm, monkeypatch, provider):
    _store(lm, provider, "http://10.0.0.5:8000/v1")
    _serve(monkeypatch, lambda r: httpx.Response(500, text="x" * 290 + KEY))
    message, _ = _errors(lm)
    assert KEY[:8] not in message and len(message) < 450, message


def test_what_the_log_redactor_knows_is_masked_too(lm, monkeypatch):
    _store(lm, "openai", "http://10.0.0.5:8000/v1")
    _serve(monkeypatch, lambda r: httpx.Response(
        500, text="upstream http://bob@corp.com:FAKE-other@proxy/v1 failed"))
    message, _ = _errors(lm)
    assert "FAKE-other" not in message and "@proxy/v1 failed" in message, message


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_transport_error_text_is_masked(lm, monkeypatch, provider):
    _store(lm, provider, f"http://10.0.0.5:8000/v1?sig={SIG}")

    def fail(request):
        raise httpx.ConnectError(f"failed for {request.url}", request=request)
    _serve(monkeypatch, fail)
    message, tested = _errors(lm)
    assert "ConnectError" in message
    assert SIG not in message and SIG not in json.dumps(tested)


def test_an_ordinary_upstream_message_is_shown(lm, monkeypatch):
    _store(lm, "openai", "http://10.0.0.5:8000/v1")
    text = "The model `m` does not exist. max_tokens must be at most 1024."
    _serve(monkeypatch, lambda r: httpx.Response(404, text=text))
    message, _ = _errors(lm)
    assert message.endswith(f"chat/completions returned HTTP 404: {text}")


def test_an_echoed_aws_session_token_is_masked(lm, monkeypatch, tmp_path):
    pytest.importorskip("boto3")
    token = "FAKE-session-token-0123456789"
    for name, value in {"AWS_ACCESS_KEY_ID": "AKIDEXAMPLE", "AWS_SECRET_ACCESS_KEY": "FAKEawssecret",
                        "AWS_SESSION_TOKEN": token, "AWS_EC2_METADATA_DISABLED": "true",
                        "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none"),
                        "AWS_CONFIG_FILE": str(tmp_path / "none")}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    _store(lm, "bedrock", "", region="us-east-1", auth="aws", api_key="")

    def signature_mismatch(request):
        sent = request.headers["x-amz-security-token"]
        return httpx.Response(403, json={
            "message": f"canonical string: x-amz-security-token:{sent}\nhost"})
    _serve(monkeypatch, signature_mismatch)
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 502 and "HTTP 403" in r.text, r.text
    assert token not in r.text


# ── A saved query stays a query ──────────────────────────────────────────────

def _upstream(request):
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "m"}]})
    if request.url.path.endswith("/messages"):
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


@pytest.mark.parametrize("provider,base,paths,extra", [
    ("openai", "http://10.0.0.5:8000/v1", ["/v1/models", "/v1/chat/completions"], ""),
    ("openai", "http://10.0.0.5:8000/proxy/v1/", ["/proxy/v1/models",
                                                  "/proxy/v1/chat/completions"], ""),
    ("anthropic", "http://10.0.0.5:8000/gw/v1", ["/gw/v1/models", "/gw/v1/messages"],
     "&limit=100"),
])
def test_request_paths_are_added_before_a_saved_query(lm, monkeypatch, caplog,
                                                      provider, base, paths, extra):
    _store(lm, provider, f"{base}?sig={SIG}")
    seen = _serve(monkeypatch, _upstream)
    with caplog.at_level(logging.INFO, logger="httpx"):
        assert lm.client.post("/api/assistant/test").json()["ok"]
        assert lm.client.post("/api/assistant/chat", json=CHAT).status_code == 200
    assert [r.url.path for r in seen] == paths
    assert [r.url.query.decode() for r in seen] == [f"sig={SIG}{extra}", f"sig={SIG}"]
    lines = [r.getMessage() for r in caplog.records
             if r.name == "httpx" and "testserver" not in r.getMessage()]
    assert len(lines) == 2 and all("?***" in line and SIG not in line for line in lines), lines
