"""Alerts whose end Alertmanager did not report (api/alert_ends.py), and records of an
alert that fired again since (api/alerts.py close_replaced).

Alertmanager and Prometheus are stand-ins behind httpx; the checks run one after the other,
without the minute between them.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from test_alert_notify import anyio_backend  # noqa: F401

pytestmark = pytest.mark.anyio


def _ts(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def _alert(gpu="0", status="firing", started=60, **labels):
    labels = {"alertname": "GPUHot", "severity": "critical", "component": "gpu", "gpu": gpu,
              "instance": "dcgm:9400", **labels}
    return {"status": status, "labels": {k: v for k, v in labels.items() if v},
            "annotations": {"summary": f"GPU {gpu} above 85C"}, "startsAt": STARTS[started],
            "endsAt": _ts(1) if status == "resolved" else "0001-01-01T00:00:00Z",
            "fingerprint": f"{labels['alertname']}-{labels['instance']}-{gpu}"}


STARTS = {m: _ts(m) for m in (60, 30, 5)}


@pytest.fixture
def w(lm, monkeypatch, tmp_path):
    from api import activity, alert_ends, alerts, notify
    monkeypatch.setattr(alerts, "ALERT_HISTORY_PATH", tmp_path / "history.json")
    monkeypatch.setattr(alerts, "_history", {})
    monkeypatch.setattr(alerts, "_loaded", False)
    monkeypatch.setattr(alert_ends, "_missing", {})
    sent = []
    monkeypatch.setattr(notify, "schedule", sent.append)
    activity.activity_log.clear()
    # what each of the two answers: the alerts it has, or a whole answer
    world = SimpleNamespace(client=lm.client, lm=lm, mod=alert_ends, alerts=alerts, sent=sent,
                            am=[], prom=[], asked=[], activity=activity)

    def handler(request):
        prom = request.url.path == "/api/v1/alerts"
        world.asked.append("prom" if prom else "am")
        answer = world.prom if prom else world.am
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        if prom:
            return httpx.Response(200, json={"status": "success", "data": {"alerts": answer}})
        return httpx.Response(200, json=answer)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(
        *a, transport=httpx.MockTransport(handler), **k))
    yield world
    activity.activity_log.clear()


def _receive(w, *received, receiver="critical-gpu"):
    r = w.client.post("/api/alerts/webhook", json={
        "version": "4", "status": received[0]["status"], "receiver": receiver, "alerts": list(received)})
    assert r.status_code == 200
    w.sent.clear()


async def _checks(w, times):
    for _ in range(times):
        await w.mod.check_once()


def _records(w):
    return {(r["fired_at"][:16], r["gpu"]): r for r in w.alerts.history()}


def _status(w):
    return [r["status"] for r in w.alerts.history()]


def _feed(w):
    return [e["detail"] for e in w.activity.activity_log]


async def test_an_alert_nobody_has_any_more_ends_and_is_sent(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    assert _status(w) == ["firing"] and w.sent == []
    before = datetime.now(timezone.utc)
    await _checks(w, 1)
    [rec] = w.alerts.history()
    assert (rec["status"], rec["duration"]) == ("resolved", None)
    ended = w.alerts._parse_ts(rec["resolved_at"])
    assert before - timedelta(minutes=1) < ended <= before     # when it was first missing
    [message] = w.sent
    assert (message["status"], message["receiver"]) == ("resolved", "critical-gpu")
    [alert] = message["alerts"]
    assert alert["status"] == "resolved" and alert["fingerprint"] == _alert()["fingerprint"]
    assert alert["labels"] == {"alertname": "GPUHot", "severity": "critical", "component": "gpu",
                               "instance": "dcgm:9400", "gpu": "0"}
    assert (alert["startsAt"], alert["endsAt"]) == (rec["fired_at"], rec["resolved_at"])
    assert "Its end was not reported" in alert["annotations"]["description"]
    assert alert["annotations"]["description"].endswith("It was: GPU 0 above 85C")
    assert any("GPUHot is no longer active (its end was not reported)" in m for m in _feed(w))
    await _checks(w, 2 * w.mod.CHECKS_MISSING)
    assert len(w.sent) == 1


async def test_the_end_is_in_the_file(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING)
    w.alerts._history.clear()
    w.alerts._loaded = False
    assert _status(w) == ["resolved"]


async def test_the_messages_a_channel_gets(w):
    from api import notify
    _receive(w, _alert(gpu="0"), _alert(gpu="1"))
    _receive(w, _alert(alertname="DiskFull", gpu="", component=""), receiver="log-only")
    await _checks(w, w.mod.CHECKS_MISSING)
    assert {m["receiver"]: len(m["alerts"]) for m in w.sent} == {"critical-gpu": 2, "log-only": 1}
    texts = {m["receiver"]: notify.build_text(m["alerts"]) for m in w.sent}
    assert "RESOLVED critical: GPUHot (gpu 1)" in texts["critical-gpu"]
    assert "RESOLVED critical: DiskFull (dcgm:9400)" in texts["log-only"]
    assert notify.build_title(w.sent[0]["alerts"]) == "[RESOLVED:2] GPUHot"


async def test_an_alert_alertmanager_holds_does_not_end(w):
    _receive(w, _alert(gpu="0"), _alert(gpu="1"))
    w.am = [{**_alert(gpu="0"), "endsAt": _ts(-5)}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert {gpu: r["status"] for (_, gpu), r in _records(w).items()} == {"0": "firing", "1": "resolved"}


@pytest.mark.parametrize("state", ["firing", "pending"])
async def test_an_alert_prometheus_shows_does_not_end(w, state):
    _receive(w, _alert(gpu="0"), _alert(gpu="1"))
    w.prom = [{"labels": _alert(gpu="0")["labels"], "state": state}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert {gpu: r["status"] for (_, gpu), r in _records(w).items()} == {"0": "firing", "1": "resolved"}


async def test_another_alert_in_prometheus_does_not_count(w):
    _receive(w, _alert())
    w.prom = [{"labels": _alert(alertname="Other")["labels"]},
              {"labels": _alert(instance="other:1")["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert _status(w) == ["resolved"]


async def test_a_record_without_its_gpu_is_kept_while_any_gpu_has_the_alert(w):
    _receive(w, _alert(gpu="0"))
    [rec] = w.alerts._history.values()
    del rec["gpu"]              # written by an older version
    w.prom = [{"labels": _alert(gpu="1")["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert rec["status"] == "firing"


REFUSED = httpx.ConnectError("refused")


@pytest.mark.parametrize("who, answer", [
    ("am", REFUSED), ("am", httpx.Response(503)), ("am", httpx.Response(200, json={})),
    ("prom", REFUSED), ("prom", httpx.ReadTimeout("slow")), ("prom", httpx.Response(503)),
    ("prom", httpx.Response(200, text="<html>")), ("prom", httpx.Response(200, json=[])),
    ("prom", httpx.Response(200, json={"status": "error", "data": {"alerts": []}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {"alerts": None}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {"alerts": [{"labels": None}]}})),
])
async def test_without_a_good_answer_nothing_ends_and_the_count_starts_again(w, who, answer):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    setattr(w, who, answer)
    await _checks(w, w.mod.CHECKS_MISSING + 1)
    assert _status(w) == ["firing"]
    setattr(w, who, [])
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    assert _status(w) == ["firing"] and w.sent == []
    await _checks(w, 1)
    assert _status(w) == ["resolved"]


async def test_the_count_starts_again_when_the_alert_was_there_or_reported(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    w.prom = [{"labels": _alert()["labels"]}]
    await _checks(w, 1)
    w.prom = []
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    _receive(w, _alert())           # a reminder
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    assert _status(w) == ["firing"]
    await _checks(w, 1)
    assert _status(w) == ["resolved"]


async def test_an_end_reported_after_all_gives_the_real_time(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING)
    _receive(w, _alert(status="resolved"))
    [rec] = w.alerts.history()
    assert rec["status"] == "resolved" and rec["duration"] == pytest.approx(59 * 60, abs=5)


async def test_nobody_is_asked_while_nothing_fires(w):
    await _checks(w, 1)
    _receive(w, _alert(status="resolved"))
    await _checks(w, 1)
    assert w.asked == []


async def test_a_later_occurrence_ends_the_record_of_the_one_before(w):
    _receive(w, _alert(started=60), _alert(gpu="1", started=60))
    _receive(w, _alert(started=30))
    by = _records(w)
    old, new = by[(STARTS[60][:16], "0")], by[(STARTS[30][:16], "0")]
    assert (old["status"], old["duration"], old["resolved_at"]) == ("resolved", None, new["fired_at"])
    assert new["status"] == "firing" and by[(STARTS[60][:16], "1")]["status"] == "firing"
    # an old one that arrives late does not end the new one
    w.am = [{**_alert(started=30), "endsAt": _ts(-5)}]
    _receive(w, _alert(started=60))
    assert _records(w)[(STARTS[30][:16], "0")]["status"] == "firing"
    assert _records(w)[(STARTS[60][:16], "0")]["status"] == "resolved"


async def test_records_left_firing_by_an_older_version_end_without_a_message(w):
    _receive(w, _alert(started=30))
    [new] = w.alerts._history.values()
    old = {**new, "id": "old", "fired_at": STARTS[60]}
    w.alerts._history["old"] = old
    w.am = [{**_alert(started=30), "endsAt": _ts(-5)}]
    await _checks(w, 1)
    assert (old["status"], new["status"], w.sent) == ("resolved", "firing", [])


async def test_a_fault_does_not_end_the_watch(w, monkeypatch, caplog):
    calls = []

    async def check():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    async def nap(seconds):
        assert seconds == w.mod.CHECK_SECONDS
        if len(calls) >= 2:
            await asyncio.Event().wait()
    monkeypatch.setattr(w.mod, "check_once", check)
    monkeypatch.setattr(w.mod, "_sleep", nap)
    app = w.lm.main.app.router
    handlers = {f.__name__: f for f in (*app.on_startup, *app.on_shutdown)}
    await handlers["_start_alert_ends"]()
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(calls) == 2 and "alerts that have ended failed" in caplog.text
    await handlers["_stop_alert_ends"]()
    assert w.mod._task.cancelled()
