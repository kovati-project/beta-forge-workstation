"""Alerts whose end Alertmanager did not report (api/alert_ends.py), and records of an
alert that fired again since (api/alerts.py close_replaced).

Alertmanager and Prometheus are stand-ins behind httpx; the checks run one after the other,
without the minute between them.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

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


def _target(instance, health="up", **labels):
    return {"labels": {"job": "j", "instance": instance, **labels}, "health": health}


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
                            am=[], prom=[], asked=[], activity=activity, meanwhile=None,
                            rules={"GPUHot": "ok", "DiskFull": "ok", "Other": "ok"},
                            targets=[_target("dcgm:9400"), _target("other:1"),
                                     _target("vllm:8000", "down", profile_gated="true")])

    def handler(request):
        prom = request.url.path.startswith("/api/v1/")
        world.asked.append("prom" if prom else "am")
        answer = world.prom if prom else world.am
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        if request.url.path == "/api/v1/rules":
            rules = [{"name": name, "health": health,
                      "alerts": [a for a in answer if a["labels"]["alertname"] == name]}
                     for name, health in world.rules.items()]
            return httpx.Response(200, json={"status": "success", "data": {"groups": [
                {"rules": rules[:1]}, {"rules": rules[1:]}]}})
        if prom:
            if world.meanwhile:
                world.meanwhile()
            return httpx.Response(200, json={"status": "success",
                                             "data": {"activeTargets": world.targets}})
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
    return {(r["fired_at"][:16], r["labels"].get("gpu")): r for r in w.alerts.history()}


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
    del rec["labels"]           # written by an older version
    w.prom = [{"labels": _alert(gpu="1")["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert rec["status"] == "firing"
    w.prom = []
    await _checks(w, w.mod.CHECKS_MISSING)
    assert rec["status"] == "resolved"
    assert w.sent[0]["alerts"][0]["labels"] == {
        "alertname": "GPUHot", "severity": "critical", "component": "gpu", "instance": "dcgm:9400"}


async def test_a_record_without_labels_is_found_whatever_the_rules_spelling_of_the_severity(w):
    _receive(w, _alert(severity="crit"))
    [rec] = w.alerts._history.values()
    assert rec["severity"] == "critical"
    del rec["labels"]           # written by an older version
    w.prom = [{"labels": _alert(severity="crit")["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert (rec["status"], w.sent) == ("firing", [])


async def test_an_alert_that_differs_in_any_label_is_another_one(w):
    _receive(w, _alert(gpu="", name="a"), _alert(gpu="", instance="", name="b"))
    w.prom = [{"labels": _alert(gpu="", name="c")["labels"]},
              {"labels": _alert(gpu="", instance="", name="b")["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert {r["labels"]["name"]: r["status"] for r in w.alerts.history()} == {"a": "resolved", "b": "firing"}


async def test_a_label_that_was_cut_is_still_the_same(w):
    long = _alert(gpu="", name="x" * 10_000)
    _receive(w, long)
    w.prom = [{"labels": long["labels"]}]
    await _checks(w, w.mod.CHECKS_MISSING)
    assert _status(w) == ["firing"]


@pytest.mark.parametrize("unknown", [
    {"targets": [_target("dcgm:9400", "down"), _target("other:1")]},
    {"targets": [_target("dcgm:9400", "unknown"), _target("other:1")]},
    {"targets": [_target("dcgm:9400", "down"), _target("dcgm:9400")]},
    {"targets": [_target("other:1")]}, {"targets": []},
    {"rules": {"GPUHot": "err"}}, {"rules": {"GPUHot": "unknown"}}, {"rules": {"Other": "ok"}},
])
async def test_without_the_alerts_data_or_rule_it_does_not_end(w, unknown):
    known = {name: getattr(w, name) for name in unknown}
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    vars(w).update(unknown)
    await _checks(w, w.mod.CHECKS_MISSING + 1)
    vars(w).update(known)
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    assert _status(w) == ["firing"] and w.sent == []
    await _checks(w, 1)
    assert _status(w) == ["resolved"]


async def test_an_alert_without_an_instance_needs_all_targets_but_those_of_a_loadout(w):
    _receive(w, _alert(gpu="", instance=""))
    w.targets[1] = _target("other:1", "down")
    await _checks(w, w.mod.CHECKS_MISSING)
    assert _status(w) == ["firing"]
    w.targets[1] = _target("other:1")       # vllm:8000 is still down
    await _checks(w, w.mod.CHECKS_MISSING)
    assert _status(w) == ["resolved"]


async def test_a_reminder_during_the_last_check_counts(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    [rec] = w.alerts._history.values()
    w.meanwhile = lambda: rec.update(last_seen=_ts(0))
    await _checks(w, 1)
    assert _status(w) == ["firing"]


async def test_an_end_reported_during_the_last_check_is_not_sent_again(w):
    _receive(w, _alert())
    await _checks(w, w.mod.CHECKS_MISSING - 1)
    [rec] = w.alerts._history.values()
    w.meanwhile = lambda: rec.update(status="resolved", resolved_at=_ts(1), duration=5)
    await _checks(w, 1)
    assert w.sent == [] and rec["duration"] == 5


async def test_prometheus_has_a_limited_time_for_the_whole_answer(w, monkeypatch):
    monkeypatch.setattr(w.mod, "PROMETHEUS_SECONDS", 0.05)
    client = SimpleNamespace(get=lambda url: asyncio.Event().wait())
    asked = asyncio.create_task(w.mod._ask(client, "rules"))
    done, _ = await asyncio.wait([asked], timeout=5)
    asked.cancel()
    assert done and isinstance(asked.exception(), asyncio.TimeoutError)


def test_alertmanager_has_the_time_to_report_the_end_itself(w):
    route = yaml.safe_load((Path(__file__).resolve().parents[2] / "configs/alertmanager/alertmanager.yml")
                           .read_text(encoding="utf-8"))["route"]
    minutes = [int(r["group_interval"].removesuffix("m")) for r in (route, *route["routes"])
               if "group_interval" in r]
    waits = (w.mod.CHECKS_MISSING - 1) * w.mod.CHECK_SECONDS     # from the first check to the last
    assert minutes and waits >= max(minutes) * 60 + 120


REFUSED = httpx.ConnectError("refused")


@pytest.mark.parametrize("who, answer", [
    ("am", REFUSED), ("am", httpx.Response(503)), ("am", httpx.Response(200, json={})),
    ("prom", REFUSED), ("prom", httpx.ReadTimeout("slow")), ("prom", httpx.Response(503)),
    ("prom", httpx.Response(200, text="<html>")), ("prom", httpx.Response(200, json=[])),
    ("prom", httpx.Response(200, json={"status": "error", "data": {
        "groups": [{"rules": [{"name": "GPUHot", "health": "ok", "alerts": []}]}],
        "activeTargets": [_target("dcgm:9400")]}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {"groups": None}})),
    ("prom", httpx.Response(200, json={"status": "success", "data": {"groups": [], "activeTargets": [{}]}})),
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
    end = _alert(status="resolved")
    _receive(w, end)
    [rec] = w.alerts.history()
    lasted = w.alerts._parse_ts(end["endsAt"]) - w.alerts._parse_ts(end["startsAt"])
    assert (rec["status"], rec["duration"]) == ("resolved", int(lasted.total_seconds()))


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
    # an old one that arrives late changes nothing, whether Alertmanager answers or not
    feed = _feed(w)
    for w.am in ([{**_alert(started=30), "endsAt": _ts(-5)}], REFUSED):
        r = w.client.post("/api/alerts/webhook", json={
            "version": "4", "status": "firing", "receiver": "x", "alerts": [_alert(started=60)]})
        assert r.status_code == 200 and w.sent == [] and _feed(w) == feed
    assert _records(w)[(STARTS[30][:16], "0")]["status"] == "firing"
    assert _records(w)[(STARTS[60][:16], "0")]["status"] == "resolved"


async def test_records_left_firing_by_an_older_version_end_without_a_message(w):
    _receive(w, _alert(started=30))
    [new] = w.alerts._history.values()
    old = {**new, "id": "old", "fired_at": STARTS[60]}
    w.alerts._history.clear()
    w.alerts._history.update({"old": old, new["id"]: new})
    w.am = [{**_alert(started=30), "endsAt": _ts(-5)}]
    await _checks(w, 1)
    assert (old["status"], new["status"], w.sent) == ("resolved", "firing", [])
    assert [r["status"] for r in w.alerts._read_file()[0]] == ["resolved", "firing"]


@pytest.mark.parametrize("before", ["firing", "resolved"])
async def test_a_start_from_a_clock_that_was_ahead_does_not_end_a_later_alert(w, before):
    ahead = {**_alert(), "startsAt": _ts(-120)}
    _receive(w, ahead)
    if before == "resolved":
        _receive(w, {**ahead, "status": "resolved", "endsAt": _ts(-121)})
    _receive(w, _alert(started=5))
    assert _status(w) == [before, "firing"]


async def test_a_fault_does_not_end_the_watch(w, monkeypatch, caplog):
    calls = []

    async def check():
        calls.append(dict(w.mod._missing))
        if len(calls) == 1:
            w.mod._missing["x"] = (9, "", None)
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
    assert calls == [{}, {}] and "alerts that have ended failed" in caplog.text
    await handlers["_stop_alert_ends"]()
    assert w.mod._task.cancelled()
