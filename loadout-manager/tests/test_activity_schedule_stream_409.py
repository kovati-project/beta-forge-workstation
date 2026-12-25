"""#409: what the open activity feed repeats, `days: []` in POST /schedule, and
paths or raw exception text in the stack-update stream."""

import asyncio
import json
import logging
from collections import deque
from datetime import datetime
from pathlib import Path

import pytest

from test_alerts_webhook import _alert, _payload, alerts  # noqa: F401
from test_mutating_endpoints import _post_update, _running, stack  # noqa: F401

SECRET = "internal-host-9f3a"
SECRET_PATH = f"/srv/{SECRET}/secret-path"


# ── /api/activity ───────────────────────────────────────────────────────────

def test_a_firing_alert_puts_name_and_severity_in_the_open_feed(alerts):
    alert = _alert("firing")
    alert["annotations"] = {"summary": f"{SECRET}:8000 is down", "description": SECRET}
    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [alert]))
    feed = alerts.client.get("/api/activity").text
    assert SECRET not in feed
    (event,) = alerts.client.get("/api/activity").json()["events"]
    assert event["detail"] == f"{alert['labels']['alertname']} firing ({alert['labels']['severity']})"
    # the protected history keeps the text
    assert SECRET in alerts.client.get("/api/alerts/history").text


def test_assistant_config_events_name_no_backend_url(lm):
    url = f"http://{SECRET}:11434/v1"
    body = {"name": "box", "provider": "openai", "base_url": url, "model": "m"}
    assert lm.client.post("/api/assistant/configs", json=body).status_code == 200
    assert lm.client.put("/api/assistant/configs/box", json={"model": "n"}).status_code == 200
    assert lm.client.put("/api/assistant/config", json={"model": "o"}).status_code == 200
    assert lm.client.post("/api/assistant/configs/box/activate").status_code == 200
    events = lm.client.get("/api/activity", params={"n": 20}).json()["events"]
    assert len(events) == 4
    assert SECRET not in json.dumps(events)


def test_events_recorded_before_the_upgrade_are_trimmed_on_load(lm, monkeypatch, tmp_path):
    from api import activity
    path = tmp_path / "old.jsonl"
    old = [
        ("alert", f"GPUHighTemp firing (critical): {SECRET} is hot"),
        ("loadout", f"assistant config 'box' set to ollama http://{SECRET}:11434"),
        ("loadout", f"assistant config 'box' activated (ollama http://{SECRET}:11434)"),
        ("alert", "GPUHighTemp resolved after 30s"),
        ("loadout", "assistant config 'box' activated (ollama)"),
        ("model", "download of a/b failed: HTTP 404"),
    ]
    path.write_text("".join(json.dumps({"ts": i, "type": t, "detail": d}) + "\n"
                            for i, (t, d) in enumerate(old)))
    monkeypatch.setattr(activity, "activity_log", deque(maxlen=50))
    assert activity.load(path) == 6
    assert [e["detail"] for e in reversed(activity.activity_log)] == [
        "GPUHighTemp firing (critical)",
        "assistant config 'box' set to ollama",
        "assistant config 'box' activated (ollama)",
        "GPUHighTemp resolved after 30s",
        "assistant config 'box' activated (ollama)",
        "download of a/b failed: HTTP 404",
    ]


# ── POST /schedule ──────────────────────────────────────────────────────────

def test_an_empty_day_list_is_refused(lm):
    r = lm.client.post("/schedule", json={"profile": "idle", "time": "07:00", "days": []})
    assert r.status_code == 400 and "at least one day" in r.json()["detail"]["message"]
    assert lm.client.get("/schedule").json()["schedule"] == []


def test_a_stored_entry_with_an_empty_day_list_still_runs_daily(lm):
    """Entries saved before #409 keep doing what they did."""
    entry = {"id": "old", "profile": "idle", "time": "07:00", "days": [], "enabled": True}
    lm.main._last_fired.pop("old", None)
    assert lm.main._entry_due(entry, datetime(2026, 12, 25, 7, 0))
    lm.main._last_fired.pop("old", None)


# ── POST /api/stack/update ──────────────────────────────────────────────────

def _no_secret(lines, caplog):
    text = "\n".join(lines)
    assert SECRET not in text, text
    assert SECRET in caplog.text


def test_missing_compose_file_line_names_no_directory(stack, monkeypatch, caplog):
    monkeypatch.setattr(stack.secrets, "COMPOSE_DIR", Path(SECRET_PATH))
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        _, lines = _post_update(stack)
    assert "ERROR: compose.storage.yml not found; see the loadout-manager log" in lines
    _no_secret(lines, caplog)


def test_unrecordable_previous_image_line_names_no_file(stack, monkeypatch, caplog):
    def full(*a):
        raise OSError(28, "No space left on device", f"{SECRET_PATH}/stack-previous-images.json")
    monkeypatch.setattr(stack.stack, "_record_previous", full)
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"], lines=["sha256:old img:1"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"], lines=["sha256:new"])
    _running(stack, "grafana")
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        _, lines = _post_update(stack)
    assert any(l.startswith("Note: grafana: could not record its previous image") for l in lines)
    _no_secret(lines, caplog)


def test_unexpected_error_text_stays_in_the_log(stack, monkeypatch, caplog):
    async def boom(*a):
        raise RuntimeError(f"cannot read {SECRET_PATH}")
    monkeypatch.setattr(stack.stack, "_report_only_note", boom)
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        _, lines = _post_update(stack)
    assert lines[-1] == "Update finished with 1 error(s): the update stopped unexpectedly"
    _no_secret(lines, caplog)


def test_unstartable_docker_error_stays_in_the_log(stack, monkeypatch, caplog):
    async def missing(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", f"{SECRET_PATH}/docker")

    async def run():
        result = {}
        return [l async for l in stack.stack._stream_cmd(["docker", "compose", "pull"], result)], result

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        lines, result = asyncio.run(run())
    assert result == {"rc": 127}
    _no_secret(lines, caplog)
