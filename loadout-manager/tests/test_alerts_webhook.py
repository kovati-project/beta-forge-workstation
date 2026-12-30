"""
POST /api/alerts/webhook — the Alertmanager webhook_configs target (issue #64).

Payloads are Alertmanager's webhook format, version 4. Checks that firing and
resolved notifications land in the alert history (GET /api/alerts/history),
the activity feed, and the active-alerts fallback, and that the receivers in
configs/alertmanager/alertmanager.yml actually point at this endpoint.

Not proven here: that a real Alertmanager container reaches loadout-manager over
the ai-workstation network (host check; see the PR).
"""

import errno
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]

# Yesterday, not a fixed date: the history drops resolved alerts older than
# HISTORY_DAYS, so a hard-coded date makes these tests fail a week later.
DAY = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
STARTS = f"{DAY}T10:00:00.123456789Z"
ENDS = f"{DAY}T10:05:30.5Z"


def _payload(status, alerts, receiver="critical-gpu"):
    return {
        "version": "4",
        "groupKey": '{}/{severity="critical"}:{alertname="GPUHighTemp"}',
        "truncatedAlerts": 0,
        "status": status,
        "receiver": receiver,
        "groupLabels": {"alertname": "GPUHighTemp"},
        "commonLabels": {"alertname": "GPUHighTemp", "severity": "critical"},
        "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093",
        "alerts": alerts,
    }


def _alert(status, gpu="0", ends="0001-01-01T00:00:00Z", fingerprint=None):
    return {
        "status": status,
        "labels": {"alertname": "GPUHighTemp", "severity": "critical",
                   "component": "gpu", "gpu": gpu, "instance": "dcgm-exporter:9400"},
        "annotations": {"summary": f"GPU {gpu} above 85C",
                        "description": "Temperature high for 5 minutes"},
        "startsAt": STARTS,
        "endsAt": ends,
        "generatorURL": "http://prometheus:9090/graph?g0.expr=DCGM_FI_DEV_GPU_TEMP",
        "fingerprint": fingerprint or f"fp-gpu{gpu}",
    }


@pytest.fixture
def alerts(lm, monkeypatch, tmp_path):
    from api import activity, alerts as mod

    monkeypatch.setattr(mod, "ALERT_HISTORY_PATH", tmp_path / "alert-history.json")
    monkeypatch.setattr(mod, "_history", {})
    monkeypatch.setattr(mod, "_loaded", False)
    monkeypatch.setattr(mod, "_notified_unsaved", type(mod._notified_unsaved)())
    activity.activity_log.clear()

    async def unreachable():
        return None
    monkeypatch.setattr(mod, "_fetch_alertmanager", unreachable)
    # Nothing leaves the process: Alertmanager refuses, unless a test says otherwise (am).
    import httpx
    real = httpx.AsyncClient

    def answer_with(handler):
        monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *a, **k: real(
            *a, transport=httpx.MockTransport(handler), **k))

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)
    answer_with(refuse)

    yield SimpleNamespace(client=lm.client, activity=activity, mod=mod, answer_with=answer_with)
    activity.activity_log.clear()


def _history(alerts):
    r = alerts.client.get("/api/alerts/history")
    assert r.status_code == 200
    return r.json()["alerts"]


def test_firing_alert_is_recorded(alerts):
    r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "recorded": 1}

    [rec] = _history(alerts)
    assert rec["name"] == "GPUHighTemp"
    assert rec["status"] == "firing"
    assert rec["severity"] == "critical"
    assert rec["component"] == "gpu"
    assert rec["receiver"] == "critical-gpu"
    assert rec["fired_at"] == f"{DAY}T10:00:00.123456Z"
    assert rec["description"] == "GPU 0 above 85C"
    assert rec["resolved_at"] is None and rec["duration"] is None

    # surfaces as active (banner) when Alertmanager itself is unreachable
    active = alerts.client.get("/api/alerts").json()
    assert [a["name"] for a in active] == ["GPUHighTemp"]
    assert active[0]["description"] == "GPU 0 above 85C"

    events = alerts.activity.activity_log
    assert [e["type"] for e in events] == ["alert"]
    assert "GPUHighTemp firing" in events[0]["detail"]


def test_resolved_alert_updates_the_same_record(alerts):
    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    r = alerts.client.post("/api/alerts/webhook",
                           json=_payload("resolved", [_alert("resolved", ends=ENDS)]))
    assert r.status_code == 200

    [rec] = _history(alerts)
    assert rec["status"] == "resolved"
    assert rec["resolved_at"] == f"{DAY}T10:05:30.500000Z"
    assert rec["duration"] == 330
    assert alerts.client.get("/api/alerts").json() == []

    details = [e["detail"] for e in alerts.activity.activity_log]
    assert len(details) == 2
    assert "resolved after 330s" in details[0]   # newest first


def test_resolved_without_prior_firing_is_still_recorded(alerts):
    alerts.client.post("/api/alerts/webhook",
                       json=_payload("resolved", [_alert("resolved", ends=ENDS)]))
    [rec] = _history(alerts)
    assert rec["status"] == "resolved" and rec["duration"] == 330


def test_repeat_notifications_do_not_duplicate(alerts):
    for _ in range(3):   # Alertmanager re-sends every repeat_interval
        alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert len(_history(alerts)) == 1
    assert len(alerts.activity.activity_log) == 1


def test_grouped_payload_with_mixed_statuses(alerts):
    alerts.client.post("/api/alerts/webhook", json=_payload(
        "firing", [_alert("firing", gpu="0"), _alert("firing", gpu="1")]))
    alerts.client.post("/api/alerts/webhook", json=_payload(
        "firing", [_alert("firing", gpu="0"), _alert("resolved", gpu="1", ends=ENDS)]))

    by_gpu = {r["fingerprint"]: r["status"] for r in _history(alerts)}
    assert by_gpu == {"fp-gpu0": "firing", "fp-gpu1": "resolved"}


def test_history_persists_across_restart(alerts, monkeypatch):
    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert alerts.mod.ALERT_HISTORY_PATH.exists()

    monkeypatch.setattr(alerts.mod, "_history", {})   # simulate a fresh process
    monkeypatch.setattr(alerts.mod, "_loaded", False)
    assert [r["name"] for r in _history(alerts)] == ["GPUHighTemp"]


def test_rejects_malformed_payload(alerts):
    r = alerts.client.post("/api/alerts/webhook", json={"version": "4", "alerts": [{"labels": {}}]})
    assert r.status_code == 422
    assert _history(alerts) == []


def test_webhook_needs_no_forward_auth_in_appliance_mode(alerts, monkeypatch):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert r.status_code == 200
    # everything else still requires Authentik headers
    assert alerts.client.get("/api/alerts/history").status_code == 401


def test_every_receiver_posts_to_the_webhook_with_send_resolved():
    cfg = yaml.safe_load((REPO / "configs/alertmanager/alertmanager.yml").read_text())
    receivers = {r["name"]: r for r in cfg["receivers"]}
    routed = {cfg["route"]["receiver"]} | {r["receiver"] for r in cfg["route"]["routes"]}
    assert routed <= receivers.keys()
    for name in routed:
        hooks = receivers[name].get("webhook_configs", [])
        assert any(h["url"] == "http://loadout-manager:8800/api/alerts/webhook"
                   and h.get("send_resolved") is True for h in hooks), name


def test_loadout_manager_shares_a_network_with_alertmanager():
    def nets(path, service):
        c = yaml.safe_load((REPO / "docker" / path).read_text())
        declared = c.get("networks", {})
        names = c["services"][service].get("networks") or ["default"]
        return {declared.get(n, {}).get("name", n) for n in names}

    assert "ai-workstation" in nets("compose.loadout.yml", "loadout-manager") \
        & nets("compose.monitoring.yml", "alertmanager")


# ── shared secret (#161) ─────────────────────────────────────────────────────

TOKEN = "wh-0123456789abcdef0123456789abcdef"


@pytest.fixture
def secured(alerts, monkeypatch, tmp_path):
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("ALERTMANAGER_WEBHOOK_TOKEN", TOKEN)
    return alerts


def _post(alerts, headers=None, payload=None):
    return alerts.client.post("/api/alerts/webhook", headers=headers or {},
                              json=payload or _payload("firing", [_alert("firing")]))


def test_webhook_open_while_no_token_is_configured(alerts, monkeypatch, tmp_path):
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("ALERTMANAGER_WEBHOOK_TOKEN", raising=False)
    assert _post(alerts).status_code == 200
    # an Authorization header is simply ignored then (Alertmanager sends an empty Bearer)
    assert _post(alerts, {"Authorization": "Bearer "}).status_code == 200


def test_webhook_accepts_the_bearer_token(secured):
    r = _post(secured, {"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.json()["recorded"] == 1
    assert _post(secured, {"Authorization": f"bearer {TOKEN}"}).status_code == 200


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer wrong"},
    {"Authorization": "Bearer "},
    {"Authorization": f"Bearer {TOKEN}x"},
    {"Authorization": f"Bearer {TOKEN[:-1]}"},
    {"Authorization": TOKEN},                       # no scheme
    {"Authorization": f"Basic {TOKEN}"},
    {"X-API-Key": TOKEN},                           # only the Authorization header counts
    {"Authorization": "Bearer nk_not-the-webhook-token"},
])
def test_webhook_rejects_missing_or_wrong_token(secured, headers):
    r = _post(secured, headers)
    assert r.status_code == 401, headers
    assert r.headers["www-authenticate"] == "Bearer"
    assert _history(secured) == []
    assert len(secured.activity.activity_log) == 0


def test_webhook_checks_the_token_before_parsing_the_body(secured):
    r = secured.client.post("/api/alerts/webhook", json={"nonsense": True})
    assert r.status_code == 401        # not 422: validation errors are not shown to strangers


def test_webhook_token_is_read_from_env_file_per_request(alerts, monkeypatch, tmp_path):
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("ALERTMANAGER_WEBHOOK_TOKEN", raising=False)
    access.ENV_FILE.write_text(f"ALERTMANAGER_WEBHOOK_TOKEN={TOKEN}\n")
    assert _post(alerts).status_code == 401
    assert _post(alerts, {"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    access.ENV_FILE.write_text("ALERTMANAGER_WEBHOOK_TOKEN=rotated\n")      # rotation: no restart
    assert _post(alerts, {"Authorization": f"Bearer {TOKEN}"}).status_code == 401
    assert _post(alerts, {"Authorization": "Bearer rotated"}).status_code == 200


def test_webhook_token_applies_with_enforcement_on_and_in_appliance_mode(secured, monkeypatch):
    for name, value in (("LOADOUT_REQUIRE_AUTH", "true"), ("KOVATI_OS_MODE", "appliance")):
        monkeypatch.setenv(name, value)
        assert _post(secured).status_code == 401, name
        assert _post(secured, {"Authorization": f"Bearer {TOKEN}"}).status_code == 200, name
        monkeypatch.delenv(name)


def test_webhook_token_is_not_an_api_credential(secured, monkeypatch):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    r = secured.client.get("/api/keys", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 401


def test_startup_warns_while_the_webhook_is_open(alerts, monkeypatch, tmp_path, caplog):
    import logging
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", tmp_path / ".env")
    caplog.set_level(logging.WARNING, logger="api.access")
    monkeypatch.delenv("ALERTMANAGER_WEBHOOK_TOKEN", raising=False)
    access.log_startup_posture()
    assert "ALERTMANAGER_WEBHOOK_TOKEN is not set" in caplog.text
    caplog.clear()
    monkeypatch.setenv("ALERTMANAGER_WEBHOOK_TOKEN", TOKEN)
    access.log_startup_posture()
    assert "ALERTMANAGER_WEBHOOK_TOKEN" not in caplog.text
    assert TOKEN not in caplog.text


def test_alertmanager_sends_the_token_from_the_file_compose_writes():
    """alertmanager.yml reads the secret from a file; the compose entrypoint writes
    the env var to that same file before starting Alertmanager."""
    cfg = yaml.safe_load((REPO / "configs/alertmanager/alertmanager.yml").read_text())
    paths = set()
    for rcv in cfg["receivers"]:
        for hook in rcv.get("webhook_configs", []):
            auth = hook["http_config"]["authorization"]
            assert auth["type"] == "Bearer"
            assert "credentials" not in auth, "the secret must not be in the repo"
            paths.add(auth["credentials_file"])
    assert len(paths) == 1
    [path] = paths

    svc = yaml.safe_load((REPO / "docker/compose.monitoring.yml").read_text())["services"]["alertmanager"]
    assert svc["entrypoint"] == ["/bin/sh", "-c"]
    script = "\n".join(svc["command"])
    assert f"> {path}" in script and "$$ALERTMANAGER_WEBHOOK_TOKEN" in script
    assert script.index(f"> {path}") < script.index("exec /bin/alertmanager")
    assert "--config.file=/etc/alertmanager/alertmanager.yml" in script
    assert "ALERTMANAGER_WEBHOOK_TOKEN=${ALERTMANAGER_WEBHOOK_TOKEN:-}" in svc["environment"]


# ── age, order and what a record may lack ────────────────────────────────────

def _ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat().replace("+00:00", "Z")


def _stored(name, status="firing", **over):
    """A record as the history file holds it."""
    rec = {"id": f"{name}:x", "name": name, "status": status, "severity": "warning",
           "summary": "s", "description": "d", "instance": "i", "fired_at": _ago(days=1),
           "last_seen": _ago(minutes=1), "resolved_at": None}
    return {**rec, **over}


def _write_history(alerts, *records):
    alerts.mod.ALERT_HISTORY_PATH.write_text(json.dumps({"alerts": list(records)}))


def _names(records):
    return [r["name"] for r in records]


def test_the_history_keeps_seven_days_counted_from_when_an_alert_ended(alerts):
    _write_history(
        alerts,
        _stored("ended-inside", "resolved", resolved_at=_ago(days=6, hours=12)),
        _stored("ended-before", "resolved", resolved_at=_ago(days=7, hours=12)),  # seen since
        _stored("silent-inside", last_seen=_ago(days=6, hours=12)),
        _stored("silent-before", last_seen=_ago(days=7, hours=12)),
    )
    assert sorted(_names(_history(alerts))) == ["ended-inside", "silent-inside"]


def test_a_full_history_drops_what_was_seen_longest_ago(alerts, monkeypatch):
    monkeypatch.setattr(alerts.mod, "HISTORY_MAX", 2)
    _write_history(alerts, _stored("mid", last_seen=_ago(hours=2)),
                   _stored("new", last_seen=_ago(hours=1)),
                   _stored("old", last_seen=_ago(hours=3)))
    assert sorted(_names(_history(alerts))) == ["mid", "new"]


def test_a_stored_time_that_cannot_be_read_hides_no_alert(alerts):
    _write_history(alerts, _stored("odd", last_seen="yesterday"))
    assert _names(_history(alerts)) == ["odd"]
    r = alerts.client.get("/api/alerts")
    assert r.status_code == 200 and _names(r.json()) == ["odd"], r.text


@pytest.mark.parametrize("field", ["id", "name", "status", "severity", "summary", "description",
                                   "instance", "fired_at", "last_seen"])
def test_a_stored_record_that_lacks_a_field_is_set_aside_not_served(alerts, field):
    broken = _stored("broken")
    del broken[field]
    _write_history(alerts, _stored("whole"), broken)

    assert _names(_history(alerts)) == ["whole"]
    assert _names(alerts.client.get("/api/alerts").json()) == ["whole"]
    assert any("damaged" in e["detail"] for e in alerts.activity.activity_log)


def test_alerts_without_a_fingerprint_are_told_apart_by_their_labels(alerts):
    def alert(labels):
        return {**_alert("firing"), "fingerprint": "", "labels": labels}

    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [
        alert({"alertname": "Disk", "disk": "a"}), alert({"alertname": "Disk", "disk": "b"})]))
    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [
        alert({"disk": "a", "alertname": "Disk"})]))            # the same, another order

    assert len(_history(alerts)) == 2


def test_a_notification_with_unusable_times_is_still_recorded(alerts):
    odd = {**_alert("resolved", ends="0001-01-01T00:00:00Z"), "startsAt": "not a time"}
    r = alerts.client.post("/api/alerts/webhook", json=_payload("resolved", [odd]))
    assert r.status_code == 200, r.text
    [rec] = _history(alerts)
    assert rec["status"] == "resolved" and rec["resolved_at"] and rec["duration"] == 0


def test_the_history_is_saved_where_its_directory_does_not_exist_yet(alerts, monkeypatch, tmp_path):
    path = tmp_path / "data" / "loadout-manager" / "alert-history.json"
    monkeypatch.setattr(alerts.mod, "ALERT_HISTORY_PATH", path)
    alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert _names(json.loads(path.read_text())["alerts"]) == ["GPUHighTemp"]


# ── a notification that cannot be saved (A1) ────────────────────────────────

def _fail_writes(alerts, monkeypatch, error):
    """Every write of the history file raises ``error`` until the returned
    function is called."""
    real = alerts.mod.state_files.replace_durably

    def refuse(*args, **kwargs):
        raise error
    monkeypatch.setattr(alerts.mod.state_files, "replace_durably", refuse)
    return lambda: monkeypatch.setattr(alerts.mod.state_files, "replace_durably", real)


def _stored_names(alerts):
    path = alerts.mod.ALERT_HISTORY_PATH
    return _names(json.loads(path.read_text())["alerts"]) if path.exists() else []


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
def test_a_full_disk_answers_503_with_the_advice_and_claims_nothing(alerts, monkeypatch, code):
    from api.errors import DISK_FULL_ADVICE
    _fail_writes(alerts, monkeypatch, OSError(code, os.strerror(code), "/secret/place"))
    r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    # Alertmanager retries a 5xx and gives up on a 4xx.
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert DISK_FULL_ADVICE in message
    assert "recorded" not in r.json() and "status" not in r.json()
    assert "/secret/place" not in r.text and os.strerror(code) not in r.text
    assert _stored_names(alerts) == []


def test_another_failed_write_answers_503_without_the_disk_advice(alerts, monkeypatch):
    from api.errors import DISK_FULL_ADVICE
    alerts.mod.ALERT_HISTORY_PATH.with_suffix(".tmp").mkdir()      # in the way of the write
    r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert "loadout-manager log" in message and DISK_FULL_ADVICE not in message
    assert str(alerts.mod.ALERT_HISTORY_PATH.parent) not in r.text
    assert _stored_names(alerts) == []


def test_a_retry_after_a_failed_save_is_recorded_once(alerts, monkeypatch):
    restore = _fail_writes(alerts, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    body = _payload("firing", [_alert("firing", gpu="0"), _alert("firing", gpu="1")])
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    restore()
    r = alerts.client.post("/api/alerts/webhook", json=body)       # Alertmanager's retry
    assert r.status_code == 200 and r.json() == {"status": "ok", "recorded": 2}

    assert sorted(r["fingerprint"] for r in _history(alerts)) == ["fp-gpu0", "fp-gpu1"]
    assert _stored_names(alerts) == ["GPUHighTemp", "GPUHighTemp"]
    assert len(alerts.activity.activity_log) == 2                  # one "firing" per alert

    # and after a restart, read back from the file
    monkeypatch.setattr(alerts.mod, "_history", {})
    monkeypatch.setattr(alerts.mod, "_loaded", False)
    assert len(_history(alerts)) == 2


def test_a_duplicate_delivery_after_a_saved_one_is_recorded_once(alerts):
    body = _payload("firing", [_alert("firing")])
    for _ in range(2):
        r = alerts.client.post("/api/alerts/webhook", json=body)
        assert r.status_code == 200 and r.json()["recorded"] == 1
    assert len(_history(alerts)) == 1 and _stored_names(alerts) == ["GPUHighTemp"]
    assert len(alerts.activity.activity_log) == 1


def test_a_retry_of_an_alert_without_a_readable_start_is_recorded_once(alerts, monkeypatch):
    odd = {**_alert("firing"), "startsAt": "not a time"}
    restore = _fail_writes(alerts, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    assert alerts.client.post("/api/alerts/webhook",
                              json=_payload("firing", [odd])).status_code == 503
    restore()
    assert alerts.client.post("/api/alerts/webhook",
                              json=_payload("firing", [odd])).status_code == 200
    assert _stored_names(alerts) == ["GPUHighTemp"]


def test_a_notification_whose_save_failed_is_passed_on_once(alerts, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts.mod.notify, "schedule", sent.append)
    restore = _fail_writes(alerts, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    body = _payload("firing", [_alert("firing")])
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    assert len(sent) == 1               # a full disk is when an alert matters
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    restore()
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 200
    assert len(sent) == 1               # not again for Alertmanager's retries
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 200
    assert len(sent) == 2               # a later repeat is passed on as before



def test_while_saving_fails_the_same_notification_goes_out_about_once_an_hour(
        alerts, monkeypatch):
    """Alertmanager sends a payload it could not deliver again at every
    group_interval (5m) for as long as the answer is 503; with the disk full
    for 6 hours that is 72 deliveries, passed on about once an hour."""
    sent, now = [], [1000.0]
    monkeypatch.setattr(alerts.mod.notify, "schedule", sent.append)
    monkeypatch.setattr(alerts.mod, "_clock", lambda: now[0])
    restore = _fail_writes(alerts, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    body = _payload("firing", [_alert("firing")])

    hours, every = 6, 5 * 60
    for i in range(hours * 3600 // every):
        now[0] += every if i else 0
        assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    assert len(sent) == hours

    restore()       # saved at last, by a retry at once: not passed on again...
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 200
    assert len(sent) == hours
    now[0] += every  # ...and the next repeat is passed on as before
    assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 200
    assert len(sent) == hours + 1


def _hot(status, temp, gpu="0", ends="0001-01-01T00:00:00Z"):
    """GPUHighTemp as configs/prometheus/alerts.yml sends it: {{ $value }} in the
    description, and an end that moves forward while it fires."""
    alert = _alert(status, gpu=gpu, ends=ends)
    alert["annotations"]["description"] = f"GPU {gpu} temperature {temp}C exceeds 83C"
    return alert


@pytest.fixture
def unsaved(alerts, monkeypatch):
    """Every write fails, the clock is the test's, and what is passed on is kept."""
    sent, now = [], [1000.0]
    monkeypatch.setattr(alerts.mod.notify, "schedule", sent.append)
    monkeypatch.setattr(alerts.mod, "_clock", lambda: now[0])
    _fail_writes(alerts, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))

    def post(body, after=0):
        now[0] += after
        assert alerts.client.post("/api/alerts/webhook", json=body).status_code == 503
    return SimpleNamespace(sent=sent, post=post)


def test_while_saving_fails_a_changing_value_does_not_make_it_a_new_notification(unsaved):
    """Every send of a rule with {{ $value }} in its description differs in that
    value (and in a firing alert's end); it is still the same alert."""
    hours, every = 6, 5 * 60
    posted = []
    for i in range(hours * 3600 // every):
        ends = f"{DAY}T{10 + i // 12:02d}:{i % 12 * 5:02d}:00Z"
        body = _payload("firing", [_hot("firing", 84 + i % 7, ends=ends)])
        body["commonAnnotations"] = {"description": body["alerts"][0]["annotations"]["description"]}
        posted.append(body)
        unsaved.post(body, after=every if i else 0)
    assert len(unsaved.sent) == hours
    # what is passed on is the payload as it came, its value included
    assert [s["alerts"][0]["annotations"]["description"] for s in unsaved.sent] == [
        b["alerts"][0]["annotations"]["description"] for b in posted[::12]]
    assert len({s["alerts"][0]["annotations"]["description"] for s in unsaved.sent}) > 1


def test_while_saving_fails_different_alerts_are_each_passed_on(unsaved):
    unsaved.post(_payload("firing", [_hot("firing", 84, gpu="0")]))
    unsaved.post(_payload("firing", [_hot("firing", 84, gpu="1")]), after=60)
    assert [s["alerts"][0]["labels"]["gpu"] for s in unsaved.sent] == ["0", "1"]
    # an alert joining the group makes a new notification too
    unsaved.post(_payload("firing", [_hot("firing", 85, gpu="0"),
                                     _hot("firing", 86, gpu="1")]), after=60)
    assert len(unsaved.sent) == 3


def test_while_saving_fails_the_resolve_is_passed_on(unsaved):
    unsaved.post(_payload("firing", [_hot("firing", 90)]))
    unsaved.post(_payload("resolved", [_hot("resolved", 80, ends=ENDS)]), after=5 * 60)
    assert [s["status"] for s in unsaved.sent] == ["firing", "resolved"]
    unsaved.post(_payload("resolved", [_hot("resolved", 79, ends=ENDS)]), after=5 * 60)
    assert len(unsaved.sent) == 2       # its retry is not
    # and the same alert firing again later (a new start) is passed on
    again = _hot("firing", 91)
    again["startsAt"] = f"{DAY}T11:00:00Z"
    unsaved.post(_payload("firing", [again]), after=5 * 60)
    assert [s["status"] for s in unsaved.sent] == ["firing", "resolved", "firing"]


@pytest.mark.parametrize("code, name", [(errno.ENOSPC, "ENOSPC"), (errno.EACCES, "EACCES")])
def test_the_log_of_a_failed_write_names_the_errno_and_the_answer_does_not(
        alerts, monkeypatch, caplog, code, name):
    _fail_writes(alerts, monkeypatch, OSError(code, os.strerror(code), "/secret/place"))
    with caplog.at_level("WARNING", logger=alerts.mod.logger.name):
        r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
    assert r.status_code == 503
    assert f"Error {name})" in caplog.text        # PermissionError for EACCES
    assert name not in r.text and "/secret/place" not in r.text


def test_a_failed_save_after_a_damaged_file_logs_the_errno(alerts, monkeypatch, caplog):
    alerts.mod.ALERT_HISTORY_PATH.write_text("{not json")
    _fail_writes(alerts, monkeypatch, OSError(errno.EROFS, "Read-only file system"))
    with caplog.at_level("WARNING", logger=alerts.mod.logger.name):
        assert alerts.client.get("/api/alerts/history").status_code == 200
    assert "Could not write alert history" in caplog.text and "OSError EROFS" in caplog.text


def test_an_error_without_an_errno_is_logged_by_its_type(alerts):
    assert alerts.mod._os_error(ValueError("x")) == "ValueError"
    assert alerts.mod._os_error(OSError("no errno")) == "OSError"


# ── a stored record nested too deep (alerts-deep-record) ─────────────────────

# Deeper than Python's recursion limit (1000), which well_formed() and the
# encoders run into, and shallow enough for the C JSON parser of every 3.12
# release (1500 in 3.12.0), so that the file itself parses.
DEEP = 1200


@pytest.mark.parametrize("first", ["webhook", "history", "alerts"])
def test_a_stored_record_nested_too_deep_is_set_aside_not_served(alerts, first):
    deep = json.dumps(_stored("deep", id="deep:x"))[:-1] + \
        ', "labels": ' + "[" * DEEP + "]" * DEEP + "}"
    alerts.mod.ALERT_HISTORY_PATH.write_text(
        '{"alerts": [' + json.dumps(_stored("whole")) + ", " + deep + "]}")
    json.loads(alerts.mod.ALERT_HISTORY_PATH.read_text())       # the file itself parses

    def webhook():
        r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [_alert("firing")]))
        assert r.status_code == 200 and r.json() == {"status": "ok", "recorded": 1}, r.text

    def history():
        r = alerts.client.get("/api/alerts/history")
        assert r.status_code == 200, r.text
        return _names(r.json()["alerts"])

    def active():
        r = alerts.client.get("/api/alerts")
        assert r.status_code == 200, r.text
        return _names(r.json())

    {"webhook": webhook, "history": history, "alerts": active}[first]()
    webhook()                                       # and every delivery after it
    assert sorted(history()) == ["GPUHighTemp", "whole"]
    assert sorted(active()) == ["GPUHighTemp", "whole"]
    assert sorted(_stored_names(alerts)) == ["GPUHighTemp", "whole"]
    assert any("damaged" in e["detail"] for e in alerts.activity.activity_log)
    [kept] = alerts.mod.ALERT_HISTORY_PATH.parent.glob("*.damaged*")
    assert "[" * DEEP in kept.read_text()           # kept aside as it was


def test_the_damaged_record_log_does_not_carry_its_content(alerts, caplog):
    secret = "secret-host-name"
    deep = {**_stored("deep", id="deep:x"), "summary": secret}
    text = json.dumps(deep)[:-1] + ', "labels": ' + "[" * DEEP + "]" * DEEP + "}"
    alerts.mod.ALERT_HISTORY_PATH.write_text('{"alerts": [' + text + "]}")
    with caplog.at_level("DEBUG"):
        assert alerts.client.get("/api/alerts/history").status_code == 200
    assert "damaged" in caplog.text and secret not in caplog.text


# ── an alert without a readable start that fires again (alerts-deep-record) ──

def test_a_stored_record_without_an_end_that_fires_again_is_recorded(alerts):
    """A hand-edited record that says "resolved" but has no resolved_at."""
    rec = _stored("GPUHighTemp", "resolved", id="fp-gpu0:not a time", fingerprint="fp-gpu0")
    del rec["resolved_at"]
    _write_history(alerts, rec)
    odd = {**_alert("firing"), "startsAt": "not a time"}
    for _ in range(2):
        r = alerts.client.post("/api/alerts/webhook", json=_payload("firing", [odd]))
        assert r.status_code == 200, r.text
    assert sorted(r["status"] for r in _history(alerts)) == ["firing", "resolved"]


def test_an_alert_without_a_readable_start_that_fires_again_gets_a_new_record(alerts, monkeypatch):
    def post(status, ends="0001-01-01T00:00:00Z"):
        odd = {**_alert(status, ends=ends), "startsAt": "not a time"}
        r = alerts.client.post("/api/alerts/webhook", json=_payload(status, [odd]))
        assert r.status_code == 200, r.text

    post("firing")
    post("resolved", ends=ENDS)
    post("firing")
    post("firing")                                  # a repeat of the new one
    records = _history(alerts)
    by_status = {r["status"]: r for r in records}
    assert len(records) == 2 and set(by_status) == {"firing", "resolved"}
    assert by_status["firing"]["resolved_at"] is None and by_status["firing"]["duration"] is None
    assert by_status["resolved"]["resolved_at"] and by_status["resolved"]["duration"] is not None
    assert by_status["firing"]["id"] != by_status["resolved"]["id"]
    details = [e["detail"] for e in alerts.activity.activity_log]
    assert sum("firing" in d for d in details) == 2 and sum("resolved" in d for d in details) == 1

    # both read back from the file after a restart, under their own ids
    monkeypatch.setattr(alerts.mod, "_history", {})
    monkeypatch.setattr(alerts.mod, "_loaded", False)
    assert sorted(r["status"] for r in _history(alerts)) == ["firing", "resolved"]
    post("resolved", ends=ENDS)                     # the new one ends; the old one stays
    assert [r["status"] for r in _history(alerts)] == ["resolved", "resolved"]


# ── half a surrogate pair (A11) ──────────────────────────────────────────────

def test_a_lone_surrogate_in_an_alert_does_not_take_the_pages_down(alerts):
    alert = _alert("firing")
    alert["labels"] = {**alert["labels"], "alertname": "Bad\ud800Name", "x\udc00": "y"}
    alert["annotations"] = {"summary": "\udfff"}
    body = json.dumps(_payload("firing", [alert]))     # ASCII: the escape survives as text
    assert "\\ud800" in body
    r = alerts.client.post("/api/alerts/webhook", content=body,
                           headers={"Content-Type": "application/json"})
    assert r.status_code == 200, r.text

    [rec] = _history(alerts)
    assert rec["name"] == "Bad\ufffdName" and rec["summary"] == "\ufffd"
    r = alerts.client.get("/api/alerts")
    assert r.status_code == 200 and _names(r.json()) == ["Bad\ufffdName"]
    assert _stored_names(alerts) == ["Bad\ufffdName"]


def test_a_lone_surrogate_already_in_the_file_is_served(alerts):
    alerts.mod.ALERT_HISTORY_PATH.write_text(
        json.dumps({"alerts": [_stored("Old\ud800")]}))    # escaped, as json.dumps writes it
    assert _names(_history(alerts)) == ["Old\ufffd"]
    r = alerts.client.get("/api/alerts")
    assert r.status_code == 200 and _names(r.json()) == ["Old\ufffd"]


# ── found unnoticed by mutation-pass-5 ───────────────────────────────────────

def _odd(status, ends="0001-01-01T00:00:00Z"):
    """An alert whose start cannot be read."""
    return {**_alert(status, ends=ends), "startsAt": "not a time"}


def _post_ok(alerts, alert):
    r = alerts.client.post("/api/alerts/webhook", json=_payload(alert["status"], [alert]))
    assert r.status_code == 200, r.text


def test_a_retried_resolve_of_an_alert_without_a_readable_start_is_one_record(alerts):
    """Alertmanager sends the resolve again after a 503: that is not a new occurrence."""
    _post_ok(alerts, _odd("firing"))
    _post_ok(alerts, _odd("resolved", ends=ENDS))
    _post_ok(alerts, _odd("resolved", ends=ENDS))
    assert [r["status"] for r in _history(alerts)] == ["resolved"]


def test_every_occurrence_of_an_alert_without_a_readable_start_keeps_its_record(alerts):
    """Each record set aside on a new firing has an id of its own, so a third
    occurrence does not overwrite the first."""
    ends2 = f"{DAY}T12:05:30Z"
    _post_ok(alerts, _odd("firing"))
    _post_ok(alerts, _odd("resolved", ends=ENDS))
    _post_ok(alerts, _odd("firing"))
    _post_ok(alerts, _odd("resolved", ends=ends2))
    _post_ok(alerts, _odd("firing"))
    records = _history(alerts)
    assert sorted(r["status"] for r in records) == ["firing", "resolved", "resolved"]
    assert len({r["id"] for r in records}) == 3
    assert sorted(r["resolved_at"] for r in records if r["resolved_at"]) == [
        f"{DAY}T10:05:30.500000Z", f"{DAY}T12:05:30Z"]


def test_the_duration_of_an_alert_without_a_readable_start_runs_from_its_first_receipt(
        alerts, monkeypatch):
    """With no start to read, it fired when it was first received; the resolve,
    received later, does not restart the count."""
    class Clock(datetime):
        at = datetime.fromisoformat(f"{DAY}T10:00:00+00:00")

        @classmethod
        def now(cls, tz=None):
            return cls.at

    monkeypatch.setattr(alerts.mod, "datetime", Clock)
    _post_ok(alerts, _odd("firing"))
    Clock.at = datetime.fromisoformat(f"{DAY}T10:06:00+00:00")
    _post_ok(alerts, _odd("resolved", ends=ENDS))         # ended 10:05:30.5
    [rec] = _history(alerts)
    assert rec["fired_at"] == f"{DAY}T10:00:00Z" and rec["duration"] == 330


def test_while_saving_fails_one_alert_of_a_group_resolving_is_passed_on(unsaved):
    """The group stays firing; what changed is the one alert's status."""
    unsaved.post(_payload("firing", [_hot("firing", 90, gpu="0"), _hot("firing", 90, gpu="1")]))
    unsaved.post(_payload("firing", [_hot("resolved", 80, gpu="0", ends=ENDS),
                                     _hot("firing", 91, gpu="1")]), after=5 * 60)
    assert [[a["status"] for a in s["alerts"]] for s in unsaved.sent] == [
        ["firing", "firing"], ["resolved", "firing"]]


def test_while_saving_fails_the_same_alerts_for_another_receiver_or_group_are_passed_on(unsaved):
    body = _payload("firing", [_hot("firing", 90)])
    unsaved.post(body)
    unsaved.post({**body, "receiver": "default"}, after=60)
    unsaved.post({**body, "groupKey": '{}/{severity="warning"}:{alertname="GPUHighTemp"}'}, after=60)
    assert len(unsaved.sent) == 3


def test_while_saving_fails_the_oldest_remembered_notification_is_forgotten_first(
        unsaved, alerts, monkeypatch):
    """The memory of what was passed on is bounded; a repeat counts as recent."""
    monkeypatch.setattr(alerts.mod, "_NOTIFIED_UNSAVED_MAX", 2)

    def post(gpu):
        unsaved.post(_payload("firing", [_hot("firing", 90, gpu=gpu)]), after=60)

    for gpu in ("0", "1", "0", "2", "0", "1"):
        post(gpu)
    # "0" repeated before "2" came, so "1" was the oldest and was forgotten
    assert [s["alerts"][0]["labels"]["gpu"] for s in unsaved.sent] == ["0", "1", "2", "1"]


# ── a firing delivery that arrives after the resolve (alert-late-firing) ─────
#
# The same fingerprint and start as a record already resolved is either a late
# delivery (Alertmanager's retry after a 503) or the same alert firing again
# (Alertmanager resolved it when Prometheus fell silent, and Prometheus sent it
# again: same start). The webhook asks Alertmanager which.

FUTURE = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def am(alerts):
    """Alertmanager's GET /api/v2/alerts, as the test sets it: "active" (holds
    GPU 0 firing), "inactive" (holds nothing, or only GPU 0 resolved), or "down".
    Every request is kept."""
    import httpx
    state = SimpleNamespace(mode="inactive", asked=[])

    def handler(request):
        state.asked.append(request)
        if state.mode == "down":
            raise httpx.ConnectError("refused", request=request)
        if state.mode == "active":
            alert = _alert("firing")
            return httpx.Response(200, json=[{**alert, "endsAt": FUTURE, "status": {
                "state": "active", "silencedBy": [], "inhibitedBy": []}}])
        # resolved and not yet forgotten: no longer active
        return httpx.Response(200, json=[{**_alert("firing"), "endsAt": ENDS}])

    alerts.answer_with(handler)
    return state


def _sent(alerts, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts.mod.notify, "schedule", sent.append)
    return sent


def _statuses(sent):
    return [s["status"] for s in sent]


def test_a_late_firing_delivery_does_not_reopen_a_resolved_alert(alerts, am):
    """Alertmanager retries an older firing notification after a 503, and it
    lands after the resolve: the alert has still ended (note A10 in #1031)."""
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    assert am.asked == []                       # nothing to ask about until then
    _post_ok(alerts, _alert("firing"))
    assert len(am.asked) == 1 and am.asked[0].url.path == "/api/v2/alerts"
    [rec] = _history(alerts)
    assert (rec["status"], rec["resolved_at"], rec["duration"]) == (
        "resolved", f"{DAY}T10:05:30.500000Z", 330)
    assert json.loads(alerts.mod.ALERT_HISTORY_PATH.read_text())["alerts"][0]["status"] == \
        "resolved"
    # not shown as firing while Alertmanager cannot be reached
    assert alerts.client.get("/api/alerts").json() == []
    # and no second "firing" in the activity feed
    details = [e["detail"] for e in alerts.activity.activity_log]
    assert sum("firing" in d for d in details) == 1 and sum("resolved" in d for d in details) == 1


def test_a_late_firing_delivery_leaves_when_the_resolved_alert_was_last_seen(
        alerts, am, monkeypatch):
    """last_seen ages a record out of the history; a stale delivery is not a sighting."""
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    [before] = _history(alerts)
    later = datetime.now(timezone.utc) + timedelta(minutes=5)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return later
    monkeypatch.setattr(alerts.mod, "datetime", Clock)
    _post_ok(alerts, _alert("firing"))
    [after] = _history(alerts)
    assert after == before


def test_a_resolve_that_arrives_before_the_firing_stays_resolved(alerts, am):
    """A new alert whose firing notification was delayed past its resolve."""
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    _post_ok(alerts, _alert("firing"))
    [rec] = _history(alerts)
    assert (rec["status"], rec["resolved_at"], rec["duration"]) == (
        "resolved", f"{DAY}T10:05:30.500000Z", 330)
    assert alerts.client.get("/api/alerts").json() == []


def test_the_same_alert_firing_again_with_a_later_start_gets_a_new_record(alerts, am):
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    again = {**_alert("firing"), "startsAt": f"{DAY}T11:00:00Z"}
    _post_ok(alerts, again)
    assert am.asked == []                       # a new start needs no asking
    _post_ok(alerts, _alert("firing"))          # the old one's late firing, after all that
    records = _history(alerts)                  # newest first
    assert [(r["status"], r["fired_at"], r["resolved_at"], r["duration"]) for r in records] == [
        ("firing", f"{DAY}T11:00:00Z", None, None),
        ("resolved", f"{DAY}T10:00:00.123456Z", f"{DAY}T10:05:30.500000Z", 330)]
    assert [a["starts_at"] for a in alerts.client.get("/api/alerts").json()] == [
        f"{DAY}T11:00:00Z"]


def test_a_repeated_resolve_still_updates_the_record(alerts, am):
    """Only a firing delivery is in question; a resolve sent again is recorded as before."""
    later = f"{DAY}T10:06:00Z"
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    _post_ok(alerts, _alert("resolved", ends=later))
    [rec] = _history(alerts)
    assert (rec["status"], rec["resolved_at"]) == ("resolved", later)
    assert am.asked == []


def test_a_late_firing_delivery_is_not_passed_on(alerts, am, monkeypatch):
    """Its resolve has gone out already; "FIRING" after it would say it fired again."""
    sent = _sent(alerts, monkeypatch)
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    _post_ok(alerts, _alert("firing"))
    assert _statuses(sent) == ["firing", "resolved"]
    # one with news in it goes out without the late alert
    mixed = _payload("firing", [_alert("firing", gpu="0"), _alert("firing", gpu="1")])
    r = alerts.client.post("/api/alerts/webhook", json=mixed)
    assert r.status_code == 200 and r.json()["recorded"] == 2
    assert len(sent) == 3 and [a["fingerprint"] for a in sent[2]["alerts"]] == ["fp-gpu1"]
    assert sent[2]["status"] == "firing"
    assert sorted(r["status"] for r in _history(alerts)) == ["firing", "resolved"]
    # the notification's status follows what is left in it
    gone = {**_alert("resolved", gpu="1"), "endsAt": ENDS}
    _post_ok(alerts, {**_alert("firing", gpu="0")})
    r = alerts.client.post("/api/alerts/webhook",
                           json=_payload("firing", [_alert("firing", gpu="0"), gone]))
    assert r.status_code == 200
    assert sent[-1]["status"] == "resolved"
    assert [a["fingerprint"] for a in sent[-1]["alerts"]] == ["fp-gpu1"]


def test_after_a_restart_a_late_firing_delivery_is_told_from_the_file(alerts, am, monkeypatch):
    sent = _sent(alerts, monkeypatch)
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    monkeypatch.setattr(alerts.mod, "_history", {})
    monkeypatch.setattr(alerts.mod, "_loaded", False)
    _post_ok(alerts, _alert("firing"))
    assert _statuses(sent) == ["firing", "resolved"]
    assert [r["status"] for r in _history(alerts)] == ["resolved"]


# The four messages a real Alertmanager 0.35.1 sent when Prometheus fell silent
# for longer than the alert's endsAt and then sent it again (review of #1042):
# firing, resolved, firing, firing (a repeat), all with the same startsAt.
_FOUR = [("firing", "0001-01-01T00:00:00Z"), ("resolved", ENDS),
         ("firing", "0001-01-01T00:00:00Z"), ("firing", "0001-01-01T00:00:00Z")]


@pytest.mark.parametrize("mode, sent_after", [
    ("active", ["firing", "resolved", "firing", "firing"]),
    ("down", ["firing", "resolved", "firing", "firing"]),       # a spare "firing" over a lost one
    ("inactive", ["firing", "resolved"]),
])
def test_the_same_start_after_a_resolve_is_asked_of_alertmanager(alerts, am, monkeypatch,
                                                                  mode, sent_after):
    am.mode = mode
    sent = _sent(alerts, monkeypatch)
    for status, ends in _FOUR:
        _post_ok(alerts, _alert(status, ends=ends))
    assert _statuses(sent) == sent_after
    [rec] = _history(alerts)
    active = alerts.client.get("/api/alerts").json()            # from the history
    details = [e["detail"] for e in alerts.activity.activity_log]
    if mode == "inactive":
        assert (rec["status"], rec["resolved_at"], rec["duration"]) == (
            "resolved", f"{DAY}T10:05:30.500000Z", 330)
        assert active == [] and sum("firing" in d for d in details) == 1
        assert len(am.asked) == 2               # each late delivery asks
    else:
        # reopened, its old end cleared (not A10's "firing" with an end)
        assert (rec["status"], rec["resolved_at"], rec["duration"]) == ("firing", None, None)
        assert rec["fired_at"] == f"{DAY}T10:00:00.123456Z"
        assert [a["name"] for a in active] == ["GPUHighTemp"]
        assert sum("firing" in d for d in details) == 2
        assert len(am.asked) == 1               # once reopened, the repeat is a plain repeat
        # and when it is resolved again, it is resolved with its end
        _post_ok(alerts, _alert("resolved", ends=f"{DAY}T10:20:00Z"))
        [rec] = _history(alerts)
        assert (rec["status"], rec["duration"]) == ("resolved", 20 * 60 - 1)  # from 10:00:00.12


@pytest.mark.parametrize("mode, sent_after", [
    ("active", ["firing", "resolved", "firing"]),
    ("down", ["firing", "resolved", "firing"]),
    ("inactive", ["firing", "resolved"]),
])
def test_while_saving_fails_the_same_start_after_a_resolve(alerts, am, unsaved, mode, sent_after):
    """The repeat limit (#1005, #1023) still holds back the repeat; but the
    reopening firing is news, not a retry of the first, though it looks the same."""
    am.mode = mode
    for status, ends in _FOUR:
        unsaved.post(_payload(status, [_hot(status, 90, ends=ends)]), after=5 * 60)
    assert _statuses(unsaved.sent) == sent_after
    [rec] = alerts.mod.history()
    assert rec["status"] == ("resolved" if mode == "inactive" else "firing")


def test_alertmanager_is_asked_briefly(alerts, am):
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    _post_ok(alerts, _alert("firing"))
    timeout = am.asked[0].extensions["timeout"]
    assert 0 < max(t for t in timeout.values() if t) <= 5


@pytest.mark.parametrize("answer", [
    (500, []), (200, "not a list"), (200, [{"labels": "not a map"}]), (200, [1]),
    (200, {}), (200, {"alerts": []}), (200, None)])
def test_an_odd_answer_from_alertmanager_counts_as_none(alerts, am, monkeypatch, answer):
    """Taken as firing, like no answer at all; an empty object is no "none active"."""
    import httpx
    sent = _sent(alerts, monkeypatch)
    alerts.answer_with(lambda r: httpx.Response(answer[0], json=answer[1]))
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    _post_ok(alerts, _alert("firing"))
    [rec] = _history(alerts)
    assert (rec["status"], rec["resolved_at"], rec["duration"]) == ("firing", None, None)
    assert _statuses(sent) == ["firing", "resolved", "firing"]


def test_an_answer_that_trickles_in_is_cut_off_after_the_limit(alerts, am, monkeypatch):
    """httpx's timeout is per read; the limit is for the whole request. An answer
    that would take about 12 s, a piece every 0.3 s, is no answer after 2 s."""
    import asyncio
    import time
    import httpx
    sent = _sent(alerts, monkeypatch)

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"["
            for _ in range(40):
                await asyncio.sleep(0.3)
                yield b" "
            yield b"]"                          # "none active", had it been waited for
    alerts.answer_with(lambda r: httpx.Response(200, stream=Trickle()))
    _post_ok(alerts, _alert("firing"))
    _post_ok(alerts, _alert("resolved", ends=ENDS))
    began = time.monotonic()
    _post_ok(alerts, _alert("firing"))
    took = time.monotonic() - began
    assert alerts.mod.ACTIVE_CHECK_SECONDS * 0.9 <= took < alerts.mod.ACTIVE_CHECK_SECONDS + 3
    assert [r["status"] for r in _history(alerts)] == ["firing"]
    assert _statuses(sent) == ["firing", "resolved", "firing"]


def test_an_alert_held_active_is_found_by_its_labels_without_a_fingerprint(alerts, am):
    """A notification without fingerprints is matched by the label hash."""
    am.mode = "active"
    bare = [{k: v for k, v in a.items() if k != "fingerprint"} for a in (
        _alert("firing"), _alert("resolved", ends=ENDS), _alert("firing"))]
    for a in bare:
        _post_ok(alerts, a)
    assert [r["status"] for r in _history(alerts)] == ["firing"]


def test_a_late_firing_in_a_mixed_delivery_leaves_a_waiting_resolve_alone(alerts, am, monkeypatch):
    """With #1053 a message a channel did not take waits in api/alert_queue.py,
    and a newer message about an alert replaces it. A late firing is no newer
    news: the "resolved" that waits is still sent, the late firing is not, and
    the other alert in the same delivery is."""
    from api import alert_queue, notify
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example.org/in")
    monkeypatch.setattr(alert_queue, "ALERT_QUEUE_PATH", alerts.mod.ALERT_HISTORY_PATH.with_name(
        "alert-queue.json"))
    monkeypatch.setattr(alert_queue, "_waiting", [])
    monkeypatch.setattr(alert_queue, "_loaded", False)
    monkeypatch.setattr(alert_queue, "_superseded", set())
    monkeypatch.setattr(notify, "_start_workers", lambda: None)     # the channel is down

    def waiting():
        return [[(a["fingerprint"], a["status"]) for a in m.alerts]
                for m in alert_queue.waiting("webhook")]

    _post_ok(alerts, _alert("firing", gpu="0"))
    _post_ok(alerts, _alert("resolved", gpu="0", ends=ENDS))
    assert waiting() == [[("fp-gpu0", "resolved")]]     # the firing was replaced by its end

    mixed = _payload("firing", [_alert("firing", gpu="0"), _alert("firing", gpu="1")])
    r = alerts.client.post("/api/alerts/webhook", json=mixed)
    assert r.status_code == 200, r.text
    assert waiting() == [[("fp-gpu0", "resolved")], [("fp-gpu1", "firing")]]
    assert {r["fingerprint"]: r["status"] for r in _history(alerts)} == {
        "fp-gpu0": "resolved", "fp-gpu1": "firing"}
