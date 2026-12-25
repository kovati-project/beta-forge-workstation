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

import logging
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from test_mutating_endpoints import am, FakeAlertmanager, GOOD_ROUTE  # noqa: F401  (fixture)
from test_api_access import access, enforce  # noqa: F401  (fixtures)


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
    assert phone["webhook_configs"][0] == {"url": "••••••", "send_resolved": True}
    assert phone["email_configs"][0] == {"to": "me@example.com", "auth_password": "••••••"}
    assert NTFY not in r.text and SMTP_PASSWORD not in r.text
    # Not a secret: a path to a file Alertmanager reads, kept as is.
    assert by_name["log-only"]["webhook_configs"][0]["http_config"]["authorization"] == {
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


def test_patch_can_change_a_receiver_and_keep_its_secret(am_secrets):
    body = am_secrets.client.get("/api/operations/alert-routing").json()
    phone = next(rc for rc in body["receivers"] if rc["name"] == "phone")
    phone["webhook_configs"][0]["send_resolved"] = False
    assert am_secrets.client.patch("/api/operations/alert-routing",
                                   json={"receivers": body["receivers"]}).status_code == 200
    saved = {rc["name"]: rc for rc in yaml.safe_load(am_secrets.path.read_text())["receivers"]}
    assert saved["phone"]["webhook_configs"][0] == {"url": NTFY, "send_resolved": False}
    assert saved["phone"]["email_configs"][0]["auth_password"] == SMTP_PASSWORD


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
