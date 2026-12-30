"""`python -m overseer doctor` with the external reviewer: what it says of OpenHands."""

import httpx
import pytest

from overseer import openhands
from overseer.__main__ import doctor
from overseer.supervisor import Decision, Supervisor


@pytest.mark.parametrize("answer, code, line", [
    (httpx.Response(200, json={"llm_model": "openai/kovati-chat"}), 0, "PASS  OpenHands"),
    # a host whose OpenHands settings were never saved: said, not a failed phase 11
    (httpx.Response(404, json={"error": "Settings not found"}), 0, "WARN  OpenHands: no saved settings yet"),
    (httpx.Response(500), 1, "FAIL  OpenHands"),
    (httpx.Response(401), 1, "FAIL  OpenHands"),
], ids=["saved", "none-saved", "broken", "refused"])
def test_openhands_check(monkeypatch, capsys, answer, code, line):
    real = openhands.OpenHands
    monkeypatch.setattr(openhands, "OpenHands", lambda url: real(
        url, transport=httpx.MockTransport(lambda _request: answer), retry_delays=()))
    monkeypatch.setenv("OVERSEER_API_TOKEN", "t" * 32)
    monkeypatch.setenv("SUPERVISOR", "external")

    assert doctor() == code
    assert line in capsys.readouterr().out


def test_the_review_check_asks_the_model(monkeypatch, capsys):
    real = openhands.OpenHands
    monkeypatch.setattr(openhands, "OpenHands", lambda url: real(
        url, transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"llm_model": "m"})),
        retry_delays=()))
    monkeypatch.setenv("OVERSEER_API_TOKEN", "t" * 32)
    monkeypatch.setenv("SUPERVISOR", "bedrock")
    monkeypatch.delenv("ESCALATION_LLM_MODEL", raising=False)

    async def review(self, review, state):
        d = Decision(action="done", reason="r", message_to_agent="", progress_summary="", risk_flags=[])
        return d, {"model": "anthropic.claude-opus-5-5", "input_tokens": 1, "output_tokens": 1}

    async def probe(self):
        probes.append(self)

    probes = []
    monkeypatch.setattr(Supervisor, "review", review)
    monkeypatch.setattr(Supervisor, "probe", probe)

    assert doctor() == 0
    assert "PASS  Supervisor (Bedrock)" in capsys.readouterr().out and len(probes) == 1
