"""
What Settings > Auth and the Traces page are told when Authentik answers, and when
Langfuse answers in ways the happy path does not (#682). An unreachable Authentik
is in test_fail_closed_paths.py, an unreachable Langfuse in test_traces_api.py.

httpx goes to a MockTransport. Not proven here: what a real Authentik or Langfuse
answers, or which fields its traces carry.
"""

import httpx
import pytest

from test_traces_api import lf  # noqa: F401  (lf is a fixture)


def test_auth_status_is_running_when_authentik_answers_200(lm, monkeypatch):
    from api import auth
    seen = []
    real = httpx.AsyncClient

    def answer(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"version_current": "x"})

    monkeypatch.setattr(auth, "AUTHENTIK_URL", "http://authentik.test:9000")
    monkeypatch.setattr(auth.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(answer)))

    r = lm.client.get("/api/auth/status")

    assert r.json() == {"running": True, "port": auth.PORT_MAP["authentik"]}
    assert seen == ["http://authentik.test:9000/api/v3/admin/version/"]


def test_a_date_range_is_sent_to_langfuse_as_timestamps(api, lf):
    r = api.client.get("/api/traces", params={"start_date": "2026-06-01", "end_date": "2026-06-06"})

    assert r.status_code == 200, r.text
    (req,) = lf.seen
    assert req.url.params["fromTimestamp"] == "2026-06-01"
    assert req.url.params["toTimestamp"] == "2026-06-06"


def test_latency_ceiling_and_status_narrow_the_traces(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, json={"data": [
        {"id": "fast-ok", "latency": 1.0, "status": "SUCCESS"},
        {"id": "slow-ok", "latency": 9.0, "status": "success"},
        {"id": "fast-failed", "latency": 1.0, "status": "error"},
        {"id": "no-fields"},
    ]})

    body = api.client.get("/api/traces", params={"max_latency": 2, "status": "success"}).json()

    assert [t["id"] for t in body["traces"]] == ["fast-ok"]
    assert body["count"] == 1 and body["total"] is None      # no meta: not invented


@pytest.mark.xfail(strict=True, reason="#682: an answer from Langfuse that is not JSON "
                                       "is reported as an internal error")
def test_an_answer_that_is_not_json_is_a_langfuse_failure(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, text="<html>starting</html>")

    r = api.client.get("/api/traces")

    assert r.status_code in (502, 503), r.text
    assert "Langfuse" in r.json()["detail"]["message"]
