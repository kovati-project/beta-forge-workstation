"""
The assistant's backend URL takes no userinfo, query or fragment (the key has its
own write-only field), and GET /api/assistant/config and /configs, which read-only
keys and non-admin users may call, mask them in configs saved before that rule.
"""

import json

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


def test_the_masked_url_cannot_be_saved_over_the_real_one(lm):
    """The settings form sends back what it was shown: that must be refused, not
    silently replace the stored credential with the mask."""
    url = f"http://user:{SECRET}@10.0.0.5:8000/v1"
    _store(lm, "openai", url)
    shown = lm.client.get("/api/assistant/config").json()["base_url"]
    r = lm.client.put("/api/assistant/config", json={"base_url": shown, "model": "other"})
    assert r.status_code == 422
    assert lm.main.assistant_api.load_config()["base_url"] == url
