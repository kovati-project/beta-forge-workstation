"""
/api/mcp/*: names that are not servers, a reply that follows other messages, and
a server that is down. httpx goes to a MockTransport; nothing leaves the process.
"""

import json

import httpx
import pytest


@pytest.fixture
def server(lm, monkeypatch):
    """One fake for all four servers. ``before`` are messages it streams ahead of
    each answer; ``down`` refuses the connection."""
    from api import mcp
    state = {"before": [], "down": False}

    def handler(request):
        if state["down"]:
            raise httpx.ConnectError("refused", request=request)
        msg = json.loads(request.content) if request.content else {}
        if "id" not in msg:
            return httpx.Response(202)
        result = ({"tools": [{"name": "t1"}]} if msg["method"] == "tools/list"
                  else {"capabilities": {}, "serverInfo": {}})
        answer = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            text="".join(f"data: {json.dumps(m)}\n\n" for m in [*state["before"], answer]))

    real = httpx.AsyncClient
    monkeypatch.setattr(mcp.httpx, "AsyncClient", lambda *a, **k: real(
        *a, **{**k, "transport": httpx.MockTransport(handler)}))
    return state


@pytest.mark.parametrize("name", ["mcp-nothing", "xyz-fetch"])
def test_a_name_that_only_looks_like_a_server_is_404(lm, server, name):
    assert lm.client.get(f"/api/mcp/servers/{name}/tools").status_code == 404
    assert lm.client.post(f"/api/mcp/{name}/test").status_code == 404


def test_messages_ahead_of_the_answer_are_passed_over(lm, server):
    server["before"] = [["not", "a", "message"],
                        {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}]
    r = lm.client.get("/api/mcp/servers/fetch/tools")
    assert r.status_code == 200, r.text
    assert r.json()["tools"] == [{"name": "t1"}]


def test_a_server_that_is_down_is_not_a_server_without_tools(lm, server):
    server["down"] = True
    assert lm.client.get("/api/mcp/servers/fetch/tools").status_code == 503
