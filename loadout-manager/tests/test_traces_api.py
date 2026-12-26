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

    assert r.status_code == 503, r.text      # #289: was 200 {"available": false}
    assert "LANGFUSE_PUBLIC_KEY" in r.json()["detail"]["message"]
    assert lf.seen == []  # no bare 401 round trip


def test_langfuse_unreachable_is_unavailable_with_reason(api, lf):
    def boom(request):
        raise httpx.ConnectError("All connection attempts failed")
    lf.state["handler"] = boom

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text
    assert "unreachable" in r.json()["detail"]["message"]


def test_langfuse_401_is_unavailable_not_a_bare_401(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(401, json={"message": "no"})

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text
    assert "rejected" in r.json()["detail"]["message"]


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
    assert body["total"] == 1                     # of the matches, not of all traces
    (req,) = lf.seen
    assert req.url.host == "langfuse.test" and req.url.path == "/api/public/traces"
    assert req.url.params["model"] == "m1"
    expected = "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    assert req.headers["authorization"] == expected


def test_compose_passes_keys_and_in_network_url():
    repo = Path(__file__).resolve().parents[2]
    env = yaml.safe_load((repo / "docker/compose.loadout.yml").read_text())[
        "services"]["loadout-manager"]["environment"]
    assert "LOADOUT_LANGFUSE_URL=http://langfuse:3000" in env
    assert "LANGFUSE_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY:-}" in env
    assert "LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET_KEY:-}" in env
    example = (repo / "docker/.env.example").read_text().splitlines()
    assert "LANGFUSE_PUBLIC_KEY=" in example and "LANGFUSE_SECRET_KEY=" in example


# ── keys saved through the Settings page apply live ─────────────────────────

def test_keys_saved_in_env_file_take_effect_without_restart(api, lf):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", "")
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_SECRET_KEY", "")
    assert api.client.get("/api/traces").status_code == 503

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
    assert api.client.get("/api/traces").status_code == 503 and len(lf.seen) == 1


def test_start_up_environment_is_the_fallback(api, lf):
    # docker/.env has no Langfuse keys: the container environment (pk-test/sk-test) is used
    api.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    assert api.client.get("/api/traces").json()["available"] is True
    assert lf.seen[-1].headers["authorization"] == \
        "Basic " + base64.b64encode(b"pk-test:sk-test").decode()


# ── latency/status are filtered here: across Langfuse's pages, not within one ─

def _paged(rows, meta=True):
    """A fake Langfuse that pages `rows` by its page and limit parameters."""
    def handler(request):
        page, limit = int(request.url.params["page"]), int(request.url.params["limit"])
        body = {"data": rows[(page - 1) * limit:page * limit]}
        if meta:
            body["meta"] = {"page": page, "limit": limit, "totalItems": len(rows),
                            "totalPages": -(-len(rows) // limit)}
        return httpx.Response(200, json=body)
    return handler


def _rows(n, slow=()):
    return [{"id": f"t{i}", "latency": 9.0 if i in slow else 1.0} for i in range(n)]


def _get(api, **params):
    r = api.client.get("/api/traces", params=params)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("meta", [True, False], ids=["meta", "no meta"])
def test_matches_on_a_later_langfuse_page_are_found_and_counted(api, lf, meta):
    lf.state["handler"] = _paged(_rows(250, slow={120, 210}), meta)

    body = _get(api, min_latency=5, limit=10)

    assert [t["id"] for t in body["traces"]] == ["t120", "t210"]
    assert body["count"] == 2 and body["total"] == 2
    assert body["total_is_lower_bound"] is False
    assert [r.url.params["page"] for r in lf.seen] == ["1", "2", "3"]


def test_page_counts_filtered_traces(api, lf):
    lf.state["handler"] = _paged(_rows(300, slow={1, 101, 102, 201, 202}))

    body = _get(api, min_latency=5, limit=2, page=2)

    assert [t["id"] for t in body["traces"]] == ["t102", "t201"]
    assert body["page"] == 2 and body["total"] == 5
    assert body["total_is_lower_bound"] is False


def test_the_scan_stops_once_the_page_is_full_and_says_so(api, lf):
    lf.state["handler"] = _paged(_rows(500, slow=set(range(500))))

    body = _get(api, min_latency=5, limit=50)

    assert body["count"] == 50 and body["total"] == 100
    assert body["total_is_lower_bound"] is True
    assert len(lf.seen) == 1


def test_the_scan_is_bounded(api, lf):
    size, pages = lf.traces.SCAN_PAGE_SIZE, lf.traces.MAX_SCAN_PAGES
    lf.state["handler"] = _paged(_rows(size * pages + 1, slow={size * pages}))

    body = _get(api, min_latency=5)

    assert body["traces"] == [] and body["total"] == 0
    assert body["total_is_lower_bound"] is True
    assert len(lf.seen) == pages


def test_a_trace_that_moved_to_the_next_page_is_counted_once(api, lf):
    # A new trace arriving during the scan shifts the older ones down by one.
    def handler(request):
        rows = _rows(150, slow={99})
        if request.url.params["page"] == "1":
            return httpx.Response(200, json={"data": rows[:100], "meta": {"totalPages": 2}})
        return httpx.Response(200, json={"data": rows[99:], "meta": {"totalPages": 2}})
    lf.state["handler"] = handler

    body = _get(api, min_latency=5)

    assert [t["id"] for t in body["traces"]] == ["t99"] and body["total"] == 1


def test_an_error_on_a_later_page_is_not_a_partial_answer(api, lf):
    first = _paged(_rows(250))
    lf.state["handler"] = lambda request: (
        first(request) if request.url.params["page"] == "1" else httpx.Response(500))

    assert api.client.get("/api/traces", params={"min_latency": 5}).status_code == 502


@pytest.mark.parametrize("params", [{}, {"min_latency": 0, "model": ""}], ids=["none", "UI default"])
def test_without_a_local_filter_langfuse_pages_and_counts(api, lf, params):
    lf.state["handler"] = _paged(_rows(250))

    body = _get(api, limit=10, page=3, **params)

    assert body["total"] == 250 and body["total_is_lower_bound"] is False
    assert [t["id"] for t in body["traces"]] == [f"t{i}" for i in range(20, 30)]
    (req,) = lf.seen
    assert (req.url.params["page"], req.url.params["limit"]) == ("3", "10")
