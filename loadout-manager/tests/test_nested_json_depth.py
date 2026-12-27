"""Untrusted JSON that nests deeply (a model's tool arguments, a client's loadout
spec, a model or MCP server's reply) is refused at api/json_depth.MAX_DEPTH
instead of ending in RecursionError somewhere in the code that walks it."""

import asyncio
import json

import httpx
import pytest

LIMIT = 32                                  # api/json_depth.MAX_DEPTH
REFUSAL = "nested more than 32 levels deep"
DEPTHS = [LIMIT + 1, 500, 2000, 100_000]    # past each of the recursion limits
CHAT = {"messages": [{"role": "user", "content": "hi"}]}


def nested(depth, kind="list"):
    """JSON text of `depth` lists or objects inside each other (built as text:
    json.dumps cannot write the deepest ones)."""
    if kind == "list":
        return "[" * depth + "]" * depth
    return '{"a":' * depth + "1" + "}" * depth


def nested_value(depth):
    value = 1
    for _ in range(depth):
        value = [value]
    return value


def args_of_depth(depth, kind="list"):
    """Tool arguments that are `depth` levels deep, the object itself included."""
    return '{"name": "deep", "services": %s}' % nested(depth - 1, kind)


def test_the_limit_is_the_one_these_tests_assume(lm):
    from api.json_depth import MAX_DEPTH
    assert MAX_DEPTH == LIMIT


def test_too_deep_counts_containers(lm):
    from api.json_depth import too_deep
    assert not too_deep("x") and not too_deep(nested_value(LIMIT))
    assert too_deep(nested_value(LIMIT + 1))
    assert too_deep({"a": 1, "b": [nested_value(LIMIT - 1)]})
    assert too_deep(nested_value(100_000))


def test_too_deep_ends_on_a_value_that_contains_itself(lm):
    """A YAML anchor loop in the stored loadouts is not depth."""
    from api.json_depth import too_deep
    loop = []
    loop += [loop, loop]
    assert not too_deep(loop)


# ── the model's tool arguments ───────────────────────────────────────────────

@pytest.fixture
def model(lm, monkeypatch):
    """Scripted model: each item is a whole assistant message."""
    a = lm.main.assistant_api
    script, seen = [], []

    async def complete(cfg, messages, tools):
        seen.append([dict(m) for m in messages])
        return script.pop(0)

    async def models(cfg, timeout=5.0):
        return ["m"]

    monkeypatch.setattr(a, "_complete", complete)
    monkeypatch.setattr(a, "list_models", models)
    return type("M", (), {"script": script, "seen": seen})


def _tool_turn(name, arguments, **extra):
    return {"tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": name, "arguments": arguments}, **extra}]}


@pytest.mark.parametrize("kind", ["list", "dict"])
@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("tool", ["create_loadout", "get_status", "no_such_tool"])
def test_deep_tool_arguments_are_a_tool_error(lm, model, tool, depth, kind):
    model.script += [_tool_turn(tool, args_of_depth(depth, kind)), {"content": "done"}]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "done"
    told = json.loads(model.seen[-1][-1]["content"])
    assert REFUSAL in told["error"]
    for action in r.json()["actions"]:
        assert action["args"] == {} and not action["ok"]


def test_tool_arguments_at_the_limit_reach_the_tool(lm, model):
    model.script += [_tool_turn("create_loadout", args_of_depth(LIMIT)), {"content": "done"}]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 200, r.text
    [action] = r.json()["actions"]
    assert action["args"] == json.loads(args_of_depth(LIMIT))
    # the loadout validator answered, not the depth check
    assert "services must be" in action["result"]["error"]


@pytest.mark.parametrize("depth", [LIMIT + 1, 500])
def test_deep_object_tool_arguments_are_a_tool_error(lm, model, depth):
    """Arguments sent as an object, not a string, are held to the same limit."""
    args = json.loads(args_of_depth(depth))
    model.script += [_tool_turn("create_loadout", args), {"content": "done"}]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 200, r.text
    assert REFUSAL in json.loads(model.seen[-1][-1]["content"])["error"]


@pytest.mark.parametrize("depth", [500, 2000])
def test_a_deep_model_message_outside_the_arguments_is_502(lm, model, depth):
    model.script += [_tool_turn("get_status", "{}", extra=nested_value(depth))]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 502, r.text
    assert REFUSAL in r.json()["detail"]["message"]


# ── hosted providers: the reply is JSON with the arguments as objects ────────

HOSTED = {
    "anthropic": ({"provider": "anthropic", "base_url": "https://api.anthropic.com",
                   "model": "claude-x", "api_key": "fake-key"},
                  lambda args: {"content": [{"type": "tool_use", "id": "t1",
                                             "name": "create_loadout", "input": args}]},
                  {"content": [{"type": "text", "text": "done"}]}),
    "bedrock": ({"provider": "bedrock", "region": "us-east-1", "auth": "api_key",
                 "model": "anthropic.claude-x", "api_key": "fake-key"},
                lambda args: {"output": {"message": {"content": [
                    {"toolUse": {"toolUseId": "t1", "name": "create_loadout",
                                 "input": args}}]}}},
                {"output": {"message": {"content": [{"text": "done"}]}}}),
}


@pytest.fixture
def http(lm, monkeypatch):
    """httpx answered by a script of responses; records the requests."""
    script, requests = [], []

    def handler(request):
        requests.append(request)
        return script.pop(0)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    return type("Http", (), {"script": script, "requests": requests})


@pytest.mark.parametrize("depth", [LIMIT + 1, 900])
@pytest.mark.parametrize("provider", sorted(HOSTED))
def test_hosted_deep_tool_input_is_a_tool_error(lm, http, provider, depth):
    config, tool_reply, final = HOSTED[provider]
    assert lm.client.put("/api/assistant/config", json=config).status_code == 200
    args = {"name": "deep", "services": nested_value(depth)}
    http.script += [httpx.Response(200, json=tool_reply(args)), httpx.Response(200, json=final)]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 200, r.text
    assert REFUSAL in r.json()["actions"][0]["result"]["error"]
    assert len(http.requests[-1].content) < 20_000      # the deep input is not sent back


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("provider", sorted(HOSTED))
def test_hosted_reply_the_parser_cannot_read_is_502(lm, http, provider, status):
    assert lm.client.put("/api/assistant/config", json=HOSTED[provider][0]).status_code == 200
    http.script += [httpx.Response(status, content=nested(100_000, "dict").encode())]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 502, r.text


def test_hosted_deep_error_message_is_502(lm, http):
    assert lm.client.put("/api/assistant/config", json=HOSTED["anthropic"][0]).status_code == 200
    body = '{"error": {"message": %s}}' % nested(5000)
    http.script += [httpx.Response(400, content=body.encode())]
    r = lm.client.post("/api/assistant/chat", json=CHAT)
    assert r.status_code == 502, r.text


@pytest.mark.parametrize("raw", [args_of_depth(2000), args_of_depth(100_000),
                                 {"a": nested_value(2000)}])
def test_replayed_deep_arguments_are_dropped(lm, raw):
    from api import assistant_providers
    assert assistant_providers._parse_args(raw) == {}


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_model_ids_that_are_not_text_are_left_out(lm, http, provider):
    a = lm.main.assistant_api
    body = '{"data": [{"id": %s}, {"id": "real"}]}' % nested(2000)
    http.script += [httpx.Response(200, content=body.encode())]
    cfg = {"provider": provider, "base_url": "https://api.example.com/v1", "api_key": ""}
    assert asyncio.run(a.list_models(cfg)) == ["real"]


# ── MCP servers ──────────────────────────────────────────────────────────────

def _rpc(result):
    return httpx.Response(200, headers={"content-type": "application/json"},
                          content=('{"jsonrpc": "2.0", "id": 1, "result": %s}' % result).encode())


@pytest.mark.parametrize("depth", [LIMIT + 1, 2000])
def test_deep_mcp_result_is_an_mcp_error(lm, depth):
    from api import mcp
    with pytest.raises(mcp.MCPError, match=REFUSAL):
        mcp._parse_response(_rpc(nested(depth, "dict")), 1)


def test_mcp_result_at_the_limit_is_read(lm):
    from api import mcp
    # the JSON-RPC envelope is one of the levels
    assert mcp._parse_response(_rpc(nested(LIMIT - 1, "dict")), 1)


# ── the client: custom loadouts ──────────────────────────────────────────────

def _send(lm, method, path, field, depth, kind):
    body = '{"name": "deep", "%s": %s}' % (field, nested(depth - 1, kind))
    return lm.client.request(method, path, content=body,
                             headers={"content-type": "application/json"})


@pytest.mark.parametrize("kind", ["list", "dict"])
@pytest.mark.parametrize("depth", [LIMIT + 1, 500, 2000])
@pytest.mark.parametrize("field", ["services", "description", "unknown"])
@pytest.mark.parametrize("method,path", [("POST", "/loadouts"), ("PUT", "/loadouts/deep")])
def test_deep_loadout_spec_is_422(lm, method, path, field, depth, kind):
    if method == "PUT":                     # an unknown name is a 404 before the spec is read
        spec = {"name": "deep", "description": "d", "services": ["comfyui"],
                "vram_required_gb": 8}
        assert lm.client.post("/loadouts", json=spec).status_code == 201
    r = _send(lm, method, path, field, depth, kind)
    assert r.status_code == 422, r.text
    assert REFUSAL in r.text


def test_loadout_spec_at_the_limit_is_validated_as_usual(lm):
    r = _send(lm, "POST", "/loadouts", "services", LIMIT, "list")
    assert r.status_code == 422, r.text
    assert "services must be" in r.text and "nested more than" not in r.text


@pytest.mark.parametrize("depth", [LIMIT + 1, 2000])
@pytest.mark.parametrize("body", ['{"messages": %s}', '{"messages": [{"role": "user", "content": %s}]}'])
def test_deep_chat_history_is_422(lm, body, depth):
    # Already true before the depth limit: the history is never walked.
    r = lm.client.post("/api/assistant/chat", content=body % nested(depth),
                       headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
