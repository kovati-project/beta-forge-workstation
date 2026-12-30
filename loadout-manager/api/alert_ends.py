"""Ends of alerts that nobody reported.

Alertmanager reports the end of an alert once, and only if it knew the alert. After a
restart of the whole server it does not: it keeps no alerts over a restart, and Prometheus
does not report the end of one it no longer knows. The history (api/alerts.py) would then
show the alert as firing for days, and a phone that got "FIRING" would never hear more.

So while the history has a firing alert, this asks every CHECK_SECONDS whether it is still
on. It has ended when neither Alertmanager holds it nor Prometheus shows it, as firing or
as pending, in CHECKS_MISSING checks in a row. Pending counts because after its restart
Prometheus has to see a problem for the rule's whole "for" time (up to 20 minutes) again
before it reports it.

No answer, or an odd one, is never taken for "not there": the count starts again.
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


async def _prometheus_alerts() -> Optional[List[Dict[str, str]]]:
    """The labels of each alert that is firing or pending in Prometheus. None when it
    does not say."""
    try:
        async with httpx.AsyncClient(timeout=PROMETHEUS_SECONDS) as client:
            # httpx's timeout is per read; this one is for the whole request
            r = await asyncio.wait_for(client.get(f"{PROMETHEUS_URL}/api/v1/alerts"),
                                       PROMETHEUS_SECONDS)
        if r.status_code == 200:
            body = r.json()
            if body["status"] != "success":
                raise ValueError("not a success")
            found = [a["labels"] for a in body["data"]["alerts"]]
            if not all(isinstance(labels, dict) for labels in found):
                raise ValueError("labels")
            return found
        reason = f"HTTP {r.status_code}"
    except Exception as e:
        reason = type(e).__name__
    warn_occasionally(logger, "Prometheus could not say which alerts are on (%s); none is taken "
                      "as ended", reason)
    return None


def _shown(rec: Dict, labels: Dict[str, str]) -> bool:
    """Whether these labels can be those of the recorded alert. The record has only some
    of its labels: when in doubt, yes."""
    return (labels.get("alertname") == rec["name"]
            and labels.get("instance", "") == rec["instance"]
            and ("gpu" not in rec or labels.get("gpu", "") == rec["gpu"]))


def _firing() -> List[Dict]:
    return [r for r in alerts.history() if r["status"] == "firing"]


async def check_once() -> None:
    alerts.history()            # reads the file, if that is still to be done
    alerts.close_replaced()
    if not _firing():
        _missing.clear()
        return
    held = await alerts._active_fingerprints("none is taken as ended")
    shown = await _prometheus_alerts() if held is not None else None
    if held is None or shown is None:
        _missing.clear()
        return
    now = datetime.now(timezone.utc)
    before = dict(_missing)
    _missing.clear()
    ended = []
    for rec in _firing():       # again: a notification can have come in meanwhile
        if alerts.fingerprint_of(rec) in held or any(_shown(rec, labels) for labels in shown):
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
    labels = {"alertname": rec["name"], "severity": rec["severity"]}
    labels.update({k: rec[k] for k in ("component", "instance", "gpu") if rec.get(k)})
    text = (f"No longer active. Its end was not reported: it was found missing at "
            f"{since:%Y-%m-%d %H:%M} UTC. It was: {rec['description'] or rec['name']}")
    return {"status": "resolved", "labels": labels,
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
