"""The loadout assistant and input of an unexpected shape: half a surrogate pair
in the client's messages, and a reply from an OpenAI-compatible server whose
message, content or tool calls are not what the API says they are.

httpx is replaced by a MockTransport, so the request to the model server is
really encoded and the reply really parsed."""

import json

import httpx
import pytest

OPENAI = {"model": "m"}
ANTHROPIC = {"provider": "anthropic", "base_url": "https://api.anthropic.com",
             "model": "claude-x", "api_key": "fake-key"}


@pytest.fixture
def server(lm, monkeypatch):
    """A scripted model server: `script` holds reply bodies, served in order,
    and `sent` the decoded request bodies."""
    script, sent = [], []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "application/json"},
                              content=json.dumps(script.pop(0)).encode())

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))

    def use(config):
        r = lm.client.put("/api/assistant/config", json=config)
        assert r.status_code == 200, r.text

    use(OPENAI)
    return type("Server", (), {"script": script, "sent": sent, "use": staticmethod(use)})


def _chat(lm, messages=None):
    # Encoded here: the test client, too, cannot put a lone surrogate in UTF-8.
    body = {"messages": messages or [{"role": "user", "content": "hi"}]}
    return lm.client.post("/api/assistant/chat", content=json.dumps(body).encode(),
                          headers={"content-type": "application/json"})


def _completion(message):
    return {"choices": [{"message": message}]}


DONE = _completion({"role": "assistant", "content": "done"})


def _status_call(cid="good"):
    return {"id": cid, "type": "function",
            "function": {"name": "get_status", "arguments": "{}"}}


# ── the client's messages ────────────────────────────────────────────────────

@pytest.mark.parametrize("config,reply", [
    (OPENAI, DONE),
    (ANTHROPIC, {"content": [{"type": "text", "text": "done"}]}),
], ids=["openai", "anthropic"])
def test_unpaired_surrogates_in_the_messages_are_replaced(lm, server, config, reply):
    server.use(config)
    server.script.append(reply)
    # An earlier turn too: the UI sends the whole history, a failed send included.
    r = _chat(lm, [{"role": "user", "content": "a\ud800b"},
                   {"role": "assistant", "content": "\udfff"},
                   {"role": "user", "content": "\ud800"}])
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "done"
    [request] = server.sent
    # Anthropic takes an assistant turn as a list of blocks.
    assert [m["content"] if isinstance(m["content"], str) else m["content"][0]["text"]
            for m in request["messages"] if m["role"] != "system"] == [
        "a\ufffdb", "\ufffd", "\ufffd"]


def test_other_text_in_the_messages_is_sent_as_it_is(lm, server):
    server.script.append(DONE)
    text = "Paire B \u00e9 \U0001F600"      # the emoji is escaped as a surrogate pair
    assert _chat(lm, [{"role": "user", "content": text}]).status_code == 200
    assert server.sent[0]["messages"][-1]["content"] == text


# ── the reply as a whole ─────────────────────────────────────────────────────

@pytest.mark.parametrize("message", [None, "hello", ["hello"], 7],
                         ids=["null", "string", "list", "number"])
def test_a_message_that_is_not_an_object_is_502(lm, server, message):
    server.script.append(_completion(message))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "returned an unexpected body" in r.json()["detail"]["message"]


@pytest.mark.parametrize("content", [
    7, 1.5, True, ["hello"], [{"type": "text", "text": "hello"}], {"text": "hello"}],
    ids=["int", "float", "bool", "list", "parts", "object"])
def test_content_that_is_not_text_is_502(lm, server, content):
    server.script.append(_completion({"role": "assistant", "content": content}))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "content that is not text" in r.json()["detail"]["message"]


@pytest.mark.parametrize("message", [
    {}, {"content": None}, {"content": []}, {"content": 0}, {"content": False},
    {"content": None, "tool_calls": None}, {"content": None, "tool_calls": []}],
    ids=["absent", "null", "empty-list", "zero", "false", "null-calls", "no-calls"])
def test_an_empty_reply_of_any_shape_is_no_reply(lm, server, message):
    server.script.append(_completion(message))
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "(no reply)"


@pytest.mark.parametrize("content", [None, 7, ["hello"], {"text": "hello"}],
                         ids=["null", "number", "list", "object"])
def test_content_that_is_not_text_is_left_out_of_a_tool_turn(lm, server, content):
    server.script += [_completion({"content": content, "tool_calls": [_status_call()]}), DONE]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "done"
    turn, result = server.sent[1]["messages"][-2:]
    assert turn["content"] == "" and turn["tool_calls"] == [_status_call()]
    assert "error" not in json.loads(result["content"])


@pytest.mark.parametrize("calls", [
    {"name": "get_status"}, "get_status", 7, True],
    ids=["object", "string", "number", "bool"])
def test_tool_calls_that_are_not_a_list_are_502(lm, server, calls):
    server.script.append(_completion({"content": "done", "tool_calls": calls}))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "tool_calls that are not a list" in r.json()["detail"]["message"]


# ── one tool call ────────────────────────────────────────────────────────────

def _run_beside_a_good_call(lm, server, bad):
    """The error for `bad`, and the call as it is replayed. The other call of the
    turn runs, and what goes back to the server is a well-formed turn."""
    server.script += [_completion({"content": None, "tool_calls": [bad, _status_call()]}), DONE]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "done"
    [action] = r.json()["actions"]          # get_status is not listed as an action
    assert not action["ok"] and action["args"] == {}
    assert action["tool"] == "invalid_tool_call"
    turn, told, other = server.sent[1]["messages"][-3:]
    replayed, good = turn["tool_calls"]
    assert good == _status_call() and "error" not in json.loads(other["content"])
    # hosted APIs refuse an empty name
    assert replayed["function"] == {**replayed["function"], "name": "invalid_tool_call",
                                    "arguments": "{}"}
    assert replayed["type"] == "function"
    assert told["tool_call_id"] == replayed["id"] and other["tool_call_id"] == good["id"]
    assert json.loads(told["content"]) == action["result"]
    return action["result"]["error"], replayed


def _refused(cid):
    """A call that named no tool, as it is replayed."""
    return {"id": cid, "type": "function",
            "function": {"name": "invalid_tool_call", "arguments": "{}"}}


@pytest.mark.parametrize("call", [None, "get_status", 7, ["get_status"]],
                         ids=["null", "string", "number", "list"])
def test_a_tool_call_that_is_not_an_object_is_a_tool_error(lm, server, call):
    error, replayed = _run_beside_a_good_call(lm, server, call)
    assert error == "invalid tool call: it must be a JSON object"
    assert replayed == _refused("call_0_0")


@pytest.mark.parametrize("call", [{}, {"function": None}], ids=["empty", "null-function"])
def test_a_tool_call_with_nothing_in_it_is_given_an_id_and_a_type(lm, server, call):
    error, replayed = _run_beside_a_good_call(lm, server, call)
    assert error == "invalid tool call: its function must be a JSON object"
    assert replayed == _refused("call_0_0")


@pytest.mark.parametrize("function", [
    "get_status", ["get_status"], 7, True, None, "", 0, [], "absent"],
    ids=["string", "list", "number", "bool", "null", "empty-string", "zero",
         "empty-list", "absent"])
def test_a_function_that_is_not_an_object_is_a_tool_error(lm, server, function):
    bad = {"id": "bad", "type": "function"}
    if function != "absent":
        bad["function"] = function
    error, replayed = _run_beside_a_good_call(lm, server, bad)
    assert error == "invalid tool call: its function must be a JSON object"
    assert replayed == _refused("bad")


@pytest.mark.parametrize("name", [None, "", 7, ["get_status"], {"n": "get_status"}, "absent"],
                         ids=["null", "empty", "number", "list", "object", "absent"])
def test_a_tool_name_that_is_not_a_string_is_a_tool_error(lm, server, name):
    function = {"arguments": '{"name": "idle"}'}
    if name != "absent":
        function["name"] = name
    error, _ = _run_beside_a_good_call(lm, server,
                                       {"id": "bad", "type": "function", "function": function})
    assert error == "invalid tool call: its function name must be a non-empty string"


@pytest.mark.parametrize("cid", [7, 0, True, float("nan"), None, "", ["c1"], {"id": "c1"},
                                 "absent"],
                         ids=["number", "zero", "bool", "nan", "null", "empty", "list",
                              "object", "absent"])
def test_a_tool_call_without_a_usable_id_runs_under_a_new_one(lm, server, cid):
    call = {"function": {"name": "get_status", "arguments": "{}"}}     # no type either
    if cid != "absent":
        call["id"] = cid
    server.script += [_completion({"tool_calls": [call, call]}), DONE]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    turn, first, second = server.sent[1]["messages"][-3:]
    assert turn["tool_calls"] == [_status_call("call_0_0"), _status_call("call_0_1")]
    assert [first["tool_call_id"], second["tool_call_id"]] == ["call_0_0", "call_0_1"]
    assert "error" not in json.loads(first["content"])


BEDROCK = {"provider": "bedrock", "region": "us-east-1", "auth": "api_key",
           "api_key": "fake-key", "model": "us.anthropic.claude-x"}


def _openai_step(n):
    return DONE if n is None else _completion(
        {"tool_calls": [{"function": {"name": "get_status", "arguments": "{}"}}]})


def _anthropic_step(n):
    block = ({"type": "text", "text": "done"} if n is None
             else {"type": "tool_use", "name": "get_status", "input": {}})
    return {"content": [block]}


def _bedrock_step(n):
    block = ({"text": "done"} if n is None
             else {"toolUse": {"name": "get_status", "input": {}}})
    return {"output": {"message": {"content": [block]}}}


def _ids(request):
    """(the ids of the calls, the ids the results answer), of any provider."""
    calls, results = [], []
    for m in request["messages"]:
        calls += [c["id"] for c in m.get("tool_calls") or []]
        results += [m["tool_call_id"]] if "tool_call_id" in m else []
        for block in m["content"] if isinstance(m.get("content"), list) else []:
            if block.get("type") == "tool_use":
                calls.append(block["id"])
            elif block.get("type") == "tool_result":
                results.append(block["tool_use_id"])
            elif "toolUse" in block:
                calls.append(block["toolUse"]["toolUseId"])
            elif "toolResult" in block:
                results.append(block["toolResult"]["toolUseId"])
    return calls, results


@pytest.mark.parametrize("config,step", [
    (OPENAI, _openai_step), (ANTHROPIC, _anthropic_step), (BEDROCK, _bedrock_step),
], ids=["openai", "anthropic", "bedrock"])
def test_new_ids_differ_from_step_to_step(lm, server, config, step):
    server.use(config)
    server.script += [step(0), step(1), step(None)]
    r = _chat(lm)
    assert r.status_code == 200, r.text
    assert _ids(server.sent[-1]) == (["call_0_0", "call_1_0"], ["call_0_0", "call_1_0"])


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("where", ["call", "function"])
def test_a_number_that_is_not_json_beside_the_arguments_is_502(lm, server, where, number):
    call = _status_call()
    (call if where == "call" else call["function"])["extra"] = [float(number)]
    server.script.append(_completion({"tool_calls": [call]}))
    r = _chat(lm)
    assert r.status_code == 502, r.text
    assert "NaN or an infinite number" in r.json()["detail"]["message"]
