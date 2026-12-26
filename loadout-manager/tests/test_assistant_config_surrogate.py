"""Half a surrogate pair ("\\ud800") in a saved assistant config. No answer or
request can be encoded with it, so a write that holds one is refused, and a
config that was saved with one before can still be read and corrected."""

import json

import httpx
import pytest

LONE = "\ud800"
FAKE_KEY = "sk-fake-stored"
BEDROCK = {"provider": "bedrock", "region": "us-east-1", "auth": "api_key"}


def _send(lm, method, url, body):
    # Encoded here: the test client, too, cannot put a lone surrogate in UTF-8.
    return lm.client.request(method, url, content=json.dumps(body).encode(),
                             headers={"content-type": "application/json"})


def _get(lm, url="/api/assistant/config"):
    r = lm.client.get(url)
    assert r.status_code == 200, r.text
    return r.json()


def _file(lm):
    return lm.main.assistant_api.CONFIG_PATH


def _stored(lm, name="default"):
    return json.loads(_file(lm).read_text())["configs"][name]


def _save_file(lm, configs, active="default"):
    """A config file as an earlier version could write it."""
    _file(lm).write_text(json.dumps({"version": 2, "active": active, "configs": configs}))


def _openai(**over):
    return {"provider": "openai", "base_url": "http://vllm-4gpu:8000/v1", "model": "m",
            "api_key": "", "runs_on": "auto", "timeout_s": 120, **over}


# ── new writes are refused ───────────────────────────────────────────────────

WRITES = [
    pytest.param({"model": "a" + LONE}, "model", id="model"),
    pytest.param({"model": "\udfff"}, "model", id="low-half"),
    pytest.param({"api_key": "sk-fake-" + LONE}, "api_key", id="api_key"),
    pytest.param({"base_url": "http://vllm-4gpu:8000/v" + LONE}, "base_url", id="base_url"),
    pytest.param({"runs_on": "external" + LONE}, "runs_on", id="runs_on"),
    pytest.param({**BEDROCK, "region": "us-east-1" + LONE}, "region", id="region"),
    pytest.param({**BEDROCK, "auth": "aws" + LONE}, "auth", id="auth"),
    pytest.param({**BEDROCK, "model": "m" + LONE}, "model", id="bedrock-model"),
    pytest.param({"provider": "openai" + LONE}, "provider", id="provider"),
    pytest.param({"ex" + LONE: 1}, "unknown setting", id="unknown-key"),
]


@pytest.mark.parametrize("update,named", WRITES)
@pytest.mark.parametrize("method,url,extra", [
    ("PUT", "/api/assistant/config", {}),
    ("PUT", "/api/assistant/configs/default", {}),
    ("POST", "/api/assistant/configs", {"name": "new"}),
    ("POST", "/api/assistant/test", {}),
    ("POST", "/api/assistant/configs/test", {}),
    ("POST", "/api/assistant/configs/default/test", {}),
], ids=["put-active", "put-named", "create", "test-active", "test-new", "test-named"])
def test_a_surrogate_in_a_setting_is_422_and_nothing_is_saved(lm, method, url, extra,
                                                              update, named):
    _save_file(lm, {"default": _openai(api_key=FAKE_KEY)})
    before = _file(lm).read_bytes()
    r = _send(lm, method, url, {**extra, **update})
    assert r.status_code == 422, r.text
    assert named in r.json()["detail"]["message"]
    assert "sk-fake" not in r.text
    assert _file(lm).read_bytes() == before
    assert _get(lm)["model"] == "m"


def test_a_surrogate_in_a_new_configs_name_is_422(lm):
    r = _send(lm, "POST", "/api/assistant/configs", {"name": "a" + LONE})
    assert r.status_code == 422, r.text


def test_a_whole_surrogate_pair_is_an_ordinary_character(lm):
    r = _send(lm, "PUT", "/api/assistant/config", {"model": "m \U0001F600"})
    assert r.status_code == 200, r.text
    assert _get(lm)["model"] == "m \U0001F600"


# ── a config saved before ────────────────────────────────────────────────────

def test_a_stored_config_with_surrogates_can_be_read_and_corrected(lm):
    _save_file(lm, {"default": _openai(model="a" + LONE, api_key="sk-fake-" + LONE,
                                       base_url="http://vllm-4gpu:8000/v\udc00")})
    for url in ("/api/assistant/config", "/api/assistant/configs"):
        r = lm.client.get(url)
        assert r.status_code == 200, r.text
        assert "sk-fake" not in r.text
    shown = _get(lm)
    assert shown["model"] == "a\ufffd"
    assert shown["base_url"] == "http://vllm-4gpu:8000/v\ufffd"
    # a key that cannot be sent is no key: the form says so and asks for one
    assert shown["api_key_set"] is False
    assert shown["self"]["service"] == "vllm-4gpu"

    r = _send(lm, "PUT", "/api/assistant/config",
              {"provider": "openai", "model": "good", "base_url": "http://vllm-4gpu:8000/v1",
               "runs_on": "auto", "api_key": "sk-fake-new"})
    assert r.status_code == 200, r.text
    assert r.json()["model"] == "good" and r.json()["api_key_set"] is True
    saved = _stored(lm)
    assert (saved["model"], saved["base_url"], saved["api_key"]) == (
        "good", "http://vllm-4gpu:8000/v1", "sk-fake-new")


def test_correcting_one_field_keeps_the_stored_key(lm):
    _save_file(lm, {"default": _openai(model="a" + LONE, api_key=FAKE_KEY)})
    assert _get(lm)["api_key_set"] is True
    r = _send(lm, "PUT", "/api/assistant/config", {"model": "good"})
    assert r.status_code == 200, r.text
    assert (_stored(lm)["model"], _stored(lm)["api_key"]) == ("good", FAKE_KEY)


def test_a_bad_config_that_is_not_active_does_not_block_the_others(lm):
    _save_file(lm, {"default": _openai(), "old": _openai(model="a" + LONE)})
    configs = {c["name"]: c for c in _get(lm)["configs"]}
    assert configs["old"]["model"] == "a\ufffd" and configs["default"]["model"] == "m"
    r = _send(lm, "PUT", "/api/assistant/configs/old", {"model": "good"})
    assert r.status_code == 200, r.text
    assert _stored(lm, "old")["model"] == "good"


@pytest.mark.parametrize("field", ["region", "auth", "runs_on"])
def test_a_surrogate_in_any_other_stored_setting_can_be_corrected(lm, field):
    """These could only be written by hand: every earlier write refused them."""
    good = {**BEDROCK, "model": "", "api_key": "", "runs_on": "auto", "timeout_s": 120}
    _save_file(lm, {"default": {**good, field: good[field] + LONE}})
    assert _get(lm)[field] == good[field] + "\ufffd"
    r = _send(lm, "PUT", "/api/assistant/config", {field: good[field]})
    assert r.status_code == 200, r.text
    assert _stored(lm)[field] == good[field]


def test_a_flat_file_with_a_surrogate_is_migrated_and_readable(lm):
    _file(lm).write_text(json.dumps({"base_url": "http://vllm-4gpu:8000/v1",
                                     "model": "a" + LONE}))
    assert _get(lm)["model"] == "a\ufffd"
    assert _stored(lm)["model"] == "a\ufffd"
    # the backup is the file as it was
    backup = _file(lm).with_name("assistant.json.v1.bak")
    assert json.loads(backup.read_text())["model"] == "a" + LONE


def test_a_chat_with_a_stored_surrogate_key_sends_no_key_and_says_why(lm, monkeypatch, caplog):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    _save_file(lm, {"default": _openai(model="a" + LONE, api_key="sk-fake-" + LONE)})
    r = _send(lm, "POST", "/api/assistant/chat",
              {"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    [request] = sent
    assert "authorization" not in request.headers
    assert json.loads(request.content)["model"] == "a\ufffd"
    assert "enter the API key again" in caplog.text
    assert "sk-fake" not in caplog.text
