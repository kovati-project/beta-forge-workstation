"""Loadout assistant: Anthropic and Bedrock providers, and several saved configs (#249).

No test here talks to a network: httpx is replaced by a MockTransport that
serves scripted replies and records each request, and AWS credentials come from
environment variables with the instance-metadata lookup switched off."""

import json
import sys

import httpx
import pytest

PAIR_B = {"name": "solo-pair-b", "description": "Pair B only",
          "services": ["vllm-pair-b"], "vram_required_gb": 44}

ANTHROPIC_KEY = "sk-ant-test-0123456789"
BEDROCK_KEY = "bedrock-api-key-0123456789"
CLAUDE = {"provider": "anthropic", "api_key": ANTHROPIC_KEY, "model": "claude-sonnet-5-5"}
BEDROCK = {"provider": "bedrock", "region": "us-east-1", "auth": "api_key",
           "api_key": BEDROCK_KEY, "model": "us.anthropic.claude-sonnet-5-5-v1:0"}


# ── harness ──────────────────────────────────────────────────────────────────

@pytest.fixture
def http(lm, monkeypatch):
    """Replace httpx's client with a scripted transport. `http.script` is a list
    of httpx.Response (or callables request -> Response) served in order;
    `http.requests` records every request. An unscripted request fails the test."""
    script, requests = [], []

    def handler(request):
        requests.append(request)
        assert script, f"unexpected request {request.method} {request.url}"
        step = script.pop(0)
        return step(request) if callable(step) else step

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    return type("Http", (), {"script": script, "requests": requests})


def _aws_env(monkeypatch, keys=True):
    for k in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
              "AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_WEB_IDENTITY_TOKEN_FILE",
              "AWS_BEARER_TOKEN_BEDROCK"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")        # never reach 169.254.169.254
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/config")
    if keys:
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
    else:
        monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
        monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)


def _anthropic_reply(*blocks, status=200):
    return httpx.Response(status, json={"id": "msg_1", "type": "message", "role": "assistant",
                                        "content": list(blocks), "stop_reason": "end_turn"})


def _text(t):
    return {"type": "text", "text": t}


def _tool_use(name, args, tid="toolu_1"):
    return {"type": "tool_use", "id": tid, "name": name, "input": args}


def _converse_reply(*blocks):
    return httpx.Response(200, json={"output": {"message": {"role": "assistant",
                                                            "content": list(blocks)}},
                                     "stopReason": "end_turn"})


def _body(request):
    return json.loads(request.content)


def _chat(lm, text="hi"):
    return lm.client.post("/api/assistant/chat",
                          json={"messages": [{"role": "user", "content": text}]})


def _put(lm, **cfg):
    r = lm.client.put("/api/assistant/config", json=cfg)
    assert r.status_code == 200, r.text
    return r.json()


def _create(lm, name, **cfg):
    r = lm.client.post("/api/assistant/configs", json={"name": name, **cfg})
    assert r.status_code == 200, r.text
    return r.json()


def _summary(lm, name):
    (c,) = [c for c in lm.client.get("/api/assistant/configs").json()["configs"] if c["name"] == name]
    return c


def _store(lm):
    return json.loads(lm.main.assistant_api.CONFIG_PATH.read_text())


# ── adapters: canonical <-> provider shapes ──────────────────────────────────

def _convo():
    return [
        {"role": "system", "content": "You are the assistant."},
        {"role": "user", "content": "make a loadout"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "list_loadouts", "arguments": "{}"}},
            {"id": "t2", "type": "function", "function": {"name": "get_status", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": json.dumps({"loadouts": []})},
        {"role": "tool", "tool_call_id": "t2", "content": json.dumps({"error": "boom"})},
    ]


TOOLS = [{"type": "function", "function": {
    "name": "get_status", "description": "Status.",
    "parameters": {"type": "object", "properties": {"x": {"type": "string"}}}}}]


def test_anthropic_request_shape(lm):
    p = lm.main.assistant_api.providers
    body = p.to_anthropic(_convo(), TOOLS)
    assert body["system"] == "You are the assistant."
    assert body["tools"] == [{"name": "get_status", "description": "Status.",
                              "input_schema": TOOLS[0]["function"]["parameters"]}]
    user, assistant, results = body["messages"]
    assert user == {"role": "user", "content": "make a loadout"}
    # An empty text part is not sent (the API rejects it); the calls are tool_use blocks.
    assert assistant == {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "list_loadouts", "input": {}},
        {"type": "tool_use", "id": "t2", "name": "get_status", "input": {}}]}
    # Both results of one turn travel in ONE user message, in order, errors flagged.
    assert results["role"] == "user"
    assert [(b["tool_use_id"], b.get("is_error")) for b in results["content"]] == [("t1", None), ("t2", True)]
    assert "temperature" not in body


def test_anthropic_reply_is_translated_to_a_canonical_message(lm):
    p = lm.main.assistant_api.providers
    msg = p.from_anthropic({"content": [
        {"type": "thinking", "thinking": "hmm"}, _text("Looking."),
        _tool_use("create_loadout", PAIR_B, "toolu_9"), _text("Done.")]})
    assert msg["role"] == "assistant" and msg["content"] == "Looking.\nDone."
    (call,) = msg["tool_calls"]
    assert call["id"] == "toolu_9" and call["function"]["name"] == "create_loadout"
    assert json.loads(call["function"]["arguments"]) == PAIR_B
    assert "tool_calls" not in p.from_anthropic({"content": [_text("hi")]})
    with pytest.raises(p.AssistantUnavailable):
        p.from_anthropic({"content": "nope"})


def test_converse_request_shape(lm):
    p = lm.main.assistant_api.providers
    body = p.to_converse(_convo(), TOOLS)
    assert body["system"] == [{"text": "You are the assistant."}]
    assert body["inferenceConfig"] == {"maxTokens": p.MAX_TOKENS}
    assert body["toolConfig"]["tools"] == [{"toolSpec": {
        "name": "get_status", "description": "Status.",
        "inputSchema": {"json": TOOLS[0]["function"]["parameters"]}}}]
    user, assistant, results = body["messages"]
    assert user == {"role": "user", "content": [{"text": "make a loadout"}]}
    assert [b["toolUse"]["toolUseId"] for b in assistant["content"]] == ["t1", "t2"]
    assert [(b["toolResult"]["toolUseId"], b["toolResult"].get("status"))
            for b in results["content"]] == [("t1", None), ("t2", "error")]
    # no tools -> no toolConfig (Bedrock rejects an empty list)
    assert "toolConfig" not in p.to_converse([{"role": "user", "content": "x"}], [])


def test_converse_reply_is_translated_to_a_canonical_message(lm):
    p = lm.main.assistant_api.providers
    msg = p.from_converse({"output": {"message": {"content": [
        {"text": "Ok."}, {"toolUse": {"toolUseId": "tu1", "name": "get_status", "input": {}}}]}}})
    assert msg["content"] == "Ok." and msg["tool_calls"][0]["id"] == "tu1"
    assert msg["tool_calls"][0]["function"]["arguments"] == "{}"
    with pytest.raises(p.AssistantUnavailable):
        p.from_converse({"output": {}})


def test_a_tool_call_without_an_id_is_left_for_the_tool_loop_to_name(lm):
    # test_assistant_input_shapes.py: the ids it gets there differ from step to step
    p = lm.main.assistant_api.providers
    msg = p.from_anthropic({"content": [{"type": "tool_use", "name": "get_status", "input": {}}]})
    assert msg["tool_calls"][0]["id"] is None


# ── Bedrock endpoint: derived from a validated region, never a URL ───────────

@pytest.mark.parametrize("region", ["us-east-1", "eu-central-1", "ap-southeast-2", "us-gov-west-1",
                                    "il-central-1", "ap-southeast-4"])
def test_valid_regions_derive_the_endpoint(lm, region):
    p = lm.main.assistant_api.providers
    assert p.bedrock_host(region) == f"bedrock-runtime.{region}.amazonaws.com"


def test_china_regions_use_the_cn_domain(lm):
    assert lm.main.assistant_api.providers.bedrock_host("cn-north-1") == \
        "bedrock-runtime.cn-north-1.amazonaws.com.cn"


@pytest.mark.parametrize("region", [
    "", "us-east", "US-EAST-1", "us-east-1.evil.com", "evil.com/x", "us-east-1@evil.com",
    "us-east-1/../x", "http://evil.com", "us_east_1", "us-east-1\x00", "us-east-1\nx", "a-b-1",
    "localhost", "127.0.0.1", None, 5, ["us-east-1"], "us-east-100",
])
def test_bad_regions_are_refused(lm, region):
    p = lm.main.assistant_api.providers
    with pytest.raises(ValueError):
        p.validate_region(region)
    r = lm.client.post("/api/assistant/configs", json={"name": "b", "provider": "bedrock",
                                                       "region": region, "auth": "aws"})
    assert r.status_code == 422, (region, r.text)


def test_the_model_id_is_one_escaped_path_segment(lm):
    p = lm.main.assistant_api.providers
    assert p.bedrock_url("us-east-1", "us.anthropic.claude-sonnet-5-5-v1:0") == (
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/"
        "us.anthropic.claude-sonnet-5-5-v1%3A0/converse")
    arn = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.x-v1:0"
    url = p.bedrock_url("us-east-1", arn)
    assert "/model/arn%3Aaws%3Abedrock%3Aus-east-1%3A123456789012%3Ainference-profile%2F" in url
    assert url.endswith("/converse") and url.count("/model/") == 1
    for bad in ("", "../x", "a b", "a?b", "a#b", "a\nb", "a%2Fb", "-x", "x" * 2049):
        with pytest.raises(ValueError):
            p.bedrock_url("us-east-1", bad)


@pytest.mark.parametrize("base,expected", [
    ("https://api.anthropic.com", "https://api.anthropic.com/v1/messages"),
    ("https://api.anthropic.com/", "https://api.anthropic.com/v1/messages"),
    ("https://api.anthropic.com/v1", "https://api.anthropic.com/v1/messages"),
    ("https://gw.example.com/anthropic", "https://gw.example.com/anthropic/v1/messages"),
])
def test_anthropic_urls(lm, base, expected):
    assert lm.main.assistant_api.providers.anthropic_url(base, "messages") == expected


# ── Anthropic through the whole tool loop ────────────────────────────────────

def test_anthropic_chat_runs_the_tool_loop_and_creates_a_loadout(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [_anthropic_reply(_text("Creating."), _tool_use("create_loadout", PAIR_B)),
                    _anthropic_reply(_text("Created solo-pair-b."))]
    r = _chat(lm, "make a pair B only loadout")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"] == "Created solo-pair-b." and body["provider"] == "anthropic"
    assert body["actions"][0]["tool"] == "create_loadout" and body["actions"][0]["ok"]
    assert lm.main.load_profiles()["solo-pair-b"]["custom"] is True

    first, second = http.requests
    assert str(first.url) == "https://api.anthropic.com/v1/messages"
    assert first.headers["x-api-key"] == ANTHROPIC_KEY
    assert first.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in first.headers
    b1 = _body(first)
    assert b1["model"] == "claude-sonnet-5-5" and b1["max_tokens"] > 0
    assert "CANNOT activate" not in b1["system"]            # a hosted model can propose switches
    assert {t["name"] for t in b1["tools"]} >= {"create_loadout", "activate_loadout"}
    # The second request carries the assistant's tool_use and our tool_result.
    msgs = _body(second)["messages"]
    assert msgs[-2]["content"][-1]["type"] == "tool_use"
    assert msgs[-1]["content"][0]["type"] == "tool_result"
    assert msgs[-1]["content"][0]["tool_use_id"] == "toolu_1"


def test_anthropic_tool_errors_go_back_to_the_model_flagged(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [_anthropic_reply(_tool_use("create_loadout", {**PAIR_B, "services": ["open-webui"]})),
                    _anthropic_reply(_text("That service is not available."))]
    body = _chat(lm).json()
    assert body["actions"][0]["ok"] is False
    result = _body(http.requests[1])["messages"][-1]["content"][0]
    assert result["is_error"] is True and "not defined" in result["content"]


def test_a_hosted_provider_can_propose_switches_even_when_the_default_backend_could_not(lm, http):
    """Local default (vllm-4gpu) is edit-only; a hosted config is not a managed service."""
    assert lm.client.get("/api/assistant/config").json()["can_switch"] is False
    _create(lm, "claude", activate=True, **CLAUDE)
    state = lm.client.get("/api/assistant/config").json()
    assert state["can_switch"] is True and state["self"]["service"] is None
    assert state["hosted"] is True and "hosted provider" in state["self"]["reason"]

    http.script += [_anthropic_reply(_tool_use("activate_loadout", {"name": "image-studio"})),
                    _anthropic_reply(_text("Please confirm."))]
    (prop,) = _chat(lm).json()["proposals"]
    assert prop["action"] == "activate" and not lm.docker.calls
    # The model was told it is NOT done, and was never given the proposal id.
    assert "NOT done" in json.dumps(_body(http.requests[1]))
    assert prop["id"] not in json.dumps([_body(r) for r in http.requests])
    assert lm.client.post("/api/assistant/confirm", json={"id": prop["id"]}).status_code == 200
    assert lm.state["active_profile"] == "image-studio"


# An Anthropic-compatible server on this machine or the LAN (vLLM's /v1/messages, a
# LiteLLM proxy) is not hosted: it is matched like an OpenAI-compatible backend, so
# self-protection still stops a switch that would take it down.

@pytest.mark.parametrize("url,service", [
    ("http://vllm-4gpu:8000", "vllm-4gpu"),
    ("http://vllm-4gpu:8000/v1", "vllm-4gpu"),
    ("http://localhost:8002", "vllm-4gpu"),
    ("http://host.docker.internal:8014", "vllm-huihui"),
])
def test_a_local_anthropic_compatible_server_on_a_managed_service_cannot_switch(lm, http, url, service):
    cfg = _create(lm, "local-claude", activate=True, provider="anthropic", base_url=url, model="m")
    assert cfg["self"]["service"] == service and cfg["hosted"] is False
    assert cfg["can_switch"] is False and service in cfg["switch_refusal"]
    http.script += [_anthropic_reply(_tool_use("activate_loadout", {"name": "image-studio"}),
                                     _tool_use("stop_loadouts", {}, "toolu_2")),
                    _anthropic_reply(_text("Can't."))]
    body = _chat(lm).json()
    assert [a["ok"] for a in body["actions"]] == [False, False] and body["proposals"] == []
    assert service in body["actions"][0]["result"]["error"]
    assert "CANNOT activate" in _body(http.requests[0])["system"]
    assert not lm.docker.calls and lm.state["switching"] is False


def test_confirm_is_refused_when_the_active_config_became_a_local_anthropic_server(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [_anthropic_reply(_tool_use("activate_loadout", {"name": "image-studio"})),
                    _anthropic_reply(_text("Confirm?"))]
    (prop,) = _chat(lm).json()["proposals"]
    _create(lm, "local-claude", activate=True, provider="anthropic", base_url="http://vllm-4gpu:8000")
    r = lm.client.post("/api/assistant/confirm", json={"id": prop["id"]})
    assert r.status_code == 409 and "vllm-4gpu" in r.json()["detail"]["message"]
    assert not lm.docker.calls


@pytest.mark.parametrize("url", ["http://192.168.1.20:4000", "http://litellm:4000", "http://gateway.local:4000"])
def test_a_lan_anthropic_gateway_that_is_not_a_managed_service_can_switch(lm, url):
    cfg = _create(lm, "gw", activate=True, provider="anthropic", base_url=url, model="m")
    assert cfg["self"]["service"] is None and cfg["can_switch"] is True and cfg["hosted"] is False


def test_runs_on_still_applies_to_a_local_anthropic_server(lm):
    cfg = _create(lm, "gw", activate=True, provider="anthropic", base_url="http://192.168.1.20:4000",
                  model="m", runs_on="vllm-pair-a")
    assert cfg["self"]["service"] == "vllm-pair-a" and cfg["can_switch"] is False
    cfg = _create(lm, "gw2", activate=True, provider="anthropic", base_url="http://vllm-4gpu:8000",
                  model="m", runs_on="external")
    assert cfg["self"]["service"] is None and cfg["can_switch"] is True


@pytest.mark.parametrize("url", ["https://api.anthropic.com", "https://gw.example.com", "https://8.8.8.8"])
def test_anthropic_at_a_public_host_is_hosted(lm, url):
    cfg = _create(lm, "claude", activate=True, provider="anthropic", base_url=url, api_key=ANTHROPIC_KEY)
    assert cfg["hosted"] is True and cfg["self"]["service"] is None
    assert lm.main.assistant_api.is_hosted({"provider": "bedrock"}) is True
    assert lm.main.assistant_api.is_hosted({"provider": "openai", "base_url": "https://api.example.com/v1"}) is False


def test_a_local_anthropic_server_gets_the_full_status_a_hosted_one_does_not(lm, http):
    lm.state["last_error"] = "failed\nSECRET_TOKEN=abc"
    _create(lm, "gw", activate=True, provider="anthropic", base_url="http://192.168.1.20:4000", model="m")
    http.script += [_anthropic_reply(_tool_use("get_status", {})), _anthropic_reply(_text("ok"))]
    _chat(lm)
    assert "SECRET_TOKEN" in json.dumps(_body(http.requests[1]))        # not hosted: unchanged

    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [_anthropic_reply(_tool_use("get_status", {})), _anthropic_reply(_text("ok"))]
    _chat(lm)
    assert "SECRET_TOKEN" not in json.dumps(_body(http.requests[3]))


def test_runs_on_cannot_make_a_hosted_provider_a_managed_service(lm):
    cfg = _create(lm, "claude", activate=True, runs_on="vllm-4gpu", **CLAUDE)
    assert cfg["can_switch"] is True and cfg["self"]["service"] is None


def test_confirm_checks_self_protection_against_the_config_active_now(lm, http):
    """A proposal made through a hosted model is refused if the active config has
    since been switched to the local vLLM that every switch would stop."""
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [_anthropic_reply(_tool_use("activate_loadout", {"name": "image-studio"})),
                    _anthropic_reply(_text("Confirm?"))]
    (prop,) = _chat(lm).json()["proposals"]
    assert lm.client.post("/api/assistant/configs/default/activate").status_code == 200
    r = lm.client.post("/api/assistant/confirm", json={"id": prop["id"]})
    assert r.status_code == 409 and "vllm-4gpu" in r.json()["detail"]["message"]
    assert not lm.docker.calls


def test_anthropic_errors_are_502_and_never_echo_the_key(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(401, json={"type": "error", "error": {
        "type": "authentication_error", "message": f"invalid x-api-key {ANTHROPIC_KEY}"}}))
    r = _chat(lm)
    assert r.status_code == 502
    assert "HTTP 401" in r.json()["detail"]["message"] and "refused" in r.json()["detail"]["message"]
    assert ANTHROPIC_KEY not in r.text


def test_anthropic_unreachable_is_502_and_never_echoes_the_key(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)

    def boom(request):
        raise httpx.ConnectError(f"cannot connect with {ANTHROPIC_KEY}")
    http.script.append(boom)
    r = _chat(lm)
    assert r.status_code == 502 and "unreachable" in r.json()["detail"]["message"]
    assert ANTHROPIC_KEY not in r.text


def test_anthropic_does_not_follow_redirects(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(302, headers={"location": "http://169.254.169.254/x"}))
    assert _chat(lm).status_code == 502
    assert len(http.requests) == 1


def test_anthropic_without_a_model_uses_the_first_listed(lm, http):
    _create(lm, "claude", activate=True, provider="anthropic", api_key=ANTHROPIC_KEY)
    http.script += [httpx.Response(200, json={"data": [{"id": "claude-opus-5-5"}, {"id": "claude-haiku-5-5"}]}),
                    _anthropic_reply(_text("hello"))]
    body = _chat(lm).json()
    assert body["model"] == "claude-opus-5-5"
    assert http.requests[0].method == "GET" and http.requests[0].url.path == "/v1/models"
    assert _body(http.requests[1])["model"] == "claude-opus-5-5"


def test_anthropic_model_is_not_required_or_hardcoded(lm):
    _create(lm, "claude", provider="anthropic", api_key=ANTHROPIC_KEY)
    assert _summary(lm, "claude")["model"] == ""
    assert _summary(lm, "claude")["base_url"] == "https://api.anthropic.com"


# ── Bedrock through the whole tool loop ──────────────────────────────────────

def test_bedrock_api_key_chat_runs_the_tool_loop(lm, http):
    _create(lm, "bedrock", activate=True, **BEDROCK)
    http.script += [_converse_reply({"text": "On it."},
                                    {"toolUse": {"toolUseId": "tu1", "name": "create_loadout", "input": PAIR_B}}),
                    _converse_reply({"text": "Created."})]
    r = _chat(lm, "make one")
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "Created." and r.json()["provider"] == "bedrock"
    assert lm.main.load_profiles()["solo-pair-b"]["custom"] is True

    first, second = http.requests
    assert first.url.host == "bedrock-runtime.us-east-1.amazonaws.com"
    assert first.url.raw_path.decode() == "/model/us.anthropic.claude-sonnet-5-5-v1%3A0/converse"
    assert first.headers["authorization"] == f"Bearer {BEDROCK_KEY}"
    assert "x-api-key" not in first.headers
    assert _body(first)["toolConfig"]["tools"]
    last = _body(second)["messages"][-1]["content"][0]["toolResult"]
    assert last["toolUseId"] == "tu1"


def test_bedrock_proposals_stay_available(lm, http):
    _create(lm, "bedrock", activate=True, **BEDROCK)
    http.script += [_converse_reply({"toolUse": {"toolUseId": "a", "name": "stop_loadouts", "input": {}}}),
                    _converse_reply({"text": "Please confirm."})]
    body = _chat(lm).json()
    assert [p["action"] for p in body["proposals"]] == ["stop"]
    assert not lm.docker.downs


def test_bedrock_signs_with_sigv4_from_the_aws_credential_chain(lm, http, monkeypatch):
    _aws_env(monkeypatch)
    _create(lm, "bedrock", activate=True, provider="bedrock", region="eu-central-1",
            auth="aws", model="eu.anthropic.claude-sonnet-5-5-v1:0")
    http.script.append(_converse_reply({"text": "hi"}))
    assert _chat(lm).json()["reply"] == "hi"
    (req,) = http.requests
    auth = req.headers["authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/eu-central-1/bedrock/aws4_request" in auth and "Signature=" in auth
    assert "x-amz-date" in req.headers
    assert req.url.host == "bedrock-runtime.eu-central-1.amazonaws.com"
    assert "wJalrXUtnFEMI" not in json.dumps(dict(req.headers))        # the secret is never sent


def test_bedrock_with_session_credentials_sends_the_token(lm, http, monkeypatch):
    _aws_env(monkeypatch)
    monkeypatch.setenv("AWS_SESSION_TOKEN", "session-token-xyz")
    _create(lm, "bedrock", activate=True, provider="bedrock", region="us-east-1", auth="aws",
            model="m.v1:0")
    http.script.append(_converse_reply({"text": "hi"}))
    assert _chat(lm).status_code == 200
    assert http.requests[0].headers["x-amz-security-token"] == "session-token-xyz"


def test_bedrock_without_aws_credentials_says_so(lm, http, monkeypatch):
    _aws_env(monkeypatch, keys=False)
    _create(lm, "bedrock", activate=True, provider="bedrock", region="us-east-1", auth="aws",
            model="m.v1:0")
    r = _chat(lm)
    assert r.status_code == 502 and "No AWS credentials" in r.json()["detail"]["message"]
    assert http.requests == []                      # nothing was sent unsigned


def test_bedrock_without_boto3_says_so_and_api_keys_still_work(lm, http, monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)             # import boto3 -> ImportError
    _create(lm, "aws", activate=True, provider="bedrock", region="us-east-1", auth="aws",
            model="m.v1:0")
    r = _chat(lm)
    assert r.status_code == 502 and "boto3 is not installed" in r.json()["detail"]["message"]
    _create(lm, "key", activate=True, **BEDROCK)
    http.script.append(_converse_reply({"text": "hi"}))
    assert _chat(lm).status_code == 200


def test_bedrock_needs_a_model_and_has_no_default(lm, http):
    _create(lm, "bedrock", activate=True, provider="bedrock", region="us-east-1", auth="api_key",
            api_key=BEDROCK_KEY)
    assert _summary(lm, "bedrock")["model"] == ""
    r = _chat(lm)
    assert r.status_code == 422 and "model" in r.json()["detail"]["message"].lower()
    assert http.requests == []


def test_bedrock_error_replies_never_echo_the_key(lm, http):
    _create(lm, "bedrock", activate=True, **BEDROCK)
    http.script.append(httpx.Response(403, json={"message": f"bad token {BEDROCK_KEY}"}))
    r = _chat(lm)
    assert r.status_code == 502 and "HTTP 403" in r.json()["detail"]["message"]
    assert BEDROCK_KEY not in r.text


def test_an_error_echoing_a_signed_request_shows_no_credential(lm, http, monkeypatch):
    """With the AWS chain the config holds no key: what was sent is the secret."""
    _aws_env(monkeypatch)
    monkeypatch.setenv("AWS_SESSION_TOKEN", "FAKEsession0123456789")
    _create(lm, "bedrock", activate=True, provider="bedrock", region="us-east-1", auth="aws",
            model="m.v1:0")

    def refuse(req):
        # as for a token from a profile or an instance role: the redactor does
        # not know it from the environment, only from the request that was sent
        monkeypatch.delenv("AWS_SESSION_TOKEN")
        return httpx.Response(403, json={"message": "bad request: " + " ".join(
            [req.headers["authorization"], req.headers["x-amz-security-token"]])})
    http.script.append(refuse)
    r = _chat(lm)
    assert r.status_code == 502, r.text
    (req,) = http.requests
    assert req.headers["authorization"] not in r.text and "Signature=" not in r.text
    assert "FAKEsession0123456789" not in r.text


@pytest.mark.parametrize("answer", ["<html>", "[]"], ids=["not json", "not an object"])
def test_a_200_that_is_no_reply_is_a_502(lm, http, answer):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, text=answer))
    assert _chat(lm).status_code == 502


@pytest.mark.parametrize("config, reply", [(CLAUDE, _anthropic_reply), (BEDROCK, _converse_reply)],
                         ids=["anthropic", "bedrock"])
def test_a_block_that_is_no_object_does_not_end_the_reply(lm, http, config, reply):
    _create(lm, "other", activate=True, **config)
    http.script.append(reply("junk", {"type": "text", "text": "still here"}))
    assert _chat(lm).json()["reply"] == "still here"


def test_an_unusable_model_list_is_reported_not_raised(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={"data": [1]}))
    r = lm.client.post("/api/assistant/test", json={})
    assert r.status_code == 200 and r.json()["ok"] is False, r.text


def test_an_anthropic_model_without_an_id_is_not_offered(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={"data": [{"id": ""}, {"id": "real"}]}))
    assert lm.client.post("/api/assistant/test", json={}).json()["models"] == ["real"]


def test_a_saved_bedrock_region_that_is_no_region_is_a_502(lm, http):
    """A config edited by hand: nothing checked it on the way in."""
    lm.main.assistant_api.CONFIG_PATH.write_text(json.dumps({
        "version": 2, "active": "b", "configs": {"b": {**BEDROCK, "region": "nowhere"}}}))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert http.requests == []


# ── Test button ──────────────────────────────────────────────────────────────

def test_test_anthropic_lists_models_and_returns_no_key(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={"data": [{"id": "claude-haiku-5-5"}]}))
    r = lm.client.post("/api/assistant/configs/claude/test", json={})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["models"] == ["claude-haiku-5-5"]
    assert r.json()["provider"] == "anthropic" and ANTHROPIC_KEY not in r.text
    assert http.requests[0].headers["x-api-key"] == ANTHROPIC_KEY


def test_test_reports_a_refused_key_as_not_ok(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(401, json={"error": {"message": "invalid x-api-key"}}))
    r = lm.client.post("/api/assistant/test", json={})
    assert r.status_code == 200 and r.json()["ok"] is False and "HTTP 401" in r.json()["error"]


def test_test_bedrock_sends_one_short_message_to_the_model(lm, http):
    _create(lm, "bedrock", activate=True, **BEDROCK)
    http.script.append(_converse_reply({"text": "ok"}))
    r = lm.client.post("/api/assistant/configs/bedrock/test", json={})
    assert r.json() == {"ok": True, "provider": "bedrock",
                        "endpoint": "bedrock-runtime.us-east-1.amazonaws.com", "base_url": None,
                        "models": [BEDROCK["model"]]}
    (req,) = http.requests
    assert "toolConfig" not in _body(req) and len(_body(req)["messages"]) == 1


def test_test_bedrock_without_a_model_asks_for_one(lm, http):
    _create(lm, "bedrock", provider="bedrock", region="us-east-1", auth="api_key", api_key=BEDROCK_KEY)
    r = lm.client.post("/api/assistant/configs/bedrock/test", json={})
    assert r.json()["ok"] is False and "model" in r.json()["error"]
    assert http.requests == []


@pytest.mark.parametrize("override", [
    {"base_url": "https://gw.example.com"},                      # another URL
    {"provider": "bedrock", "region": "us-east-1", "auth": "api_key", "model": "m.v1:0"},   # another provider
])
def test_test_never_sends_a_stored_key_to_a_different_endpoint(lm, http, override):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={"data": []}) if "base_url" in override
                       else _converse_reply({"text": "ok"}))
    out = lm.client.post("/api/assistant/configs/claude/test", json=override).json()
    for req in http.requests:
        assert ANTHROPIC_KEY not in json.dumps(dict(req.headers))
        assert req.headers.get("x-api-key", "") == "" and "authorization" not in req.headers
    if "base_url" not in override:         # Bedrock with no key of its own: refuses to send anything
        assert out["ok"] is False and http.requests == []


def test_test_sends_a_key_supplied_in_the_request_and_the_stored_key_only_to_the_stored_endpoint(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script += [httpx.Response(200, json={"data": []})] * 3
    lm.client.post("/api/assistant/configs/claude/test", json={"base_url": "https://api.anthropic.com/"})
    lm.client.post("/api/assistant/configs/claude/test", json={"base_url": "https://gw.example.com",
                                                                "api_key": "sk-typed-123"})
    lm.client.post("/api/assistant/configs/claude/test", json={"model": "other-model"})
    assert [r.headers["x-api-key"] for r in http.requests] == [ANTHROPIC_KEY, "sk-typed-123", ANTHROPIC_KEY]


def test_test_of_an_unsaved_form_does_not_save_it(lm, http):
    http.script.append(httpx.Response(200, json={"data": []}))
    r = lm.client.post("/api/assistant/test", json={"provider": "anthropic", "api_key": "sk-draft-123456"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert not lm.main.assistant_api.CONFIG_PATH.exists()
    assert [c["name"] for c in lm.client.get("/api/assistant/configs").json()["configs"]] == ["default"]
    assert lm.client.get("/api/assistant/config").json()["provider"] == "openai"


OPENAI_KEY = "sk-lan-test-0123456789"
LAN = {"provider": "openai", "base_url": "http://10.0.0.5:8000/v1", "model": "m", "api_key": OPENAI_KEY}


def _sent(requests):
    return "".join(json.dumps(dict(r.headers)) for r in requests)


@pytest.mark.parametrize("active", [LAN, CLAUDE, BEDROCK], ids=["openai", "anthropic", "bedrock"])
def test_test_of_a_new_config_does_not_use_the_active_configs_key(lm, http, active):
    _create(lm, "keyed", activate=True, **active)
    form = {k: v for k, v in active.items() if k != "api_key"}        # same endpoint, key left empty
    if active["provider"] != "bedrock":                  # bedrock sends nothing without a key
        http.script.append(httpx.Response(401, json={"error": {"message": "no key"}}))
    r = lm.client.post("/api/assistant/configs/test", json=form)
    assert r.status_code == 200 and r.json()["ok"] is False, r.text
    assert active["api_key"] not in _sent(http.requests)
    assert len(http.requests) == (0 if active["provider"] == "bedrock" else 1)
    _create(lm, "copy", **form)                          # and Create stores what was tested
    assert _store(lm)["configs"]["copy"]["api_key"] == ""


def test_test_of_a_new_config_uses_the_typed_key_and_saves_nothing(lm, http):
    http.script.append(httpx.Response(200, json={"data": [{"id": "m"}]}))
    r = lm.client.post("/api/assistant/configs/test",            # the body Create takes
                       json={**LAN, "name": "lan", "activate": True})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert http.requests[0].headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert OPENAI_KEY not in r.text
    assert not lm.main.assistant_api.CONFIG_PATH.exists()


def test_test_of_a_new_config_validates_like_create(lm, http):
    for body in ({"provider": "anthropic", "base_url": "http://169.254.169.254"},
                 {"base_url": "http://***@10.0.0.5:8000/v1"},
                 {"provider": "bedrock"},
                 {"region": "us-east-1"}):
        tried = lm.client.post("/api/assistant/configs/test", json=body)
        made = lm.client.post("/api/assistant/configs", json={"name": "x", **body})
        assert tried.status_code == made.status_code == 422, body
        assert tried.json() == made.json()
    assert http.requests == []


def test_a_saved_config_named_test_is_still_reachable(lm, http):
    _create(lm, "test", **CLAUDE)
    assert lm.client.put("/api/assistant/configs/test", json={"model": "m2"}).status_code == 200
    http.script.append(httpx.Response(200, json={"data": []}))
    assert lm.client.post("/api/assistant/configs/test/test", json={}).json()["ok"] is True
    assert http.requests[0].headers["x-api-key"] == ANTHROPIC_KEY          # its own key
    assert lm.client.delete("/api/assistant/configs/test").status_code == 200


def test_test_and_save_share_the_url_target_rules(lm, http):
    for url in ("http://169.254.169.254", "https://metadata.google.internal", "http://[fe80::1]"):
        r = lm.client.post("/api/assistant/test", json={"provider": "anthropic", "base_url": url})
        assert r.status_code == 422, url
        r = lm.client.post("/api/assistant/configs", json={"name": "x", "provider": "anthropic", "base_url": url})
        assert r.status_code == 422, url
    assert http.requests == []


def test_test_unknown_config_is_404(lm):
    assert lm.client.post("/api/assistant/configs/nope/test", json={}).status_code == 404


# ── Config validation ────────────────────────────────────────────────────────

@pytest.mark.parametrize("cfg,why", [
    ({"provider": "gemini"}, "provider"),
    ({"provider": "anthropic", "region": "us-east-1"}, "unknown"),          # bedrock field
    ({"provider": "bedrock", "region": "us-east-1", "base_url": "https://x.example.com"}, "unknown"),
    ({"provider": "openai", "auth": "aws"}, "unknown"),
    ({"provider": "bedrock"}, "region is required"),
    ({"provider": "bedrock", "region": "us-east-1", "auth": "iam"}, "auth"),
    ({"provider": "bedrock", "region": "us-east-1", "auth": "aws", "api_key": "k" * 20}, "credential chain"),
    ({"provider": "bedrock", "region": "us-east-1", "model": "a b"}, "model"),
    ({"provider": "bedrock", "region": "us-east-1", "model": "../../x"}, "model"),
    ({"provider": "anthropic", "base_url": "http://api.example.com"}, "https"),
    ({"provider": "anthropic", "base_url": "https://u:p@api.example.com"}, "credentials"),
    ({"provider": "anthropic", "base_url": "ftp://api.example.com"}, "http"),
    ({"provider": "anthropic", "api_key": "a\nb: c"}, "api_key"),
    ({"provider": "anthropic", "api_key": 5}, "api_key"),
    ({"provider": "anthropic", "timeout_s": 1}, "timeout"),
    ({"provider": "anthropic", "runs_on": "nope"}, "runs_on"),
])
def test_invalid_configs_are_refused_with_the_reason(lm, cfg, why):
    r = lm.client.post("/api/assistant/configs", json={"name": "x", **cfg})
    assert r.status_code == 422 and why.lower() in r.json()["detail"]["message"].lower(), r.text
    assert [c["name"] for c in lm.client.get("/api/assistant/configs").json()["configs"]] == ["default"]


def test_http_is_allowed_for_a_local_anthropic_compatible_gateway_only(lm):
    for url in ("http://localhost:4000", "http://litellm:4000", "http://192.168.1.20:4000",
                "http://gateway.local:4000"):
        assert _create(lm, "gw", provider="anthropic", base_url=url, api_key="k-1234567")
        lm.client.delete("/api/assistant/configs/gw")
    for url in ("http://api.example.com", "http://8.8.8.8"):
        r = lm.client.post("/api/assistant/configs", json={"name": "gw", "provider": "anthropic", "base_url": url})
        assert r.status_code == 422


def test_an_anthropic_base_url_is_normalized(lm):
    _create(lm, "gw", provider="anthropic", base_url="https://gw.example.com/anthropic/v1/", api_key="k-1234567")
    assert _summary(lm, "gw")["base_url"] == "https://gw.example.com/anthropic"


# ── Keys are write-only ──────────────────────────────────────────────────────

def test_keys_are_never_returned_by_any_route(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    _create(lm, "bedrock", **BEDROCK)
    http.script += [httpx.Response(200, json={"data": []})] * 2
    texts = [
        lm.client.get("/api/assistant/config").text,
        lm.client.get("/api/assistant/configs").text,
        lm.client.put("/api/assistant/configs/bedrock", json={"model": "m2.v1:0"}).text,
        lm.client.post("/api/assistant/configs/claude/activate").text,
        lm.client.post("/api/assistant/configs/claude/test", json={}).text,
        lm.client.post("/api/assistant/test", json={"model": "x"}).text,
        lm.client.delete("/api/assistant/configs/bedrock").text,
    ]
    blob = "\n".join(texts)
    assert ANTHROPIC_KEY not in blob and BEDROCK_KEY not in blob and "api_key\":" not in blob
    assert _summary(lm, "claude")["api_key_set"] is True
    assert "api_key" not in _summary(lm, "claude")


def test_a_failing_request_does_not_log_or_return_the_key(lm, http, caplog):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(500, text=f"upstream said {ANTHROPIC_KEY}"))
    r = _chat(lm)
    assert ANTHROPIC_KEY not in r.text and ANTHROPIC_KEY not in caplog.text


def test_the_config_file_is_0600_and_keys_live_only_there(lm):
    _create(lm, "claude", **CLAUDE)
    path = lm.main.assistant_api.CONFIG_PATH
    assert path.stat().st_mode & 0o777 == 0o600
    assert _store(lm)["configs"]["claude"]["api_key"] == ANTHROPIC_KEY


def test_omitting_the_key_keeps_it_and_an_empty_key_clears_it(lm):
    _create(lm, "claude", **CLAUDE)
    lm.client.put("/api/assistant/configs/claude", json={"model": "claude-haiku-5-5"})
    assert _summary(lm, "claude")["api_key_set"] is True and _summary(lm, "claude")["model"] == "claude-haiku-5-5"
    lm.client.put("/api/assistant/configs/claude", json={"api_key": ""})
    assert _summary(lm, "claude")["api_key_set"] is False


@pytest.mark.parametrize("change", [
    {"base_url": "https://gw.example.com"},
    {"provider": "openai", "base_url": "https://api.example.com/v1"},
    {"provider": "bedrock", "region": "us-east-1", "auth": "api_key"},
])
def test_changing_the_endpoint_or_provider_drops_the_stored_key(lm, change):
    _create(lm, "claude", **CLAUDE)
    lm.client.put("/api/assistant/configs/claude", json=change)
    assert _summary(lm, "claude")["api_key_set"] is False
    assert _store(lm)["configs"]["claude"]["api_key"] == ""


def test_changing_the_endpoint_with_a_new_key_keeps_the_new_key(lm):
    _create(lm, "claude", **CLAUDE)
    lm.client.put("/api/assistant/configs/claude", json={"base_url": "https://gw.example.com", "api_key": "new-key-123"})
    assert _store(lm)["configs"]["claude"]["api_key"] == "new-key-123"


def test_changing_the_bedrock_region_or_auth_drops_the_stored_key(lm):
    _create(lm, "bedrock", **BEDROCK)
    lm.client.put("/api/assistant/configs/bedrock", json={"model": "m.v1:0"})
    assert _summary(lm, "bedrock")["api_key_set"] is True            # same endpoint: kept
    lm.client.put("/api/assistant/configs/bedrock", json={"region": "eu-west-1"})
    assert _summary(lm, "bedrock")["api_key_set"] is False
    lm.client.put("/api/assistant/configs/bedrock", json={"api_key": BEDROCK_KEY})
    assert _summary(lm, "bedrock")["api_key_set"] is True
    lm.client.put("/api/assistant/configs/bedrock", json={"auth": "aws"})
    assert _summary(lm, "bedrock")["api_key_set"] is False


def test_provider_change_starts_from_that_providers_defaults(lm):
    _create(lm, "x", provider="openai", base_url="https://api.example.com/v1", model="gpt-x", api_key="k-123456")
    lm.client.put("/api/assistant/configs/x", json={"provider": "anthropic"})
    c = _summary(lm, "x")
    assert c["provider"] == "anthropic" and c["base_url"] == "https://api.anthropic.com" and c["model"] == ""
    assert c["api_key_set"] is False and "region" not in c


# ── Saved configs: CRUD, activation, migration ───────────────────────────────

def test_a_fresh_install_has_one_config_named_default(lm):
    out = lm.client.get("/api/assistant/configs").json()
    assert out["active"] == "default" and out["providers"] == ["openai", "anthropic", "bedrock"]
    (c,) = out["configs"]
    assert c["name"] == "default" and c["provider"] == "openai" and c["active"] is True
    assert c["base_url"] == "http://vllm-4gpu:8000/v1"


def test_the_old_single_config_file_becomes_the_config_named_default(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    path.write_text(json.dumps({"base_url": "https://api.example.com/v1", "model": "gpt-x",
                                "api_key": "sk-legacy-123456", "runs_on": "external", "timeout_s": 90}))
    out = lm.client.get("/api/assistant/configs").json()
    assert out["active"] == "default"
    (c,) = out["configs"]
    assert (c["name"], c["provider"], c["base_url"], c["model"], c["runs_on"], c["timeout_s"]) == \
        ("default", "openai", "https://api.example.com/v1", "gpt-x", "external", 90)
    assert c["api_key_set"] is True and "sk-legacy-123456" not in json.dumps(out)
    # rewritten in the new shape, key kept, still 0600
    saved = json.loads(path.read_text())
    assert saved["version"] == 2 and saved["active"] == "default"
    assert saved["configs"]["default"]["api_key"] == "sk-legacy-123456"
    assert path.stat().st_mode & 0o777 == 0o600
    # the old file is kept for a rollback, byte for byte, 0600, and never overwritten
    bak = path.with_name(path.name + ".v1.bak")
    assert json.loads(bak.read_text()) == {"base_url": "https://api.example.com/v1", "model": "gpt-x",
                                           "api_key": "sk-legacy-123456", "runs_on": "external", "timeout_s": 90}
    assert bak.stat().st_mode & 0o777 == 0o600
    lm.client.put("/api/assistant/config", json={"model": "gpt-y"})
    assert json.loads(bak.read_text())["model"] == "gpt-x"
    # and chat uses it unchanged
    assert lm.client.get("/api/assistant/config").json()["base_url"] == "https://api.example.com/v1"


def test_migration_ignores_unknown_legacy_fields_and_survives_a_corrupt_file(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    path.write_text(json.dumps({"base_url": "http://localhost:8002/v1", "junk": 1}))
    assert "junk" not in _store_after_get(lm)["configs"]["default"]
    path.write_text("{not json")
    assert lm.client.get("/api/assistant/config").status_code == 503
    assert path.read_text() == "{not json"      # never saved over


def _store_after_get(lm):
    lm.client.get("/api/assistant/config")
    return _store(lm)


def test_create_list_edit_activate_delete(lm):
    _create(lm, "local", base_url="http://192.168.1.20:8000", model="qwen")
    _create(lm, "claude", **CLAUDE)
    names = lambda: [(c["name"], c["active"]) for c in lm.client.get("/api/assistant/configs").json()["configs"]]
    assert names() == [("claude", False), ("default", True), ("local", False)]

    out = lm.client.post("/api/assistant/configs/claude/activate").json()
    assert out["name"] == "claude" and out["provider"] == "anthropic" and out["can_switch"] is True
    assert names() == [("claude", True), ("default", False), ("local", False)]
    assert lm.client.get("/api/assistant/config").json()["name"] == "claude"

    # PUT /config edits the ACTIVE config; PUT /configs/{name} any
    _put(lm, model="claude-haiku-5-5")
    assert _summary(lm, "claude")["model"] == "claude-haiku-5-5"
    lm.client.put("/api/assistant/configs/local", json={"model": "qwen2"})
    assert _summary(lm, "local")["model"] == "qwen2" and _summary(lm, "claude")["model"] == "claude-haiku-5-5"

    assert lm.client.delete("/api/assistant/configs/local").status_code == 200
    assert names() == [("claude", True), ("default", False)]


def test_the_active_config_cannot_be_deleted_so_there_is_always_one(lm):
    r = lm.client.delete("/api/assistant/configs/default")
    assert r.status_code == 409 and "active" in r.json()["detail"]["message"]
    _create(lm, "claude", **CLAUDE)
    assert lm.client.delete("/api/assistant/configs/default").status_code == 409
    lm.client.post("/api/assistant/configs/claude/activate")
    assert lm.client.delete("/api/assistant/configs/default").status_code == 200
    assert lm.client.get("/api/assistant/config").json()["name"] == "claude"


def test_create_can_activate_in_the_same_request(lm):
    out = _create(lm, "claude", activate=True, **CLAUDE)
    assert out["name"] == "claude" and out["provider"] == "anthropic"


def test_conflicts_and_unknown_names(lm):
    _create(lm, "claude", **CLAUDE)
    assert lm.client.post("/api/assistant/configs", json={"name": "claude"}).status_code == 409
    for call in (lambda: lm.client.put("/api/assistant/configs/nope", json={}),
                 lambda: lm.client.delete("/api/assistant/configs/nope"),
                 lambda: lm.client.post("/api/assistant/configs/nope/activate")):
        assert call().status_code == 404


@pytest.mark.parametrize("name", ["", "Claude", "has space", "-x", ".x", "a/b", "a" * 41, "x\n", None, 5, "../x"])
def test_config_names_are_restricted(lm, name):
    body = {} if name is None else {"name": name}
    assert lm.client.post("/api/assistant/configs", json=body).status_code == 422


def test_there_is_a_limit_on_saved_configs(lm):
    limit = lm.main.assistant_api.MAX_CONFIGS
    for i in range(limit - 1):
        _create(lm, f"c{i}", base_url="http://localhost:8000")
    r = lm.client.post("/api/assistant/configs", json={"name": "one-too-many"})
    assert r.status_code == 409


def test_a_stored_active_name_that_no_longer_exists_falls_back(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    path.write_text(json.dumps({"version": 2, "active": "gone", "configs": {
        "b": {"provider": "anthropic", "api_key": "k-1234567"}, "a": {"provider": "openai"}}}))
    assert lm.client.get("/api/assistant/configs").json()["active"] == "a"


def test_a_stored_config_with_junk_is_cleaned_not_trusted(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    path.write_text(json.dumps({"version": 2, "active": "x", "configs": {
        "x": {"provider": "anthropic", "region": "us-east-1", "evil": 1},
        "Bad Name": {"provider": "openai"}, "y": "str"}}))
    cfgs = lm.client.get("/api/assistant/configs").json()["configs"]
    assert [c["name"] for c in cfgs] == ["x"] and "region" not in cfgs[0] and "evil" not in cfgs[0]


# ── Data that reaches a hosted provider ──────────────────────────────────────

def test_a_hosted_model_sees_only_the_first_line_of_a_switch_error(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    lm.state["last_error"] = "Switch to 'x' failed: compose up exited 1\nSECRET_TOKEN=abc123\n" + "log line\n" * 50
    http.script += [_anthropic_reply(_tool_use("get_status", {})), _anthropic_reply(_text("ok"))]
    _chat(lm)
    sent = json.dumps(_body(http.requests[1]))
    assert "compose up exited 1" in sent and "SECRET_TOKEN" not in sent and "log line" not in sent


def test_a_local_model_still_gets_the_full_status(lm, monkeypatch):
    ops = lm.main._AssistantOps(hosted=False)
    lm.state["last_error"] = "a\nb"
    assert ops.status()["last_error"] == "a\nb"
    assert lm.main._AssistantOps(hosted=True).status()["last_error"] == "a"


def test_the_tools_a_hosted_model_can_call_are_unchanged(lm):
    names = {t["function"]["name"] for t in lm.main.assistant_api.TOOLS}
    assert names == {"list_loadouts", "get_status", "create_loadout", "update_loadout",
                     "activate_loadout", "stop_loadouts"}


# ── Access ───────────────────────────────────────────────────────────────────

def test_config_routes_need_admin_for_writes_when_enforcement_is_on(lm, monkeypatch):
    from api import access
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    for method, path in [("POST", "/api/assistant/configs"), ("PUT", "/api/assistant/configs/x"),
                         ("DELETE", "/api/assistant/configs/x"),
                         ("POST", "/api/assistant/configs/x/activate"),
                         ("POST", "/api/assistant/configs/x/test")]:
        assert access.requires_admin(method, path), (method, path)
    assert access.is_protected("GET", "/api/assistant/configs")
    assert not access.requires_admin("GET", "/api/assistant/configs")


def test_region_and_model_are_stripped_before_they_are_stored(lm):
    _create(lm, "b", provider="bedrock", region=" us-east-1 ", auth="aws", model=" m.v1:0 ")
    c = _summary(lm, "b")
    assert c["region"] == "us-east-1" and c["model"] == "m.v1:0"


def test_a_fresh_install_and_an_already_migrated_file_make_no_backup(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    bak = path.with_name(path.name + ".v1.bak")
    lm.client.get("/api/assistant/config")
    _create(lm, "claude", **CLAUDE)
    assert not bak.exists()


def test_a_later_v1_file_is_backed_up_under_a_timestamped_name(lm):
    a = lm.main.assistant_api
    path = a.CONFIG_PATH
    first = {"base_url": "https://api.example.com/v1", "model": "one"}
    path.write_text(json.dumps(first))
    lm.client.get("/api/assistant/config")
    bak = path.with_name(path.name + ".v1.bak")
    assert json.loads(bak.read_text()) == first
    # an older image writes a v1 file again; the next read migrates it again
    second = {"base_url": "https://api.example.com/v1", "model": "two"}
    path.write_text(json.dumps(second))
    lm.client.get("/api/assistant/config")
    assert json.loads(bak.read_text()) == first                       # never overwritten
    extra = [p for p in path.parent.glob(path.name + ".v1.*.bak")]
    assert len(extra) == 1 and json.loads(extra[0].read_text()) == second
    assert extra[0].stat().st_mode & 0o777 == 0o600


def test_same_second_v1_backups_get_a_numbered_suffix(lm, monkeypatch):
    a = lm.main.assistant_api
    path = a.CONFIG_PATH
    monkeypatch.setattr(a.time, "strftime", lambda fmt, t=None: "20260101T000000")
    bodies = [json.dumps({"model": m}) for m in ("one", "two", "three", "four")]
    for body in bodies:
        path.write_text(body)
        a._keep_v1_backup(path)
    names = sorted(p.name for p in path.parent.glob(path.name + ".v1*"))
    assert names == sorted([path.name + ".v1.bak", path.name + ".v1.20260101T000000.bak",
                            path.name + ".v1.20260101T000000-2.bak",
                            path.name + ".v1.20260101T000000-3.bak"])
    for body, name in zip(bodies, [".v1.bak", ".v1.20260101T000000.bak",
                                   ".v1.20260101T000000-2.bak", ".v1.20260101T000000-3.bak"]):
        f = path.with_name(path.name + name)
        assert f.read_text() == body and f.stat().st_mode & 0o777 == 0o600


def test_a_failed_backup_leaves_the_old_file_alone(lm, monkeypatch):
    a = lm.main.assistant_api
    path = a.CONFIG_PATH
    old = json.dumps({"base_url": "https://api.example.com/v1", "api_key": "sk-legacy-123456"})
    path.write_text(old)

    def refuse(p):
        raise PermissionError("read-only")
    monkeypatch.setattr(a, "_keep_v1_backup", refuse)
    # still readable as "default" this run, but not rewritten
    assert lm.client.get("/api/assistant/config").json()["base_url"] == "https://api.example.com/v1"
    assert path.read_text() == old


# ── a tool call cut off by max_tokens is not run ─────────────────────────────

def test_a_truncated_anthropic_tool_call_is_not_run(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={
        "content": [_tool_use("create_loadout", {"name": "solo-pair-b", "descr": "cut o"})],
        "stop_reason": "max_tokens"}))
    r = _chat(lm)
    assert r.status_code == 502 and "max_tokens" in r.json()["detail"]["message"] and "not run" in r.json()["detail"]["message"]
    assert "solo-pair-b" not in lm.main.load_profiles() and len(http.requests) == 1


def test_a_truncated_bedrock_tool_call_is_not_run(lm, http):
    _create(lm, "bedrock", activate=True, **BEDROCK)
    http.script.append(httpx.Response(200, json={
        "output": {"message": {"content": [{"toolUse": {"toolUseId": "t", "name": "create_loadout", "input": {}}}]}},
        "stopReason": "max_tokens"}))
    r = _chat(lm)
    assert r.status_code == 502 and "max_tokens" in r.json()["detail"]["message"]
    assert len(http.requests) == 1


CUT_NOTE = "\n\n(The reply was cut off here: it reached the token limit.)"


@pytest.mark.parametrize("stop,note", [
    ("max_tokens", CUT_NOTE), ("model_context_window_exceeded", CUT_NOTE), ("end_turn", ""), (["odd"], "")])
def test_a_text_reply_cut_by_max_tokens_is_returned_and_says_so(lm, http, stop, note):
    _create(lm, "claude", activate=True, **CLAUDE)
    _create(lm, "bedrock", provider="bedrock", region="us-east-1", auth="api_key",
            api_key="k" * 20, model="m.v1:0")
    http.script.append(httpx.Response(200, json={"content": [_text("Part of an answ")],
                                                 "stop_reason": stop}))
    assert _chat(lm).json()["reply"] == "Part of an answ" + note
    assert lm.client.post("/api/assistant/configs/bedrock/activate").status_code == 200
    http.script.append(httpx.Response(200, json={
        "output": {"message": {"content": [{"text": "Part of an answ"}]}}, "stopReason": stop}))
    assert _chat(lm).json()["reply"] == "Part of an answ" + note


def test_an_empty_reply_cut_by_max_tokens_says_so(lm, http):
    _create(lm, "claude", activate=True, **CLAUDE)
    http.script.append(httpx.Response(200, json={"content": [], "stop_reason": "max_tokens"}))
    assert CUT_OFF in _chat(lm).json()["reply"]


# ── unpaired surrogates in what a model server sends ─────────────────────────
# JSON may escape half a surrogate pair ("\ud800"), which no UTF-8 answer or
# request can carry.

# Valid text that must arrive as it was sent: accents, CJK, and characters
# outside the BMP (a surrogate pair on the wire).
UNICODE = "\u00e9 \u6f22 \U0001F600 \ufffd \ud7ff\ue000"


def _wire(body, status=200):
    """A reply with every non-ASCII character escaped, as a server may send it.
    (httpx.Response(json=...) cannot encode a lone surrogate.)"""
    return httpx.Response(status, content=json.dumps(body).encode(),
                          headers={"content-type": "application/json"})


def _openai_wire(content, calls=None):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [{"id": i, "type": "function",
                                  "function": {"name": n, "arguments": a}} for i, n, a in calls]
    return _wire({"choices": [{"message": message}]})


def _anthropic_wire(content, calls=None):
    blocks = [_text(content)] if content else []
    blocks += [_tool_use(n, json.loads(a), i) for i, n, a in calls or []]
    return _wire({"content": blocks, "stop_reason": "end_turn"})


def _converse_wire(content, calls=None):
    blocks = [{"text": content}] if content else []
    blocks += [{"toolUse": {"toolUseId": i, "name": n, "input": json.loads(a)}}
               for i, n, a in calls or []]
    return _wire({"output": {"message": {"role": "assistant", "content": blocks}},
                  "stopReason": "end_turn"})


def _use(lm, provider):
    if provider == "openai":
        _put(lm, model="local-model")
    else:
        _create(lm, provider, activate=True, **(CLAUDE if provider == "anthropic" else BEDROCK))
    return {"openai": _openai_wire, "anthropic": _anthropic_wire,
            "bedrock": _converse_wire}[provider]


WIRE_PROVIDERS = ["openai", "anthropic", "bedrock"]


@pytest.mark.parametrize("provider", WIRE_PROVIDERS)
def test_a_lone_surrogate_in_the_reply_text_is_replaced(lm, http, provider):
    wire = _use(lm, provider)
    http.script.append(wire(f"a\ud800b\udfffc {UNICODE}"))
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == f"a\ufffdb\ufffdc {UNICODE}"


@pytest.mark.parametrize("provider", WIRE_PROVIDERS)
def test_a_lone_surrogate_in_a_tool_turn_does_not_fail_the_other_calls(lm, http, provider):
    wire = _use(lm, provider)
    spec = {**PAIR_B, "description": UNICODE}
    http.script += [
        wire("Working \ud800", [("good", "create_loadout", json.dumps(spec)),
                                ("id\udc00", "get\ud800_status", "{}")]),
        wire(f"Done. {UNICODE}")]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"] == f"Done. {UNICODE}"
    good, bad = body["actions"]
    assert good["ok"] and good["args"] == spec
    assert bad["tool"] == "get\ufffd_status" and not bad["ok"]
    assert bad["result"] == {"error": "Unknown tool 'get\ufffd_status'"}
    # what went back to the model server
    sent = json.dumps(_body(http.requests[1]), ensure_ascii=False)
    sent.encode()
    assert "Working \ufffd" in sent and "id\ufffd" in sent and "get\ufffd_status" in sent


def test_a_lone_surrogate_in_tool_args_still_fails_only_that_call(lm, http):
    """Arguments are not patched up: the model is told instead (#806)."""
    wire = _use(lm, "openai")
    http.script += [wire("", [("c1", "create_loadout",
                               json.dumps({**PAIR_B, "description": "\ud800"},
                                          ensure_ascii=False))]),
                    wire("Done.")]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    [action] = r.json()["actions"]
    assert not action["ok"] and "unpaired surrogate" in action["result"]["error"]
    assert "solo-pair-b" not in lm.main.load_profiles()


@pytest.mark.parametrize("provider", WIRE_PROVIDERS)
def test_a_lone_surrogate_in_an_upstream_error_is_replaced(lm, http, provider):
    _use(lm, provider)
    body = {"error": {"message": f"bad \ud800 request {UNICODE}"}}
    http.script.append(_wire(body, status=400))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "HTTP 400" in r.json()["detail"]["message"]


@pytest.mark.parametrize("cfg", [{"provider": "openai"}, CLAUDE], ids=["openai", "anthropic"])
def test_a_lone_surrogate_in_a_model_id_is_replaced(lm, http, cfg):
    _create(lm, "other", activate=True, **{**cfg, "model": ""})
    models = _wire({"data": [{"id": f"m\ud800 {UNICODE}"}]})
    reply = _anthropic_wire("Hi") if cfg["provider"] == "anthropic" else _openai_wire("Hi")
    http.script += [models, reply, models]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["model"] == f"m\ufffd {UNICODE}"
    r = lm.client.post("/api/assistant/test")
    assert r.status_code == 200, r.text
    assert r.json()["models"] == [f"m\ufffd {UNICODE}"]


def test_a_lone_surrogate_in_a_discovered_model_id_is_replaced(lm, http):
    http.script += [_wire({"data": [{"id": "m\ud800"}]})] * (
        sum(n != "vllm-embed" for n in lm.main.assistant_api.VLLM_URLS))
    r = lm.client.get("/api/assistant/discover")
    assert r.status_code == 200, r.text
    assert {m for s in r.json()["servers"] for m in s["models"]} == {"m\ufffd"}


# ── reply parts of the wrong shape ───────────────────────────────────────────

NOT_TEXT = [7, 1.5, True, ["hello"], {"text": "hello"}]
NOT_TEXT_IDS = ["int", "float", "bool", "list", "object"]


def _block(provider, text):
    return _text(text) if provider == "anthropic" else {"text": text}


def _reply(provider, *blocks):
    return (_anthropic_reply if provider == "anthropic" else _converse_reply)(*blocks)


@pytest.mark.parametrize("text", NOT_TEXT, ids=NOT_TEXT_IDS)
@pytest.mark.parametrize("provider", ["anthropic", "bedrock"])
def test_an_answer_with_text_that_is_not_a_string_is_502(lm, http, provider, text):
    _use(lm, provider)
    # Beside good text too: the rest would pass for the whole answer.
    http.script.append(_reply(provider, _block(provider, "Part."), _block(provider, text)))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "content that is not text" in r.json()["detail"]["message"]


@pytest.mark.parametrize("text", NOT_TEXT, ids=NOT_TEXT_IDS)
@pytest.mark.parametrize("provider", ["anthropic", "bedrock"])
def test_text_that_is_not_a_string_is_left_out_of_a_tool_turn(lm, http, provider, text):
    _use(lm, provider)
    tool = (_tool_use("get_status", {}) if provider == "anthropic" else
            {"toolUse": {"toolUseId": "toolu_1", "name": "get_status", "input": {}}})
    http.script += [_reply(provider, _block(provider, text), _block(provider, "Looking."), tool),
                    _reply(provider, _block(provider, "Done."))]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "Done."
    turn = _body(http.requests[1])["messages"][1]["content"]
    assert [b["text"] for b in turn if "text" in b] == ["Looking."]
    assert len(turn) == 2       # the text and the call


@pytest.mark.parametrize("text", [None, "", 0, False, [], {}],
                         ids=["null", "empty", "zero", "false", "empty-list", "empty-object"])
@pytest.mark.parametrize("provider", ["anthropic", "bedrock"])
def test_an_empty_text_of_any_shape_is_no_reply(lm, http, provider, text):
    _use(lm, provider)
    http.script.append(_reply(provider, _block(provider, text)))
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "(no reply)"


@pytest.mark.parametrize("body", [
    {"output": "hello"}, {"output": ["hello"]}, {"output": 7}, {"output": True},
    {"output": {"message": "hello"}}, {"output": {"message": ["hello"]}},
    {"output": {"message": 7}}],
    ids=["output-string", "output-list", "output-number", "output-bool",
         "message-string", "message-list", "message-number"])
def test_a_converse_output_that_is_not_an_object_is_502(lm, http, body):
    _use(lm, "bedrock")
    http.script += [httpx.Response(200, json=body)] * 2
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "converse returned an unexpected body" in r.json()["detail"]["message"]
    r = lm.client.post("/api/assistant/test")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False and "unexpected body" in r.json()["error"]


# ── OpenAI-compatible replies cut off at the token limit ─────────────────────

def _completion(finish_reason, content=None, **message):
    return httpx.Response(200, json={"choices": [{
        "index": 0, "finish_reason": finish_reason,
        "message": {"role": "assistant", "content": content, **message}}]})


def _openai_call(name, arguments, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": arguments}}


def test_a_truncated_openai_tool_call_is_not_run(lm, http):
    _put(lm, model="qwen")
    http.script.append(_completion("length", tool_calls=[
        _openai_call("create_loadout", '{"name": "solo-pair-b", "descr')]))
    r = _chat(lm)
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert "max_tokens" in message and "not run" in message and "invalid arguments" not in message
    assert "solo-pair-b" not in lm.main.load_profiles() and len(http.requests) == 1


CUT_OFF = "cut off before it reached an answer"


@pytest.mark.parametrize("content,reply", [
    ("<think>the user wants", CUT_OFF),
    ("  \n<think>the user wants", CUT_OFF),
    ("<think>a</think>\n<think>and then", CUT_OFF),
    ("Done.\n<think>should I also", "Done." + CUT_NOTE),
    ("<think>a</think>Done.", "Done." + CUT_NOTE),
    ("The <think> tag holds the reasoning.", "The <think> tag holds the reasoning." + CUT_NOTE),
])
def test_a_think_block_without_an_end_is_not_shown(lm, http, content, reply):
    _put(lm, model="qwen")
    http.script.append(_completion("length", content))
    got = _chat(lm).json()["reply"]
    assert got == reply or (reply == CUT_OFF and CUT_OFF in got and "<think>" not in got)


def test_a_reply_cut_off_in_separate_reasoning_says_so(lm, http):
    """With a reasoning parser (compose.inference.yml) the thinking is not in the
    content, which is then empty."""
    _put(lm, model="qwen")
    http.script.append(_completion("length", None, reasoning_content="the user wants"))
    assert CUT_OFF in _chat(lm).json()["reply"]


@pytest.mark.parametrize("finish_reason,content,reply", [
    ("stop", None, "(no reply)"),
    ("stop", "<think></think>", "(no reply)"),
    ("stop", "All of an answer", "All of an answer"),
    ("length", "Part of an answ", "Part of an answ" + CUT_NOTE),
])
def test_other_replies(lm, http, finish_reason, content, reply):
    _put(lm, model="qwen")
    http.script.append(_completion(finish_reason, content))
    assert _chat(lm).json()["reply"] == reply


def test_a_cut_off_last_answer_keeps_what_was_already_done(lm, http):
    _put(lm, model="qwen")
    http.script += [_completion("tool_calls", tool_calls=[
        _openai_call("create_loadout", json.dumps(PAIR_B))]), _completion("length", "<think>now")]
    body = _chat(lm).json()
    assert [a["ok"] for a in body["actions"]] == [True]
    assert CUT_OFF in body["reply"]


# ── AWS credentials that cannot be loaded ────────────────────────────────────

SSO_CONFIG = """[default]
sso_start_url = https://example.awsapps.com/start
sso_region = us-east-1
sso_account_id = 123456789012
sso_role_name = Developer
"""


def _aws_config(lm, monkeypatch, tmp_path):
    _aws_env(monkeypatch, keys=False)
    _create(lm, "bedrock", activate=True, provider="bedrock", region="us-east-1", auth="aws",
            model="m.v1:0")


def test_an_expired_aws_login_is_a_readable_502(lm, http, monkeypatch, tmp_path, caplog):
    """Real botocore: an SSO profile with no cached token, as after it expired."""
    _aws_config(lm, monkeypatch, tmp_path)
    config = tmp_path / "config"
    config.write_text(SSO_CONFIG)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("HOME", str(tmp_path))
    r = _chat(lm)
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert "AWS credentials could not be loaded" in message and "expired" in message
    assert "loadout-manager log" in message and "123456789012" not in message
    assert http.requests == []
    assert "AWS credentials could not be loaded" in caplog.text


@pytest.mark.parametrize("failing", ["get_credentials", "get_frozen_credentials"])
def test_the_aws_error_text_stays_out_of_the_answer(lm, http, monkeypatch, tmp_path, caplog, failing):
    """botocore's text quotes what a credential process printed."""
    import boto3
    from botocore.exceptions import CredentialRetrievalError

    def fail():
        raise CredentialRetrievalError(provider="custom-process",
                                       error_msg="token printed-by-the-helper-42 rejected")

    class Session:
        def get_credentials(self):
            if failing == "get_credentials":
                fail()
            return type("Creds", (), {"get_frozen_credentials": staticmethod(fail)})()

    monkeypatch.setattr(boto3, "Session", Session)
    _aws_config(lm, monkeypatch, tmp_path)
    chat = _chat(lm)
    test = lm.client.post("/api/assistant/configs/bedrock/test", json={})
    assert chat.status_code == 502 and test.json()["ok"] is False
    for text in (chat.text, test.text):
        assert "CredentialRetrievalError" in text and "printed-by-the-helper" not in text
    assert "custom-process" in caplog.text          # the reason is for the log


def test_the_logged_aws_reason_is_scrubbed(lm, http, monkeypatch, tmp_path, caplog):
    """A credential helper can print an assignment; the log line is redacted too."""
    import boto3

    class Session:
        def get_credentials(self):
            raise RuntimeError("helper failed: AWS_SECRET_ACCESS_KEY=printed-by-the-helper-42")

    monkeypatch.setattr(boto3, "Session", Session)
    _aws_config(lm, monkeypatch, tmp_path)
    assert _chat(lm).status_code == 502
    assert "helper failed" in caplog.text and "printed-by-the-helper" not in caplog.text
