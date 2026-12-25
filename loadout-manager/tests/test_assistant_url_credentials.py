"""
The assistant's backend URL takes no userinfo, query or fragment (the key has its
own write-only field), and GET /api/assistant/config and /configs, which read-only
keys and non-admin users may call, mask them in configs saved before that rule.
"""

import json
import logging

import httpx
import pytest

from test_api_access import CADDY_IP, _client, _make_key, access, enforce  # noqa: F401

SECRET = "hunter2-do-not-serve"

BAD_URLS = [
    f"http://user:{SECRET}@10.0.0.5:8000/v1",
    f"http://{SECRET}@10.0.0.5:8000/v1",
    f"http://:{SECRET}@10.0.0.5:8000",
    "http://@10.0.0.5:8000/v1",
    f"http://10.0.0.5:8000/v1?api_key={SECRET}",
    f"http://10.0.0.5:8000?api_key={SECRET}",
    "http://10.0.0.5:8000/v1?",
    f"http://10.0.0.5:8000/v1#{SECRET}",
    "http://10.0.0.5:8000/v1#",
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_credentials_query_and_fragment_are_refused_on_every_write(lm, url):
    c = lm.client
    for response in (
        c.put("/api/assistant/config", json={"base_url": url}),
        c.post("/api/assistant/configs", json={"name": "x", "base_url": url}),
        c.put("/api/assistant/configs/default", json={"base_url": url}),
        c.post("/api/assistant/test", json={"base_url": url}),
    ):
        assert response.status_code == 422, response.text
        assert "must not contain credentials" in response.text
        assert SECRET not in response.text
    assert not lm.main.assistant_api.CONFIG_PATH.exists()


@pytest.mark.parametrize("url,saved", [
    ("http://10.0.0.5:8000", "http://10.0.0.5:8000/v1"),
    ("http://10.0.0.5:8000/proxy/a@b/v1/", "http://10.0.0.5:8000/proxy/a@b/v1"),
    ("http://[fd00::5]:8000/v1", "http://[fd00::5]:8000/v1"),
])
def test_ordinary_urls_are_unchanged(lm, url, saved):
    r = lm.client.put("/api/assistant/config", json={"base_url": url})
    assert r.status_code == 200, r.text
    assert r.json()["base_url"] == r.json()["endpoint"] == saved


# What an older version would have saved, and what a reader may see of it.
STORED = [
    ("openai", f"http://user:{SECRET}@10.0.0.5:8000/v1", "http://***@10.0.0.5:8000/v1"),
    ("openai", f"http://{SECRET}@10.0.0.5/v1", "http://***@10.0.0.5/v1"),
    ("openai", f"http://10.0.0.5:8000/v1?key={SECRET}", "http://10.0.0.5:8000/v1?***"),
    ("openai", f"http://u:{SECRET}@[fd00::5]:80/v1?k={SECRET}#{SECRET}",
     "http://***@[fd00::5]:80/v1?***#***"),
    ("anthropic", f"https://u:{SECRET}@gw.example.com", "https://***@gw.example.com"),
]


def _store(lm, provider, url):
    lm.main.assistant_api.CONFIG_PATH.write_text(json.dumps({
        "version": 2, "active": "old",
        "configs": {"old": {"provider": provider, "base_url": url, "model": "m"}}}))


@pytest.mark.parametrize("provider,url,shown", STORED)
@pytest.mark.parametrize("who", ["read-only key", "non-admin user"])
def test_saved_credentials_are_masked_for_readers(lm, enforce, who, provider, url, shown):
    _store(lm, provider, url)
    if who == "read-only key":
        from api import keys as keys_mod
        raw = _make_key(enforce, "ro")
        store = keys_mod._load_keys()
        store["ro"]["scope"] = "read-only"
        keys_mod._save_keys(store)
        client, headers = lm.client, {"X-API-Key": raw}
    else:
        client, headers = _client(lm, CADDY_IP), {"X-Authentik-Username": "alice"}

    one = client.get("/api/assistant/config", headers=headers)
    many = client.get("/api/assistant/configs", headers=headers)
    assert one.status_code == many.status_code == 200, one.text + many.text
    assert SECRET not in one.text and SECRET not in many.text
    for cfg in (one.json(), *one.json()["configs"], *many.json()["configs"]):
        assert cfg["base_url"] == cfg["endpoint"] == shown


def test_a_saved_credential_keeps_working_and_survives_other_edits(lm):
    url = f"http://user:{SECRET}@10.0.0.5:8000/v1"
    _store(lm, "openai", url)
    r = lm.client.put("/api/assistant/config", json={"model": "other"})
    assert r.status_code == 200 and SECRET not in r.text
    assert lm.main.assistant_api.load_config()["base_url"] == url


def test_the_masked_url_is_never_saved_over_the_real_one(lm):
    """The settings form sends back what it was shown: that means "unchanged", and
    must not replace the stored credential with the mask."""
    url = f"http://user:{SECRET}@10.0.0.5:8000/v1"
    _store(lm, "openai", url)
    shown = lm.client.get("/api/assistant/config").json()["base_url"]
    r = lm.client.put("/api/assistant/config", json={"base_url": shown, "model": "other"})
    assert r.status_code == 200, r.text
    assert lm.main.assistant_api.load_config()["base_url"] == url


# ── The settings form sends the shown URL back with every Save and Test ──────

KEY = "sk-fake-stored-key"


def _store_keyed(lm, provider, url, name="old"):
    lm.main.assistant_api.CONFIG_PATH.write_text(json.dumps({
        "version": 2, "active": name,
        "configs": {name: {"provider": provider, "base_url": url, "model": "m",
                           "api_key": KEY}}}))


def _serve(monkeypatch, handler):
    """Route the assistant's requests to ``handler``; returns the URLs asked for."""
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(
        *a, transport=httpx.MockTransport(record), **k))
    return seen


def _models(request):
    return httpx.Response(200, json={"data": [{"id": "m"}]})


def _form(provider, shown, **extra):
    return {"provider": provider, "base_url": shown, **extra}


@pytest.mark.parametrize("path", ["/api/assistant/config", "/api/assistant/configs/old"])
@pytest.mark.parametrize("provider,url,shown", STORED)
def test_saving_the_shown_url_back_keeps_the_stored_url_and_key(lm, path, provider, url, shown):
    _store_keyed(lm, provider, url)
    r = lm.client.put(path, json=_form(provider, shown, model="other"))
    assert r.status_code == 200, r.text
    assert SECRET not in r.text and KEY not in r.text
    saved = lm.main.assistant_api.load_config()
    assert (saved["base_url"], saved["api_key"], saved["model"]) == (url, KEY, "other")


@pytest.mark.parametrize("url,shown", [
    ("http://10.0.0.5:8000/v1?", "http://10.0.0.5:8000/v1?"),
    ("http://10.0.0.5:8000/v1#", "http://10.0.0.5:8000/v1#"),
])
def test_a_stored_url_with_an_empty_query_or_fragment_can_be_saved(lm, url, shown):
    _store_keyed(lm, "openai", url)
    r = lm.client.put("/api/assistant/config", json=_form("openai", shown, model="other"))
    assert r.status_code == 200, r.text
    assert lm.main.assistant_api.load_config()["base_url"] == url


@pytest.mark.parametrize("sent", [
    "http://***@10.0.0.6:8000/v1",       # another host
    "http://***@10.0.0.5:9000/v1",       # another port
    "http://***@10.0.0.5:8000/v2",       # another path
    "https://***@10.0.0.5:8000/v1",      # another scheme
    "http://***@10.0.0.5:8000/v1/",
    "http://***@10.0.0.5:8000/v1?***",
])
def test_an_edited_mask_is_still_refused(lm, monkeypatch, sent):
    url = f"http://user:{SECRET}@10.0.0.5:8000/v1"
    _store_keyed(lm, "openai", url)
    seen = _serve(monkeypatch, _models)
    for r in (lm.client.put("/api/assistant/config", json=_form("openai", sent)),
              lm.client.post("/api/assistant/test", json=_form("openai", sent))):
        assert r.status_code == 422, r.text
        assert SECRET not in r.text
    assert not seen
    assert lm.main.assistant_api.load_config()["base_url"] == url


def test_the_mask_does_not_carry_over_to_another_provider(lm):
    url = f"http://user:{SECRET}@10.0.0.5:8000/v1"
    _store_keyed(lm, "openai", url)
    r = lm.client.put("/api/assistant/config",
                      json=_form("anthropic", "http://***@10.0.0.5:8000/v1"))
    assert r.status_code == 422, r.text
    assert lm.main.assistant_api.load_config()["base_url"] == url


def test_the_mask_of_one_config_cannot_be_used_in_a_new_one(lm):
    _store_keyed(lm, "openai", f"http://user:{SECRET}@10.0.0.5:8000/v1")
    r = lm.client.post("/api/assistant/configs",
                       json={"name": "copy", **_form("openai", "http://***@10.0.0.5:8000/v1")})
    assert r.status_code == 422, r.text


# ── The Test button and the errors it shows ──────────────────────────────────

@pytest.mark.parametrize("path", ["/api/assistant/test", "/api/assistant/configs/old/test"])
@pytest.mark.parametrize("form", [False, True], ids=["empty body", "form"])
@pytest.mark.parametrize("provider,url,shown", STORED)
def test_the_test_route_uses_the_stored_url_and_shows_the_mask(
        lm, monkeypatch, path, form, provider, url, shown):
    _store_keyed(lm, provider, url)
    seen = _serve(monkeypatch, _models)
    r = lm.client.post(path, json=_form(provider, shown) if form else None)
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert SECRET not in r.text and KEY not in r.text
    assert r.json()["base_url"] == r.json()["endpoint"] == shown
    asked = seen[0].url
    assert asked.host == httpx.URL(url).host and asked.userinfo == httpx.URL(url).userinfo
    assert "***" not in str(asked)


def _unreachable(request):
    raise httpx.ConnectError("All connection attempts failed", request=request)


@pytest.mark.parametrize("handler", [
    _unreachable,
    lambda request: httpx.Response(500),
    lambda request: httpx.Response(200, text="not json"),
], ids=["unreachable", "http error", "bad body"])
@pytest.mark.parametrize("url", [f"http://user:{SECRET}@10.0.0.5:8000/v1",
                                 f"http://10.0.0.5:8000/v1?k={SECRET}"])
def test_test_errors_name_only_the_masked_url(lm, monkeypatch, handler, url):
    _store_keyed(lm, "openai", url)
    _serve(monkeypatch, handler)
    r = lm.client.post("/api/assistant/test")
    assert r.status_code == 200 and not r.json()["ok"], r.text
    assert "***" in r.json()["error"] and SECRET not in r.text


@pytest.mark.parametrize("model", ["m", ""], ids=["completion", "model list"])
def test_chat_errors_name_only_the_masked_url(lm, monkeypatch, model):
    _store_keyed(lm, "openai", f"http://user:{SECRET}@10.0.0.5:8000/v1")
    lm.client.put("/api/assistant/config", json={"model": model})
    _serve(monkeypatch, _unreachable)
    r = lm.client.post("/api/assistant/chat",
                       json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502, r.text
    assert "***@10.0.0.5" in r.text and SECRET not in r.text


def test_a_server_without_models_is_named_by_the_masked_url(lm, monkeypatch):
    _store_keyed(lm, "openai", f"http://user:{SECRET}@10.0.0.5:8000/v1")
    lm.client.put("/api/assistant/config", json={"model": ""})
    _serve(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))
    r = lm.client.post("/api/assistant/chat",
                       json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502, r.text
    assert "serves no models" in r.text and SECRET not in r.text


@pytest.mark.parametrize("provider,url,shown", STORED)
def test_the_request_log_does_not_hold_the_credential(lm, monkeypatch, caplog,
                                                      provider, url, shown):
    _store_keyed(lm, provider, url)
    _serve(monkeypatch, _models)
    with caplog.at_level(logging.INFO, logger="httpx"):
        assert lm.client.post("/api/assistant/test").json()["ok"]
    # the test client logs its own requests to "testserver" on the same logger
    lines = [r.getMessage() for r in caplog.records
             if r.name == "httpx" and "testserver" not in r.getMessage()]
    assert lines and all("***" in line and SECRET not in line for line in lines), lines


def test_the_request_log_keeps_ordinary_queries(lm, caplog):
    url = httpx.URL("http://prometheus:9090/api/v1/query", params={"query": 'a{p="/x"} @ 1'})
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info("HTTP Request: GET %s", url)
    assert str(url) in caplog.text
