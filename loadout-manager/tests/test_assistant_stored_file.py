"""assistant.json as another version or a hand edit can leave it.

A file from a newer version (a store version this code does not know) is never
written over, nor read: 409, file unchanged. A stored setting of the wrong type
(`base_url: 7`, `runs_on: [1]`, `timeout_s: NaN`) is reported by name, never by
value, shown as its default, kept in the file until a PUT sets that field, and
makes the config unusable (nothing is sent with it) until then."""

import json

import httpx
import pytest

FAKE_KEY = "sk-fake-stored"
GOOD_URL = "http://127.0.0.1:8000/v1"


def _file(lm):
    return lm.main.assistant_api.CONFIG_PATH


def _write(lm, store):
    _file(lm).write_text(json.dumps(store))       # NaN is written as NaN


def _stored(lm, name="default"):
    return json.loads(_file(lm).read_text())["configs"][name]


def _openai(**over):
    return {"provider": "openai", "model": "m", "api_key": FAKE_KEY, "runs_on": "external",
            "timeout_s": 30, "base_url": GOOD_URL, **over}


@pytest.fixture
def sent(monkeypatch):
    """Every request the assistant makes: none may leave this machine."""
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    return requests


# ── A6: a file from a newer version ──────────────────────────────────────────

NEWER = {"version": 3, "active": "default", "future_setting": {"x": 1},
         "configs": {"default": {**_openai(), "future_field": "kept"},
                     "other": _openai(model="n")}}

REQUESTS = [("GET", "/api/assistant/config", None),
            ("GET", "/api/assistant/configs", None),
            ("PUT", "/api/assistant/config", {"model": "x"}),
            ("PUT", "/api/assistant/configs/other", {"model": "x"}),
            ("POST", "/api/assistant/configs", {"name": "new"}),
            ("POST", "/api/assistant/configs/other/activate", None),
            ("DELETE", "/api/assistant/configs/other", None),
            ("POST", "/api/assistant/test", {}),
            ("POST", "/api/assistant/chat", {"messages": [{"role": "user", "content": "hi"}]})]


@pytest.mark.parametrize("method,url,body", REQUESTS,
                         ids=[f"{m} {u}" for m, u, _ in REQUESTS])
def test_a_file_from_a_newer_version_is_409_and_left_as_it_is(lm, sent, method, url, body):
    _write(lm, NEWER)
    before = _file(lm).read_bytes()
    r = lm.client.request(method, url, json=body)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["message"] == lm.main.assistant_api.NEWER_FILE
    assert "newer version" in r.json()["detail"]["message"]
    assert _file(lm).read_bytes() == before
    assert not sent
    assert not list(_file(lm).parent.glob("assistant.json.*"))   # no temp file left


def test_the_current_version_is_still_read_and_saved(lm):
    _write(lm, {**NEWER, "version": 2})
    r = lm.client.put("/api/assistant/config", json={"model": "x"})
    assert r.status_code == 200, r.text
    assert json.loads(_file(lm).read_text())["version"] == 2


@pytest.mark.parametrize("version", ["3", 2.5, True, None])
def test_a_version_that_is_not_a_number_is_not_written_over(lm, version):
    _write(lm, {**NEWER, "version": version})
    before = _file(lm).read_bytes()
    assert lm.client.get("/api/assistant/config").status_code == 503
    assert lm.client.put("/api/assistant/config", json={"model": "x"}).status_code == 503
    assert _file(lm).read_bytes() == before


# ── A10: a stored setting of the wrong type ──────────────────────────────────

BAD = [("base_url", 7, GOOD_URL),
       ("runs_on", [1], "external"),
       ("timeout_s", float("nan"), 60),
       ("model", {"a": 1}, "m2")]


def _problem(a, field):
    return {"field": field, "kind": "invalid", "message": a.field_problem(field)}


@pytest.mark.parametrize("field,bad,good", BAD, ids=[f for f, _, _ in BAD])
def test_a_bad_setting_is_listed_and_get_answers(lm, field, bad, good):
    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(**{field: bad})}})
    r = lm.client.get("/api/assistant/config")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["problems"] == [_problem(a, field)]
    assert body[field] == a.default_config("openai")[field]
    assert repr(bad) not in json.dumps(body["problems"])
    r = lm.client.get("/api/assistant/configs")
    assert r.status_code == 200, r.text
    assert r.json()["configs"][0]["problems"] == [_problem(a, field)]


@pytest.mark.parametrize("field,bad,good", BAD, ids=[f for f, _, _ in BAD])
def test_a_put_of_another_setting_keeps_the_bad_one_and_its_problem(lm, field, bad, good):
    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(**{field: bad})}})
    other = {"api_key": "sk-fake-new"}
    r = lm.client.put("/api/assistant/config", json=other)
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == [_problem(a, field)]
    kept = _stored(lm)[field]
    assert kept == bad or (field == "timeout_s" and kept != kept)    # NaN != NaN


@pytest.mark.parametrize("field,bad,good", BAD, ids=[f for f, _, _ in BAD])
def test_a_put_of_the_field_repairs_it(lm, field, bad, good):
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(**{field: bad})}})
    r = lm.client.put("/api/assistant/config", json={field: good})
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == []
    assert r.json()[field] == good
    assert _stored(lm)[field] == good
    assert lm.client.get("/api/assistant/config").json()["problems"] == []


def test_a_put_of_the_shown_default_repairs_it_too(lm):
    """The settings form sends back what it shows: the default in place of the bad value."""
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(timeout_s=float("nan"))}})
    shown = lm.client.get("/api/assistant/config").json()["timeout_s"]
    r = lm.client.put("/api/assistant/config", json={"timeout_s": shown})
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == [] and _stored(lm)["timeout_s"] == shown


def test_a_named_config_with_a_bad_setting_can_be_repaired(lm):
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(), "other": _openai(base_url=7)}})
    r = lm.client.put("/api/assistant/configs/other", json={"base_url": GOOD_URL})
    assert r.status_code == 200, r.text
    assert _stored(lm, "other")["base_url"] == GOOD_URL


@pytest.mark.parametrize("field,bad,good", BAD, ids=[f for f, _, _ in BAD])
def test_usable_is_false_with_a_bad_setting(lm, field, bad, good):
    a = lm.main.assistant_api
    stored = _openai(**{field: bad})
    assert a._usable(_openai()) is True
    assert a._usable(stored) is False
    assert a._usable(a._readable(stored)) is False        # its defaults are not used either


def test_a_config_with_a_bad_setting_sends_nothing(lm, sent):
    """The default shown in place of a bad base_url is not where its key belongs."""
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(base_url=7)}})
    r = lm.client.post("/api/assistant/test", json={})
    assert r.status_code == 200 and r.json()["ok"] is False, r.text
    assert r.json()["error"] == lm.main.assistant_api.NOT_USABLE
    r = lm.client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502, r.text
    assert not sent
    # A Test of the form with the setting fixed is tried (no stored key: the endpoint changed).
    r = lm.client.post("/api/assistant/test", json={"base_url": GOOD_URL})
    assert r.json()["ok"] is True, r.text
    assert sent and "authorization" not in sent[0].headers


# ── a stored key while a setting it is bound to is invalid ───────────────────
#
# What is shown in place of an invalid base_url, region or auth is a default,
# not the stored value: no update keeps the stored key unless it sends one.

NEW_KEY = "sk-fake-new"


def _provider_cfg(provider):
    return _openai(provider=provider, base_url=7)


def _default_url(lm, provider):
    return lm.main.assistant_api.default_config(provider)["base_url"]


def _key_headers(request):
    return [request.headers.get("authorization", ""), request.headers.get("x-api-key", "")]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_save_of_the_shown_default_url_does_not_keep_the_stored_key(lm, provider):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _provider_cfg(provider)}})
    shown = lm.client.get("/api/assistant/config").json()
    assert shown["base_url"] == _default_url(lm, provider) and shown["api_key_set"] is True
    r = lm.client.put("/api/assistant/config", json={"base_url": shown["base_url"], "model": "m"})
    assert r.status_code == 200, r.text
    assert r.json()["api_key_set"] is False and r.json()["problems"] == []
    assert _stored(lm)["api_key"] == ""


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_save_with_a_key_in_the_request_keeps_that_key(lm, provider):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _provider_cfg(provider)}})
    r = lm.client.put("/api/assistant/config",
                      json={"base_url": _default_url(lm, provider), "api_key": NEW_KEY})
    assert r.status_code == 200, r.text
    assert r.json()["api_key_set"] is True
    assert _stored(lm)["api_key"] == NEW_KEY


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_save_of_another_setting_does_not_keep_the_stored_key(lm, provider):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _provider_cfg(provider)}})
    r = lm.client.put("/api/assistant/config", json={"model": "x"})
    assert r.status_code == 200, r.text
    assert _stored(lm)["api_key"] == "" and _stored(lm)["base_url"] == 7


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_key_saved_before_the_repair_does_not_survive_it_unless_sent_again(lm, provider):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _provider_cfg(provider)}})
    assert lm.client.put("/api/assistant/config", json={"api_key": NEW_KEY}).status_code == 200
    assert _stored(lm)["api_key"] == NEW_KEY and _stored(lm)["base_url"] == 7
    r = lm.client.put("/api/assistant/config", json={"base_url": _default_url(lm, provider)})
    assert r.status_code == 200, r.text
    assert _stored(lm)["api_key"] == "" and r.json()["api_key_set"] is False


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_test_of_the_shown_default_url_does_not_use_the_stored_key(lm, sent, provider):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _provider_cfg(provider)}})
    lm.client.post("/api/assistant/test", json={"base_url": _default_url(lm, provider)})
    assert all(FAKE_KEY not in h for req in sent for h in _key_headers(req))
    sent.clear()
    r = lm.client.post("/api/assistant/test",
                       json={"base_url": _default_url(lm, provider), "api_key": NEW_KEY})
    assert r.json()["ok"] is True, r.text
    assert sent and any(NEW_KEY in h for h in _key_headers(sent[0]))
    assert all(FAKE_KEY not in h for req in sent for h in _key_headers(req))
    assert _stored(lm)["api_key"] == FAKE_KEY          # a Test saves nothing


BEDROCK_BAD_AUTH = {"provider": "bedrock", "region": "us-east-1", "auth": 5, "model": "m",
                    "api_key": FAKE_KEY, "runs_on": "auto", "timeout_s": 120}


def test_bedrock_with_an_invalid_auth_lists_it_and_keeps_no_key_unless_sent(lm):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": BEDROCK_BAD_AUTH}})
    shown = lm.client.get("/api/assistant/config").json()
    assert shown["auth"] == "aws"
    assert [p["field"] for p in shown["problems"]] == ["auth"]
    r = lm.client.put("/api/assistant/config", json={"model": "y"})
    assert r.status_code == 200, r.text
    assert _stored(lm)["api_key"] == "" and _stored(lm)["auth"] == 5


def test_bedrock_with_an_invalid_auth_is_repaired_with_a_key_in_the_request(lm):
    _write(lm, {"version": 2, "active": "default", "configs": {"default": BEDROCK_BAD_AUTH}})
    r = lm.client.put("/api/assistant/config", json={"auth": "api_key", "api_key": NEW_KEY})
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == [] and r.json()["api_key_set"] is True
    assert _stored(lm)["auth"] == "api_key" and _stored(lm)["api_key"] == NEW_KEY


def test_a_save_that_runs_during_another_is_not_written_over(lm, monkeypatch):
    """Read, merge and write are one step: a second save waits for the first."""
    import threading
    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default",
                "configs": {"default": _openai(base_url=7)}})
    real_check = a.check_target
    other = {}

    def save_other():
        other["result"] = a.save_config({"model": "from-other"}, [])

    def check_and_race(url):
        t = threading.Thread(target=save_other)
        t.start()
        t.join(0.5)                 # without the lock it finishes here
        other["thread"] = t
        real_check(url)

    monkeypatch.setattr(a, "check_target", check_and_race)
    a.save_config({"base_url": GOOD_URL}, [])
    other["thread"].join(5)
    assert not other["thread"].is_alive()
    stored = _stored(lm)
    assert stored["base_url"] == GOOD_URL and stored["model"] == "from-other"


# ── a setting the key is bound to that the file lacks ────────────────────────

@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("how", ["removed", "misspelled"])
def test_a_missing_base_url_is_listed_and_the_stored_key_is_not_kept(lm, provider, how):
    a = lm.main.assistant_api
    cfg = _openai(provider=provider)
    url = cfg.pop("base_url")
    if how == "misspelled":
        cfg["base_ur1"] = url
    _write(lm, {"version": 2, "active": "default", "configs": {"default": cfg}})
    shown = lm.client.get("/api/assistant/config").json()
    assert shown["base_url"] == _default_url(lm, provider)
    assert shown["problems"] == [{"field": "base_url", "kind": "missing",
                                  "message": a.missing_problem("base_url")}]
    assert a._usable(cfg) is False
    r = lm.client.put("/api/assistant/config", json={"base_url": shown["base_url"]})
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == [] and r.json()["api_key_set"] is False
    assert _stored(lm)["api_key"] == "" and _stored(lm)["base_url"] == shown["base_url"]


def test_a_missing_base_url_is_repaired_with_a_key_in_the_request(lm):
    cfg = _openai()
    del cfg["base_url"]
    _write(lm, {"version": 2, "active": "default", "configs": {"default": cfg}})
    r = lm.client.put("/api/assistant/config", json={"base_url": GOOD_URL, "api_key": NEW_KEY})
    assert r.status_code == 200, r.text
    assert _stored(lm)["api_key"] == NEW_KEY and r.json()["problems"] == []


def test_a_bedrock_config_without_auth_lists_it(lm):
    cfg = {k: v for k, v in BEDROCK_BAD_AUTH.items() if k != "auth"}
    _write(lm, {"version": 2, "active": "default", "configs": {"default": cfg}})
    shown = lm.client.get("/api/assistant/config").json()
    assert [p["field"] for p in shown["problems"]] == ["auth"]
    assert lm.client.put("/api/assistant/config", json={"model": "y"}).status_code == 200
    assert _stored(lm)["api_key"] == ""


# ── a slow name lookup does not hold up the server ───────────────────────────

def test_a_save_with_a_slow_lookup_does_not_block_chat_or_health(lm, monkeypatch):
    """The address check (DNS) runs outside the store lock, and the async routes
    read the store off the event loop: other requests keep being answered."""
    import asyncio
    import time

    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _openai()}})
    slow = 1.5

    def slow_resolve(host, port):
        time.sleep(slow)
        return []

    async def fake_chat(*args, **kwargs):
        return {"reply": "ok", "actions": [], "proposals": [], "model": "m", "self": {}}

    monkeypatch.setattr(a, "_resolve", slow_resolve)
    monkeypatch.setattr(a, "chat", fake_chat)

    async def run():
        gaps = []
        done = asyncio.Event()

        async def tick():
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        transport = httpx.ASGITransport(app=lm.main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            ticker = asyncio.create_task(tick())
            save = asyncio.create_task(
                c.put("/api/assistant/config", json={"base_url": "http://slow-host:8000/v1"}))
            await asyncio.sleep(0.3)            # the save is in its lookup now
            started = time.monotonic()
            chat = await c.post("/api/assistant/chat",
                                json={"messages": [{"role": "user", "content": "hi"}]})
            health = await c.get("/health")
            answered = time.monotonic() - started
            saved = await save
            done.set()
            await ticker
        return gaps, answered, chat, health, saved

    gaps, answered, chat, health, saved = asyncio.run(run())
    assert saved.status_code == 200, saved.text
    assert chat.status_code == 200, chat.text
    assert health.status_code == 200, health.text
    assert answered < slow / 2, answered
    assert max(gaps) < slow / 2, max(gaps)
    assert _stored(lm)["base_url"] == "http://slow-host:8000/v1"


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_missing_base_url_stays_missing_after_a_save_of_another_setting(lm, provider):
    cfg = _openai(provider=provider)
    cfg["base_ur1"] = cfg.pop("base_url")
    _write(lm, {"version": 2, "active": "default", "configs": {"default": cfg}})
    r = lm.client.put("/api/assistant/config", json={"timeout_s": 60})
    assert r.status_code == 200, r.text
    assert [p["field"] for p in r.json()["problems"]] == ["base_url"]
    assert "base_url" not in _stored(lm) and _stored(lm)["timeout_s"] == 60
    assert lm.client.get("/api/assistant/config").json()["problems"][0]["kind"] == "missing"


# ── what the lookup outside the lock must not change ─────────────────────────

def _slow_resolver(a, monkeypatch, seconds, calls=None):
    import time

    def resolve(host, port):
        if calls is not None:
            calls.append(host)
        time.sleep(seconds)
        return []
    monkeypatch.setattr(a, "_resolve", resolve)


def test_an_activation_during_the_lookup_does_not_move_the_save(lm, monkeypatch):
    """The save goes to the config that was active when it began."""
    import threading
    import time
    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "d",
                "configs": {"d": _openai(), "e": _openai(model="e-model", api_key="sk-fake-e")}})
    _slow_resolver(a, monkeypatch, 1.0)
    result = {}

    def save():
        result["r"] = lm.client.put("/api/assistant/config",
                                    json={"base_url": "http://slow-host:8000/v1"})

    t = threading.Thread(target=save)
    t.start()
    time.sleep(0.3)                     # the save is in its lookup now
    assert lm.client.post("/api/assistant/configs/e/activate").status_code == 200
    t.join(10)
    assert result["r"].status_code == 200, result["r"].text
    assert result["r"].json()["name"] == "d"
    assert _stored(lm, "d")["base_url"] == "http://slow-host:8000/v1"
    assert _stored(lm, "e") == _openai(model="e-model", api_key="sk-fake-e")


def test_a_save_looks_the_address_up_once(lm, monkeypatch):
    """Checked before the lock, and not again under it when it is the same."""
    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _openai()}})
    calls = []
    _slow_resolver(a, monkeypatch, 0, calls)
    r = lm.client.put("/api/assistant/config", json={"base_url": "http://slow-host:8000/v1"})
    assert r.status_code == 200, r.text
    assert calls == ["slow-host"]


def test_chat_and_confirm_do_not_wait_for_the_store_lock_on_the_event_loop(lm, monkeypatch):
    """While another thread holds the store lock, the loop keeps running."""
    import asyncio
    import threading
    import time

    a = lm.main.assistant_api
    _write(lm, {"version": 2, "active": "default", "configs": {"default": _openai()}})

    async def fake_chat(*args, **kwargs):
        return {"reply": "ok", "actions": [], "proposals": [], "model": "m", "self": {}}

    monkeypatch.setattr(a, "chat", fake_chat)
    monkeypatch.setattr(a, "switch_refusal", lambda *args: "refused in this test")
    pid = a.create_proposal("stop", None, "stop all")["id"]
    held = 1.0
    holding = threading.Event()

    def hold_lock():
        with a._store_lock:
            holding.set()
            time.sleep(held)

    async def run():
        gaps = []
        done = asyncio.Event()

        async def tick():
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        transport = httpx.ASGITransport(app=lm.main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            holder = threading.Thread(target=hold_lock)
            holder.start()
            await asyncio.to_thread(holding.wait)
            ticker = asyncio.create_task(tick())
            chat, confirm = await asyncio.gather(
                c.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "hi"}]}),
                c.post("/api/assistant/confirm", json={"id": pid}))
            done.set()
            await ticker
            await asyncio.to_thread(holder.join)
        return gaps, chat, confirm

    gaps, chat, confirm = asyncio.run(run())
    assert chat.status_code == 200, chat.text
    assert confirm.status_code == 409, confirm.text
    assert max(gaps) < held / 2, max(gaps)
