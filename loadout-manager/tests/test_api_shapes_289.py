"""
One error body, one alert-routing shape, real 503s (#289, #361; owner decision
2026-12-25).

* Every error response is {"detail": {"message": str, "errors": [...]?}}:
  HTTPException with a string or a dict, request validation (422), an unknown
  route (404), the access middleware's 401/403, an unhandled exception (500).
* GET /api/operations/alert-routing returns what PATCH accepts: full receiver
  objects, credentials masked; PATCH puts a masked value back from the stored
  config, so GET -> PATCH (same body) -> GET is a no-op.
* "Cannot be read right now" is a 503 with that body, not 200
  {"available": false} (and /api/services without Docker is 503, not {}).
"""

import itertools
import logging
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from test_mutating_endpoints import am, FakeAlertmanager, GOOD_ROUTE  # noqa: F401  (fixture)
from test_api_access import access, enforce  # noqa: F401  (fixtures)
from test_alert_notify import notify, anyio_backend  # noqa: F401  (fixtures)


@pytest.fixture
def errors(main_module):
    """api.errors, imported only after conftest has stubbed pynvml/docker and
    redirected the host paths (a module-level `from api import ...` here would
    import every router at collection time, before that)."""
    from api import errors as module
    return module


def _is_error_shape(body, message=None):
    assert set(body) == {"detail"}, body
    detail = body["detail"]
    assert isinstance(detail, dict) and isinstance(detail.get("message"), str) and detail["message"]
    if "errors" in detail:
        assert isinstance(detail["errors"], list)
    if message is not None:
        assert detail["message"] == message
    return detail


# ── the handlers, on a bare app ──────────────────────────────────────────────

class Item(BaseModel):
    name: str
    count: int


@pytest.fixture
def bare(errors):
    app = FastAPI()
    errors.install(app)

    @app.get("/string")
    def string():
        raise HTTPException(409, "already running")

    @app.get("/dict")
    def as_dict():
        raise HTTPException(422, {"message": "Invalid loadout", "errors": ["a", "b"]})

    @app.get("/dict-extra")
    def dict_extra():
        raise HTTPException(503, {"authentik": "unreachable", "message": "Authentik is unreachable"})

    @app.get("/errors-only")
    def errors_only():
        raise HTTPException(400, {"errors": ["x is wrong"]})

    @app.get("/no-detail")
    def no_detail():
        raise HTTPException(404)

    @app.get("/headers")
    def headers():
        raise HTTPException(401, "no", headers={"WWW-Authenticate": "Bearer"})

    @app.post("/items")
    def items(item: Item, n: int = 1):
        return item

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret path /compose/.env")

    @app.get("/down")
    def down():
        raise errors.unavailable("Prometheus timed out")

    return TestClient(app, raise_server_exceptions=False)


def test_string_detail_becomes_message(bare):
    r = bare.get("/string")
    assert r.status_code == 409
    assert r.json() == {"detail": {"message": "already running"}}


def test_dict_detail_keeps_message_and_errors(bare):
    r = bare.get("/dict")
    assert r.status_code == 422
    assert r.json() == {"detail": {"message": "Invalid loadout", "errors": ["a", "b"]}}


def test_route_specific_fields_stay_next_to_message(bare):
    r = bare.get("/dict-extra")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "Authentik is unreachable", "authentik": "unreachable"}}


def test_dict_without_message_gets_one(bare):
    assert _is_error_shape(bare.get("/errors-only").json(), "x is wrong")["errors"] == ["x is wrong"]
    assert _is_error_shape(bare.get("/no-detail").json(), "Not Found")


def test_exception_headers_are_kept(bare):
    r = bare.get("/headers")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    _is_error_shape(r.json(), "no")


def test_validation_error_is_422_with_message_and_errors(bare):
    r = bare.post("/items", params={"n": "x"}, json={"name": "a"})
    assert r.status_code == 422
    detail = _is_error_shape(r.json())
    # the same "field: message" text the UI used to build from the raw list
    assert "count: Field required" in detail["message"]
    assert "n: Input should be a valid integer" in detail["message"]
    assert {tuple(e["loc"]) for e in detail["errors"]} == {("body", "count"), ("query", "n")}


def test_unknown_route_and_method(bare):
    r = bare.get("/nope")
    assert r.status_code == 404 and r.json() == {"detail": {"message": "Not Found"}}
    r = bare.delete("/string")
    assert r.status_code == 405 and _is_error_shape(r.json(), "Method Not Allowed")


def test_unhandled_exception_is_a_fixed_500(bare, caplog, errors):
    with caplog.at_level(logging.ERROR, logger="api.errors"):
        r = bare.get("/boom")
    assert r.status_code == 500
    assert r.json() == {"detail": {"message": errors.INTERNAL_ERROR_MESSAGE}}
    assert "/compose" not in r.text


def test_unavailable_helper_is_503(bare):
    r = bare.get("/down")
    assert r.status_code == 503 and r.json() == {"detail": {"message": "Prometheus timed out"}}


def test_normalize_detail_forms(errors):
    assert errors.normalize_detail("x", 400) == {"message": "x"}
    assert errors.normalize_detail("", 400) == {"message": "Bad Request"}
    assert errors.normalize_detail(None, 503) == {"message": "Service Unavailable"}
    assert errors.normalize_detail([{"loc": ["body", "a"], "msg": "bad"}], 422) == {
        "message": "a: bad", "errors": [{"loc": ["body", "a"], "msg": "bad"}]}
    assert errors.normalize_detail({"message": "m", "errors": "one"}, 422) == {"message": "m", "errors": ["one"]}


# ── the real app ─────────────────────────────────────────────────────────────

def test_app_string_http_exception_has_the_shape(lm):
    r = lm.client.post("/activate/no-such-profile")
    assert r.status_code == 404
    _is_error_shape(r.json(), "Profile 'no-such-profile' not found")


def test_app_validation_error_has_the_shape(lm):
    r = lm.client.get("/api/traces", params={"limit": "lots"})
    assert r.status_code == 422
    detail = _is_error_shape(r.json())
    assert detail["message"].startswith("limit: ") and detail["errors"][0]["loc"] == ["query", "limit"]


def test_app_unknown_route_has_the_shape(lm):
    r = lm.client.get("/api/no-such-thing")
    assert r.status_code == 404 and r.json() == {"detail": {"message": "Not Found"}}


def test_access_middleware_answers_have_the_shape(lm, enforce):
    # CSRF (always on) and 401 with enforcement on are built outside the handlers.
    r = lm.client.post("/stop", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "is not allowed" in _is_error_shape(r.json())["message"]
    r = TestClient(lm.main.app, client=("192.0.2.10", 50000)).get("/api/keys")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert _is_error_shape(r.json())["message"].startswith("Authentication required")


# ── alert routing: GET returns what PATCH accepts ───────────────────────────

NTFY = "https://ntfy.sh/private-topic-9f3a"
SMTP_PASSWORD = "smtp-pass-9f3a"


@pytest.fixture
def am_secrets(am):
    """The repo's alertmanager.yml plus a receiver that holds two credentials."""
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({
        "name": "phone",
        "webhook_configs": [{"url": NTFY, "send_resolved": True}],
        "email_configs": [{"to": "me@example.com", "auth_password": SMTP_PASSWORD}],
    })
    config["route"]["routes"].append({"matchers": ["severity = critical"], "receiver": "phone"})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    am.stored = config
    return am


def test_get_returns_full_receivers_with_secrets_masked(am_secrets):
    r = am_secrets.client.get("/api/operations/alert-routing")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"route", "receivers", "inhibit_rules", "config_path"}
    by_name = {rc["name"]: rc for rc in body["receivers"]}
    assert set(by_name) == {"log-only", "critical-gpu", "critical-all", "training", "phone"}
    phone = by_name["phone"]
    # a URL keeps its scheme and host; the path (the ntfy topic) is the secret
    assert phone["webhook_configs"][0] == {"url": "https://ntfy.sh/••••••", "send_resolved": True}
    assert phone["email_configs"][0] == {"to": "me@example.com", "auth_password": "••••••"}
    assert NTFY not in r.text and SMTP_PASSWORD not in r.text
    # Not a secret: a path to a file Alertmanager reads, kept as is.
    in_app = by_name["log-only"]["webhook_configs"][0]
    assert in_app["url"] == "http://loadout-manager:8800/••••••"
    assert in_app["http_config"]["authorization"] == {
        "type": "Bearer", "credentials_file": "/tmp/webhook-token"}
    assert body["route"] == am_secrets.stored["route"]
    assert body["inhibit_rules"] == am_secrets.stored["inhibit_rules"]


def test_get_patch_get_round_trip_is_a_no_op(am_secrets):
    first = am_secrets.client.get("/api/operations/alert-routing").json()
    r = am_secrets.client.patch("/api/operations/alert-routing", json=first)
    assert r.status_code == 200, r.text
    assert am_secrets.fake.calls == [("POST", "/-/reload")]
    assert am_secrets.client.get("/api/operations/alert-routing").json() == first
    saved = yaml.safe_load(am_secrets.path.read_text())
    # the real credentials are still in the file, not the mask
    assert saved["receivers"] == am_secrets.stored["receivers"]
    assert saved["route"] == am_secrets.stored["route"]
    assert saved["global"] == am_secrets.stored["global"]


def test_patch_can_change_one_entry_and_keep_the_others_secrets(am_secrets):
    body = am_secrets.client.get("/api/operations/alert-routing").json()
    phone = next(rc for rc in body["receivers"] if rc["name"] == "phone")
    phone["email_configs"][0]["to"] = "other@example.com"
    phone["email_configs"][0]["auth_password"] = "new-pass"
    assert am_secrets.client.patch("/api/operations/alert-routing",
                                   json={"receivers": body["receivers"]}).status_code == 200
    saved = {rc["name"]: rc for rc in yaml.safe_load(am_secrets.path.read_text())["receivers"]}
    assert saved["phone"]["webhook_configs"][0] == {"url": NTFY, "send_resolved": True}
    assert saved["phone"]["email_configs"][0] == {"to": "other@example.com", "auth_password": "new-pass"}


def test_an_edited_entry_that_keeps_a_mask_needs_the_real_value(am_secrets):
    # The entry no longer looks like the stored one, so its mask is not trusted.
    body = am_secrets.client.get("/api/operations/alert-routing").json()
    phone = next(rc for rc in body["receivers"] if rc["name"] == "phone")
    phone["webhook_configs"][0]["send_resolved"] = False
    r = am_secrets.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422
    assert any("webhook_configs[0].url" in e and "Send the real URL or secret" in e
               for e in r.json()["detail"]["errors"])
    phone["webhook_configs"][0]["url"] = NTFY
    assert am_secrets.client.patch("/api/operations/alert-routing",
                                   json={"receivers": body["receivers"]}).status_code == 200
    saved = {rc["name"]: rc for rc in yaml.safe_load(am_secrets.path.read_text())["receivers"]}
    assert saved["phone"]["webhook_configs"][0] == {"url": NTFY, "send_resolved": False}


def test_patch_can_replace_a_secret(am_secrets):
    body = am_secrets.client.get("/api/operations/alert-routing").json()
    phone = next(rc for rc in body["receivers"] if rc["name"] == "phone")
    phone["webhook_configs"][0]["url"] = "https://ntfy.sh/new-topic"
    assert am_secrets.client.patch("/api/operations/alert-routing",
                                   json={"receivers": body["receivers"]}).status_code == 200
    saved = {rc["name"]: rc for rc in yaml.safe_load(am_secrets.path.read_text())["receivers"]}
    assert saved["phone"]["webhook_configs"][0]["url"] == "https://ntfy.sh/new-topic"


def test_a_mask_with_nothing_stored_behind_it_is_refused(am_secrets):
    body = am_secrets.client.get("/api/operations/alert-routing").json()
    body["receivers"].append({"name": "new", "webhook_configs": [{"url": "••••••"}]})
    r = am_secrets.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422
    detail = _is_error_shape(r.json(), "Invalid Alertmanager config; nothing was written")
    assert any("receivers[5].webhook_configs[0].url" in e for e in detail["errors"])
    assert am_secrets.fake.calls == []
    assert yaml.safe_load(am_secrets.path.read_text())["receivers"] == am_secrets.stored["receivers"]


def test_patch_422_and_404_have_the_shape(am):
    r = am.client.patch("/api/operations/alert-routing", json={"route": {"receiver": "nope"}})
    assert r.status_code == 422
    assert any("not a defined receiver" in e for e in _is_error_shape(r.json())["errors"])
    am.path.unlink()
    r = am.client.get("/api/operations/alert-routing")
    assert r.status_code == 404
    _is_error_shape(r.json(), "AlertManager config not found; see the loadout-manager log")


# ── 503 instead of 200 {"available": false} ─────────────────────────────────

def test_services_without_a_docker_client_is_503_not_empty(lm, monkeypatch, errors):
    from api import services
    monkeypatch.setattr(services, "docker_client", None)
    r = lm.client.get("/api/services")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": errors.DOCKER_UNAVAILABLE}}


def test_services_when_docker_stops_answering_is_503(lm, monkeypatch, caplog, errors):
    from api import services

    def refuse(**kwargs):   # the docker module api.services imported (a stub in tests)
        raise services.docker.errors.DockerException("Error while fetching server API version: /var/run/docker.sock")

    monkeypatch.setattr(services, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=refuse)))
    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = lm.client.get("/api/services")
    assert r.status_code == 503 and r.json() == {"detail": {"message": errors.DOCKER_UNAVAILABLE}}
    assert "docker.sock" not in r.text and "docker.sock" in caplog.text


# ── alert routing: a masked value is restored only when it matches for certain ──

TOK_A = "https://ntfy.sh/topic-a-9f3a"
TOK_B = "https://ntfy.sh/topic-b-9f3a"


@pytest.fixture
def am_two(am):
    """A receiver with two webhooks that differ only in their secret URL."""
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "two", "webhook_configs": [
        {"url": TOK_A, "send_resolved": True}, {"url": TOK_B, "send_resolved": True}]})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    am.stored = config
    return am


def _two(am):
    body = am.client.get("/api/operations/alert-routing").json()
    return body, next(rc for rc in body["receivers"] if rc["name"] == "two")


def _saved_two(am):
    return next(rc for rc in yaml.safe_load(am.path.read_text())["receivers"] if rc["name"] == "two")


def test_deleting_an_entry_does_not_move_its_secret_to_the_next(am_two):
    body, two = _two(am_two)
    del two["webhook_configs"][0]
    r = am_two.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422, r.text      # was: B saved with A's URL
    assert any("webhook_configs[0].url" in e for e in r.json()["detail"]["errors"])
    assert _saved_two(am_two)["webhook_configs"][0]["url"] == TOK_A and am_two.fake.calls == []


def test_inserting_an_entry_does_not_shift_secrets(am_two):
    body, two = _two(am_two)
    two["webhook_configs"].insert(0, {"url": "https://ntfy.sh/new", "send_resolved": True})
    r = am_two.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422
    assert {e.split(" ")[0] for e in r.json()["detail"]["errors"]} == {
        "receivers[4].webhook_configs[1].url", "receivers[4].webhook_configs[2].url"}


def test_entries_that_differ_outside_the_secret_follow_their_secret_when_reordered(am):
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "two", "webhook_configs": [
        {"url": TOK_A, "send_resolved": True}, {"url": "https://other.example/b-9f3a", "send_resolved": False}]})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    body, two = _two(am)
    two["webhook_configs"].reverse()
    assert am.client.patch("/api/operations/alert-routing",
                           json={"receivers": body["receivers"]}).status_code == 200
    assert _saved_two(am)["webhook_configs"] == [
        {"url": "https://other.example/b-9f3a", "send_resolved": False}, {"url": TOK_A, "send_resolved": True}]
    # ... and a deletion of one of them keeps the other's own secret
    body, two = _two(am)
    del two["webhook_configs"][0]
    assert am.client.patch("/api/operations/alert-routing",
                           json={"receivers": body["receivers"]}).status_code == 200
    assert _saved_two(am)["webhook_configs"] == [{"url": TOK_A, "send_resolved": True}]


def test_reordering_look_alike_entries_is_refused_or_harmless(am_two):
    # Two entries that are identical once masked cannot be told apart: a reorder
    # sends the very body GET gave, so nothing changes (no secret moves to
    # different settings).
    body, two = _two(am_two)
    two["webhook_configs"].reverse()
    assert am_two.client.patch("/api/operations/alert-routing",
                               json={"receivers": body["receivers"]}).status_code == 200
    assert _saved_two(am_two)["webhook_configs"] == am_two.stored["receivers"][-1]["webhook_configs"]


# Two URLs on one host, or two whose userinfo is misread, are shown alike.
ALIKE = [("https://hooks.slack.example/services/T/B/a-9f3a",
          "https://hooks.slack.example/services/T/B/b-9f3a"),
         ("http://n8n:5678/webhook/a-9f3a?to=ops@corp.example", "http://gotify/u@b-9f3a/x")]


def _entries(am, *entries):
    """A receiver "ops" of webhooks (URL, send_resolved): the stored entries and
    the receivers as GET shows them."""
    stored = [{"url": url, "send_resolved": flag} for url, flag in entries]
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "ops", "webhook_configs": stored})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    body = am.client.get("/api/operations/alert-routing")
    assert "9f3a" not in body.text
    return stored, body.json()["receivers"]


def _patch_ops(am, body):
    r = am.client.patch("/api/operations/alert-routing", json={"receivers": body})
    assert "9f3a" not in r.text
    saved = next(x for x in yaml.safe_load(am.path.read_text())["receivers"] if x["name"] == "ops")
    return r.status_code, saved["webhook_configs"]


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
@pytest.mark.parametrize("edited", [0, 1])
def test_an_edit_that_makes_an_entry_look_like_another_loses_no_url(am, a, b, edited):
    # was: 200, and the edited entry got the other one's URL
    stored, body = _entries(am, (a, edited == 0), (b, edited != 0))
    body[-1]["webhook_configs"][edited]["send_resolved"] = False
    assert _patch_ops(am, body) == (422, stored)


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
@pytest.mark.parametrize("change", [
    lambda w: w.reverse(),
    lambda w: w.pop(0),
    lambda w: w.insert(0, {"url": "https://ntfy.sh/new", "send_resolved": True}),
    lambda w: w[0].update(send_resolved=False, max_alerts=1),
    lambda w: (w[0].update(send_resolved=False), w[1].update(send_resolved=True)),
], ids=["reorder", "delete first", "insert first", "edit", "swap settings"])
def test_a_change_among_look_alike_entries_is_refused(am, a, b, change):
    stored, body = _entries(am, (a, True), (b, False))
    change(body[-1]["webhook_configs"])
    assert _patch_ops(am, body) == (422, stored)


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
@pytest.mark.parametrize("flags", [(True, False), (True, True)], ids=["differ", "identical"])
def test_look_alike_entries_sent_back_unchanged_are_kept(am, a, b, flags):
    stored, body = _entries(am, (a, flags[0]), (b, flags[1]))
    assert _patch_ops(am, body) == (200, stored)


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
def test_a_look_alike_entry_left_in_its_place_keeps_its_url(am, a, b):
    stored, body = _entries(am, (a, True), (b, False))
    del body[-1]["webhook_configs"][1]
    assert _patch_ops(am, body) == (200, stored[:1])


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
def test_one_of_two_identical_looking_entries_cannot_be_removed(am, a, b):
    stored, body = _entries(am, (a, True), (b, True))
    del body[-1]["webhook_configs"][1]
    assert _patch_ops(am, body) == (422, stored)


@pytest.mark.parametrize("a,b", ALIKE, ids=["one host", "misread"])
def test_an_entry_can_be_replaced_beside_a_look_alike(am, a, b):
    stored, body = _entries(am, (a, True), (b, False))
    body[-1]["webhook_configs"][0]["url"] = "https://hooks.slack.example/services/T/B/new"
    new = {"url": "https://hooks.slack.example/services/T/B/new", "send_resolved": True}
    assert _patch_ops(am, body) == (200, [new, stored[1]])


def test_changes_beside_distinguishable_entries_keep_their_urls(am):
    # the edited entry holds nothing masked, so no stored value can follow it
    stored, body = _entries(am, ("https://ntfy.sh/a-9f3a", True), ("http://ntfy.lan", True),
                            ("https://other.example/b-9f3a", False))
    entries = body[-1]["webhook_configs"]
    entries[1]["send_resolved"] = False
    entries.reverse()
    assert _patch_ops(am, body) == (200, [stored[2], {**stored[1], "send_resolved": False},
                                          stored[0]])


def test_dropping_a_password_does_not_bring_in_the_look_alike_url(am):
    # was: 200, and the first entry got the second one's URL
    a, b = ALIKE[0]
    stored = [{"url": a, "http_config": {"basic_auth": {"username": "u", "password": "pw-9f3a"}}},
              {"url": b}]
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "ops", "webhook_configs": stored})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    body = am.client.get("/api/operations/alert-routing").json()["receivers"]
    del body[-1]["webhook_configs"][0]["http_config"]
    assert _patch_ops(am, body) == (422, stored)


@pytest.mark.parametrize("other", [[], [{"url": "https://ntfy.sh/c-9f3a"}]], ids=["alone", "beside"])
def test_a_typed_misread_url_does_not_get_a_stored_password(am, other):
    # it is shown as "***" like the stored one, which would send the password elsewhere
    auth = {"basic_auth": {"username": "u", "password": "pw-9f3a"}}
    stored = [{"url": ALIKE[1][1], "http_config": auth}, *other]
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "ops", "webhook_configs": stored})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    body = am.client.get("/api/operations/alert-routing").json()["receivers"]
    body[-1]["webhook_configs"][0]["url"] = "http://elsewhere.example/x@y.example"
    if other:
        body[-1]["webhook_configs"].reverse()
    assert _patch_ops(am, body) == (422, stored)


def test_no_body_built_from_what_get_shows_loses_or_copies_a_url():
    """Every short list of look-alike webhooks against every body that can be
    made from the values GET shows for it."""
    from api import operations
    urls = [u for pair in ALIKE for u in pair]
    entry = lambda url, flag: {"url": url, "send_resolved": flag}     # noqa: E731
    seen = accepted = 0
    for size in (2, 3):
        for picked in itertools.product(itertools.product(urls, (True, False)), repeat=size):
            stored = [entry(u, f) for u, f in picked]
            shown = [entry(operations._mask_url(u), f) for u, f in picked]
            choices = [entry(u, f) for u in sorted({x["url"] for x in shown}) for f in (True, False)]
            for length in range(1, 4):
                for body in itertools.product(choices, repeat=length):
                    seen += 1
                    out, problems = operations._restore_receivers(
                        [{"name": "r", "webhook_configs": list(body)}],
                        [{"name": "r", "webhook_configs": stored}])
                    if problems:
                        continue
                    accepted += 1
                    got = [(w["url"], w["send_resolved"]) for w in out[0]["webhook_configs"]]
                    had = list(picked)
                    # nothing added or removed: every URL is still there
                    if sorted(x["url"] for x in body) == sorted(x["url"] for x in shown):
                        assert sorted(u for u, _ in got) == sorted(u for u, _ in had), (had, body, got)
                    # only entries GET showed, at most once each: they stay whole
                    left = list(shown)
                    if all(x in left and not left.remove(x) for x in body):
                        for pair in got:
                            assert pair in had, (picked, body, got)
                            had.remove(pair)
    assert seen > 30000 and accepted > 1000, (seen, accepted)


# ── alert routing: every credential GET returns is masked ────────────────────

CRED_RECEIVER = {
    "name": "creds",
    "webhook_configs": [{
        "url": "https://hooks.example/abc-9f3a",
        "http_config": {
            "proxy_url": "http://user:proxypass-9f3a@proxy.example:3128",
            "http_headers": {"X-Api": {"values": ["hdrval-9f3a"], "secrets": ["hdrsecret-9f3a"],
                                       "files": ["/etc/hdr"]}},
            "basic_auth": {"username": "u", "password": "basicpass-9f3a"},
            "oauth2": {"client_id": "cid", "client_secret": "oauthsecret-9f3a",
                       "token_url": "https://auth.example/token"},
        },
    }],
    "incidentio_configs": [{"url": "https://api.incident.io/v2/alert_events/http/x",
                            "alert_source_token": "incidentio-9f3a"}],
    "rocketchat_configs": [{"token_id": "rcid-9f3a", "token": "rctoken-9f3a", "channel": "#a"}],
    "slack_configs": [{"api_url": "https://hooks.slack.com/services/T/B/slack-9f3a",
                       "app_token": "xapp-9f3a", "channel": "#alerts"}],
    "telegram_configs": [{"bot_token": "tg-9f3a", "chat_id": 1}],
    "email_configs": [{"to": "a@example.com", "auth_password": "smtp-9f3a", "auth_identity": "a"}],
}


@pytest.fixture
def am_creds(am):
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append(CRED_RECEIVER)
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    am.stored = config
    return am


def test_every_credential_is_masked(am_creds):
    r = am_creds.client.get("/api/operations/alert-routing")
    assert r.status_code == 200
    assert "9f3a" not in r.text                   # every secret above carries this marker
    rc = next(x for x in r.json()["receivers"] if x["name"] == "creds")
    hc = rc["webhook_configs"][0]["http_config"]
    assert hc["proxy_url"] == "http://proxy.example:3128/••••••"
    assert hc["http_headers"]["X-Api"] == {"values": ["••••••"], "secrets": ["••••••"], "files": ["/etc/hdr"]}
    assert hc["basic_auth"] == {"username": "u", "password": "••••••"}
    assert hc["oauth2"]["client_secret"] == "••••••" and hc["oauth2"]["client_id"] == "cid"
    assert rc["incidentio_configs"][0]["alert_source_token"] == "••••••"
    assert rc["rocketchat_configs"][0] == {"token_id": "••••••", "token": "••••••", "channel": "#a"}
    assert rc["slack_configs"][0] == {"api_url": "https://hooks.slack.com/••••••", "app_token": "••••••",
                                      "channel": "#alerts"}
    assert rc["telegram_configs"][0] == {"bot_token": "••••••", "chat_id": 1}


def test_every_masked_credential_round_trips(am_creds):
    first = am_creds.client.get("/api/operations/alert-routing").json()
    assert am_creds.client.patch("/api/operations/alert-routing", json=first).status_code == 200
    saved = yaml.safe_load(am_creds.path.read_text())
    assert saved["receivers"] == am_creds.stored["receivers"]


def test_a_url_without_userinfo_or_path_is_shown_as_is(am_creds):
    from api import operations
    assert operations._mask_url("http://proxy.example:3128") == "http://proxy.example:3128"
    assert operations._mask_url("http://proxy.example:3128/") == "http://proxy.example:3128/"
    assert operations._mask_url("https://h.example/x?k=1") == "https://h.example/••••••"


# ── validation errors do not echo what was sent ──────────────────────────────

def test_validation_error_does_not_echo_the_submitted_value(lm):
    secret = "hunter2-9f3a-secret"
    r = lm.client.patch("/api/operations/alert-routing", json={"receivers": {"password": secret}})
    assert r.status_code == 422
    assert secret not in r.text
    for e in r.json()["detail"]["errors"]:
        assert set(e) <= {"loc", "msg", "type"}


def test_a_real_value_among_look_alikes_is_not_matched_by_position(am_two):
    # Stored [A, B] on one host. Sending [masked, new real URL on that host]
    # looks unchanged once masked, but the mask could be A's or B's: refused.
    body, two = _two(am_two)
    two["webhook_configs"][1]["url"] = "https://ntfy.sh/new-topic"
    r = am_two.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422, r.text
    assert [e.split(" ")[0] for e in r.json()["detail"]["errors"]] == ["receivers[4].webhook_configs[0].url"]
    assert _saved_two(am_two)["webhook_configs"] == am_two.stored["receivers"][-1]["webhook_configs"]
    assert am_two.fake.calls == []


def test_a_malformed_url_is_422_not_500(am_two):
    body, two = _two(am_two)
    two["webhook_configs"][0]["url"] = "http://[x"
    r = am_two.client.patch("/api/operations/alert-routing", json={"receivers": body["receivers"]})
    assert r.status_code == 422, r.text
    assert any(e.startswith("receivers[4].webhook_configs[0].url is not a valid URL")
               for e in r.json()["detail"]["errors"])
    assert am_two.fake.calls == []


def test_a_malformed_stored_url_is_masked_whole(am):
    from api import operations
    assert operations._mask_url("http://[x") == "••••••"


def test_channel_test_without_a_channel_is_a_409_with_the_shape(notify):
    """POST /api/alerts/channels/test raises a plain-string 409 when nothing is
    configured; the global handler gives it the {detail: {message}} shape."""
    r = notify.client.post("/api/alerts/channels/test")
    assert r.status_code == 409
    assert _is_error_shape(r.json())
    assert "channel" in r.json()["detail"]["message"].lower()


# ── which stored secret a masked value stands for ────────────────────────────

def _with_receiver(am, **configs):
    """The repo's alertmanager.yml plus the receiver ``phone``; returns it as GET
    shows it."""
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append({"name": "phone", **configs})
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))
    body = am.client.get("/api/operations/alert-routing").json()
    return body["receivers"], next(r for r in body["receivers"] if r["name"] == "phone")


def _save(am, receivers):
    return am.client.patch("/api/operations/alert-routing", json={"receivers": receivers})


def _phone(am):
    return next(r for r in yaml.safe_load(am.path.read_text())["receivers"]
                if r["name"] == "phone")


def _hook(host, topic, token):
    return {"url": f"https://{host}/{topic}",
            "http_config": {"authorization": {"type": "Bearer", "credentials": token}}}


def test_entries_that_change_places_or_address_keep_their_own_secrets(am):
    one, two = _hook("one.example", "a", "token-a"), _hook("two.example", "b", "token-b")
    receivers, phone = _with_receiver(am, webhook_configs=[one, two])
    phone["webhook_configs"].reverse()
    assert _save(am, receivers).status_code == 200
    assert _phone(am)["webhook_configs"] == [two, one]

    phone["webhook_configs"][0]["url"] = "https://two.example/moved"      # its token stays
    assert _save(am, receivers).status_code == 200, "a new address keeps the masked token"
    assert _phone(am)["webhook_configs"] == [_hook("two.example", "moved", "token-b"), one]


def test_look_alikes_with_new_addresses_need_their_real_tokens(am):
    """Both URLs are replaced and both tokens left masked: the masks look alike,
    so their order proves nothing and a token could go to the wrong address."""
    receivers, phone = _with_receiver(am, webhook_configs=[
        _hook("ntfy.sh", "old-a", "token-a"), _hook("ntfy.sh", "old-b", "token-b")])
    before = am.path.read_text()
    for hook, topic in zip(phone["webhook_configs"], ("new-b", "new-a")):
        hook["url"] = f"https://ntfy.sh/{topic}"
    r = _save(am, receivers)
    assert r.status_code == 422, r.text
    assert am.path.read_text() == before


@pytest.mark.parametrize("sent, status, stored", [
    ("•••", 200, "smtp-secret"),                    # any run of the mask character
    ("new-••••••", 422, "smtp-secret"),             # an edited mask is not the old value
])
def test_only_a_bare_mask_stands_for_the_stored_secret(am, sent, status, stored):
    receivers, phone = _with_receiver(am, email_configs=[
        {"to": "me@example.com", "auth_password": "smtp-secret"}])
    phone["email_configs"][0]["auth_password"] = sent
    r = _save(am, receivers)
    assert r.status_code == status, r.text
    assert _phone(am)["email_configs"][0]["auth_password"] == stored


def test_more_masks_than_stored_secrets_is_422_and_nothing_is_written(am):
    receivers, phone = _with_receiver(am, webhook_configs=[{
        "url_file": "/run/url",
        "http_config": {"http_headers": {"X-Key": {"secrets": ["one"]}}}}])
    before = am.path.read_text()
    phone["webhook_configs"][0]["http_config"]["http_headers"]["X-Key"]["secrets"] *= 2
    r = _save(am, receivers)
    assert r.status_code == 422, r.text
    assert am.path.read_text() == before and am.fake.calls == []


def test_child_routes_that_are_not_a_list_are_422(am):
    r = am.client.patch("/api/operations/alert-routing",
                        json={"route": {"receiver": "critical-all", "routes": 5}})
    assert r.status_code == 422, r.text
    assert "route.routes must be a list" in r.json()["detail"]["errors"]
