"""The alert messages that a channel (api/notify.py) has not taken yet.

Each channel has its own list, oldest first. It is also in a small JSON file, so that
a restart does not lose a message. Alertmanager has had its "ok" for these messages and
does not send them again before its next reminder; the end of an alert it never repeats.

Only the newest news of an alert is kept: supersede() takes an alert out of every older
message. A message is never sent for an alert that has ended since.

The file is not written before it has been read. While it cannot be, or while the disk is
full, the messages are kept in memory only. After a restart on a full disk a message can
then be sent that was sent before, or that is no longer the newest.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import state_files
from .json_depth import too_deep, well_formed
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

ALERT_QUEUE_PATH = Path(os.getenv(
    "ALERT_QUEUE_PATH", "/data/loadout-manager/alert-queue.json"))
CHANNELS = ("webhook", "email")
# Messages per channel. Over it the oldest goes, one with no firing alert before one that
# has any. A message holds one group of alerts, and a
# reminder replaces the one before it, so this many are never waiting in normal use.
MAX_WAITING = 100
_clock = time.monotonic     # the tests set the time


class Message:
    """One notification for one channel. ``payload`` is Alertmanager's, with only the
    alerts that are still to be sent. The rest below is not in the file."""

    def __init__(self, channel: str, payload: Dict[str, Any], at: float, age: float = 0.0):
        self.channel = channel
        self.payload = payload
        self.at = at                # time.time() when it came in
        self._born = _clock() - age     # so that setting the clock does not make it old
        self.failures = 0           # rounds of attempts that failed
        self.due = 0.0              # when to try (api/notify.py _clock)
        self.recipients: Any = None     # email: who still has to get it

    @property
    def alerts(self) -> List[Dict[str, Any]]:
        return self.payload["alerts"]

    @property
    def age(self) -> float:
        """Seconds since it came in."""
        return _clock() - self._born


_waiting: List[Message] = []
_loaded = False                     # the file has been read, or there is none
_superseded: Set[str] = set()       # alerts with newer news, while it could not be read


def _alert_id(alert: Dict[str, Any]) -> str:
    return alert.get("fingerprint") or json.dumps(alert.get("labels") or {}, sort_keys=True)


def _drop_alerts(ids: Set[str]) -> None:
    for message in _waiting:
        message.payload = {**message.payload,
                           "alerts": [a for a in message.alerts if _alert_id(a) not in ids]}
    _waiting[:] = [m for m in _waiting if m.alerts]


def _message(entry: Any) -> Optional[Message]:
    """The message in one entry of the file; None when it is not one."""
    if not isinstance(entry, dict) or too_deep(entry):
        return None
    entry = well_formed(entry)
    channel, at, payload = entry.get("channel"), entry.get("at"), entry.get("payload")
    alerts = payload.get("alerts") if isinstance(payload, dict) else None
    if (channel not in CHANNELS or isinstance(at, bool) or not isinstance(at, (int, float))
            or not 0 <= at < 1e11 or not isinstance(alerts, list) or not alerts):
        return None
    for alert in alerts:
        if not (isinstance(alert, dict) and isinstance(alert.get("fingerprint", ""), str)
                and all(isinstance(alert.get(part) or {}, dict)
                        and all(isinstance(v, str) for v in (alert.get(part) or {}).values())
                        for part in ("labels", "annotations"))):
            return None
    now = time.time()
    at = min(at, now)       # the clock was ahead when it was written
    return Message(channel, payload, at, now - at)


def load() -> bool:
    """Read the file, once. False while that cannot be done. A damaged one is kept under
    another name, and what can be used of it is carried over."""
    global _loaded
    if _loaded:
        return True
    entries: Any = []
    try:
        try:
            raw = ALERT_QUEUE_PATH.read_bytes()
        except FileNotFoundError:
            raw = b""
        if raw.strip():
            try:
                data = json.loads(raw)
                entries = data.get("waiting") if isinstance(data, dict) else None
            except (ValueError, RecursionError):
                entries = None
        read = [_message(e) for e in entries] if isinstance(entries, list) else [None]
        if None in read:
            kept = state_files.set_aside(ALERT_QUEUE_PATH)
            if kept is None:
                raise OSError("every name for a copy is taken")
            logger.warning("The waiting alert messages %s were damaged; the file is kept as %s",
                           ALERT_QUEUE_PATH, kept.name)
    except OSError as e:
        warn_occasionally(logger, "The waiting alert messages %s cannot be read (%s): the file is "
                          "not changed, and new messages are kept in memory until it can be",
                          ALERT_QUEUE_PATH, type(e).__name__)
        return False
    _loaded = True
    newer = list(_waiting)
    _waiting[:] = [m for m in read if m]
    outdated = bool(_superseded)
    _drop_alerts(_superseded)
    _superseded.clear()
    _waiting.extend(newer)
    if None in read or newer or outdated:       # else a restart would read the old ones again
        save()
    return True


def save() -> None:
    """Write the file. A failure is logged; the next change tries again."""
    if not _loaded:
        return
    try:
        ALERT_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        entries = [{"channel": m.channel, "at": m.at, "payload": m.payload} for m in _waiting]
        state_files.replace_durably(ALERT_QUEUE_PATH, json.dumps({"waiting": entries}),
                                    ALERT_QUEUE_PATH.with_suffix(".tmp"))
    except Exception as e:
        warn_occasionally(logger, "Could not write the waiting alert messages %s (%s): a restart "
                          "would lose them", ALERT_QUEUE_PATH, type(e).__name__)


def supersede(payload: Dict[str, Any]) -> None:
    """There is newer news of the alerts in ``payload``: drop the older."""
    ids = {_alert_id(a) for a in payload.get("alerts") or []}
    if not _loaded:
        _superseded.update(ids)
    _drop_alerts(ids)


def add(channel: str, payload: Dict[str, Any]) -> None:
    _waiting.append(Message(channel, payload, time.time()))
    mine = waiting(channel)
    if len(mine) > MAX_WAITING:
        warn_occasionally(logger, "More than %d alert messages wait for the %s channel: old "
                          "ones are dropped", MAX_WAITING, channel)
        ended = [m for m in mine if all(a.get("status") == "resolved" for a in m.alerts)]
        _waiting.remove((ended or mine)[0])


def waiting(channel: str) -> List[Message]:
    """What waits for ``channel``, oldest first."""
    return [m for m in _waiting if m.channel == channel]


def holds(message: Message) -> bool:
    """False once everything in it is superseded, or it was dropped."""
    return message in _waiting


def remove(message: Message) -> None:
    _waiting.remove(message)
    save()
