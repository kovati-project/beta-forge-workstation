"""
GET /api/traces against Langfuse (FR-19, #31).

httpx.AsyncClient is swapped for one on a MockTransport, so nothing leaves the
process. Not proven here: that a real Langfuse accepts the keys, or that
loadout-manager reaches http://langfuse:3000 over the ai-workstation network
(host check).
"""

import base64
from pathlib import Path

import httpx
import pytest
import yaml


@pytest.fixture
def lf(api, monkeypatch):
    from api import traces
    seen = []
    state = {"handler": lambda request: httpx.Response(200, json={"data": []})}
    real = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(traces, "LANGFUSE_URL", "http://langfuse.test:3000")
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setattr(traces.httpx, "AsyncClient", factory)

    class L:
        pass
    o = L()
    o.seen, o.state, o.traces, o.monkeypatch = seen, state, traces, monkeypatch
    return o


@pytest.mark.parametrize("pub,sec", [("", ""), ("pk-test", ""), ("", "sk-test")])
def test_missing_keys_is_unavailable_with_reason_and_no_request(api, lf, pub, sec):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", pub)
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_SECRET_KEY", sec)

    r = api.client.get("/api/traces")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is False
    assert "LANGFUSE_PUBLIC_KEY" in body["reason"]
    assert body["traces"] == []
    assert lf.seen == []  # no bare 401 round trip


def test_langfuse_unreachable_is_unavailable_with_reason(api, lf):
    def boom(request):
        raise httpx.ConnectError("All connection attempts failed")
    lf.state["handler"] = boom

    r = api.client.get("/api/traces")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is False
    assert "unreachable" in body["reason"]
    assert "http://langfuse.test:3000" in body["reason"]


def test_langfuse_401_is_unavailable_not_a_bare_401(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(401, json={"message": "no"})

    r = api.client.get("/api/traces")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is False
    assert "rejected" in body["reason"]


def test_other_langfuse_error_is_502(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(500)

    r = api.client.get("/api/traces")

    assert r.status_code == 502


def test_success_sends_basic_auth_and_filters(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, json={
        "data": [
            {"id": "a", "latency": 1.0, "status": "success"},
            {"id": "b", "latency": 6.0, "status": "success"},
        ],
        "meta": {"totalItems": 2},
    })

    r = api.client.get("/api/traces", params={"model": "m1", "min_latency": 2})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert [t["id"] for t in body["traces"]] == ["b"]
    assert body["total"] == 2
    (req,) = lf.seen
    assert req.url.host == "langfuse.test" and req.url.path == "/api/public/traces"
    assert req.url.params["model"] == "m1"
    expected = "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    assert req.headers["authorization"] == expected


def test_compose_passes_keys_and_in_network_url():
    repo = Path(__file__).resolve().parents[2]
    env = yaml.safe_load((repo / "docker/compose.loadout.yml").read_text())[
        "services"]["loadout-manager"]["environment"]
    assert "LANGFUSE_URL=http://langfuse:3000" in env
    assert "LANGFUSE_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY:-}" in env
    assert "LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET_KEY:-}" in env
    example = (repo / "docker/.env.example").read_text().splitlines()
    assert "LANGFUSE_PUBLIC_KEY=" in example and "LANGFUSE_SECRET_KEY=" in example


# ── keys saved through the Settings page apply live ─────────────────────────

def test_keys_saved_in_env_file_take_effect_without_restart(api, lf):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", "")
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_SECRET_KEY", "")
    assert api.client.get("/api/traces").json()["available"] is False

    r = api.client.patch("/api/config/LANGFUSE_PUBLIC_KEY", json={"value": "pk-live"})
    assert r.status_code == 200
    r = api.client.patch("/api/config/LANGFUSE_SECRET_KEY", json={"value": "sk-live"})
    assert r.status_code == 200

    body = api.client.get("/api/traces").json()
    assert body["available"] is True
    (req,) = lf.seen
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"pk-live:sk-live").decode()


def test_env_file_value_wins_and_clearing_it_disables_traces(api, lf):
    api.env_file.write_text("LANGFUSE_PUBLIC_KEY=pk-file\nLANGFUSE_SECRET_KEY=sk-file\n")
    api.client.get("/api/traces")
    assert lf.seen[-1].headers["authorization"] == \
        "Basic " + base64.b64encode(b"pk-file:sk-file").decode()

    api.env_file.write_text("LANGFUSE_PUBLIC_KEY=\nLANGFUSE_SECRET_KEY=sk-file\n")
    body = api.client.get("/api/traces").json()
    assert body["available"] is False and len(lf.seen) == 1


def test_start_up_environment_is_the_fallback(api, lf):
    # docker/.env has no Langfuse keys: the container environment (pk-test/sk-test) is used
    api.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    assert api.client.get("/api/traces").json()["available"] is True
    assert lf.seen[-1].headers["authorization"] == \
        "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
