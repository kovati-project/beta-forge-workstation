"""Ends of alerts that nobody reported.

Alertmanager reports the end of an alert once, and only if it knew the alert. After a
restart of the whole server it does not: it keeps no alerts over a restart, and Prometheus
does not report the end of one it no longer knows. The history (api/alerts.py) would then
show the alert as firing for days, and a phone that got "FIRING" would never hear more.

So while the history has a firing alert, this asks every CHECK_SECONDS whether it is still
on. It has ended when neither Alertmanager holds it nor Prometheus shows it, as firing or
as pending, in CHECKS_MISSING checks in a row. Pending counts because Prometheus can need
the rule's whole "for" time (up to 20 minutes) after an outage before it reports it again.

What is not known is never taken for "not there"; the count then starts again. That is:
no answer from one of the two, or an odd one; a rule that Prometheus doesn't have, or
could not evaluate; and an exporter that doesn't answer, because without its data
Prometheus shows no alert, whatever is wrong. An exporter that answers but leaves the
value out cannot be told from an alert that is over.
"""

import asyncio
import contextlib
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import httpx

try:
    from config import PROMETHEUS_URL
except ImportError:
    from ..config import PROMETHEUS_URL
from . import alerts, notify
from .activity import log_event
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

CHECK_SECONDS = 60
# Longer than the group_interval (5m in configs/alertmanager/alertmanager.yml):
# Alertmanager forgets an alert as soon as it ends, and reports the end with the next
# message of its group. That report has the real time of the end, so it goes first.
CHECKS_MISSING = 10
PROMETHEUS_SECONDS = 5.0
_sleep = asyncio.sleep      # the tests do not wait

# history key -> (checks in a row without it, its last_seen then, when it was first missing)
_missing: Dict[str, Tuple[int, str, datetime]] = {}


async def _ask(client: httpx.AsyncClient, path: str) -> Dict:
    # httpx's timeout is per read; this one is for the whole request
    r = await asyncio.wait_for(client.get(f"{PROMETHEUS_URL}/api/v1/{path}"), PROMETHEUS_SECONDS)
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}")
    body = r.json()
    if body["status"] != "success":
        raise ValueError("not a success")
    return body["data"]


class _Prometheus:
    """What Prometheus knows: its alerting rules with their alerts, and its targets."""

    def __init__(self, rules: Dict, targets: Dict):
        self.alerts: Dict[str, List[Dict[str, str]]] = {}   # rule -> the labels of each alert
        self.failing = set()                                # rules that were not evaluated
        for group in rules["groups"]:
            for rule in group["rules"]:
                shown = self.alerts.setdefault(rule["name"], [])
                # cut as the labels in the history are
                shown += [alerts.WebhookAlert(status="firing", labels=a["labels"]).labels
                          for a in rule["alerts"]]
                if rule["health"] != "ok":
                    self.failing.add(rule["name"])
        self.up: Dict[str, bool] = {}       # instance -> whether it answers
        self.all_up = True                  # of those that every loadout needs
        for target in targets["activeTargets"]:
            labels, up = target["labels"], target["health"] == "up"
            instance = labels["instance"]
            self.up[instance] = up and self.up.get(instance, True)
            if labels.get("profile_gated") != "true":   # as in the rule ServiceDown
                self.all_up = self.all_up and up

    def lacks(self, rec: Dict) -> bool:
        """Whether the recorded alert is certainly not on."""
        if rec["name"] not in self.alerts or rec["name"] in self.failing:
            return False
        mine = _labels(rec)
        # An alert without an instance can come from any of the targets.
        seen = self.up.get(mine["instance"], False) if mine.get("instance") else self.all_up
        if mine is not rec.get("labels"):
            # A record of an older version has only some of its labels (in doubt, it is
            # shown), and the severity not as the rule spells it ("crit" is "critical").
            mine.pop("severity", None)
        return seen and not any(all(mine.get(k, v) == v for k, v in shown.items())
                                for shown in self.alerts[rec["name"]])


async def _prometheus() -> Optional[_Prometheus]:
    """None when it does not say, or not in the shape that is expected."""
    try:
        async with httpx.AsyncClient(timeout=PROMETHEUS_SECONDS) as client:
            return _Prometheus(await _ask(client, "rules?type=alert"),
                               await _ask(client, "targets?state=active"))
    except Exception as e:
        warn_occasionally(logger, "Prometheus could not say which alerts are on (%s); none is "
                          "taken as ended", type(e).__name__)
        return None


def _labels(rec: Dict) -> Dict[str, str]:
    labels = rec.get("labels")
    if isinstance(labels, dict) and labels.get("alertname") == rec["name"]:
        return labels
    some = {"alertname": rec["name"], "severity": rec["severity"],
            "component": rec.get("component"), "instance": rec["instance"]}
    return {k: v for k, v in some.items() if v}


def _firing() -> List[Dict]:
    return [r for r in alerts.history() if r["status"] == "firing"]


async def check_once() -> None:
    alerts.history()            # reads the file, if that is still to be done
    if alerts.close_replaced():
        alerts._save()
    if not _firing():
        _missing.clear()
        return
    held = await alerts._active_fingerprints("none is taken as ended")
    prometheus = await _prometheus() if held is not None else None
    if held is None or prometheus is None:
        _missing.clear()
        return
    now = datetime.now(timezone.utc)
    before = dict(_missing)
    _missing.clear()
    ended = []
    for rec in _firing():       # again: a notification can have come in meanwhile
        if alerts.fingerprint_of(rec) in held or not prometheus.lacks(rec):
            continue
        count, last_seen, since = before.get(rec["id"], (0, rec["last_seen"], now))
        if last_seen != rec["last_seen"]:       # reported again since
            count, since = 0, now
        if count + 1 < CHECKS_MISSING:
            _missing[rec["id"]] = (count + 1, rec["last_seen"], since)
        else:
            ended.append((rec, since))
    if ended:
        _end(ended)


def _end(ended: List[Tuple[Dict, datetime]]) -> None:
    messages: Dict[str, List[Dict]] = {}
    for rec, since in ended:
        messages.setdefault(rec.get("receiver") or "", []).append(_alert(rec, since))
        alerts.end_unreported(rec, since)
        # Name only: the feed needs no credentials (#409)
        log_event("alert", f"{rec['name']} is no longer active (its end was not reported)")
    alerts._save()
    for receiver, group in messages.items():
        notify.schedule({
            "version": "4", "groupKey": "end-not-reported", "truncatedAlerts": 0,
            "status": "resolved", "receiver": receiver, "groupLabels": {}, "commonLabels": {},
            "commonAnnotations": {}, "externalURL": "", "alerts": group})


def _alert(rec: Dict, since: datetime) -> Dict:
    """The end, as Alertmanager would have reported it, from what the record has."""
    text = (f"Prometheus no longer has this alert. Its end was not reported: it was found "
            f"missing at {since:%Y-%m-%d %H:%M} UTC. It was: {rec['description'] or rec['name']}")
    return {"status": "resolved", "labels": _labels(rec),
            "annotations": {"summary": rec["summary"], "description": text},
            "startsAt": rec["fired_at"], "endsAt": alerts._iso(since), "generatorURL": "",
            "fingerprint": alerts.fingerprint_of(rec)}


async def _run() -> None:
    while True:
        await _sleep(CHECK_SECONDS)
        try:
            await check_once()
        except Exception:       # one bad pass must not end the watch
            _missing.clear()
            logger.exception("The check for alerts that have ended failed")


_task: Optional[asyncio.Task] = None


def start() -> None:
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
