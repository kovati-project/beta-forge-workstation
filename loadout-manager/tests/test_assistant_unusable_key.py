"""An assistant API key that cannot be put in an HTTP header: a new one is
refused, and a stored one is left out, reported as `api_key_unusable` and can be
removed. No part of it is in an answer or in the log."""

import json
import logging
import socket
import threading

import h11
import httpx
import pytest

# Every bad key holds MARK, so that any part of one that gets out is seen.
MARK = "MARKER"
ACCENTED = f"sk-{MARK}-é"
NEW_KEY = "sk-fake-new"
BEDROCK = {"provider": "bedrock", "region": "us-east-1", "auth": "api_key"}


@pytest.fixture(autouse=True)
def _all_logs(caplog):
    caplog.set_level(logging.DEBUG)         # the HTTP client's lines too


@pytest.fixture
def server():
    """A model server on loopback that answers 401. A real socket, so that the
    HTTP client checks the headers as it does in production. Yields its URL and
    the head of each request it got."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    heads = []

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                data = b""
                while b"\r\n\r\n" not in data:
                    part = conn.recv(65536)
                    if not part:
                        break
                    data += part
                head, _, body = data.partition(b"\r\n\r\n")
                if not head:
                    continue
                heads.append(head)
                length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")
                               if line.lower().startswith(b"content-length:")), 0)
                while len(body) < length:       # or closing would reset the connection
                    part = conn.recv(65536)
                    if not part:
                        break
                    body += part
                conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 2\r\n"
                             b"Connection: close\r\n\r\n{}")

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/v1", heads
    listener.close()


@pytest.fixture
def aws(monkeypatch):
    """Bedrock's URL cannot be pointed elsewhere: nothing may leave this machine."""
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(403, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    return sent


def _file(lm):
    return lm.main.assistant_api.CONFIG_PATH


def _save_file(lm, configs, active="default"):
    """The config file written directly, past the checks of the API."""
    _file(lm).write_text(json.dumps({"version": 2, "active": active, "configs": configs}))


def _stored(lm, name="default"):
    return json.loads(_file(lm).read_text())["configs"][name]


def _openai(**over):
    return {"provider": "openai", "model": "m", "api_key": "", "runs_on": "external",
            "timeout_s": 30, "base_url": "http://vllm-4gpu:8000/v1", **over}


def _clean(text):
    """No part of a bad key, and no escape that stands for one of its characters."""
    assert MARK not in text, text
    assert "é" not in text and "xe9" not in text, text


def _request(lm, method, url, body=None):
    r = lm.client.request(method, url, json=body)
    _clean(r.text)
    return r


def _shown(lm, name="default"):
    r = _request(lm, "GET", "/api/assistant/configs")
    assert r.status_code == 200, r.text
    return {c["name"]: c for c in r.json()["configs"]}[name]


def _chat(lm):
    return _request(lm, "POST", "/api/assistant/chat",
                    {"messages": [{"role": "user", "content": "hi"}]})


# ── a new key ────────────────────────────────────────────────────────────────

ENTRIES = [("PUT", "/api/assistant/config", {}),
           ("PUT", "/api/assistant/configs/other", {}),
           ("POST", "/api/assistant/configs", {"name": "new"}),
           ("POST", "/api/assistant/test", {}),
           ("POST", "/api/assistant/configs/test", {}),
           ("POST", "/api/assistant/configs/other/test", {})]
ENTRY_IDS = ["put-active", "put-named", "create", "test-active", "test-new", "test-named"]


@pytest.mark.parametrize("key", [ACCENTED, f"sk-{MARK}\u2013x", f"sk-{MARK}\u201d",
                                 f"sk-{MARK}\u200b", f"sk-{MARK}\u00a0x", f"é{MARK}"],
                         ids=["accent", "dash", "quote", "zero-width", "inner-nbsp", "first"])
@pytest.mark.parametrize("method,url,extra", ENTRIES, ids=ENTRY_IDS)
def test_a_key_outside_ascii_is_422_and_nothing_is_saved(lm, caplog, method, url, extra, key):
    _save_file(lm, {"default": _openai(api_key="sk-fake-old"), "other": _openai()})
    before = _file(lm).read_bytes()
    r = _request(lm, method, url, {**extra, "api_key": key})
    assert r.status_code == 422, r.text
    assert "api_key holds a character that cannot be sent" in r.json()["detail"]["message"]
    assert _file(lm).read_bytes() == before
    _clean(caplog.text)


@pytest.mark.parametrize("method,url,extra", ENTRIES, ids=ENTRY_IDS)
def test_a_bedrock_key_outside_ascii_is_422(lm, caplog, aws, method, url, extra):
    bedrock = _openai(**BEDROCK, model="m")
    del bedrock["base_url"]
    _save_file(lm, {"default": bedrock, "other": bedrock})
    before = _file(lm).read_bytes()
    r = _request(lm, method, url, {**extra, **BEDROCK, "api_key": ACCENTED})
    assert r.status_code == 422, r.text
    assert "api_key holds a character" in r.json()["detail"]["message"]
    assert _file(lm).read_bytes() == before and not aws
    _clean(caplog.text)


@pytest.mark.parametrize("sent,kept", [
    ("sk-fake !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~", None),
    ("  sk-fake  ", "sk-fake"),
    ("\u00a0sk-fake\u3000", "sk-fake"),      # str.strip() takes them
], ids=["printable-ascii", "spaces", "unicode-spaces"])
def test_a_key_that_can_be_sent_is_saved(lm, sent, kept):
    r = lm.client.put("/api/assistant/config", json={"api_key": sent})
    assert r.status_code == 200, r.text
    assert _stored(lm)["api_key"] == (sent if kept is None else kept)
    assert r.json()["api_key_set"] is True and r.json()["api_key_unusable"] is False


def test_a_request_body_that_is_not_an_object_is_not_repeated_back(lm, caplog):
    for method, url, _ in ENTRIES:
        assert _request(lm, method, url, ACCENTED).status_code == 422
    _clean(caplog.text)


# ── what counts as sendable is what the HTTP client accepts ──────────────────

def _client_accepts(value):
    """As httpx and h11 treat a header value."""
    try:
        h11.Request(method="GET", target="/",
                    headers=[("Host", "x"), ("X-Key", value.encode("ascii"))])
    except (UnicodeError, h11.LocalProtocolError):
        return False
    return True


def test_a_key_is_usable_exactly_when_both_headers_can_carry_it(lm):
    a = lm.main.assistant_api
    wrong = []
    for char in [chr(i) for i in range(0x100)] + ["\u2013", "\ud800"]:
        for key in (f"a{char}b", f"a{char}", f"{char}b"):
            x_api_key = a.providers.anthropic_headers({"api_key": key})["x-api-key"]
            expected = _client_accepts(x_api_key) and _client_accepts(f"Bearer {key}")
            if a._sendable_key(key) != expected:
                wrong.append(repr(key))
    assert not wrong


# ── a stored key that cannot be sent ─────────────────────────────────────────

BAD_KEYS = [pytest.param(k, id=i) for i, k in [
    ("accent", ACCENTED), ("surrogate", f"sk-{MARK}\ud800"), ("newline", f"sk-{MARK}\n"),
    ("trailing-space", f"sk-{MARK} "), ("trailing-tab", f"sk-{MARK}\t"),
    ("return", f"sk-{MARK}\rx"), ("nul", f"sk-{MARK}\x00x"),
    ("vertical-tab", f"sk-{MARK}\x0bx"), ("form-feed", f"sk-{MARK}\x0cx"),
    ("not-text", [MARK]),
]]


@pytest.mark.parametrize("key", BAD_KEYS)
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_stored_key_that_cannot_be_sent_is_reported_and_never_sent(lm, server, caplog,
                                                                     provider, key):
    url, heads = server
    config = _openai(provider=provider, base_url=url, api_key=key)
    _save_file(lm, {"default": config})

    r = _request(lm, "GET", "/api/assistant/config")
    assert r.status_code == 200, r.text
    for shown in (r.json(), r.json()["configs"][0], _shown(lm)):
        assert (shown["api_key_set"], shown["api_key_unusable"]) == (False, True)
    r = _request(lm, "POST", "/api/assistant/configs/default/activate")
    assert r.json()["api_key_unusable"] is True

    for url_ in ("/api/assistant/test", "/api/assistant/configs/default/test"):
        r = _request(lm, "POST", url_, {})
        assert r.status_code == 200 and "HTTP 401" in r.json()["error"], r.text
    r = _chat(lm)
    assert r.status_code == 502 and "HTTP 401" in r.json()["detail"]["message"], r.text

    assert len(heads) == 3
    for head in heads:
        assert MARK.encode() not in head
        assert b"authorization:" not in head.lower()
    assert "enter the API key again" in caplog.text
    _clean(caplog.text)
    assert _stored(lm) == config            # activate wrote the file: the key stays


@pytest.mark.parametrize("key", BAD_KEYS)
def test_a_stored_bedrock_key_that_cannot_be_sent_is_never_sent(lm, aws, caplog, key):
    bedrock = _openai(**BEDROCK, model="m", api_key=key)
    del bedrock["base_url"]
    _save_file(lm, {"default": bedrock})
    assert _shown(lm)["api_key_unusable"] is True
    why = "The stored API key cannot be used; enter it again."
    for url in ("/api/assistant/test", "/api/assistant/configs/default/test"):
        assert _request(lm, "POST", url, {}).json()["error"] == why
    r = _chat(lm)
    assert r.status_code == 502 and why in r.json()["detail"]["message"], r.text
    assert not aws
    _clean(caplog.text)


def test_a_bedrock_config_without_a_key_says_that_none_is_set(lm, aws):
    bedrock = _openai(**BEDROCK, model="m")
    del bedrock["base_url"]
    _save_file(lm, {"default": bedrock})
    r = _request(lm, "POST", "/api/assistant/test", {})
    assert r.json()["error"] == "No Bedrock API key is set for this config."
    assert not aws


@pytest.mark.parametrize("provider,key,header", [
    ("openai", " sk-fake", b"Authorization: Bearer  sk-fake"),
    ("openai", "sk-fake\x01\x7f", b"Authorization: Bearer sk-fake\x01\x7f"),
    ("openai", "sk fake\tkey", b"Authorization: Bearer sk fake\tkey"),
    ("anthropic", " \tsk-fake", b"x-api-key: sk-fake"),
], ids=["leading-space", "control-chars", "inner-space", "anthropic-leading-space"])
def test_a_stored_key_that_can_be_sent_is_sent(lm, server, provider, key, header):
    url, heads = server
    _save_file(lm, {"default": _openai(provider=provider, base_url=url, api_key=key)})
    assert (_shown(lm)["api_key_set"], _shown(lm)["api_key_unusable"]) == (True, False)
    assert _chat(lm).status_code == 502
    [head] = heads
    assert header in head.split(b"\r\n")


@pytest.mark.parametrize("name", ["default", "other"])
def test_removing_the_key_leaves_the_rest_of_the_config(lm, name):
    config = _openai(provider="anthropic", model="claude-x", api_key=ACCENTED,
                     base_url="http://vllm-4gpu:8000", timeout_s=45)
    _save_file(lm, {"default": _openai(), name: config})
    url = ("/api/assistant/config" if name == "default"
           else f"/api/assistant/configs/{name}")
    r = _request(lm, "PUT", url, {"api_key": ""})
    assert r.status_code == 200, r.text
    assert _stored(lm, name) == {**config, "api_key": ""}
    assert (_shown(lm, name)["api_key_set"], _shown(lm, name)["api_key_unusable"]) == (False, False)


def test_a_new_key_replaces_one_that_cannot_be_sent(lm):
    _save_file(lm, {"default": _openai(api_key=ACCENTED)})
    r = _request(lm, "PUT", "/api/assistant/config", {"api_key": NEW_KEY})
    assert (r.json()["api_key_set"], r.json()["api_key_unusable"]) == (True, False)
    assert _stored(lm)["api_key"] == NEW_KEY
    assert "api_key_unusable" not in _file(lm).read_text()


@pytest.mark.parametrize("key", [f"sk-{MARK}\n", f"sk-{MARK} ", ACCENTED],
                         ids=["newline", "trailing-space", "accent"])
def test_it_stays_unsent_when_the_provider_and_the_url_change(lm, server, key):
    """It is kept on disk until removed, and must not be usable anywhere else."""
    url, heads = server
    _save_file(lm, {"default": _openai(provider="anthropic", api_key=key,
                                       base_url="http://vllm-4gpu:8000")})
    r = _request(lm, "PUT", "/api/assistant/config", {"provider": "openai", "base_url": url})
    assert r.status_code == 200, r.text
    assert (r.json()["api_key_set"], r.json()["api_key_unusable"]) == (False, True)
    assert _stored(lm)["api_key"] == key
    assert _chat(lm).status_code == 502
    [head] = heads
    assert b"authorization:" not in head.lower()


def test_the_file_cannot_claim_a_key_is_unusable(lm):
    _save_file(lm, {"default": _openai(api_key_unusable=True)})
    assert _shown(lm)["api_key_unusable"] is False
