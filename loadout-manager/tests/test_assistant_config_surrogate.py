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
    # The keys in the order the app writes them.
    return {"provider": "openai", "model": "m", "api_key": "", "runs_on": "auto",
            "timeout_s": 120, "base_url": "http://vllm-4gpu:8000/v1", **over}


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
                                     "model": "a" + LONE, "api_key": "sk-fake-" + LONE}))
    assert _get(lm)["model"] == "a\ufffd"
    # rewritten in the new shape, with the values as they were
    assert (_stored(lm)["model"], _stored(lm)["api_key"]) == ("a" + LONE, "sk-fake-" + LONE)


# ── what a write leaves on disk ──────────────────────────────────────────────
# Cleaned values are for reading. A stored one is replaced only by the request
# that changes it.

BAD = {"model": "a" + LONE, "api_key": "sk-fake-" + LONE,
       "base_url": "http://vllm-4gpu:8000/v\udc00"}


def _damaged(lm, active="default"):
    """A good config, a damaged one and a spare, written as the app writes them."""
    configs = {"default": _openai(), "old": _openai(**BAD), "spare": _openai()}
    _file(lm).write_text(json.dumps({"version": 2, "active": active, "configs": configs},
                                    indent=2))


def _entry(lm, name="old"):
    """The bytes of one config in the file."""
    data = _file(lm).read_bytes()
    start = data.index(f'    "{name}": {{'.encode())
    return data[start:data.index(b"\n    }", start)]


def _on_disk(lm, field):
    return f'"{field}": {json.dumps(BAD[field])}'.encode() in _entry(lm)


def _shown(lm, name="old"):
    return {c["name"]: c for c in _get(lm)["configs"]}[name]


@pytest.mark.parametrize("method,url,body", [
    ("POST", "/api/assistant/configs/old/activate", None),
    ("POST", "/api/assistant/configs/spare/activate", None),
    ("PUT", "/api/assistant/config", {"model": "other"}),
    ("PUT", "/api/assistant/configs/spare", {"api_key": "sk-fake-spare"}),
    ("POST", "/api/assistant/configs", {"name": "new", "activate": True}),
    ("DELETE", "/api/assistant/configs/spare", None),
], ids=["activate-it", "activate-other", "edit-active", "edit-other", "create", "delete-other"])
def test_a_write_to_another_config_leaves_the_stored_values(lm, method, url, body):
    _damaged(lm)
    before = _entry(lm)
    written = _file(lm).read_bytes()
    r = lm.client.request(method, url, json=body)
    assert r.status_code == 200, r.text
    assert "sk-fake-" not in r.text
    assert _file(lm).read_bytes() != written
    assert _entry(lm) == before
    assert _shown(lm)["api_key_set"] is False


def _form(lm, **edits):
    """What the settings form sends: every setting as shown, and no key."""
    shown = _shown(lm)
    return {**{k: shown[k] for k in ("provider", "model", "base_url", "runs_on")}, **edits}


@pytest.mark.parametrize("body", [
    lambda lm: {"timeout_s": 30},
    lambda lm: {"timeout_s": 30, "api_key": None},
    lambda lm: _form(lm, timeout_s=30),
], ids=["one-field", "null-key", "the-form"])
def test_an_edit_of_another_setting_leaves_the_stored_values(lm, body):
    _damaged(lm, active="old")
    r = _send(lm, "PUT", "/api/assistant/config", body(lm))
    assert r.status_code == 200, r.text
    assert r.json()["model"] == "a\ufffd" and r.json()["api_key_set"] is False
    assert all(_on_disk(lm, field) for field in BAD)
    assert _stored(lm, "old")["timeout_s"] == 30


@pytest.mark.parametrize("field,new", [
    ("model", "good"), ("model", ""), ("base_url", "http://vllm-4gpu:8000/v1"),
], ids=["model", "model-emptied", "base_url"])
def test_an_edited_setting_replaces_only_that_stored_value(lm, field, new):
    _damaged(lm, active="old")
    r = _send(lm, "PUT", "/api/assistant/config", _form(lm, **{field: new}))
    assert r.status_code == 200, r.text
    assert _stored(lm, "old")[field] == new
    assert all(_on_disk(lm, other) for other in BAD if other != field)


@pytest.mark.parametrize("key", ["sk-fake-new", ""], ids=["new-key", "cleared"])
def test_a_new_key_or_a_cleared_one_replaces_the_stored_key(lm, key):
    _damaged(lm)
    r = _send(lm, "PUT", "/api/assistant/configs/old", {"api_key": key})
    assert r.status_code == 200, r.text
    assert _stored(lm, "old")["api_key"] == key
    assert _shown(lm)["api_key_set"] is bool(key)
    assert _on_disk(lm, "model") and _on_disk(lm, "base_url")


@pytest.mark.parametrize("change", [
    {"base_url": "http://vllm-pair-a:8000/v1"},
    {"provider": "anthropic"},
    {"provider": "bedrock", "region": "us-east-1", "auth": "aws"},
], ids=["url", "provider", "aws-credentials"])
def test_a_key_that_cannot_be_sent_stays_until_replaced_or_cleared(lm, change):
    """A good key is dropped when the endpoint changes, so that it is not sent
    there. This one is never sent, and is the owner's to remove."""
    _damaged(lm, active="old")
    r = _send(lm, "PUT", "/api/assistant/config", change)
    assert r.status_code == 200, r.text
    assert r.json()["api_key_set"] is False
    assert _on_disk(lm, "api_key")


def test_deleting_the_damaged_config_removes_its_values(lm):
    _damaged(lm)
    assert lm.client.delete("/api/assistant/configs/old").status_code == 200
    assert b"sk-fake-" not in _file(lm).read_bytes()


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
