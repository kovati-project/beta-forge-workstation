"""Outbound alert notifications: a webhook (the default receiver) and email.

Alertmanager already posts every notification to ``POST /api/alerts/webhook``
(api/alerts.py), which records it in the in-app history. This module forwards the
same notifications OFF the box. Nothing is enabled by default: each channel is
off until its environment variables are set (see docs/runbooks/alert-notifications.md).

Why here and not as Alertmanager receivers: Alertmanager cannot read environment
variables or include a receiver conditionally, so an env-driven receiver means
rewriting alertmanager.yml at container start. That fights the PATCH
/api/operations/alert-routing endpoint (it rewrites the file without comments and
reloads, but a rendered copy would not change) and needs YAML built in shell from
operator-supplied strings. Forwarding here keeps alertmanager.yml static and the
routing editable, and the whole path is covered by tests with stubbed SMTP/HTTP.
Alertmanager still decides grouping, repeat_interval and send_resolved; this module
sends once per notification Alertmanager delivers.

Channels (all settings are process environment; a secret may instead be given as
``<NAME>_FILE``, the path of a file holding it, which wins over ``<NAME>``):

  webhook   ALERT_WEBHOOK_URL            http(s) endpoint, receives a POST (secret: ntfy topics
                                         and Discord webhook URLs are the only access control).
                                         The default receiver: this one setting is enough
                                         for ntfy or Discord.
            ALERT_WEBHOOK_BEARER_TOKEN   -> ``Authorization: Bearer <token>``
            ALERT_WEBHOOK_BASIC_USER / ALERT_WEBHOOK_BASIC_PASSWORD -> HTTP Basic
            ALERT_WEBHOOK_FORMAT         ``auto`` (default, see webhook_format()), ``json``
                                         (Alertmanager's webhook JSON), ``text`` or ``ntfy``
                                         (plain message plus Title/Priority headers, what
                                         ntfy renders) or ``discord`` (JSON ``content``)
  email     ALERT_EMAIL_TO               comma-separated recipients
            ALERT_SMTP_HOST, ALERT_SMTP_PORT (default 587)
            ALERT_SMTP_SECURITY          ``starttls`` (default), ``ssl`` or ``none``
            ALERT_SMTP_USER / ALERT_SMTP_PASSWORD   optional login (never without TLS)
            ALERT_EMAIL_FROM             default: the SMTP user, else alerts@<this host>
  both      ALERT_NOTIFY_MIN_SEVERITY    info | warning (default) | critical
            ALERT_NOTIFY_RESOLVED        true (default) | false

Secrets are never logged and never returned by the API; failures are reported by
exception class and HTTP status only, because httpx and smtplib messages can
contain the URL or the server banner.
"""

import asyncio
import base64
import logging
import os
import smtplib
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import EmailMessage
from functools import partial
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException

from .activity import log_event
from .errors import unavailable
from .log_limit import warn_occasionally
from .url_mask import request_logged_as, requestable

logger = logging.getLogger(__name__)

router = APIRouter()

SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
_TRUE = {"1", "true", "yes", "on"}

HTTP_TIMEOUT_S = 10.0
SMTP_TIMEOUT_S = 15.0
CONFIG_READ_TIMEOUT_S = HTTP_TIMEOUT_S     # for GET /api/alerts/channels
# A thread stuck on a hanging file system cannot be stopped, so these reads have
# their own two and leave asyncio's pool to everything else.
_config_reads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="alert-channels")
# Delivery attempts per notification and the pause before attempts 2 and 3.
ATTEMPTS = 3
BACKOFF_S = (2.0, 10.0)

# name -> {"ok": bool, "at": iso8601, "error": str | None}; last delivery result
# per channel, for GET /api/alerts/channels. Held in memory only.
_last: Dict[str, Dict[str, Any]] = {}
# Strong references so fire-and-forget delivery tasks are not garbage collected.
_tasks: set = set()
# Replaceable in tests so retries cost nothing.
_sleep = asyncio.sleep


# ── configuration ────────────────────────────────────────────────────────────

class ConfigError(Exception):
    """A channel is configured but unusable; the message never contains a secret."""


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _secret(name: str) -> str:
    """``<name>_FILE`` (a path) wins over ``<name>``. Raises ConfigError if the
    file cannot be read, so a typo disables the channel loudly instead of
    sending without credentials."""
    path = _env(name + "_FILE")
    if path:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, UnicodeError) as e:
            raise ConfigError(f"{name}_FILE is not readable ({type(e).__name__})")
    return _env(name)


def min_severity() -> str:
    raw = _env("ALERT_NOTIFY_MIN_SEVERITY").lower() or "warning"
    if raw not in SEVERITY_RANK:
        logger.warning("Ignoring invalid ALERT_NOTIFY_MIN_SEVERITY=%r; using warning", raw)
        return "warning"
    return raw


def send_resolved() -> bool:
    raw = _env("ALERT_NOTIFY_RESOLVED").lower()
    return True if not raw else raw in _TRUE


WEBHOOK_FORMATS = ("auto", "json", "text", "ntfy", "discord")
_DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
DISCORD_LIMIT = 2000   # characters in a Discord message's content


def webhook_format(setting: str, host: str, path: str) -> str:
    """The payload format actually sent: ``json``, ``text`` or ``discord``.

    ``auto`` picks ``discord`` for a Discord webhook URL (discord.com/api/webhooks/...),
    ``text`` for ntfy.sh or a host whose first label is ``ntfy`` (ntfy.example.org),
    and ``json`` for anything else. ``ntfy`` is another name for ``text``."""
    if setting == "ntfy":
        return "text"
    if setting != "auto":
        return setting
    host = host.lower()
    if host in _DISCORD_HOSTS and path.startswith("/api/webhooks/"):
        return "discord"
    if host == "ntfy.sh" or host.split(".", 1)[0] == "ntfy":
        return "text"
    return "json"


def webhook_config() -> Optional[Dict[str, Any]]:
    """None when the webhook channel is off; a dict when on; ConfigError when
    it is half-configured."""
    url = _secret("ALERT_WEBHOOK_URL")
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:          # its text can quote the netloc
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("ALERT_WEBHOOK_URL is not an http(s):// URL")
    if not requestable(url):
        raise ConfigError("ALERT_WEBHOOK_URL is not a valid URL (check the host and port; "
                          "percent-encode '@', '/', '?' and '#' in a user name or password "
                          "as %40, %2F, %3F and %23, and an '@' in the path or query as %40)")
    token = _secret("ALERT_WEBHOOK_BEARER_TOKEN")
    user = _env("ALERT_WEBHOOK_BASIC_USER")
    password = _secret("ALERT_WEBHOOK_BASIC_PASSWORD")
    if token and (user or password):
        raise ConfigError("set either ALERT_WEBHOOK_BEARER_TOKEN or ALERT_WEBHOOK_BASIC_USER/PASSWORD, not both")
    if bool(user) != bool(password):
        raise ConfigError("ALERT_WEBHOOK_BASIC_USER and ALERT_WEBHOOK_BASIC_PASSWORD must be set together")
    setting = (_env("ALERT_WEBHOOK_FORMAT") or "auto").lower()
    if setting not in WEBHOOK_FORMATS:
        raise ConfigError("ALERT_WEBHOOK_FORMAT must be one of " + ", ".join(WEBHOOK_FORMATS))
    fmt = webhook_format(setting, parts.hostname, parts.path)
    auth = "bearer" if token else "basic" if user else "none"
    if auth != "none" and parts.scheme == "http":
        # Credentials are still sent (the operator may be on a private network);
        # the status endpoint shows the scheme so it is visible.
        logger.warning("Alert webhook sends %s credentials over plain http", auth)
    # For the log: the path or query of a webhook URL is often its token.
    shown = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}/***"
    return {"url": url, "shown": shown, "host": parts.hostname,
            "scheme": parts.scheme,
            "token": token, "user": user, "password": password, "auth": auth, "format": fmt}


def email_config() -> Optional[Dict[str, Any]]:
    # Each address once: smtplib reports refusals by address.
    to = list(dict.fromkeys(a.strip() for a in _env("ALERT_EMAIL_TO").split(",") if a.strip()))
    host = _env("ALERT_SMTP_HOST")
    if not to and not host:
        return None
    if not to or not host:
        raise ConfigError("ALERT_EMAIL_TO and ALERT_SMTP_HOST must both be set")
    for addr in to:
        if "@" not in addr or any(c in addr for c in "\r\n<> "):
            raise ConfigError("ALERT_EMAIL_TO contains an invalid address")
    security = (_env("ALERT_SMTP_SECURITY") or "starttls").lower()
    if security not in ("starttls", "ssl", "none"):
        raise ConfigError("ALERT_SMTP_SECURITY must be starttls, ssl or none")
    port_raw = _env("ALERT_SMTP_PORT")
    try:
        port = int(port_raw) if port_raw else (465 if security == "ssl" else 587)
    except ValueError:
        raise ConfigError("ALERT_SMTP_PORT is not a number")
    user = _env("ALERT_SMTP_USER")
    password = _secret("ALERT_SMTP_PASSWORD")
    if bool(user) != bool(password):
        raise ConfigError("ALERT_SMTP_USER and ALERT_SMTP_PASSWORD must be set together")
    if user and security == "none":
        raise ConfigError("refusing to send SMTP credentials without TLS (ALERT_SMTP_SECURITY=none)")
    sender = _env("ALERT_EMAIL_FROM") or (user if "@" in user else f"alerts@{socket.gethostname()}")
    if any(c in sender for c in "\r\n"):
        raise ConfigError("ALERT_EMAIL_FROM is invalid")
    return {"to": to, "host": host, "port": port, "security": security,
            "user": user, "password": password, "from": sender}


def channel_states() -> Dict[str, Dict[str, Any]]:
    """Public view of both channels (no secrets): enabled, why not, last result."""
    states: Dict[str, Dict[str, Any]] = {}
    for name, loader in (("webhook", webhook_config), ("email", email_config)):
        try:
            cfg = loader()
            error = None
        except ConfigError as e:
            cfg, error = None, str(e)
        state: Dict[str, Any] = {"enabled": cfg is not None, "error": error,
                                 "last_result": _last.get(name)}
        if cfg is not None and name == "webhook":
            state.update(host=cfg["host"], scheme=cfg["scheme"], auth=cfg["auth"], format=cfg["format"])
        if cfg is not None and name == "email":
            state.update(recipients=len(cfg["to"]), smtp_host=cfg["host"], port=cfg["port"],
                         security=cfg["security"], auth=bool(cfg["user"]))
        states[name] = state
    return states


# ── message construction ─────────────────────────────────────────────────────

def _clean(text: str, limit: int = 200) -> str:
    """One line, no control characters (safe in an email Subject or HTTP header)."""
    out = "".join(c if c.isprintable() else " " for c in str(text))
    return " ".join(out.split())[:limit]


# Short spellings, coloured as these by the UI too (ui/src/utils/severity.js).
_SEVERITY_ALIASES = {"warn": "warning", "crit": "critical"}


def severity_of(labels: Dict[str, Any]) -> str:
    """The severity label without its case and surrounding spaces, a short spelling
    written out. No label (or an empty one) is a warning: every rule in
    configs/prometheus/alerts.yml has one, so such an alert was added by hand, and it
    must not be lost under the default floor."""
    severity = str(labels.get("severity") or "").strip().lower() or "warning"
    return _SEVERITY_ALIASES.get(severity, severity)


def _rank(severity: str) -> int:
    """One that is not known (``page``) ranks as critical: someone set it on purpose,
    what they meant by it cannot be told, and so no floor may drop it."""
    return SEVERITY_RANK.get(severity, SEVERITY_RANK["critical"])


def select_alerts(payload: Dict[str, Any], *, force: bool = False) -> List[Dict[str, Any]]:
    """Alerts in a notification that should leave the box, per the severity floor
    and the resolved switch. ``force`` (the test message) skips both."""
    floor = SEVERITY_RANK[min_severity()]
    resolved_ok = send_resolved()
    keep = []
    for alert in payload.get("alerts") or []:
        if force:
            keep.append(alert)
            continue
        if _rank(severity_of(alert.get("labels") or {})) < floor:
            continue
        if alert.get("status") == "resolved" and not resolved_ok:
            continue
        keep.append(alert)
    return keep


def _top_severity(alerts: List[Dict[str, Any]]) -> str:
    return max((severity_of(a.get("labels") or {}) for a in alerts),
               key=_rank, default="info")


def build_title(alerts: List[Dict[str, Any]]) -> str:
    firing = [a for a in alerts if a.get("status") != "resolved"]
    state = "FIRING" if firing else "RESOLVED"
    names = sorted({(a.get("labels") or {}).get("alertname", "alert") for a in alerts})
    return _clean(f"[{state}:{len(alerts)}] {', '.join(names)}", 150)


def build_text(alerts: List[Dict[str, Any]]) -> str:
    lines = []
    for a in alerts:
        labels, ann = a.get("labels") or {}, a.get("annotations") or {}
        head = f"{'RESOLVED' if a.get('status') == 'resolved' else 'FIRING'} " \
               f"{severity_of(labels)}: {labels.get('alertname', 'alert')}"
        where = labels.get("gpu") and f" (gpu {labels['gpu']})" or labels.get("instance") and f" ({labels['instance']})" or ""
        lines.append(_clean(head + where, 300))
        detail = ann.get("description") or ann.get("summary")
        if detail:
            lines.append("  " + _clean(detail, 500))
        # What to do about it (docs/runbooks/alerts.md); not needed once resolved.
        runbook = _clean(ann.get("runbook_url") or "", 300)
        if a.get("status") != "resolved" and runbook.startswith(("https://", "http://")):
            lines.append("  runbook: " + runbook)
    return "\n".join(lines)


def build_discord(alerts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A Discord webhook message: the title in bold, then one line per alert, cut
    to Discord's 2000-character limit. Mentions are disabled so alert text can
    never ping @everyone or a role."""
    content = f"**{build_title(alerts)}**\n{build_text(alerts)}"
    if len(content) > DISCORD_LIMIT:
        content = content[:DISCORD_LIMIT - 1] + "\u2026"
    return {"content": content, "allowed_mentions": {"parse": []}}


def build_json(payload: Dict[str, Any], alerts: List[Dict[str, Any]]) -> Dict[str, Any]:
    body = dict(payload)
    body["alerts"] = alerts
    body["status"] = "firing" if any(a.get("status") != "resolved" for a in alerts) else "resolved"
    return body


# ── senders ──────────────────────────────────────────────────────────────────

class _Retryable(Exception):
    """Transient failure (5xx, 429, connection trouble). The text is only a class
    name, a status code or a number of recipients, so it is safe to log and return."""


class _Permanent(Exception):
    """Retrying cannot help (4xx, SMTP 5xx, bad credentials). Same text rule."""


async def _post_webhook(cfg: Dict[str, Any], payload: Dict[str, Any], alerts: List[Dict[str, Any]]) -> None:
    headers: Dict[str, str] = {}
    kwargs: Dict[str, Any]
    if cfg["format"] == "text":
        priority = {2: "5", 1: "3"}.get(_rank(_top_severity(alerts)), "2")
        headers.update({"Title": build_title(alerts).encode("ascii", "replace").decode(),
                        "Priority": priority, "Content-Type": "text/plain; charset=utf-8"})
        kwargs = {"content": build_text(alerts).encode("utf-8")}
    elif cfg["format"] == "discord":
        kwargs = {"json": build_discord(alerts)}
    else:
        kwargs = {"json": build_json(payload, alerts)}
    if cfg["auth"] == "bearer":
        headers["Authorization"] = f"Bearer {cfg['token']}"
    elif cfg["auth"] == "basic":
        raw = base64.b64encode(f"{cfg['user']}:{cfg['password']}".encode("utf-8")).decode()
        headers["Authorization"] = f"Basic {raw}"
    with request_logged_as(cfg["shown"]):
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
            resp = await client.post(cfg["url"], headers=headers, **kwargs)
    if resp.status_code >= 500 or resp.status_code in (408, 429):
        raise _Retryable(f"HTTP {resp.status_code}")
    if not 200 <= resp.status_code < 300:
        raise _Permanent(f"HTTP {resp.status_code}")


def _send_email_blocking(cfg: Dict[str, Any], subject: str, body: str, to: List[str]) -> Dict[str, Any]:
    """Send to the addresses in ``to``. Returns smtplib's answer for the refused ones,
    ``{address: (code, text)}``; the server took the mail for the others."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from"]
    msg["To"] = ", ".join(cfg["to"])
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg["security"] == "ssl":
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=SMTP_TIMEOUT_S, context=ctx)
    else:
        smtp = smtplib.SMTP(cfg["host"], cfg["port"], timeout=SMTP_TIMEOUT_S)
    try:
        if cfg["security"] == "starttls":
            smtp.starttls(context=ctx)
        if cfg["user"]:
            smtp.login(cfg["user"], cfg["password"])
        return smtp.send_message(msg, to_addrs=to)
    finally:
        # Not `with smtp:`, which raises on an odd answer to QUIT: a mail that was
        # accepted would count as failed and be sent again.
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):
            smtp.close()


class _Recipients:
    """Who still has to get one notification. Kept over the attempts, so that a retry goes
    only to those who don't have it yet."""

    def __init__(self, to: List[str]):
        self.total = len(to)
        self.pending = list(to)
        self.refused: List[int] = []    # one code for each address refused for good (5xx)

    def update(self, answers: Dict[str, Any], sent: bool) -> None:
        """Take in smtplib's refusals; raise when somebody was not reached. ``sent`` is
        False when smtplib gave up: then nobody got the mail, listed in ``answers`` or not."""
        codes = {addr: answer[0] for addr, answer in answers.items()}
        permanent = [a for a in self.pending if codes.get(a, 0) >= 500]
        self.refused += [codes[a] for a in permanent]
        self.pending = [a for a in self.pending
                        if a not in permanent and (a in codes or not sent)]
        if self.pending or self.refused:
            shown = ", ".join(f"SMTP {code}" for code in sorted({*codes.values(), *self.refused}))
            kind = _Retryable if self.pending else _Permanent
            raise kind(self.describe(shown))

    def describe(self, detail: str) -> str:
        """The number, never an address: this text is logged and returned by the API."""
        return f"{len(self.pending) + len(self.refused)} of {self.total} recipients not reached ({detail})"

    def failed(self, detail: str) -> str:
        """Text for a failure that isn't about recipients. The number matters only when
        an earlier attempt reached some of them or was refused for some."""
        return detail if len(self.pending) == self.total else self.describe(detail)


async def _send_email(cfg: Dict[str, Any], alerts: List[Dict[str, Any]], who: _Recipients) -> None:
    try:
        refused = await asyncio.to_thread(
            _send_email_blocking, cfg, build_title(alerts), build_text(alerts), list(who.pending))
    except smtplib.SMTPServerDisconnected as e:
        raise _Retryable(who.failed(type(e).__name__))
    except smtplib.SMTPRecipientsRefused as e:     # nobody accepted, or a 421 on the way
        who.update(e.recipients, sent=False)
        return                                     # not reached: update() raises
    except smtplib.SMTPResponseException as e:     # before OSError: SMTPException is an OSError
        if 400 <= e.smtp_code < 500:
            raise _Retryable(who.failed(f"SMTP {e.smtp_code}"))
        raise _Permanent(who.failed(f"SMTP {e.smtp_code}"))
    except smtplib.SMTPException as e:
        raise _Permanent(who.failed(type(e).__name__))
    except (OSError, TimeoutError) as e:          # connection refused, DNS, timeout, TLS
        raise _Retryable(who.failed(type(e).__name__))
    who.update(refused, sent=True)


async def _deliver_one(send, attempts: int) -> Dict[str, Any]:
    error = "unknown"
    for attempt in range(attempts):
        try:
            await send()
            return {"ok": True, "at": _now(), "error": None}
        except _Permanent as e:
            error = str(e)
            break
        except _Retryable as e:
            error = str(e)
        except httpx.TransportError as e:   # connect/read timeout, DNS, TLS handshake
            error = type(e).__name__        # never str(e): it can contain the URL
        except Exception as e:
            error = type(e).__name__
            break
        if attempt + 1 < attempts:
            await _sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
    return {"ok": False, "at": _now(), "error": error}


def _now() -> str:
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat().replace("+00:00", "Z")


async def deliver(payload: Dict[str, Any], *, force: bool = False,
                  attempts: int = ATTEMPTS) -> Dict[str, Dict[str, Any]]:
    """Send one Alertmanager notification to every enabled channel.

    Returns {channel: {"ok", "at", "error"}} for the channels that were tried
    (empty when nothing is enabled or no alert passes the filters). Never raises:
    a notification failure must not turn into a failed Alertmanager webhook call.
    """
    results: Dict[str, Dict[str, Any]] = {}
    try:
        alerts = select_alerts(payload, force=force)
        if not alerts:
            return results
        jobs = []
        for name, loader, make in (
            ("webhook", webhook_config, lambda cfg: (lambda: _post_webhook(cfg, payload, alerts))),
            ("email", email_config, lambda cfg: partial(_send_email, cfg, alerts, _Recipients(cfg["to"]))),
        ):
            try:
                cfg = loader()
            except ConfigError as e:
                results[name] = {"ok": False, "at": _now(), "error": f"not configured: {e}"}
                _last[name] = results[name]
                # a ConfigError names the setting, never its value
                logger.warning("Alert notification via %s not sent: %s", name, e)
                log_event("alert_notify", f"{name} notification not sent: {e}")
                continue
            if cfg is not None:
                jobs.append((name, make(cfg)))
        outcomes = await asyncio.gather(*(_deliver_one(send, attempts) for n, send in jobs))
        for (name, _), outcome in zip(jobs, outcomes):
            results[name] = _last[name] = outcome
            if not outcome["ok"]:
                logger.warning("Alert notification via %s failed: %s", name, outcome["error"])
                log_event("alert_notify", f"{name} notification failed: {outcome['error']}")
    except Exception as e:  # defensive: the contract above
        logger.warning("Alert notification dispatch failed: %s", type(e).__name__)
    return results


def _any_channel_configured() -> bool:
    """True when at least one channel is on or half-configured (deliver() then
    records the configuration error instead of staying silent)."""
    for loader in (webhook_config, email_config):
        try:
            if loader() is not None:
                return True
        except ConfigError:
            return True
    return False


def schedule(payload: Dict[str, Any]) -> None:
    """Fire-and-forget deliver(), so Alertmanager's webhook call returns at once.
    Does nothing when no channel is configured (the default)."""
    if not _any_channel_configured():
        return
    task = asyncio.get_running_loop().create_task(deliver(payload))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ── routes ───────────────────────────────────────────────────────────────────

def _channels_view() -> Dict[str, Any]:
    return {"min_severity": min_severity(), "send_resolved": send_resolved(),
            "channels": channel_states()}


@router.get("/alerts/channels")
async def get_channels() -> Dict[str, Any]:
    """Which off-box notification channels are enabled, and how the last delivery
    went. Settings only; no URL path, token or password is returned. 503 when the
    ``*_FILE`` settings are not read within CONFIG_READ_TIMEOUT_S."""
    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(_config_reads, _channels_view),
            CONFIG_READ_TIMEOUT_S)
    except asyncio.TimeoutError:
        warn_occasionally(logger, "The alert channel settings were not read within %s s; is a "
                          "*_FILE setting on a file system that hangs?", CONFIG_READ_TIMEOUT_S)
        raise unavailable("The alert channel settings could not be read in time; "
                          "see the loadout-manager log")


@router.post("/alerts/channels/test")
async def test_channels() -> Dict[str, Any]:
    """Send a test notification to every enabled channel (one attempt, so a
    failure is reported here instead of being retried in the background)."""
    now = _now()
    payload = {
        "version": "4", "groupKey": "test", "status": "firing", "receiver": "test",
        "groupLabels": {"alertname": "TestNotification"},
        "commonLabels": {"alertname": "TestNotification", "severity": "warning"},
        "commonAnnotations": {}, "externalURL": "",
        "alerts": [{
            "status": "firing",
            "labels": {"alertname": "TestNotification", "severity": "warning", "component": "test"},
            "annotations": {"summary": "Test notification from the Loadout Manager",
                            "description": "If you can read this, this channel works."},
            "startsAt": now, "endsAt": "0001-01-01T00:00:00Z", "generatorURL": "", "fingerprint": "test",
        }],
    }
    results = await deliver(payload, force=True, attempts=1)
    if not results:
        raise HTTPException(status_code=409, detail="No notification channel is configured "
                            "(see docs/runbooks/alert-notifications.md)")
    log_event("alert_notify", "test notification sent: " + ", ".join(
        f"{n} {'ok' if r['ok'] else 'failed'}" for n, r in results.items()))
    return {"results": results}
