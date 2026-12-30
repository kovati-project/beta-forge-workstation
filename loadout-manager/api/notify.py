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
sends once per notification Alertmanager delivers. What a channel does not take at
first is kept (api/alert_queue.py) and tried again for KEEP_TRYING_S.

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
import contextlib
import logging
import os
import smtplib
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import EmailMessage
from functools import partial
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException

from . import alert_queue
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
# The two above count for each read, so an answer that never ends would never time out.
# This is for a whole attempt: a channel sends one message at a time.
ATTEMPT_LIMIT_S = 60.0
CONFIG_READ_TIMEOUT_S = HTTP_TIMEOUT_S     # for GET /api/alerts/channels
# A thread stuck on a hanging file system cannot be stopped, so these reads have
# their own two and leave asyncio's pool to everything else.
_config_reads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="alert-channels")
# To send, one for each channel: a file that hangs for one must not hold up the other.
_channel_reads = {name: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"alert-{name}")
                  for name in alert_queue.CHANNELS}
# Delivery attempts for a new notification and the pause before attempts 2 and 3.
ATTEMPTS = 3
BACKOFF_S = (2.0, 10.0)
# After those, one attempt after each of these pauses (the last one repeats) until the
# notification is this old.
RETRY_S = (60.0, 120.0, 300.0)
KEEP_TRYING_S = 24 * 3600.0
SETTINGS_LATE = "the settings could not be read in time"
NO_THREAD = "the settings could not be read: no thread to be had"
AGAIN = " (will be tried again)"
# A message sent this long after the notification came in says so.
LATE_S = 60.0

# name -> {"ok": bool, "at": iso8601, "error": str | None}; last delivery result
# per channel, for GET /api/alerts/channels. Held in memory only.
_last: Dict[str, Dict[str, Any]] = {}
_failing: set = set()       # channels whose last message is still to be tried again
_got_through: set = set()   # of those: another message was sent since that was reported
# channel -> (the task that sends its messages one by one, what wakes it for a new one)
_workers: Dict[str, Tuple[asyncio.Task, asyncio.Event]] = {}
# Replaceable in tests so retries cost nothing.
_sleep = asyncio.sleep
_clock = time.monotonic


# ── configuration ────────────────────────────────────────────────────────────

class ConfigError(Exception):
    """A channel is configured but unusable; the message never contains a secret."""


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _secret(name: str) -> str:
    """``<name>_FILE`` (a path) wins over ``<name>``. Raises ConfigError if the
    file cannot be read or is empty (a rewrite empties it for a moment), so a typo
    disables the channel loudly instead of sending without credentials."""
    path = _env(name + "_FILE")
    if path:
        try:
            with open(path, "r", encoding="utf-8") as f:
                value = f.read().strip()
        except (OSError, UnicodeError) as e:
            raise ConfigError(f"{name}_FILE is not readable ({type(e).__name__})")
        if not value:
            raise ConfigError(f"the file {name}_FILE names is empty")
        return value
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


def _email_to() -> List[str]:
    # Each address once: smtplib reports refusals by address.
    return list(dict.fromkeys(a.strip() for a in _env("ALERT_EMAIL_TO").split(",") if a.strip()))


def email_config() -> Optional[Dict[str, Any]]:
    to = _email_to()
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


def _config(channel: str) -> Optional[Dict[str, Any]]:
    return webhook_config() if channel == "webhook" else email_config()


async def _read_config(channel: str) -> Optional[Dict[str, Any]]:
    """_config() in a thread, as a *_FILE can hang; asyncio.TimeoutError when it does."""
    return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
        _channel_reads[channel], _config, channel), CONFIG_READ_TIMEOUT_S)


def channel_states() -> Dict[str, Dict[str, Any]]:
    """Public view of both channels (no secrets): enabled, why not, last result."""
    states: Dict[str, Dict[str, Any]] = {}
    for name in alert_queue.CHANNELS:
        try:
            cfg = _config(name)
            error = None
        except ConfigError as e:
            cfg, error = None, str(e)
        last = _last.get(name)
        if last and not last["ok"] and name in _failing and alert_queue.waiting(name):
            last = {**last, "error": last["error"] + AGAIN}
        state: Dict[str, Any] = {"enabled": cfg is not None, "error": error,
                                 "last_result": last}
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


def build_text(alerts: List[Dict[str, Any]], late: str = "") -> str:
    """``late``: a first line for a message that could not be sent in time."""
    lines = [late] if late else []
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


def build_discord(alerts: List[Dict[str, Any]], late: str = "") -> Dict[str, Any]:
    """A Discord webhook message: the title in bold, then one line per alert, cut
    to Discord's 2000-character limit. Mentions are disabled so alert text can
    never ping @everyone or a role."""
    content = f"**{build_title(alerts)}**\n{build_text(alerts, late)}"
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


async def _post_webhook(cfg: Dict[str, Any], payload: Dict[str, Any], alerts: List[Dict[str, Any]],
                        late: str = "") -> None:
    headers: Dict[str, str] = {}
    kwargs: Dict[str, Any]
    if cfg["format"] == "text":
        priority = {2: "5", 1: "3"}.get(_rank(_top_severity(alerts)), "2")
        headers.update({"Title": build_title(alerts).encode("ascii", "replace").decode(),
                        "Priority": priority, "Content-Type": "text/plain; charset=utf-8"})
        kwargs = {"content": build_text(alerts, late).encode("utf-8")}
    elif cfg["format"] == "discord":
        kwargs = {"json": build_discord(alerts, late)}
    else:
        kwargs = {"json": build_json(payload, alerts)}
    if cfg["auth"] == "bearer":
        headers["Authorization"] = f"Bearer {cfg['token']}"
    elif cfg["auth"] == "basic":
        raw = base64.b64encode(f"{cfg['user']}:{cfg['password']}".encode("utf-8")).decode()
        headers["Authorization"] = f"Basic {raw}"
    with request_logged_as(cfg["shown"]):
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
            resp = await asyncio.wait_for(client.post(cfg["url"], headers=headers, **kwargs),
                                          ATTEMPT_LIMIT_S)
    if resp.status_code >= 500 or resp.status_code in (408, 429):
        raise _Retryable(f"HTTP {resp.status_code}")
    if not 200 <= resp.status_code < 300:
        raise _Permanent(f"HTTP {resp.status_code}")


def _cut_off(smtp: smtplib.SMTP, ended: threading.Event, cut: threading.Event) -> None:
    """End the connection of an attempt that takes longer than ATTEMPT_LIMIT_S: its thread
    cannot be stopped, and could send its mail after newer news."""
    if ended.wait(ATTEMPT_LIMIT_S):
        return
    cut.set()
    while True:
        sock = getattr(smtp, "sock", None)      # not there yet while it connects
        if sock is not None:
            with contextlib.suppress(OSError):
                # The plain socket's own: an SSLSocket's would also take the TLS object
                # away from the thread that is using it.
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
        if ended.wait(0.5):
            return


def _send_email_blocking(cfg: Dict[str, Any], subject: str, body: str, to: List[str]) -> Dict[str, Any]:
    """Send to the addresses in ``to``. Returns smtplib's answer for the refused ones,
    ``{address: (code, text)}``; the server took the mail for the others."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from"]
    msg["To"] = ", ".join(cfg["to"])
    msg.set_content(body)
    ctx = ssl.create_default_context()
    kind = smtplib.SMTP_SSL if cfg["security"] == "ssl" else smtplib.SMTP
    # In two steps, because __init__ connects and reads the greeting: _cut_off() needs the
    # object before that is done.
    smtp = kind.__new__(kind)
    ended, cut = threading.Event(), threading.Event()
    threading.Thread(target=_cut_off, args=(smtp, ended, cut), daemon=True,
                     name="alert-mail-limit").start()
    try:
        smtp.__init__(cfg["host"], cfg["port"], timeout=SMTP_TIMEOUT_S,
                      **({"context": ctx} if cfg["security"] == "ssl" else {}))
        try:
            if cfg["security"] == "starttls":
                smtp.starttls(context=ctx)
            if cfg["user"]:
                smtp.login(cfg["user"], cfg["password"])
            if cut.is_set():
                raise TimeoutError
            return smtp.send_message(msg, to_addrs=to)
        finally:
            # Not `with smtp:`, which raises on an odd answer to QUIT: a mail that was
            # accepted would count as failed and be sent again.
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                smtp.close()
    finally:
        ended.set()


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


async def _in_a_thread(work: Callable[..., Any], *args: Any) -> Any:
    """asyncio.to_thread() with a thread of its own. The pool behind that one puts the work
    in its queue before it starts a thread: if that fails, the caller gets the error, and
    the mail still goes out later, perhaps after newer news."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def settle(result: Any, error: Optional[BaseException]) -> None:
        if done.done():         # cancelled meanwhile
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def run() -> None:
        result, error = None, None
        try:
            result = work(*args)
        except BaseException as e:
            error = e
        with contextlib.suppress(RuntimeError):     # the loop is closed: nobody waits
            loop.call_soon_threadsafe(settle, result, error)

    threading.Thread(target=run, name="alert-mail").start()
    return await done


async def _send_email(cfg: Dict[str, Any], alerts: List[Dict[str, Any]], who: _Recipients,
                      late: str = "") -> None:
    try:
        refused = await _in_a_thread(
            _send_email_blocking, cfg, build_title(alerts), build_text(alerts, late), list(who.pending))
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


async def _deliver_one(send: Callable[[], Awaitable[None]], attempts: int) -> Tuple[Dict[str, Any], bool]:
    """(the result, whether a later attempt can still succeed)."""
    error, again = "unknown", True
    for attempt in range(attempts):
        try:
            await send()
            return {"ok": True, "at": _now(), "error": None}, False
        except _Permanent as e:
            error, again = str(e), False
            break
        except _Retryable as e:
            error = str(e)
        # timeout, DNS, TLS, no free file handle; RuntimeError: no thread to be had
        except (httpx.TransportError, OSError, RuntimeError) as e:
            error = type(e).__name__        # never str(e): it can contain the URL
        except Exception as e:
            error, again = type(e).__name__, False
            break
        if attempt + 1 < attempts:
            await _sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
    return {"ok": False, "at": _now(), "error": error}, again


def _now() -> str:
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat().replace("+00:00", "Z")


async def deliver(payload: Dict[str, Any], *, force: bool = False,
                  attempts: int = ATTEMPTS) -> Dict[str, Dict[str, Any]]:
    """Send one Alertmanager notification to every enabled channel, now: nothing is
    kept for later. For the test message; schedule() is for real ones.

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
        for name, make in (
            ("webhook", lambda cfg: partial(_post_webhook, cfg, payload, alerts)),
            ("email", lambda cfg: partial(_send_email, cfg, alerts, _Recipients(cfg["to"]))),
        ):
            try:
                cfg = await _read_config(name)
            except (ConfigError, asyncio.TimeoutError, RuntimeError) as e:
                error = f"not configured: {e}"
                if not isinstance(e, ConfigError):
                    e = error = NO_THREAD if isinstance(e, RuntimeError) else SETTINGS_LATE
                results[name] = {"ok": False, "at": _now(), "error": error}
                _last[name] = results[name]
                # a ConfigError names the setting, never its value
                logger.warning("Alert notification via %s not sent: %s", name, e)
                log_event("alert_notify", f"{name} notification not sent: {e}")
                continue
            if cfg is not None:
                jobs.append((name, make(cfg)))
        outcomes = await asyncio.gather(*(_deliver_one(send, attempts) for n, send in jobs))
        for (name, _), (outcome, _) in zip(jobs, outcomes):
            results[name] = _last[name] = outcome
            if not outcome["ok"]:
                logger.warning("Alert notification via %s failed: %s", name, outcome["error"])
                log_event("alert_notify", f"{name} notification failed: {outcome['error']}")
    except Exception as e:  # defensive: the contract above
        logger.warning("Alert notification dispatch failed: %s", type(e).__name__)
    return results


# ── the queue ────────────────────────────────────────────────────────────────

def _channels_in_use() -> List[str]:
    """The channels that are on or half-configured. The error of a half-configured one
    is then recorded instead of staying silent. Reads no *_FILE: this runs in the event
    loop, and one that is set turns its channel on whatever is in it."""
    on = {"webhook": _env("ALERT_WEBHOOK_URL_FILE") or _env("ALERT_WEBHOOK_URL"),
          "email": _email_to() or _env("ALERT_SMTP_HOST")}
    return [name for name in alert_queue.CHANNELS if on[name]]


def schedule(payload: Dict[str, Any]) -> None:
    """Queue one Alertmanager notification for every channel in use and return at once.
    Does nothing when no channel is configured (the default). Never raises: a
    notification failure must not turn into a failed Alertmanager webhook call."""
    try:
        channels = _channels_in_use()
        if not channels:
            return
        alert_queue.load()      # or later: it is tried again each time
        # Before the filters: an alert that ended is over, sent or not.
        alert_queue.supersede(payload)
        alerts = select_alerts(payload)
        if alerts:
            for name in channels:
                alert_queue.add(name, {**payload, "alerts": alerts})
        alert_queue.save()
        _start_workers()
    except Exception as e:
        logger.warning("Alert notification dispatch failed: %s", type(e).__name__)


def start() -> None:
    """At start-up: send what was still waiting when the service stopped. Never raises."""
    try:
        if alert_queue.load():
            _start_workers()
        else:
            _workers["file"] = (asyncio.get_running_loop().create_task(_load_later()), asyncio.Event())
    except Exception as e:
        logger.warning("The waiting alert messages were not taken up: %s", type(e).__name__)


async def _load_later() -> None:
    """The file could not be read at start-up. The next alert would try again, but what
    waits should not have to wait for that."""
    while True:
        await _sleep(RETRY_S[0])
        if alert_queue.load():
            break
    _start_workers()


async def stop() -> None:
    """At shutdown. What waits is in the file."""
    tasks = [task for task, _ in _workers.values()]
    _workers.clear()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _start_workers() -> None:
    for name in alert_queue.CHANNELS:
        if not alert_queue.waiting(name):
            continue
        task, wake = _workers.get(name, (None, None))
        if task is not None and not task.done():
            wake.set()
            continue
        wake = asyncio.Event()
        _workers[name] = (asyncio.get_running_loop().create_task(_work(name, wake)), wake)


async def _pause(wake: asyncio.Event, seconds: float) -> None:
    """Until ``seconds`` have passed or there is a new message."""
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(wake.wait(), seconds)


async def _work(channel: str, wake: asyncio.Event) -> None:
    """Send what waits for one channel, one message at a time, until nothing does. One at
    a time, so that news of an alert can never overtake older news that is being sent."""
    while messages := alert_queue.waiting(channel):
        message = min(messages, key=lambda m: m.due)    # the oldest of those due now
        wait = message.due - _clock()
        if wait > 0:
            wake.clear()
            await _pause(wake, wait)
            continue
        try:
            await _send_waiting(message)
        except Exception as e:      # no thread to read the settings with, for example
            _still_waits(channel, {"ok": False, "at": _now(), "error": type(e).__name__})
            wake.clear()
            await _pause(wake, RETRY_S[0])
    _failing.discard(channel)
    _got_through.discard(channel)


def _channel_works(name: str) -> None:
    """A message got through: send what waits now, not each at its next time. "Work again"
    only once nothing waits: one message that keeps failing between others that get
    through would fill the activity feed."""
    waiting = alert_queue.waiting(name)
    for message in waiting:
        message.due = 0.0
    if name in _failing and waiting:
        _got_through.add(name)
    elif name in _failing:
        _failing.discard(name)
        log_event("alert_notify", f"{name} notifications work again")


def _sender(cfg: Dict[str, Any], message: alert_queue.Message) -> Callable[[], Awaitable[None]]:
    async def send() -> None:
        # Read here, at each attempt: newer news may have replaced some or all of it.
        alerts = message.alerts
        if not alert_queue.holds(message):
            raise _Permanent("replaced by newer news")
        late = ""
        if message.age > LATE_S:
            since = datetime.fromtimestamp(message.at, timezone.utc)
            late = f"Sent late: this message is from {since:%Y-%m-%d %H:%M} UTC"
        if message.channel == "webhook":
            await _post_webhook(cfg, message.payload, alerts, late)
        else:
            if message.recipients is None:
                message.recipients = _Recipients(cfg["to"])
            await _send_email(cfg, alerts, message.recipients, late)
    return send


async def _send_waiting(message: alert_queue.Message) -> None:
    """One round of attempts for a message: it is sent, dropped, or gets its next time."""
    name = message.channel
    if message.age > KEEP_TRYING_S:
        alert_queue.remove(message)
        _failed(name, f"given up, not sent within {KEEP_TRYING_S / 3600:.0f} hours")
        return
    try:
        cfg = await _read_config(name)
    except ConfigError as e:        # kept: the settings can be right after the next start
        outcome, again = {"ok": False, "at": _now(), "error": f"not configured: {e}"}, True
    except asyncio.TimeoutError:
        outcome, again = {"ok": False, "at": _now(), "error": SETTINGS_LATE}, True
    else:
        if cfg is None:             # switched off since
            dropped = alert_queue.waiting(name)
            for old in dropped:
                alert_queue.remove(old)
            log_event("alert_notify", f"{name} is switched off; messages that waited for it: "
                                      f"{len(dropped)}, dropped")
            return
        outcome, again = await _deliver_one(_sender(cfg, message),
                                            1 if message.failures else ATTEMPTS)
    held = alert_queue.holds(message)       # else it was replaced while it was being sent
    if outcome["ok"]:
        _last[name] = outcome
        if held:
            alert_queue.remove(message)
        _channel_works(name)
    elif held and again:
        message.due = _clock() + RETRY_S[min(message.failures, len(RETRY_S) - 1)]
        message.failures += 1
        _still_waits(name, outcome, news=message.failures == 1 and name in _got_through)
    elif held:
        alert_queue.remove(message)
        _failed(name, outcome["error"])


def _still_waits(name: str, outcome: Dict[str, Any], news: bool = False) -> None:
    """A message was not sent and will be tried again. Reported once, not for each message
    and each try. ``news``: others got through since, and now a new one does not."""
    _last[name] = outcome
    if name not in _failing or news:
        _failing.add(name)
        _got_through.discard(name)
        _report_failure(name, outcome["error"] + AGAIN)


def _failed(name: str, error: str) -> None:
    """A message is lost."""
    _last[name] = {"ok": False, "at": _now(), "error": error}
    _report_failure(name, error)


def _report_failure(name: str, error: str) -> None:
    logger.warning("Alert notification via %s failed: %s", name, error)
    log_event("alert_notify", f"{name} notification failed: {error}")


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
    for name, result in results.items():
        if result["ok"]:        # what waits does not have to wait for its next time
            _channel_works(name)
    _start_workers()
    log_event("alert_notify", "test notification sent: " + ", ".join(
        f"{n} {'ok' if r['ok'] else 'failed'}" for n, r in results.items()))
    return {"results": results}
