"""
What Settings > Auth and the Traces page are told when Authentik answers, and when
Langfuse answers in ways the happy path does not (#682). An unreachable Authentik
is in test_fail_closed_paths.py, an unreachable Langfuse in test_traces_api.py.

httpx goes to a MockTransport. Not proven here: what a real Authentik or Langfuse
answers, or which fields its traces carry.
"""

import asyncio
import gzip
import json
from types import SimpleNamespace

import httpx
import pytest

from test_traces_api import lf  # noqa: F401  (lf is a fixture)

SECRET = "sk-not-for-the-answer"
REAL_CLIENT = httpx.AsyncClient       # auth_status replaces it, more than once in a test


# What /api/v3/root/config/ sends (authentik/api/v3/config.py, 2025.2.4).
CONFIG = {"error_reporting": {"enabled": False, "sentry_dsn": "x", "environment": "customer",
                              "send_pii": False, "traces_sample_rate": 0.1},
          "capabilities": ["can_impersonate"], "cache_timeout": 300, "cache_timeout_flows": 300,
          "cache_timeout_policies": 300, "cache_timeout_reputation": 300}


def auth_status(lm, monkeypatch, answer, url="http://authentik.test:9000"):
    """GET /api/auth/status with Authentik played by ``answer``: the body and the URLs asked."""
    from api import auth, authentik_probe
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return answer(request)

    monkeypatch.setattr(auth, "AUTHENTIK_URL", url)
    monkeypatch.setattr(authentik_probe.httpx, "AsyncClient",
                        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(handler), **k))
    r = lm.client.get("/api/auth/status")
    assert r.status_code == 200, r.text
    assert "authentik.test" not in r.text
    return r.json(), seen


@pytest.mark.parametrize("config", [
    CONFIG,
    # 2026.11 has other cache timeouts and more fields.
    {**{k: v for k, v in CONFIG.items() if k != "cache_timeout_reputation"}, "cache_timeout_brands": 300},
], ids=["2025.2", "2026.11"])
def test_auth_status_is_running_for_authentik_s_public_configuration(lm, monkeypatch, config):
    body, seen = auth_status(lm, monkeypatch, lambda request: httpx.Response(200, json=config))

    assert body == {"running": True, "port": 9080}
    assert seen == ["http://authentik.test:9000/api/v3/root/config/"]


@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>Sign in</html>"),
    httpx.Response(200),                                    # what /-/health/live/ sends
    httpx.Response(200, json=["capabilities"]),
    httpx.Response(200, json={"version_current": "x"}),
    httpx.Response(200, json={**CONFIG, "capabilities": "none"}),
    httpx.Response(200, json={**CONFIG, "error_reporting": None}),
    httpx.Response(200, text="[" * 50000),
    httpx.Response(200, json={**CONFIG, "padding": "x" * 70000}),
    httpx.Response(302, headers={"Location": "http://authentik.test:9000/elsewhere"}),
    httpx.Response(200, json={**CONFIG, "cache_timeout_flows": True}),
    httpx.Response(200, json={**CONFIG, "cache_timeout_policies": False}),
], ids=["html", "empty", "list", "other-json", "wrong-type", "null", "deep", "huge",
        "redirect", "true-for-int", "false-for-int"])
def test_auth_status_is_not_running_for_an_answer_that_is_not_authentik_s(lm, monkeypatch, answer):
    body, seen = auth_status(lm, monkeypatch, lambda request: answer)

    assert body["running"] is False and body["port"] == 9080
    assert "not Authentik's" in body["reason"]
    assert len(seen) == 1                                   # no redirect followed


@pytest.mark.parametrize("status", [500, 502, 503])
def test_auth_status_points_a_server_error_at_authentik_s_log_first(lm, monkeypatch, status):
    body, _ = auth_status(lm, monkeypatch, lambda request: httpx.Response(status, json=CONFIG))

    assert body["running"] is False
    assert body["reason"].index("Authentik's log") < body["reason"].index("AUTHENTIK_URL")


def test_auth_status_refuses_a_compressed_answer_without_unpacking_it(lm, monkeypatch):
    answer = httpx.Response(200, content=gzip.compress(json.dumps(CONFIG).encode()),
                            headers={"Content-Encoding": "gzip"})

    body, _ = auth_status(lm, monkeypatch, lambda request: answer)

    assert body["running"] is False and "not Authentik's" in body["reason"]


def test_auth_status_takes_a_url_with_a_trailing_slash(lm, monkeypatch):
    body, seen = auth_status(lm, monkeypatch, lambda request: httpx.Response(200, json=CONFIG),
                             url="http://authentik.test:9000/")

    assert body["running"] is True
    assert seen == ["http://authentik.test:9000/api/v3/root/config/"]


@pytest.mark.parametrize("answer", [
    # internal/web/proxy.go: 2025.2.4, then 2026.8 and later.
    httpx.Response(502, json={"error": "failed to connect to authentik backend: authentik starting"}),
    httpx.Response(503, json={"error": "authentik starting"}),
], ids=["2025.2", "2026"])
def test_auth_status_says_that_authentik_is_starting(lm, monkeypatch, answer):
    body, _ = auth_status(lm, monkeypatch, lambda request: answer)

    assert body == {"running": False, "port": 9080, "reason": "Authentik is starting up"}


def test_auth_status_says_that_nothing_answered_and_logs_it_once(lm, monkeypatch, caplog):
    def refuse(request):
        raise httpx.ConnectError("refused")

    for _ in range(3):
        body, _ = auth_status(lm, monkeypatch, refuse)

    assert body["running"] is False and "did not answer" in body["reason"]
    logged = [r.getMessage() for r in caplog.records if r.name == "api.authentik_probe"]
    assert len(logged) == 1 and "authentik.test" in logged[0]


def test_auth_status_gives_up_on_an_answer_that_does_not_end(lm, monkeypatch):
    from api import authentik_probe

    async def trickle():
        while True:                         # each read is quick, so httpx's limit never applies
            await asyncio.sleep(0.01)
            yield b" "

    monkeypatch.setattr(authentik_probe, "_TIMEOUT", 0.2)
    body, _ = auth_status(lm, monkeypatch, lambda request: httpx.Response(200, content=trickle()))

    assert body["running"] is False and "did not answer" in body["reason"]


# ── one shared reading of Authentik ──────────────────────────────────────────

@pytest.fixture
def probe(lm, monkeypatch):
    """api/authentik_probe with Authentik played by ``probe.answer``: the URLs asked, the
    clients made and their verify=."""
    from api import authentik_probe
    p = SimpleNamespace(module=authentik_probe, asked=[], clients=[], verify=[], answer=None)

    async def handler(request):
        p.asked.append(str(request.url))
        return await p.answer(request)

    def factory(**kw):
        p.verify.append(kw.get("verify"))
        p.clients.append(REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
        return p.clients[-1]
    monkeypatch.setattr(authentik_probe.httpx, "AsyncClient", factory)
    return p


def after(seconds, status=200):
    async def answer(request):
        await asyncio.sleep(seconds)
        return httpx.Response(status, json=CONFIG)
    return answer


@pytest.mark.parametrize("status, running", [(200, True), (500, False)])
def test_calls_at_the_same_time_share_one_reading_of_authentik(probe, status, running):
    from api import auth
    probe.answer = after(0.2, status)

    async def run():
        calls = [asyncio.ensure_future(auth.get_auth_status()) for _ in range(50)]
        await asyncio.sleep(0.05)
        calls[0].cancel()                           # the one that started it leaves
        return await asyncio.gather(*calls[1:])
    answers = asyncio.run(run())

    assert len(probe.asked) == 1
    assert len(answers) == 49 and all(a == answers[0] for a in answers)
    assert answers[0]["running"] is running
    assert [c.is_closed for c in probe.clients] == [True]


def test_a_reading_of_authentik_that_has_ended_is_not_handed_out_again(probe):
    """Up, down and up again: each call asks, and says what it finds."""
    async def refuse(request):
        raise httpx.ConnectError("refused")

    async def run():
        reasons = []
        for answer in (after(0), refuse, after(0)):
            probe.answer = answer
            reasons.append((await probe.module.check("http://authentik.test"))[0])
        return reasons

    assert asyncio.run(run()) == [None, probe.module.UNREACHABLE, None]
    assert len(probe.asked) == 3


def test_another_address_does_not_get_the_reading_of_the_first(probe):
    async def by_host(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200 if request.url.host == "one.test" else 500, json=CONFIG)
    probe.answer = by_host

    async def run():
        return await asyncio.gather(probe.module.check("http://one.test"),
                                    probe.module.check("http://two.test"))
    first, second = asyncio.run(run())

    assert first == (None, 200) and second[1] == 500
    assert len(probe.asked) == 2


def test_a_reading_of_authentik_on_another_event_loop_is_not_awaited(probe):
    probe.answer = after(0.05)
    url = "http://authentik.test"
    other = asyncio.new_event_loop()
    try:
        left = other.create_task(probe.module.check(url))
        other.run_until_complete(asyncio.sleep(0.01))       # under way; the loop then stands still
        assert asyncio.run(probe.module.check(url)) == (None, 200)
        assert other.run_until_complete(left) == (None, 200)
    finally:
        other.close()


def test_the_reading_of_authentik_uses_the_shared_ssl_context(probe):
    from api import upstream
    probe.answer = after(0)

    asyncio.run(probe.module.check("https://authentik.test"))

    assert probe.verify == [upstream.SSL_CONTEXT]


def test_a_date_range_is_sent_to_langfuse_as_timestamps(api, lf):
    r = api.client.get("/api/traces", params={"start_date": "2026-06-01T00:00:00Z",
                                              "end_date": "2026-06-06T00:00:00Z"})

    assert r.status_code == 200, r.text
    (req,) = lf.seen
    assert req.url.params["fromTimestamp"] == "2026-06-01T00:00:00Z"
    assert req.url.params["toTimestamp"] == "2026-06-06T00:00:00Z"


def test_a_latency_ceiling_narrows_the_traces(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, json={"data": [
        {"id": "fast", "latency": 1.0},
        {"id": "slow", "latency": 9.0},
    ]})

    body = api.client.get("/api/traces", params={"max_latency": 2}).json()

    assert [t["id"] for t in body["traces"]] == ["fast"]
    assert body["count"] == 1 and body["total"] == 1         # counted here, without meta


def test_an_answer_that_is_not_json_is_a_langfuse_failure(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, text="<html>starting</html>")

    r = api.client.get("/api/traces")

    assert r.status_code in (502, 503), r.text
    assert "Langfuse" in r.json()["detail"]["message"]


NOT_A_PAGE = {
    "a page": f"<html>{SECRET}</html>".encode(),
    "empty": b"",
    "not text": b"\xff\xfe\x00",
    "cut off": f'{{"data": [{{"input": "{SECRET}'.encode(),
    "deeply nested": b"[" * 200000,
    "a list": f'["{SECRET}"]'.encode(),
    "null": b"null",
    "a text": f'"{SECRET}"'.encode(),
    "no data": f'{{"message": "{SECRET}"}}'.encode(),
    "data null": b'{"data": null}',
    "data an object": b'{"data": {}}',
    "a trace no object": f'{{"data": [{{}}, "{SECRET}"]}}'.encode(),
}


@pytest.mark.parametrize("content", NOT_A_PAGE.values(), ids=NOT_A_PAGE.keys())
def test_an_answer_that_is_no_page_of_traces_is_unavailable(api, lf, caplog, content):
    lf.state["handler"] = lambda request: httpx.Response(200, content=content)

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": "Langfuse did not answer with a list of traces; "
                                              "it may still be starting, check the langfuse "
                                              "container"}}
    assert "without a list of traces" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("meta", [None, [], "x", {}], ids=["null", "a list", "a text", "empty"])
def test_an_unusable_total_is_not_invented(api, lf, meta):
    lf.state["handler"] = lambda request: httpx.Response(200, json={"data": [{"id": "a"}],
                                                                    "meta": meta})

    r = api.client.get("/api/traces")

    assert r.status_code == 200, r.text
    assert r.json()["total"] is None and r.json()["count"] == 1


@pytest.mark.parametrize("params,ids", [
    ({"min_latency": 1}, ["good"]),
    ({"max_latency": 1}, ["odd", "bare"]),
], ids=["floor", "ceiling"])
def test_a_trace_with_odd_fields_does_not_break_a_filter(api, lf, params, ids):
    lf.state["handler"] = lambda request: httpx.Response(200, json={"data": [
        {"id": "good", "latency": 2},
        {"id": "odd", "latency": "2"},
        {"id": "bare", "latency": None},
    ], "meta": {"totalItems": 3}})

    r = api.client.get("/api/traces", params=params)

    assert r.status_code == 200, r.text
    assert [t["id"] for t in r.json()["traces"]] == ids
    assert r.json()["total"] == len(ids)
