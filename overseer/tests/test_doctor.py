"""`python -m overseer doctor` with the external reviewer: what it says of OpenHands."""

import httpx
import pytest

from overseer import openhands
from overseer.__main__ import doctor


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
