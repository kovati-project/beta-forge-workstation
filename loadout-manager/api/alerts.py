"""Alerts API — active alerts from Alertmanager plus an in-app alert history.

Two directions:

* Pull — ``GET /api/alerts`` asks Alertmanager for the currently firing alerts
  (the Monitor page banner and the nav badge poll this).
* Push — ``POST /api/alerts/webhook`` is the Alertmanager ``webhook_configs``
  target (configs/alertmanager/alertmanager.yml). Every notification, firing or
  resolved, is recorded in the alert-history store behind
  ``GET /api/alerts/history``, and state changes go to the activity feed.

The history store is a small JSON file (ALERT_HISTORY_PATH, on the
/data/loadout-manager bind mount) so it survives a container restart. It keeps
the last HISTORY_DAYS days, capped at HISTORY_MAX entries.

The file is never written before it has been read. While it cannot be, alerts
are kept in memory and every use tries again; one with damaged content is kept
as <name>.damaged (api/state_files.py) and a new one started.

When the file is read but a notification cannot be written to it (a full disk),
the webhook answers 503 so that Alertmanager sends it again (it retries a 5xx,
never a 4xx). What was received stays in memory: a record is keyed by the
alert's fingerprint and start, so the retry updates the same record, and the
next write that succeeds saves it. A retried firing notification can so arrive
after the alert's resolve; it does not reopen the ended alert unless Alertmanager
holds it active (_fires_again).

A resolved record without a duration is one whose end was not reported: the alert
fired again since (close_replaced; resolved_at is the later start), or was no
longer there (api/alert_ends.py; resolved_at is when that was noticed).
"""

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, model_validator

from . import access
from . import notify
from . import state_files
from .activity import log_event
from .env_number import env_number
from .errors import DISK_FULL_ADVICE, disk_full, unavailable
from .json_depth import too_deep, well_formed
from .limits import MAX_ALERT_LABELS, MAX_ALERTS, AlertText
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

router = APIRouter()

# loadout-manager reaches Alertmanager by container name on the shared
# ai-workstation network (docker/compose.loadout.yml).
ALERTMANAGER_URL = os.getenv("ALERTMANAGER_URL", "http://alertmanager:9093")

ALERT_HISTORY_PATH = Path(os.getenv(
    "ALERT_HISTORY_PATH", "/data/loadout-manager/alert-history.json"))
HISTORY_DAYS = 7
HISTORY_MAX = 500
# Alertmanager re-sends a firing alert every repeat_interval (4h at most in
# configs/alertmanager/alertmanager.yml) and sends "resolved" once. A firing
# record not refreshed for longer than this is presumed over (the resolve was
# missed, e.g. while loadout-manager was down) and is left out of the
# Alertmanager-down fallback of GET /alerts (#289).
FIRING_STALE_AFTER = timedelta(hours=env_number("ALERT_FIRING_STALE_HOURS", 8,
                                                minimum=0.001, maximum=1_000_000))

# key ("<fingerprint>:<startsAt>") -> record. One record per alert occurrence:
# Alertmanager re-sends a firing alert every repeat_interval, which updates the
# same record instead of adding a new one.
_history: Dict[str, Dict] = {}
_loaded = False     # the file has been read, or there is none: only then is it written
# Keys (_repeat_key) of notifications passed on to the off-box channels
# (api/notify.py) whose write to the file failed, with when (time.monotonic())
# each was last passed on.
_notified_unsaved: "OrderedDict[str, float]" = OrderedDict()
_NOTIFIED_UNSAVED_MAX = 1000
# A rate limit for repeats while saving fails: the same notification (the same
# alerts in the same state, whatever values their descriptions carry) is passed
# on at most once in this time while it cannot be saved. Time cannot tell a retry
# from a reminder. Alertmanager logs no failed send, so every group_interval (5m
# in configs/alertmanager/alertmanager.yml) it sends the same payload again for
# as long as we answer 503, and a reminder (repeat_interval) carries the same
# payload too. With an hour, the 30-minute training route gets half its
# reminders through during such an outage, the others all of theirs.
_UNSAVED_REPEAT_SECONDS = 60 * 60
_clock = time.monotonic     # the tests set the time
# How long the webhook waits for Alertmanager to say whether an alert recorded as
# resolved fires again (_fires_again). Short: the webhook answers Alertmanager,
# which waits for it; without an answer the alert is taken as firing.
ACTIVE_CHECK_SECONDS = 2.0


# ── Alertmanager webhook payload (version 4) ─────────────────────────────────

# What is too long or too many is cut (api/limits.py), never refused: it goes into
# the history file, the activity feed and the notifications.

# The labels and annotations read here and in api/notify.py. Alertmanager sends a
# map sorted by key, so these are kept wherever they stand in it.
_READ_KEYS = frozenset(("alertname", "severity", "component", "instance", "gpu",
                        "summary", "description", "runbook_url"))


def _clip_map(values: Dict[str, str]) -> Dict[str, str]:
    if len(values) <= MAX_ALERT_LABELS:
        return values
    kept = sorted(values, key=lambda k: k not in _READ_KEYS)[:MAX_ALERT_LABELS]
    return {k: values[k] for k in kept}


AlertMap = Annotated[Dict[AlertText, AlertText], AfterValidator(_clip_map)]


class WebhookAlert(BaseModel):
    status: AlertText
    labels: AlertMap = {}
    annotations: AlertMap = {}
    startsAt: AlertText = ""
    endsAt: AlertText = ""
    generatorURL: AlertText = ""
    fingerprint: AlertText = ""


class WebhookPayload(BaseModel):
    version: AlertText = "4"
    groupKey: AlertText = ""
    truncatedAlerts: int = 0
    status: AlertText = ""
    receiver: AlertText = ""
    groupLabels: AlertMap = {}
    commonLabels: AlertMap = {}
    commonAnnotations: AlertMap = {}
    externalURL: AlertText = ""
    alerts: List[WebhookAlert] = []

    @model_validator(mode="after")
    def _clip_alerts(self):
        dropped = len(self.alerts) - MAX_ALERTS
        if dropped > 0:
            logger.warning("Alertmanager notification with %d alerts: the last %d are dropped",
                           len(self.alerts), dropped)
            del self.alerts[MAX_ALERTS:]
            self.truncatedAlerts += dropped     # as Alertmanager counts what it leaves out
        return self


# ── helpers ──────────────────────────────────────────────────────────────────

_FRACTION = re.compile(r"(\.\d{6})\d+")


def _parse_ts(value: Optional[str]) -> Optional[datetime]:
    """Parse an Alertmanager RFC 3339 timestamp (may carry nanoseconds)."""
    if not value:
        return None
    try:
        v = _FRACTION.sub(r"\1", value.strip()).replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        # Alertmanager uses the zero time for "not ended yet".
        return None if dt.year <= 1 else dt
    except ValueError:
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _fingerprint(alert: WebhookAlert) -> str:
    if alert.fingerprint:
        return alert.fingerprint
    blob = json.dumps(alert.labels, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def _describe(labels: Dict[str, str], annotations: Dict[str, str]) -> str:
    return (annotations.get("summary") or annotations.get("description")
            or labels.get("alertname", ""))


# What the rest of this module takes from a record without checking.
_RECORD_TEXT = ("id", "name", "status", "severity", "summary", "description", "instance",
                "fired_at", "last_seen")


def _is_record(rec) -> bool:
    return (isinstance(rec, dict)
            and all(isinstance(rec.get(field), str) for field in _RECORD_TEXT)
            and isinstance(rec.get("resolved_at"), (str, type(None))))


def _read_file() -> Tuple[List[Dict], bool]:
    """(the records in the file, whether it also holds something that is none).
    A missing or empty file holds nothing. OSError when it cannot be read."""
    try:
        raw = ALERT_HISTORY_PATH.read_bytes()
    except FileNotFoundError:
        return [], False
    if not raw.strip():
        warn_occasionally(logger, "The alert history %s is empty: no earlier alerts are read "
                          "from it", ALERT_HISTORY_PATH)
        return [], False
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return [], True
    # {} holds nothing; another object without "alerts" is not this file's shape
    entries = data.get("alerts", None if data else []) if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return [], True
    # A lone surrogate written before intake replaced them would fail every answer.
    # well_formed() recurses: a record nested too deep for it (the app writes
    # none) is damaged, like one that lacks a field.
    records = [well_formed(r) for r in entries if _is_record(r) and not too_deep(r)]
    return records, len(records) < len(entries)


def _os_error(e: Exception) -> str:
    """What a log line says about a failed read or write: the error's type and,
    for an OSError, its errno name (ENOSPC, EACCES...). Never the path."""
    code = getattr(e, "errno", None)
    if isinstance(code, int):
        return f"{type(e).__name__} {errno.errorcode.get(code, code)}"
    return type(e).__name__


def _warn_unused(why: str) -> None:
    warn_occasionally(logger, "The alert history %s is not used (%s): it is not changed, and "
                      "new alerts are kept in memory until it can be", ALERT_HISTORY_PATH, why)


def _load() -> None:
    """Read the file into the history, once. A damaged one is kept under another
    name, with what can be used of it carried over."""
    global _loaded
    if _loaded:
        return
    try:
        records, damaged = _read_file()
        kept = state_files.set_aside(ALERT_HISTORY_PATH) if damaged else None
    except OSError as e:
        _warn_unused(_os_error(e))
        return
    if damaged and kept is None:
        _warn_unused("damaged, and every name for a copy of it is taken")
        return
    recorded = dict(_history)       # while the file could not be read, so newer
    _history.clear()
    _history.update({r["id"]: r for r in records})
    _history.update(recorded)
    _loaded = True
    if kept:
        logger.warning("The alert history %s was damaged; it is kept as %s",
                       ALERT_HISTORY_PATH, kept.name)
        log_event("alert", f"Alert history was damaged; the old file is kept as {kept.name}")
    if kept or recorded:
        _save()


def _write() -> None:
    """Write the history to the file, once it has been read. OSError when it
    cannot be; the file is then as it was."""
    if not _loaded:
        return
    ALERT_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    state_files.replace_durably(ALERT_HISTORY_PATH,
                                json.dumps({"alerts": list(_history.values())}),
                                ALERT_HISTORY_PATH.with_suffix(".tmp"))


def _save() -> None:
    """_write(), for a caller that has nothing to answer about it: a failure is
    logged, and the next write tries again."""
    try:
        _write()
    except Exception as e:
        logger.warning("Could not write alert history %s: %s", ALERT_HISTORY_PATH,
                       _os_error(e))


def _prune(now: datetime) -> None:
    cutoff = now - timedelta(days=HISTORY_DAYS)
    for key, rec in list(_history.items()):
        if rec["status"] == "resolved":
            last = _parse_ts(rec.get("resolved_at")) or _parse_ts(rec.get("last_seen"))
        else:
            # A firing record whose resolve never arrived ages out too (#289).
            last = _parse_ts(rec.get("last_seen"))
        if last and last < cutoff:
            del _history[key]
    if len(_history) > HISTORY_MAX:
        oldest = sorted(_history, key=lambda k: _history[k]["last_seen"])
        for key in oldest[: len(_history) - HISTORY_MAX]:
            del _history[key]


def _key(alert: WebhookAlert) -> str:
    """The history key of an alert occurrence: its fingerprint and start. Not the
    time of receipt when the start cannot be read, or every delivery of the alert
    (a retry, a repeat) would be another record."""
    parsed = _parse_ts(alert.startsAt)
    fp = _fingerprint(alert)
    return f"{fp}:{_iso(parsed)}" if parsed else f"{fp}:{alert.startsAt}"


def _fires_again(alert: WebhookAlert) -> bool:
    """A firing delivery of an occurrence already recorded as resolved: the same
    fingerprint and the same readable start. Either of two things:

    * a late delivery: an older firing notification that arrived after the
      resolve (Alertmanager's retry after a 503, or one that came late). The
      alert has ended.
    * the same alert firing again: Alertmanager also resolves an alert when
      Prometheus stops sending it for a while (its endsAt runs out), and when
      Prometheus sends it again it is the same alert, with the same start.

    The webhook tells them apart by asking Alertmanager (_active_fingerprints).
    Without a readable start, _record takes every such delivery as another
    occurrence."""
    if alert.status == "resolved" or _parse_ts(alert.startsAt) is None:
        return False
    rec = _history.get(_key(alert))
    return rec is not None and rec["status"] == "resolved"


def fingerprint_of(rec: Dict) -> str:
    fp = rec.get("fingerprint")
    return fp if isinstance(fp, str) else rec["id"].split(":", 1)[0]


def end_unreported(rec: Dict, when: datetime) -> None:
    """The alert is over, by ``when`` at the latest."""
    rec.update(status="resolved", resolved_at=_iso(when), duration=None)


def _replaced() -> Dict[str, datetime]:
    """The records whose alert has a later occurrence, and when that started. Later is
    one with a later start that was also recorded later: while the clock was ahead, a
    record can have got a start that is still to come."""
    later: Dict[str, datetime] = {}
    replaced = {}
    for key, rec in reversed(list(_history.items())):
        started = _parse_ts(rec["fired_at"])
        if started is None:
            continue
        fp = fingerprint_of(rec)
        if fp in later and started < later[fp]:
            replaced[key] = later[fp]
        else:
            later[fp] = started
    return replaced


def close_replaced() -> bool:
    """End each firing record whose alert has a later occurrence; whether there was one.
    When an alert ends and comes back between two messages, Alertmanager reports only
    the new start."""
    ended = [(key, when) for key, when in _replaced().items()
             if _history[key]["status"] == "firing"]
    for key, when in ended:
        end_unreported(_history[key], when)
    return bool(ended)


def _record(alert: WebhookAlert, receiver: str, now: datetime, late: bool = False) -> None:
    """Record one alert. ``late``: a _fires_again delivery that Alertmanager does
    not hold active, which leaves the resolved record as it is (its end,
    duration and last_seen); any other _fires_again delivery reopens it."""
    if _fires_again(alert):
        if late:
            return
        rec = _history[_key(alert)]
        rec["resolved_at"] = rec["duration"] = None     # it has not ended after all
    name = alert.labels.get("alertname", "unknown")
    parsed = _parse_ts(alert.startsAt)
    fp = _fingerprint(alert)
    key = _key(alert)
    rec = _history.get(key)
    if parsed is None and rec is not None and rec["status"] == "resolved" \
            and alert.status != "resolved":
        # It fires again after it was resolved: with no start to tell a late
        # delivery from another occurrence, taken as another occurrence (a lost
        # firing is worse than a spare record). The old record keeps its end,
        # under its own id.
        old = f"{key}@{rec.get('resolved_at')}"
        _history[old] = {**_history.pop(key), "id": old}
        rec = None
    started = parsed or (_parse_ts(rec["fired_at"]) if rec else None) or now
    previous = rec["status"] if rec else None
    if rec is None:
        rec = _history[key] = {
            "id": key,
            "fingerprint": fp,
            "name": name,
            "fired_at": _iso(started),
            "resolved_at": None,
            "duration": None,
        }
    rec.update(
        status="resolved" if alert.status == "resolved" else "firing",
        severity=notify.severity_of(alert.labels),
        component=alert.labels.get("component", ""),
        instance=alert.labels.get("instance", ""),
        labels=dict(alert.labels),      # all of them: which alert it is (api/alert_ends.py)
        summary=alert.annotations.get("summary", ""),
        description=_describe(alert.labels, alert.annotations),
        receiver=receiver,
        generator_url=alert.generatorURL,
        last_seen=_iso(now),
    )
    if rec["status"] == "resolved":
        ended = _parse_ts(alert.endsAt) or now
        rec["resolved_at"] = _iso(ended)
        rec["duration"] = max(0, int((ended - started).total_seconds()))

    # Activity feed: state changes only, not Alertmanager's periodic repeats.
    if rec["status"] != previous:
        if rec["status"] == "firing":
            # Name and severity only: /api/activity needs no credentials (the
            # dashboard polls it) and alert text can name hosts and addresses.
            # The text is in /api/alerts/history (#409).
            log_event("alert", f"{name} firing ({rec['severity']})")
        else:
            log_event("alert", f"{name} resolved after {rec['duration']}s")


def record_webhook(payload: WebhookPayload, late: frozenset = frozenset()) -> int:
    """Record every alert in an Alertmanager notification, after _load(). Returns
    the count. ``late``: the _key of each alert that is a late delivery (_record).

    OSError when the file cannot be written; the alerts are then in memory only
    (see the module docstring)."""
    now = datetime.now(timezone.utc)
    for alert in payload.alerts:
        _record(alert, payload.receiver, now, late=_key(alert) in late)
    close_replaced()
    _prune(now)
    _write()
    return len(payload.alerts)


def history() -> List[Dict]:
    """Recorded alerts, newest first. While the file cannot be read (``_loaded``
    is False), only those recorded since start-up."""
    _load()
    _prune(datetime.now(timezone.utc))
    return sorted(_history.values(), key=lambda r: r["fired_at"], reverse=True)


async def _fetch_alertmanager() -> Optional[List[Dict]]:
    """Pull active alerts from Alertmanager. Returns None if it is unreachable."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{ALERTMANAGER_URL}/api/v2/alerts?active=true&silenced=false&inhibited=false")
            if r.status_code == 200:
                return [
                    {
                        "name": a.get("labels", {}).get("alertname", "unknown"),
                        "severity": notify.severity_of(a.get("labels", {})),
                        "summary": a.get("annotations", {}).get("summary", ""),
                        "description": _describe(a.get("labels", {}), a.get("annotations", {})),
                        "instance": a.get("labels", {}).get("instance", ""),
                        "starts_at": a.get("startsAt", ""),
                        "source": "alertmanager",
                    }
                    for a in r.json()
                ]
            reason = f"HTTP {r.status_code}"
    except Exception as e:
        reason = type(e).__name__
    # The history answered instead may be empty, which looks like "all clear".
    warn_occasionally(logger, "Alertmanager gave no alerts (%s); showing those the webhook "
                      "recorded", reason)
    return None


async def _active_fingerprints(
        otherwise: str = "an alert recorded as resolved is taken as firing again",
) -> Optional[frozenset]:
    """The fingerprints of the alerts Alertmanager holds active (silenced and
    inhibited ones included: they still fire). None when it does not answer in
    ACTIVE_CHECK_SECONDS in all, or answers with something other than a list (an
    empty object is no "none active"). Each alert is also known by the label hash
    that _fingerprint uses for a notification without a fingerprint. ``otherwise``:
    what the caller does without an answer, for the log."""
    try:
        async with httpx.AsyncClient(timeout=ACTIVE_CHECK_SECONDS) as client:
            # httpx's timeout is per read: an answer that trickles in would
            # outlast it. This one is for the whole request.
            r = await asyncio.wait_for(
                client.get(f"{ALERTMANAGER_URL}/api/v2/alerts?active=true"),
                ACTIVE_CHECK_SECONDS)
            if r.status_code == 200:
                body = r.json()
                if not isinstance(body, list):
                    raise ValueError("not a list")
                now = datetime.now(timezone.utc)
                found = set()
                for a in body:
                    ends = _parse_ts(a.get("endsAt"))
                    if ends is not None and ends <= now:
                        continue        # resolved, not yet forgotten by Alertmanager
                    labels = a.get("labels") or {}
                    found.add(_fingerprint(WebhookAlert(status="firing", labels=labels,
                                                        fingerprint=a.get("fingerprint") or "")))
                    found.add(_fingerprint(WebhookAlert(status="firing", labels=labels)))
                return frozenset(found)
            reason = f"HTTP {r.status_code}"
    except Exception as e:
        reason = type(e).__name__
    warn_occasionally(logger, "Alertmanager could not say which alerts are active (%s); %s",
                      reason, otherwise)
    return None


# ── routes ───────────────────────────────────────────────────────────────────

@router.get("/alerts")
async def get_alerts() -> List[Dict]:
    """Return currently firing alerts.

    Asks Alertmanager first; if it is unreachable, falls back to the alerts the
    webhook last recorded as firing and has seen within FIRING_STALE_AFTER.
    Each alert says where it came from: "source" is "alertmanager" (live) or
    "history" (the fallback, which may be out of date). 503 when the fallback
    has nothing to show because the history file cannot be read.
    """
    live = await _fetch_alertmanager()
    if live is not None:
        return live
    fresh_since = datetime.now(timezone.utc) - FIRING_STALE_AFTER
    firing = [
        {
            "name": r["name"],
            "severity": r["severity"],
            "summary": r["summary"],
            "description": r["description"],
            "instance": r["instance"],
            "starts_at": r["fired_at"],
            "source": "history",
            "last_seen": r.get("last_seen"),
        }
        for r in history()
        if r["status"] == "firing"
        and (_parse_ts(r.get("last_seen")) or fresh_since) >= fresh_since
    ]
    if not _loaded:
        if not firing:      # an empty list would read as "all clear"
            raise unavailable("Alertmanager cannot be reached and the alert history file cannot "
                              "be read; see the loadout-manager log")
        # The answer is a plain list, with no place to say that it is partial.
        warn_occasionally(logger, "The alerts shown are only those recorded since start-up: the "
                          "alert history file cannot be read, so older ones may be missing")
    return firing


@router.get("/alerts/history")
async def get_alert_history() -> Dict:
    """Return alerts recorded by the webhook over the last HISTORY_DAYS days.

    503 while the history file cannot be read."""
    records = history()
    if not _loaded:
        raise unavailable("The alert history file cannot be read; see the loadout-manager log. "
                          "New alerts are kept and saved once it can be")
    return {"alerts": records}


def require_webhook_token(request: Request) -> None:
    """Dependency: 401 unless the bearer secret matches (once one is configured).

    A dependency, so it runs before the body is parsed: an unauthenticated
    caller learns nothing from payload validation errors."""
    if not access.webhook_authorized(request):
        logger.warning("401 alerts webhook from %s: missing or wrong bearer token",
                       request.client.host if request.client else "?")
        raise HTTPException(status_code=401, detail="Invalid or missing webhook token",
                            headers={"WWW-Authenticate": "Bearer"})


@router.post("/alerts/webhook", dependencies=[Depends(require_webhook_token)])
async def alertmanager_webhook(payload: WebhookPayload) -> Dict:
    """Alertmanager webhook receiver (payload version 4).

    Needs ``Authorization: Bearer $ALERTMANAGER_WEBHOOK_TOKEN`` once that is set
    (api/access.py webhook_authorized); open until then. 503 when the alert
    history cannot be written, so that Alertmanager sends the notification again."""
    if payload.version != "4":
        logger.warning("Alertmanager webhook payload version %s (expected 4)", payload.version)
    _load()
    # A firing delivery for an occurrence recorded as resolved (_fires_again): a
    # late one if Alertmanager does not hold the alert active; firing again if it
    # does, or if it cannot say (a spare "firing" is better than a lost one).
    again = [a for a in payload.alerts if _fires_again(a)]
    active = await _active_fingerprints() if again else None
    # One whose alert has a later occurrence is late too: that one is what is active.
    replaced = _replaced() if again else {}
    late = [a for a in again if _key(a) in replaced
            or (active is not None and _fingerprint(a) not in active)]
    recorded = 0
    try:
        recorded = record_webhook(payload, frozenset(_key(a) for a in late))
        failure = None
    except OSError as e:
        logger.error("Could not save an Alertmanager notification to the alert history %s (%s); "
                     "answering 503 so that Alertmanager sends it again",
                     ALERT_HISTORY_PATH, _os_error(e))
        failure = e
    # Off-box channels (email / webhook, api/notify.py): off unless configured,
    # and never able to fail this call. Passed on even when the save failed (a
    # full disk is when an alert matters), and then not again for the retry.
    # A late delivery is not passed on: its resolve has been already, and "FIRING"
    # after it would say it fired again. Nor would the queue keep a "resolved"
    # that still waits to be sent: a newer message about an alert replaces the
    # older (api/alert_queue.py supersede). So the late alerts are taken out of
    # the notification, and one with nothing else in it is not passed on. One
    # that reopens a resolved alert is news, not a retry of the firing passed on
    # before the resolve, even though its _repeat_key is the same.
    if late:
        rest = [a for a in payload.alerts if not any(a is b for b in late)]
        if not rest:
            return _answer(recorded, failure)
        payload = payload.model_copy(update={
            "alerts": rest,
            "status": "firing" if any(a.status != "resolved" for a in rest) else "resolved"})
    if len(late) < len(again):
        _notified_unsaved.pop(_repeat_key(payload), None)
    _notify_once(payload, saved=failure is None)
    return _answer(recorded, failure)


def _answer(recorded: int, failure: Optional[OSError]) -> Dict:
    """The webhook's answer: 503 when the notification could not be saved."""
    if failure is not None:
        why = DISK_FULL_ADVICE if disk_full(failure) else "See the loadout-manager log"
        raise unavailable("The alert could not be saved to the alert history; Alertmanager "
                          f"will send it again. {why}")
    return {"status": "ok", "recorded": recorded}


def _repeat_key(payload: WebhookPayload) -> str:
    """What tells one notification from another for _notify_once: the receiver
    and group, and per alert its fingerprint (its labels), status and start.

    Left out is what can change between two sends of the same alerts: the
    annotations (many rules in configs/prometheus/alerts.yml put {{ $value }} in
    the description, a temperature or a percentage that differs at every
    evaluation), commonAnnotations with them, and endsAt (a firing alert's end can
    move forward between sends; "resolved" is told apart by its status)."""
    key = {
        "receiver": payload.receiver,
        "groupKey": payload.groupKey,
        "status": payload.status,
        "truncatedAlerts": payload.truncatedAlerts,
        "alerts": sorted([_fingerprint(a), a.status, a.startsAt] for a in payload.alerts),
    }
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def _notify_once(payload: WebhookPayload, saved: bool) -> None:
    """notify.schedule(), unless this notification was passed on less than
    _UNSAVED_REPEAT_SECONDS ago and could not be saved then (Alertmanager's retry
    of it, or a reminder while saving still fails). The same notification is the
    same alerts in the same state (_repeat_key), even when a value in their
    description has changed; what is passed on is the payload as it came."""
    body = payload.model_dump()
    digest = _repeat_key(payload)
    now = _clock()
    last = _notified_unsaved.get(digest)
    repeat = last is not None and now - last < _UNSAVED_REPEAT_SECONDS
    if saved:
        _notified_unsaved.pop(digest, None)
    else:
        # From when it was passed on, not moved by each repeat: while the disk
        # stays full, one goes out every _UNSAVED_REPEAT_SECONDS.
        _notified_unsaved[digest] = last if repeat else now
        _notified_unsaved.move_to_end(digest)
        while len(_notified_unsaved) > _NOTIFIED_UNSAVED_MAX:
            _notified_unsaved.popitem(last=False)
    if not repeat:
        notify.schedule(body)
