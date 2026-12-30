"""
Off-box alert notifications (api/notify.py): email and an authenticated webhook,
plus GET /api/alerts as the "pull current alerts over the API" channel.

Everything is stubbed: httpx goes through MockTransport, smtplib.SMTP/SMTP_SSL are
fakes, and retries do not sleep. What this cannot prove: delivery to a real SMTP
server, ntfy, or a real Alertmanager (host check, see docs/runbooks/alert-notifications.md).
"""

import asyncio
import base64
import json
import smtplib
import ssl
import sys
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from api import log_limit

# A generic endpoint: auto-detection sends it Alertmanager's JSON.
SECRET_URL = "https://hooks.example.org/kovati-s3cr3t-topic"
NTFY_URL = "https://ntfy.sh/kovati-s3cr3t-topic"
DISCORD_URL = "https://discord.com/api/webhooks/123456789/d1sc0rd-s3cr3t-t0ken"
TOKEN = "tok-abcdef123456"
SMTP_PASSWORD = "smtp-p4ssw0rd"
LAN_IP = "192.168.1.50"

ENV_VARS = [
    "ALERT_WEBHOOK_URL", "ALERT_WEBHOOK_URL_FILE", "ALERT_WEBHOOK_BEARER_TOKEN",
    "ALERT_WEBHOOK_BEARER_TOKEN_FILE", "ALERT_WEBHOOK_BASIC_USER",
    "ALERT_WEBHOOK_BASIC_PASSWORD", "ALERT_WEBHOOK_BASIC_PASSWORD_FILE",
    "ALERT_WEBHOOK_FORMAT", "ALERT_EMAIL_TO", "ALERT_SMTP_HOST", "ALERT_SMTP_PORT",
    "ALERT_SMTP_SECURITY", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD",
    "ALERT_SMTP_PASSWORD_FILE", "ALERT_EMAIL_FROM", "ALERT_NOTIFY_MIN_SEVERITY",
    "ALERT_NOTIFY_RESOLVED", "LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES",
]


def _alert(name="GPUHighTemperature", severity="critical", status="firing", gpu="0"):
    return {
        "status": status,
        "labels": {"alertname": name, "severity": severity, "component": "gpu", "gpu": gpu},
        "annotations": {"summary": f"GPU {gpu} hot", "description": f"GPU {gpu} temperature 91C"},
        "startsAt": "2026-11-28T10:00:00Z", "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "", "fingerprint": f"fp-{name}-{gpu}",
    }


def _payload(*alerts):
    return {
        "version": "4", "groupKey": "g", "truncatedAlerts": 0,
        "status": "firing" if any(a["status"] == "firing" for a in alerts) else "resolved",
        "receiver": "critical-gpu", "groupLabels": {"alertname": "GPUHighTemperature"},
        "commonLabels": {}, "commonAnnotations": {}, "externalURL": "http://alertmanager:9093",
        "alerts": list(alerts),
    }


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Net:
    """Stubbed outbound HTTP and SMTP; records everything sent."""

    def __init__(self):
        self.requests = []
        self.am_requests = []
        self.responses = []      # status codes to return in order; then 200
        self.smtp = []           # one dict per SMTP connection
        self.smtp_errors = []    # exceptions to raise from send_message, in order
        self.quit_answer = 221   # the code answered to QUIT; None: the connection is gone
        self.smtp_refusals = []  # what send_message returns, {address: (code, text)}, in order

    def handler(self, request):
        if request.url.host == "alertmanager":       # GET /api/alerts' upstream
            self.am_requests.append(request)
            return httpx.Response(200, json=AM_ALERTS)
        self.requests.append(request)
        status = self.responses.pop(0) if self.responses else 200
        return httpx.Response(status, text="ok")


@pytest.fixture
def notify(lm, monkeypatch, tmp_path):
    from api import activity, alert_queue, alerts as alerts_mod, notify as mod
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(alerts_mod, "ALERT_HISTORY_PATH", tmp_path / "alert-history.json")
    monkeypatch.setattr(alerts_mod, "_history", {})
    monkeypatch.setattr(alerts_mod, "_loaded", False)
    monkeypatch.setattr(alert_queue, "ALERT_QUEUE_PATH", tmp_path / "alert-queue.json")
    monkeypatch.setattr(mod, "_last", {})
    activity.activity_log.clear()

    net = Net()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(mod.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(net.handler), **kw))

    async def no_sleep(_):
        pass
    monkeypatch.setattr(mod, "_sleep", no_sleep)

    class FakeSMTP:
        ssl = False

        def __init__(self, host, port, timeout=None, context=None):
            self.rec = {"host": host, "port": port, "ssl": self.ssl, "starttls": False,
                        "login": None, "messages": [], "timeout": timeout, "tls": context}
            net.smtp.append(self.rec)

        def __enter__(self):
            return self

        def __exit__(self, *a):     # as smtplib does it
            if net.quit_answer is None:
                self.close()
            elif net.quit_answer != 221:
                raise smtplib.SMTPResponseException(net.quit_answer, b"")

        def quit(self):
            self.rec["quit"] = True
            if net.quit_answer is None:
                raise smtplib.SMTPServerDisconnected("gone")
            if net.quit_answer == "reset":
                raise ConnectionResetError()
            return net.quit_answer, b""

        def close(self):
            self.rec["closed"] = True

        def starttls(self, context=None):
            self.rec["starttls"] = True
            self.rec["tls"] = context

        def login(self, user, password):
            self.rec["login"] = (user, password)

        def send_message(self, msg, to_addrs=None):
            self.rec["to"] = to_addrs
            if net.smtp_errors:
                raise net.smtp_errors.pop(0)
            self.rec["messages"].append(msg)
            return net.smtp_refusals.pop(0) if net.smtp_refusals else {}

    class FakeSMTPSSL(FakeSMTP):
        ssl = True

    monkeypatch.setattr(mod.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mod.smtplib, "SMTP_SSL", FakeSMTPSSL)
    yield type("N", (), {"mod": mod, "net": net, "client": lm.client, "activity": activity,
                         "alerts": alerts_mod, "lm": lm})
    activity.activity_log.clear()


def _webhook_env(monkeypatch, **extra):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", SECRET_URL)
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


def _email_env(monkeypatch, **extra):
    monkeypatch.setenv("ALERT_EMAIL_TO", "me@example.org, you@example.org")
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.org")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


# ── off by default ───────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_nothing_enabled_by_default(notify):
    assert await notify.mod.deliver(_payload(_alert())) == {}
    assert notify.net.requests == [] and notify.net.smtp == []
    states = notify.mod.channel_states()
    assert states["webhook"]["enabled"] is False and states["email"]["enabled"] is False
    assert notify.mod._channels_in_use() == []


def test_status_endpoint_and_test_endpoint_when_off(notify):
    r = notify.client.get("/api/alerts/channels")
    assert r.status_code == 200
    body = r.json()
    assert body["min_severity"] == "warning" and body["send_resolved"] is True
    assert not body["channels"]["webhook"]["enabled"] and not body["channels"]["email"]["enabled"]
    assert notify.client.post("/api/alerts/channels/test").status_code == 409
    assert notify.net.requests == []


def test_webhook_endpoint_creates_no_task_when_off(notify):
    r = notify.client.post("/api/alerts/webhook", json=_payload(_alert()))
    assert r.status_code == 200 and r.json()["recorded"] == 1
    assert notify.mod._workers == {}
    assert notify.net.requests == []


# ── webhook ──────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_webhook_json_with_bearer_token(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN=TOKEN)
    result = await notify.mod.deliver(_payload(_alert(), _alert("Chatty", "info", gpu="1")))
    assert result["webhook"]["ok"] is True
    [req] = notify.net.requests
    assert str(req.url) == SECRET_URL
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    body = json.loads(req.content)
    assert [a["labels"]["alertname"] for a in body["alerts"]] == ["GPUHighTemperature"]  # info dropped
    assert body["version"] == "4" and body["status"] == "firing"


@pytest.mark.anyio
async def test_webhook_basic_auth(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BASIC_USER="ops", ALERT_WEBHOOK_BASIC_PASSWORD="p:w")
    await notify.mod.deliver(_payload(_alert()))
    [req] = notify.net.requests
    scheme, _, raw = req.headers["authorization"].partition(" ")
    assert scheme == "Basic" and base64.b64decode(raw).decode() == "ops:p:w"


@pytest.mark.anyio
async def test_webhook_without_auth_sends_no_authorization(notify, monkeypatch):
    _webhook_env(monkeypatch)
    await notify.mod.deliver(_payload(_alert()))
    assert "authorization" not in notify.net.requests[0].headers


@pytest.mark.anyio
async def test_webhook_text_format_has_ntfy_headers(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_FORMAT="text")
    await notify.mod.deliver(_payload(_alert()))
    [req] = notify.net.requests
    assert req.headers["title"].startswith("[FIRING:1] GPUHighTemperature")
    assert req.headers["priority"] == "5"
    assert req.headers["content-type"].startswith("text/plain")
    assert "FIRING critical: GPUHighTemperature (gpu 0)" in req.content.decode()


@pytest.mark.parametrize("url,setting,expected", [
    (SECRET_URL, None, "json"),
    (NTFY_URL, None, "text"),
    ("https://ntfy.example.org/topic", None, "text"),         # self-hosted ntfy by name
    ("https://notntfy.example.org/topic", None, "json"),
    (DISCORD_URL, None, "discord"),
    ("https://discordapp.com/api/webhooks/1/t", None, "discord"),
    ("https://discord.com/channels/1/2", None, "json"),          # not a webhook URL
    ("https://evil.example.org/api/webhooks/1/t", None, "json"),
    (SECRET_URL, "ntfy", "text"),
    (SECRET_URL, "discord", "discord"),
    (NTFY_URL, "json", "json"),                                 # explicit setting wins
    (DISCORD_URL, "AUTO", "discord"),
])
def test_webhook_format_is_detected_from_the_url(notify, monkeypatch, url, setting, expected):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    if setting:
        monkeypatch.setenv("ALERT_WEBHOOK_FORMAT", setting)
    assert notify.mod.webhook_config()["format"] == expected


@pytest.mark.anyio
async def test_ntfy_url_alone_sends_text_with_ntfy_headers(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", NTFY_URL)
    result = await notify.mod.deliver(_payload(_alert("NodeDown", "warning")))
    assert result["webhook"]["ok"] is True
    [req] = notify.net.requests
    assert str(req.url) == NTFY_URL
    assert req.headers["title"].startswith("[FIRING:1] NodeDown") and req.headers["priority"] == "3"
    assert req.content.decode().startswith("FIRING warning: NodeDown")


@pytest.mark.anyio
async def test_discord_url_alone_sends_content_without_mentions(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", DISCORD_URL)
    alert = _alert()
    alert["annotations"]["description"] = "@everyone GPU 0 temperature 91C"
    notify.net.responses = [204]                                  # what Discord returns
    result = await notify.mod.deliver(_payload(alert))
    assert result["webhook"]["ok"] is True
    [req] = notify.net.requests
    assert str(req.url) == DISCORD_URL and req.headers["content-type"] == "application/json"
    body = json.loads(req.content)
    assert set(body) == {"content", "allowed_mentions"} and body["allowed_mentions"] == {"parse": []}
    assert body["content"].startswith("**[FIRING:1] GPUHighTemperature**\nFIRING critical: GPUHighTemperature (gpu 0)")


def test_discord_content_is_cut_to_the_message_limit(notify):
    many = [_alert(f"Alert{i:03d}", "critical", gpu=str(i)) for i in range(100)]
    content = notify.mod.build_discord(many)["content"]
    assert len(content) == 2000 and content.endswith("\u2026")      # Discord's own limit
    assert not notify.mod.build_discord(many[:1])["content"].endswith("\u2026")


RUNBOOK = "https://github.com/kovati-project/beta-forge-workstation/blob/main/docs/runbooks/alerts.md#gpuhightemperature"


def test_text_links_the_runbook_of_a_firing_alert(notify):
    alert = _alert()
    alert["annotations"]["runbook_url"] = RUNBOOK
    assert notify.mod.build_text([alert]).splitlines() == [
        "FIRING critical: GPUHighTemperature (gpu 0)",
        "  GPU 0 temperature 91C",
        f"  runbook: {RUNBOOK}",
    ]
    assert f"runbook: {RUNBOOK}" in notify.mod.build_discord([alert])["content"]


@pytest.mark.parametrize("status,url", [
    ("resolved", RUNBOOK),                      # nothing left to do
    ("firing", ""),                             # a rule without the annotation
    ("firing", "javascript:alert(1)"),          # only web links are passed on
])
def test_text_has_no_runbook_line_when_none_applies(notify, status, url):
    alert = _alert(status=status)
    alert["annotations"]["runbook_url"] = url
    assert "runbook" not in notify.mod.build_text([alert])


def test_channels_endpoint_masks_a_discord_url(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", DISCORD_URL)
    r = notify.client.get("/api/alerts/channels")
    hook = r.json()["channels"]["webhook"]
    assert (hook["host"], hook["format"]) == ("discord.com", "discord")
    for secret in ("d1sc0rd-s3cr3t-t0ken", "123456789", "/api/webhooks"):
        assert secret not in r.text


def test_test_endpoint_reaches_discord(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", DISCORD_URL)
    r = notify.client.post("/api/alerts/channels/test")
    assert r.status_code == 200 and r.json()["results"]["webhook"]["ok"] is True
    assert "TestNotification" in json.loads(notify.net.requests[0].content)["content"]


@pytest.mark.anyio
async def test_secrets_from_files_win_over_env(notify, monkeypatch, tmp_path):
    url_file = tmp_path / "url"
    url_file.write_text("https://hooks.example.org/from-file\n")
    tok_file = tmp_path / "tok"
    tok_file.write_text("file-token\n")
    _webhook_env(monkeypatch, ALERT_WEBHOOK_URL_FILE=str(url_file),
                 ALERT_WEBHOOK_BEARER_TOKEN="env-token", ALERT_WEBHOOK_BEARER_TOKEN_FILE=str(tok_file))
    await notify.mod.deliver(_payload(_alert()))
    [req] = notify.net.requests
    assert str(req.url) == "https://hooks.example.org/from-file"
    assert req.headers["authorization"] == "Bearer file-token"


@pytest.mark.anyio
async def test_unreadable_secret_file_disables_the_channel_loudly(notify, monkeypatch, tmp_path):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN_FILE=str(tmp_path / "missing"))
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["ok"] is False
    assert "not readable" in result["webhook"]["error"]
    assert notify.net.requests == []     # never sent without the credentials the operator asked for


@pytest.mark.anyio
async def test_an_unreadable_secret_file_is_reported_by_its_error_type_only(notify, monkeypatch, tmp_path):
    missing = tmp_path / "kovati-secret-dir" / "token"
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN_FILE=str(missing))
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["error"] == \
        "not configured: ALERT_WEBHOOK_BEARER_TOKEN_FILE is not readable (FileNotFoundError)"
    assert "kovati-secret-dir" not in notify.mod.channel_states()["webhook"]["error"]


@pytest.mark.parametrize("env,fragment", [
    ({"ALERT_WEBHOOK_URL": "ftp://x/y"}, "http(s)"),
    ({"ALERT_WEBHOOK_BEARER_TOKEN": "t", "ALERT_WEBHOOK_BASIC_USER": "u", "ALERT_WEBHOOK_BASIC_PASSWORD": "p"}, "not both"),
    ({"ALERT_WEBHOOK_BEARER_TOKEN": "t", "ALERT_WEBHOOK_BASIC_PASSWORD": "p"}, "not both"),
    ({"ALERT_WEBHOOK_BASIC_USER": "u"}, "together"),
    ({"ALERT_WEBHOOK_FORMAT": "xml"}, "must be one of auto, json, text, ntfy, discord"),
])
@pytest.mark.anyio
async def test_webhook_misconfiguration_is_reported_not_sent(notify, monkeypatch, env, fragment):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", SECRET_URL)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["ok"] is False and fragment in result["webhook"]["error"]
    assert notify.net.requests == []


@pytest.mark.anyio
async def test_an_unexpected_send_error_is_given_by_its_type_only_and_not_retried(notify, monkeypatch):
    _webhook_env(monkeypatch)
    tries = []

    def broken(request):
        tries.append(request)
        raise ValueError(f"cannot send to {request.url}")
    notify.net.handler = broken
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["error"] == "ValueError" and len(tries) == 1


@pytest.mark.anyio
async def test_transient_failure_is_retried(notify, monkeypatch):
    _webhook_env(monkeypatch)
    notify.net.responses = [503, 429]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["ok"] is True
    assert len(notify.net.requests) == 3


@pytest.mark.anyio
async def test_permanent_failure_is_not_retried_and_leaks_nothing(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN=TOKEN)
    notify.net.responses = [401]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"] == {"ok": False, "at": result["webhook"]["at"], "error": "HTTP 401"}
    assert len(notify.net.requests) == 1
    shown = json.dumps(notify.mod.channel_states()) + json.dumps(list(notify.activity.activity_log))
    assert "kovati-s3cr3t-topic" not in shown and TOKEN not in shown
    assert any("webhook notification failed: HTTP 401" in e["detail"] for e in notify.activity.activity_log)


@pytest.mark.anyio
async def test_connection_error_never_raises_or_leaks_url(notify, monkeypatch):
    _webhook_env(monkeypatch)

    def boom(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")
    notify.net.handler = boom
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["ok"] is False
    assert result["webhook"]["error"] == "ConnectError"
    assert "kovati-s3cr3t-topic" not in json.dumps(result)


# ── filters ──────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_info_alerts_stay_in_app(notify, monkeypatch):
    _webhook_env(monkeypatch)
    assert await notify.mod.deliver(_payload(_alert("GPUPressure", "info"))) == {}
    assert notify.net.requests == []


@pytest.mark.anyio
async def test_min_severity_critical(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_NOTIFY_MIN_SEVERITY="critical")
    assert await notify.mod.deliver(_payload(_alert("X", "warning"))) == {}
    assert (await notify.mod.deliver(_payload(_alert("Y", "critical"))))["webhook"]["ok"]


@pytest.mark.anyio
async def test_resolved_can_be_turned_off(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_NOTIFY_RESOLVED="false")
    assert await notify.mod.deliver(_payload(_alert(status="resolved"))) == {}
    await notify.mod.deliver(_payload(_alert(status="resolved"), _alert("Other", "warning")))
    body = json.loads(notify.net.requests[0].content)
    assert [a["labels"]["alertname"] for a in body["alerts"]] == ["Other"]


@pytest.mark.anyio
async def test_resolved_is_sent_by_default(notify, monkeypatch):
    _webhook_env(monkeypatch)
    await notify.mod.deliver(_payload(_alert(status="resolved")))
    assert json.loads(notify.net.requests[0].content)["status"] == "resolved"


# ── email ────────────────────────────────────────────────────────────────────

def _verifies_the_server(conn):
    assert conn["tls"].verify_mode == ssl.CERT_REQUIRED and conn["tls"].check_hostname
    assert conn["timeout"] > 0                 # a silent server does not hold the send for ever


@pytest.mark.anyio
async def test_email_starttls_with_login(notify, monkeypatch):
    _email_env(monkeypatch, ALERT_SMTP_USER="alerts@example.org", ALERT_SMTP_PASSWORD=SMTP_PASSWORD)
    result = await notify.mod.deliver(_payload(_alert(), _alert(gpu="1")))
    assert result["email"]["ok"] is True
    [conn] = notify.net.smtp
    assert (conn["host"], conn["port"], conn["ssl"], conn["starttls"]) == ("smtp.example.org", 587, False, True)
    assert conn["login"] == ("alerts@example.org", SMTP_PASSWORD)
    _verifies_the_server(conn)
    [msg] = conn["messages"]
    assert msg["To"] == "me@example.org, you@example.org"
    assert msg["From"] == "alerts@example.org"
    assert msg["Subject"] == "[FIRING:2] GPUHighTemperature"
    assert "GPU 1 temperature 91C" in msg.get_content()


@pytest.mark.anyio
async def test_email_ssl_uses_smtp_ssl_and_port_465(notify, monkeypatch):
    _email_env(monkeypatch, ALERT_SMTP_SECURITY="SSL", ALERT_EMAIL_FROM="kovati@example.org")
    await notify.mod.deliver(_payload(_alert()))
    [conn] = notify.net.smtp
    assert (conn["ssl"], conn["port"], conn["login"], conn["starttls"]) == (True, 465, None, False)
    _verifies_the_server(conn)
    assert conn["messages"][0]["From"] == "kovati@example.org"


@pytest.mark.anyio
async def test_email_subject_cannot_be_header_injected(notify, monkeypatch):
    _email_env(monkeypatch)
    evil = _alert(name="Evil\r\nBcc: attacker@example.org")
    await notify.mod.deliver(_payload(evil))
    msg = notify.net.smtp[0]["messages"][0]
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None


@pytest.mark.parametrize("env,fragment", [
    ({"ALERT_SMTP_USER": "u", "ALERT_SMTP_PASSWORD": "p", "ALERT_SMTP_SECURITY": "none"}, "without TLS"),
    ({"ALERT_SMTP_USER": "u"}, "together"),
    ({"ALERT_SMTP_SECURITY": "tls13"}, "starttls, ssl or none"),
    ({"ALERT_SMTP_PORT": "abc"}, "not a number"),
    ({"ALERT_EMAIL_TO": "not-an-address"}, "invalid address"),
    ({"ALERT_EMAIL_TO": "Me <me@example.org>"}, "invalid address"),
])
@pytest.mark.anyio
async def test_email_misconfiguration_is_reported_not_sent(notify, monkeypatch, env, fragment):
    _email_env(monkeypatch)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is False and fragment in result["email"]["error"]
    assert notify.net.smtp == []


@pytest.mark.parametrize("name,value", [("ALERT_EMAIL_TO", "me@example.org"),
                                        ("ALERT_SMTP_HOST", "smtp.example.org")])
@pytest.mark.anyio
async def test_email_needs_both_recipient_and_host(notify, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    result = await notify.mod.deliver(_payload(_alert()))
    assert "must both be set" in result["email"]["error"]


@pytest.mark.anyio
async def test_email_auth_failure_not_retried(notify, monkeypatch):
    _email_env(monkeypatch, ALERT_SMTP_USER="u@example.org", ALERT_SMTP_PASSWORD=SMTP_PASSWORD)
    notify.net.smtp_errors = [smtplib.SMTPAuthenticationError(535, b"bad credentials " + SMTP_PASSWORD.encode())]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["error"] == "SMTP 535"
    assert len(notify.net.smtp) == 1


@pytest.mark.anyio
async def test_email_temporary_failure_is_retried(notify, monkeypatch):
    _email_env(monkeypatch)
    notify.net.smtp_errors = [smtplib.SMTPResponseException(421, b"try later"),
                              smtplib.SMTPServerDisconnected("gone")]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is True
    assert len(notify.net.smtp) == 3


ME, YOU = "me@example.org", "you@example.org"


def _sent_to(notify):
    return [conn["to"] for conn in notify.net.smtp]


@pytest.mark.anyio
async def test_email_refused_for_some_is_a_failure_with_the_number(notify, monkeypatch, caplog):
    _email_env(monkeypatch)
    notify.net.smtp_refusals = [{YOU: (550, b"no such user you@example.org")}]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is False
    assert result["email"]["error"] == "1 of 2 recipients not reached (SMTP 550)"
    assert _sent_to(notify) == [[ME, YOU]]              # refused for good: no retry
    logged = caplog.text + str(list(notify.activity.activity_log))
    assert "1 of 2 recipients" in logged and "you@" not in logged


@pytest.mark.anyio
async def test_email_retry_goes_only_to_those_without_the_mail(notify, monkeypatch):
    _email_env(monkeypatch)
    notify.net.smtp_refusals = [{YOU: (451, b"greylisted")}]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is True
    assert _sent_to(notify) == [[ME, YOU], [YOU]]
    assert notify.net.smtp[1]["messages"][0]["To"] == f"{ME}, {YOU}"


@pytest.mark.anyio
async def test_email_refusal_for_good_is_remembered_over_the_retry(notify, monkeypatch):
    _email_env(monkeypatch)
    notify.net.smtp_refusals = [{ME: (550, b"no"), YOU: (451, b"later")}]
    result = await notify.mod.deliver(_payload(_alert()))
    assert _sent_to(notify) == [[ME, YOU], [YOU]]
    assert result["email"]["error"] == "1 of 2 recipients not reached (SMTP 550)"


@pytest.mark.anyio
@pytest.mark.parametrize("answers, tries, error", [
    ({ME: (451, b"x"), YOU: (452, b"x")}, 3, "2 of 2 recipients not reached (SMTP 451, SMTP 452)"),
    ({ME: (550, b"x"), YOU: (550, b"x")}, 1, "2 of 2 recipients not reached (SMTP 550)"),
    # 421: smtplib gives up at once, and the answer lists only the addresses tried so far
    ({ME: (421, b"x")}, 3, "2 of 2 recipients not reached (SMTP 421)"),
    ({ME: (500, b"x"), YOU: (500, b"x")}, 1, "2 of 2 recipients not reached (SMTP 500)"),
])
async def test_email_refused_for_all(notify, monkeypatch, answers, tries, error):
    _email_env(monkeypatch)
    notify.net.smtp_errors = [smtplib.SMTPRecipientsRefused(answers) for _ in range(3)]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is False and result["email"]["error"] == error
    assert _sent_to(notify) == [[ME, YOU]] * tries


@pytest.mark.anyio
@pytest.mark.parametrize("answer", [421, 250, None, "reset"])
async def test_email_trouble_at_quit_does_not_send_it_again(notify, monkeypatch, answer):
    _email_env(monkeypatch)
    notify.net.quit_answer = answer
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is True
    assert len(notify.net.smtp) == 1


@pytest.mark.anyio
async def test_email_refused_for_good_on_the_retry_keeps_the_number(notify, monkeypatch):
    _email_env(monkeypatch)
    answers = [{YOU: (451, b"later")}, smtplib.SMTPDataError(554, b"no")]

    def send(cfg, subject, body, to):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(notify.mod, "_send_email_blocking", send)
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["error"] == "1 of 2 recipients not reached (SMTP 554)"


@pytest.mark.anyio
async def test_email_address_given_twice_is_used_once(notify, monkeypatch):
    _email_env(monkeypatch, ALERT_EMAIL_TO=f"{ME},{YOU}, {ME}")
    await notify.mod.deliver(_payload(_alert()))
    assert _sent_to(notify) == [[ME, YOU]]


@pytest.mark.anyio
async def test_email_other_failure_on_the_retry_keeps_the_number(notify, monkeypatch):
    _email_env(monkeypatch)
    calls = []

    def send(cfg, subject, body, to):
        calls.append(to)
        if len(calls) == 1:
            return {YOU: (451, b"later")}
        raise ConnectionRefusedError("smtp.example.org")
    monkeypatch.setattr(notify.mod, "_send_email_blocking", send)
    result = await notify.mod.deliver(_payload(_alert()))
    assert calls == [[ME, YOU], [YOU], [YOU]]
    assert result["email"]["error"] == "1 of 2 recipients not reached (ConnectionRefusedError)"
    # The next notification starts with everybody again.
    calls.clear()
    monkeypatch.setattr(notify.mod, "_send_email_blocking", lambda cfg, s, b, to: calls.append(to) or {})
    assert (await notify.mod.deliver(_payload(_alert())))["email"]["ok"] is True
    assert calls == [[ME, YOU]]


@pytest.mark.anyio
async def test_one_channel_failing_does_not_stop_the_other(notify, monkeypatch):
    _webhook_env(monkeypatch)
    _email_env(monkeypatch)
    notify.net.responses = [500, 500, 500]
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["ok"] is False and result["email"]["ok"] is True
    events = [e["detail"] for e in notify.activity.activity_log]
    assert events == ["webhook notification failed: HTTP 500"]     # nothing about the sent mail


@pytest.mark.anyio
async def test_email_without_tls_and_without_a_login(notify, monkeypatch):
    """A relay on the local network."""
    _email_env(monkeypatch, ALERT_SMTP_SECURITY="none")
    assert (await notify.mod.deliver(_payload(_alert())))["email"]["ok"] is True
    [conn] = notify.net.smtp
    assert (conn["ssl"], conn["starttls"], conn["login"], conn["port"]) == (False, False, None, 587)


@pytest.mark.anyio
async def test_a_login_name_that_is_no_address_is_not_the_sender(notify, monkeypatch):
    monkeypatch.setattr(notify.mod.socket, "gethostname", lambda: "workstation")
    _email_env(monkeypatch, ALERT_SMTP_USER="apikey", ALERT_SMTP_PASSWORD=SMTP_PASSWORD)
    await notify.mod.deliver(_payload(_alert()))
    assert notify.net.smtp[0]["messages"][0]["From"] == "alerts@workstation"


@pytest.mark.parametrize("error,tries", [
    (smtplib.SMTPDataError(400, b"x"), 3),
    (smtplib.SMTPDataError(500, b"x"), 1),
    (smtplib.SMTPNotSupportedError("AUTH"), 1),
    (ValueError("x"), 1),                        # nothing smtplib documents
], ids=["400", "500", "not supported", "unexpected"])
@pytest.mark.anyio
async def test_what_is_worth_a_second_attempt(notify, monkeypatch, error, tries):
    _email_env(monkeypatch)
    notify.net.smtp_errors = [error] * 3
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is False and len(notify.net.smtp) == tries


@pytest.mark.parametrize("status,tries", [(302, 1), (500, 3)])
@pytest.mark.anyio
async def test_a_webhook_answer_that_is_no_success(notify, monkeypatch, status, tries):
    """A redirect is not followed: it counts as not delivered."""
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN=TOKEN)
    def answer(request):
        notify.net.requests.append(request)
        return httpx.Response(status, headers={"location": "https://other.example/"})
    notify.net.handler = answer
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["webhook"]["error"] == f"HTTP {status}"
    assert [str(r.url) for r in notify.net.requests] == [SECRET_URL] * tries


@pytest.mark.anyio
async def test_attempts_are_spaced_out(notify, monkeypatch):
    _webhook_env(monkeypatch)
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)
    monkeypatch.setattr(notify.mod, "_sleep", sleep)
    notify.net.responses = [503, 503, 503]
    await notify.mod.deliver(_payload(_alert()))
    assert len(pauses) == 2 and 0 < pauses[0] < pauses[1]     # none after the last attempt


@pytest.mark.anyio
async def test_a_misconfigured_channel_does_not_stop_the_other(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "ftp://x/y")
    _email_env(monkeypatch)
    result = await notify.mod.deliver(_payload(_alert()))
    assert result["email"]["ok"] is True and result["webhook"]["ok"] is False
    seen = notify.mod.channel_states()["webhook"]["last_result"]
    assert seen == result["webhook"] and seen["at"].endswith("Z")


@pytest.mark.parametrize("url", [SECRET_URL, "ftp://x/y"], ids=["configured", "misconfigured"])
@pytest.mark.anyio
async def test_a_scheduled_notification_is_delivered(notify, monkeypatch, url):
    """What the Alertmanager webhook calls; a broken setting is recorded too."""
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    notify.mod.schedule(_payload(_alert()))
    while not notify.mod.channel_states()["webhook"]["last_result"]:
        await asyncio.sleep(0)
    await notify.mod.stop()
    assert notify.mod.channel_states()["webhook"]["last_result"]["ok"] is (url == SECRET_URL)
    assert len(notify.net.requests) == (url == SECRET_URL)


# ── what gets sent ───────────────────────────────────────────────────────────

def test_a_severity_floor_that_is_no_severity_does_not_silence_alerts(notify, monkeypatch):
    monkeypatch.setenv("ALERT_NOTIFY_MIN_SEVERITY", "CRITICAL")
    assert notify.mod.min_severity() == "critical"
    monkeypatch.setenv("ALERT_NOTIFY_MIN_SEVERITY", "criticl")
    assert notify.mod.min_severity() == "warning"
    assert notify.mod.select_alerts(_payload(_alert()))


@pytest.mark.parametrize("severity, floor, sent", [
    ("page", "warning", True), ("page", "critical", True), ("error", "info", True),
    ("CRITICAL", "critical", True), (" Warning \t", "warning", True),
    (" INFO ", "warning", False), ("warning", "critical", False),
    ("warn", "warning", True), (" WARN ", "critical", False), ("Crit", "critical", True),
    # no label, or an empty one, is a warning
    (None, "warning", True), ("", "warning", True), ("  ", "warning", True), (None, "critical", False),
])
def test_which_severities_leave_the_box(notify, monkeypatch, severity, floor, sent):
    monkeypatch.setenv("ALERT_NOTIFY_MIN_SEVERITY", floor)
    alert = _alert()
    if severity is None:
        del alert["labels"]["severity"]
    else:
        alert["labels"]["severity"] = severity
    assert bool(notify.mod.select_alerts(_payload(alert))) is sent


@pytest.mark.parametrize("severities, priority, heads", [
    (("warning", "page"), "5", ["warning", "page"]),
    ((" Critical ",), "5", ["critical"]),
    ((None,), "3", ["warning"]),
    (("warn",), "3", ["warning"]),
    (("warn", "crit"), "5", ["warning", "critical"]),
])
def test_an_unknown_severity_is_not_sent_at_low_priority(notify, monkeypatch, severities, priority, heads):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", NTFY_URL)
    alerts = [_alert(f"A{n}", severity) for n, severity in enumerate(severities)]
    for alert in alerts:
        if alert["labels"]["severity"] is None:
            del alert["labels"]["severity"]
    asyncio.run(notify.mod.deliver(_payload(*alerts)))
    [request] = notify.net.requests
    assert request.headers["priority"] == priority
    text = request.content.decode()
    assert [line.split()[1].rstrip(":") for line in text.splitlines() if line.startswith("FIRING")] == heads


def test_history_and_the_live_list_read_the_severity_the_same_way(notify, stub_alertmanager, monkeypatch):
    bare, loud = _alert("Bare"), _alert("Loud", " Page ")
    del bare["labels"]["severity"]
    notify.client.post("/api/alerts/webhook", json=_payload(bare, loud))
    recorded = notify.client.get("/api/alerts/history").json()["alerts"]
    assert {r["name"]: r["severity"] for r in recorded} == {"Bare": "warning", "Loud": "page"}
    monkeypatch.setattr(sys.modules[__name__], "AM_ALERTS",
                        [{"labels": alert["labels"]} for alert in (bare, loud)])
    assert [a["severity"] for a in notify.client.get("/api/alerts").json()] == ["warning", "page"]


def test_the_ways_to_say_yes_keep_resolved_alerts_on(notify, monkeypatch):
    for value, kept in [("1", True), ("yes", True), ("on", True), ("TRUE", True),
                        ("False", False), ("0", False)]:
        monkeypatch.setenv("ALERT_NOTIFY_RESOLVED", value)
        assert notify.mod.send_resolved() is kept, value


def test_the_priority_is_that_of_the_worst_alert(notify, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", NTFY_URL)
    asyncio.run(notify.mod.deliver(_payload(
        _alert("A", "warning"), _alert("B", "critical"), _alert("C", "warning"))))
    assert notify.net.requests[0].headers["priority"] == "5"


def test_text_names_the_place_and_copes_with_missing_annotations(notify):
    resolved = _alert(status="resolved")
    resolved["labels"] = {"alertname": "NodeDown", "severity": "critical", "instance": "node:9100"}
    resolved["annotations"] = {"summary": "node gone"}
    bare = {"status": "resolved", "labels": {"alertname": "Bare", "severity": "warning"}}
    assert notify.mod.build_text([resolved, bare]).splitlines() == [
        "RESOLVED critical: NodeDown (node:9100)", "  node gone", "RESOLVED warning: Bare"]
    assert notify.mod.build_title([resolved, bare]) == "[RESOLVED:2] Bare, NodeDown"
    lan = _alert()
    lan["annotations"]["runbook_url"] = "http://wiki.lan/gpu"
    assert "  runbook: http://wiki.lan/gpu" in notify.mod.build_text([lan])
    assert notify.mod.build_title([_alert("a\x00b\x1bc")]) == "[FIRING:1] a b c"


def test_json_status_is_that_of_the_alerts_sent(notify):
    """The firing info alert is below the floor, so what goes out is all resolved."""
    payload = _payload(_alert(status="resolved"), _alert("Chatty", "info"))
    assert payload["status"] == "firing"
    kept = notify.mod.select_alerts(payload)
    assert notify.mod.build_json(payload, kept)["status"] == "resolved"


# ── API surface ──────────────────────────────────────────────────────────────

def test_alertmanager_webhook_forwards_without_waiting_and_still_records(notify, monkeypatch):
    _webhook_env(monkeypatch)
    seen = []
    monkeypatch.setattr(notify.mod, "schedule", lambda payload: seen.append(payload))
    r = notify.client.post("/api/alerts/webhook", json=_payload(_alert()))
    assert r.status_code == 200 and r.json() == {"status": "ok", "recorded": 1}
    assert [a["labels"]["alertname"] for a in seen[0]["alerts"]] == ["GPUHighTemperature"]
    assert notify.client.get("/api/alerts/history").json()["alerts"][0]["name"] == "GPUHighTemperature"


def test_alertmanager_webhook_end_to_end_delivery(notify, monkeypatch):
    """Through the real route and scheduler: the webhook channel receives the alert."""
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN=TOKEN)
    r = notify.client.post("/api/alerts/webhook", json=_payload(_alert()))
    assert r.status_code == 200
    # TestClient runs the app on its own loop and may stop it before the
    # background task finishes; drive the same delivery deterministically.
    import asyncio
    asyncio.run(notify.mod.deliver(_payload(_alert())))
    assert any(req.headers.get("authorization") == f"Bearer {TOKEN}" for req in notify.net.requests)


def test_channels_endpoint_reports_state_without_secrets(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_WEBHOOK_BEARER_TOKEN=TOKEN)
    _email_env(monkeypatch, ALERT_SMTP_USER="u@example.org", ALERT_SMTP_PASSWORD=SMTP_PASSWORD)
    r = notify.client.get("/api/alerts/channels")
    body = r.json()["channels"]
    assert body["webhook"] == {"enabled": True, "error": None, "last_result": None, "host": "hooks.example.org",
                               "scheme": "https", "auth": "bearer", "format": "json"}
    assert body["email"] == {"enabled": True, "error": None, "last_result": None, "recipients": 2,
                             "smtp_host": "smtp.example.org", "port": 587, "security": "starttls",
                             "auth": True}
    for secret in (TOKEN, SMTP_PASSWORD, "kovati-s3cr3t-topic", "me@example.org"):
        assert secret not in r.text


def test_channels_endpoint_gives_up_on_a_secret_file_that_does_not_answer(
        notify, monkeypatch, caplog):
    release, threads = threading.Event(), []

    def hang(name):
        threads.append(threading.current_thread().name)
        release.wait(5)     # only a broken build waits this out
        return ""
    monkeypatch.setattr(notify.mod, "_secret", hang)
    monkeypatch.setattr(notify.mod, "CONFIG_READ_TIMEOUT_S", 0.05, raising=False)
    monkeypatch.setattr(log_limit, "_warned", {})
    try:
        answers = [notify.client.get("/api/alerts/channels") for _ in range(3)]
    finally:
        release.set()
    assert [r.status_code for r in answers] == [503] * 3
    assert answers[0].json()["detail"]["message"] == (
        "The alert channel settings could not be read in time; see the loadout-manager log")
    # not asyncio's pool, which the other requests need
    assert threads and all(name.startswith("alert-channels") for name in threads)
    assert len([r for r in caplog.records if "were not read within" in r.getMessage()]) == 1


def test_test_endpoint_sends_once_to_each_enabled_channel(notify, monkeypatch):
    _webhook_env(monkeypatch, ALERT_NOTIFY_MIN_SEVERITY="critical")   # the test message ignores the floor
    _email_env(monkeypatch)
    r = notify.client.post("/api/alerts/channels/test")
    assert r.status_code == 200
    assert {k: v["ok"] for k, v in r.json()["results"].items()} == {"webhook": True, "email": True}
    [alert] = json.loads(notify.net.requests[0].content)["alerts"]       # once, not twice
    assert alert["labels"]["alertname"] == "TestNotification"
    # last result is visible afterwards
    assert notify.client.get("/api/alerts/channels").json()["channels"]["webhook"]["last_result"]["ok"] is True


def test_test_endpoint_reports_failure_after_a_single_attempt(notify, monkeypatch):
    _webhook_env(monkeypatch)
    notify.net.responses = [503]
    r = notify.client.post("/api/alerts/channels/test")
    assert r.status_code == 200
    assert r.json()["results"]["webhook"]["error"] == "HTTP 503"
    assert len(notify.net.requests) == 1


# ── GET /api/alerts: pull current alerts over the workstation's own API ──────

AM_ALERTS = [{
    "labels": {"alertname": "GPUCriticalTemperature", "severity": "critical", "instance": "dcgm:9400", "gpu": "2"},
    "annotations": {"summary": "GPU 2 CRITICAL temperature"},
    "startsAt": "2026-11-28T10:00:00Z",
}]


@pytest.fixture
def stub_alertmanager(notify):
    return notify.net.am_requests


def test_get_alerts_proxies_active_alertmanager_alerts(notify, stub_alertmanager):
    r = notify.client.get("/api/alerts")
    assert r.status_code == 200
    assert r.json() == [{"name": "GPUCriticalTemperature", "severity": "critical",
                         "summary": "GPU 2 CRITICAL temperature", "description": "GPU 2 CRITICAL temperature",
                         "instance": "dcgm:9400", "starts_at": "2026-11-28T10:00:00Z",
                         "source": "alertmanager"}]
    [req] = stub_alertmanager
    assert req.url.path == "/api/v2/alerts"
    assert dict(req.url.params) == {"active": "true", "silenced": "false", "inhibited": "false"}


def _key(monkeypatch, tmp_path):
    from api import access, keys
    monkeypatch.setattr(keys, "KEYS_FILE", str(tmp_path / "api_keys.json"))
    monkeypatch.setattr(access, "ENV_FILE", tmp_path / ".env")
    raw = f"{keys.KEY_PREFIX}test-alerts-0123456789abcdef"
    store = keys._load_keys()
    store["ci"] = {"hash": keys._hash(raw), "prefix": raw[:10], "created": "2026-01-01T00:00:00Z", "last_used": None}
    keys._save_keys(store)
    return raw


def test_get_alerts_needs_an_api_key_when_enforcement_is_on(notify, stub_alertmanager, monkeypatch, tmp_path):
    raw = _key(monkeypatch, tmp_path)
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    anonymous = TestClient(notify.lm.main.app, client=(LAN_IP, 50000))
    for path in ("/api/alerts", "/api/alerts/history", "/api/alerts/channels"):
        assert anonymous.get(path).status_code == 401, path
    assert stub_alertmanager == []                        # never reached the upstream
    ok = anonymous.get("/api/alerts", headers={"Authorization": f"Bearer {raw}"})
    assert ok.status_code == 200 and ok.json()[0]["name"] == "GPUCriticalTemperature"
    assert anonymous.get("/api/alerts", headers={"X-API-Key": raw}).status_code == 200
    # the Alertmanager webhook stays open: it cannot present a key
    assert anonymous.post("/api/alerts/webhook", json=_payload()).status_code == 200


def test_get_alerts_falls_back_to_recorded_alerts_when_alertmanager_is_down(notify, monkeypatch):
    async def down():
        return None
    monkeypatch.setattr(notify.alerts, "_fetch_alertmanager", down)
    notify.client.post("/api/alerts/webhook", json=_payload(_alert()))
    assert [a["name"] for a in notify.client.get("/api/alerts").json()] == ["GPUHighTemperature"]


# ── wiring ───────────────────────────────────────────────────────────────────

def test_compose_and_env_example_cover_every_setting():
    """Every ALERT_* variable api/notify.py documents is passed to the container
    (empty by default) and listed in docker/.env.example."""
    import re
    from pathlib import Path
    import yaml
    repo = Path(__file__).resolve().parents[2]
    source = (repo / "loadout-manager" / "api" / "notify.py").read_text()
    used = set(re.findall(r'"(ALERT_[A-Z_]+?)(?:_FILE)?"', source))
    used |= {m for m in re.findall(r"\b(ALERT_[A-Z_]+)\b", source.split('"""', 2)[1]) if not m.endswith("_FILE")}
    env = yaml.safe_load((repo / "docker" / "compose.loadout.yml").read_text())["services"]["loadout-manager"]["environment"]
    passed = {e.split("=", 1)[0]: e.split("=", 1)[1] for e in env if e.startswith("ALERT_")}
    example = (repo / "docker" / ".env.example").read_text()
    assert used, "no settings found"
    for name in sorted(used):
        assert passed.get(name) == "${%s:-}" % name, name          # empty default: off
        assert re.search(r"^# %s=$" % name, example, re.M), name     # commented out, never a value
    for name in ("ALERT_WEBHOOK_URL_FILE", "ALERT_WEBHOOK_BEARER_TOKEN_FILE",
                 "ALERT_WEBHOOK_BASIC_PASSWORD_FILE", "ALERT_SMTP_PASSWORD_FILE"):
        assert passed.get(name) == "${%s:-}" % name, name
