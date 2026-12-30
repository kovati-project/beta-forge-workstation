import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from anthropic import BetaFallbackState

from overseer.digest import render
from overseer.supervisor import (DECISION_SCHEMA, SYSTEM_PROMPT, ReviewInput, Supervisor, SupervisorError,
                                 render_review)

from conftest import ev

REVIEW = ReviewInput(task="Add a CLI flag --verbose.", elapsed_minutes=12.4, agent_state="running",
                     notes="flag parsed; tests missing", log="[#3] RUN: pytest\n[#4]   -> exit 1: 1 failed",
                     changed_files=["M cli.py"], steers_used=1, steers_left=7, escalated=False,
                     escalation_available=True, risky=[], error_streak=1)


class FakeMessages:
    def __init__(self, response):
        self.response, self.calls = response, []

    async def create(self, **kw):
        self.calls.append(kw)
        return self.response


def response(text, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason, model="anthropic.claude-opus-5-5",
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=900, output_tokens=120, cache_read_input_tokens=0))


def ask(sup):
    return asyncio.run(sup.review(REVIEW, BetaFallbackState()))


def supervisor_with(resp):
    sup = Supervisor("us-east-1", "anthropic.claude-opus-5-5", "anthropic.claude-opus-4-8", "medium")
    msgs = FakeMessages(resp)
    sup._client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    return sup, msgs


GOOD = json.dumps({"action": "steer", "reason": "tests fail", "message_to_agent": "Fix test_cli.py",
                   "progress_summary": "flag parsed", "risk_flags": []})


def test_request_shape():
    sup, msgs = supervisor_with(response(GOOD))
    d, usage = ask(sup)
    assert d.action == "steer" and d.message_to_agent == "Fix test_cli.py"
    kw = msgs.calls[0]
    assert kw["model"] == "anthropic.claude-opus-5-5"
    assert kw["output_config"]["effort"] == "medium"
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": DECISION_SCHEMA}
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in kw and "temperature" not in kw  # Opus 5.5: adaptive by default, no sampling params
    assert usage["input_tokens"] == 900


def test_schema_is_strict():
    assert DECISION_SCHEMA["additionalProperties"] is False
    assert set(DECISION_SCHEMA["required"]) == set(DECISION_SCHEMA["properties"])


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unusable_stop_reasons_raise(stop_reason):
    sup, _ = supervisor_with(response(GOOD, stop_reason))
    with pytest.raises(SupervisorError):
        ask(sup)


@pytest.mark.parametrize("text", ["not json", json.dumps({"action": "merge", "reason": "", "message_to_agent": "",
                                                          "progress_summary": "", "risk_flags": []})])
def test_invalid_decisions_raise(text):
    sup, _ = supervisor_with(response(text))
    with pytest.raises(SupervisorError):
        ask(sup)


def test_review_text_carries_the_run_state():
    text = render_review(REVIEW)
    for needle in ("<task>\nAdd a CLI flag --verbose.", "agent_state: running", "steers_used: 1 (remaining: 7)",
                   "escalation_available: yes", "flag parsed; tests missing", "- M cli.py",
                   "consecutive_failed_observations: 1", "[#4]   -> exit 1: 1 failed"):
        assert needle in text


def test_the_whole_review_text_is_redacted():
    """The log is redacted line by line; the task, the notes, the file names and the
    flagged commands reach the supervisor only through render_review."""
    fake = "Zx9" * 8  # stands for a credential; not one
    review = replace(REVIEW, task=f"Use DB_PASSWORD={fake} for the tests", notes=f"api_key: {fake}a",
                     changed_files=[f"A notes-token={fake}b"], risky=[f"#1 x: tool --token {fake}c"])
    text = render_review(review)
    assert "Zx9" not in text and text.count("[redacted]") == 4


def test_changed_files_beyond_the_listed_ones_are_counted():
    files = [f"M file{i:02}" for i in range(75)]
    assert "- M file59\nand 15 more\n</changed_files>" in render_review(replace(REVIEW, changed_files=files))
    assert "more\n</changed_files>" not in render_review(replace(REVIEW, changed_files=files[:60]))


def test_the_part_about_a_short_log_stands_before_the_list_of_fields():
    before, fields = SYSTEM_PROMPT.split("\nFields:\n")
    assert "log_stops_short" in before and "log_stops_short" not in fields


def test_the_lines_of_a_command_reach_the_supervisor():
    command = "token: |\n  make test\n  make install"
    log = render([ev(1, "run", args={"command": command})], 24000).text
    text = render_review(replace(REVIEW, log=log))
    assert "RUN: token: |\n    |   make test\n    |   make install" in text


@pytest.mark.parametrize("text", [
    "x" * 270 + " postgres://me:" + "Zx9" * 20 + "@host",        # not JSON
    '{"action": "done", "note": "' + "x" * 240 + " postgres://me:" + "Zx9" * 20 + '@host"}',  # wrong fields
])
def test_an_unreadable_decision_is_redacted_before_it_is_cut(text):
    sup, _ = supervisor_with(response(text))
    with pytest.raises(SupervisorError) as error:
        ask(sup)
    assert "Zx9" not in str(error.value)
