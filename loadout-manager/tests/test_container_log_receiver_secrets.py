"""Alertmanager's container log quotes receiver URLs, whose secrets are in the
path (a Slack webhook, an ntfy topic) or the userinfo. None of them is a value
of docker/.env. All values here are fake and carry the marker "9f3a"."""

import pytest
import yaml

from test_logs_and_storage_summary import (  # noqa: F401
    _no_leaked_stream_slots, _wait_streams_drained)
from test_service_gates_and_storage_delete import FakeContainer

SLACK = "https://hooks.slack.example/services/T000/B000/XyZslack9f3a"
NTFY = "https://ntfy.example.com/alerts9f3a"
BASIC = "https://bob:pass-9f3a@gw.example.com/in"
STOCK = "http://loadout-manager:8800/api/alerts/webhook"
CONFIG = {
    "global": {"smtp_auth_password": "smtp-9f3a"},
    "receivers": [{
        "name": "r",
        "webhook_configs": [{"url": STOCK}, {"url": NTFY}, {"url": BASIC}],
        "slack_configs": [{"api_url": SLACK}],
        "pagerduty_configs": [{"routing_key": "routing-9f3a"}],
    }],
}
LINES = [
    f'level=error err="Post \\"{SLACK}\\": context deadline exceeded"',
    f"notify failed url={NTFY}: 429",
    f"unsupported URL {BASIC}",
    "unknown topic alerts9f3a; path /services/T000/B000/XyZslack9f3a; bob:pass-9f3a",
    "bad routing-9f3a, smtp-9f3a",
    "Post https://removed.example.com/hook/old-9f3a?k=q-9f3a failed",     # not in the config
    'integration=webhook[0] msg="webhook ok" REAL-REASON',
]
STAMP = "2026-12-25T10:00:00.123456789Z "


class Logs(FakeContainer):
    def __init__(self, name="alertmanager", status="exited"):
        super().__init__(name, status)

    def start(self):
        self.status = "exited"

    def logs(self, tail=200, timestamps=False, stream=False, **kw):
        text = "".join((STAMP if timestamps else "") + line + "\n" for line in LINES)
        if stream:
            return iter(line.encode() for line in text.splitlines(keepends=True))
        return text.encode()


@pytest.fixture
def am_log(api, monkeypatch, tmp_path):
    from api import operations, services
    path = tmp_path / "alertmanager.yml"
    path.write_text(yaml.safe_dump(CONFIG))
    monkeypatch.setattr(operations, "ALERTMANAGER_CONFIG", str(path))
    monkeypatch.setattr(services, "_get_container", lambda name: Logs())
    api.path = path
    return api


def _clean(text):
    assert "9f3a" not in text
    assert "REAL-REASON" in text
    assert "https://hooks.slack.example/••••••" in text
    assert "webhook[0]" in text and "webhook ok" in text


def _get(api, url, **params):
    r = api.client.get(url, params=params)
    assert r.status_code == 200, r.text
    return r


def test_logs(am_log):
    lines = _get(am_log, "/api/services/alertmanager/logs").json()["logs"]
    _clean("\n".join(lines))
    assert len(lines) == len(LINES)
    assert all(line.startswith(STAMP) for line in lines)


def test_download(am_log):
    text = _get(am_log, "/api/services/alertmanager/logs", download=1).text
    _clean(text)
    assert text.count("\n") == len(LINES)


def test_stream(am_log):
    text = _get(am_log, "/api/services/alertmanager/logs/stream").text
    _clean(text)
    _wait_streams_drained()


def test_operations_logs(am_log, monkeypatch):
    from api import runtime

    async def raw(container, tail):
        return Logs().logs(timestamps=True)

    monkeypatch.setattr(runtime, "container_logs", raw)
    _clean(_get(am_log, "/api/operations/logs", service="alertmanager").text)


def test_a_changed_config_is_picked_up(am_log):
    am_log.path.write_text(yaml.safe_dump({"receivers": []}))
    assert "smtp-9f3a" in _get(am_log, "/api/services/alertmanager/logs").text
    am_log.path.write_text(yaml.safe_dump(CONFIG))
    _clean(_get(am_log, "/api/services/alertmanager/logs").text)


@pytest.mark.parametrize("broken", [None, f'receivers:\n- url: "{SLACK}" oops\n'])
def test_urls_are_masked_without_a_readable_config(am_log, caplog, broken):
    if broken is None:
        am_log.path.unlink()
    else:
        am_log.path.write_text(broken)
    text = _get(am_log, "/api/services/alertmanager/logs").text
    assert "XyZslack9f3a: context" not in text and SLACK not in text
    assert "https://ntfy.example.com/••••••" in text
    assert "9f3a" not in caplog.text


def test_prometheus_urls_are_masked(api, tmp_path):
    from api import receiver_mask
    redact = receiver_mask.log_redactor("prometheus", str(tmp_path / "none"))
    assert (redact(f"{STAMP}url=https://mimir.example.com/push/tok-9f3a err=x\n")
            == f"{STAMP}url=https://mimir.example.com/•••••• err=x\n")


def test_other_containers_keep_their_urls(api, tmp_path):
    from api import receiver_mask
    redact = receiver_mask.log_redactor("qdrant", str(tmp_path / "none"))
    assert redact("GET http://qdrant:6333/collections\n") == "GET http://qdrant:6333/collections\n"


@pytest.mark.parametrize("url,word,blanked", [
    (STOCK, "webhook", False),
    ("https://h.example/api/hooks/topicname", "topicname", False),
    ("https://h.example/api/hooks/a-long-plain-topic", "a-long-plain-topic", True),
    ("https://h.example/api/hooks/t0pic", "t0pic", True),
    ("https://ntfy.example.com/mytopic", "mytopic", True),        # the whole path
])
def test_which_last_segments_are_tokens(api, url, word, blanked):
    from api import receiver_mask
    scrub = receiver_mask.scrubber({"receivers": [{"webhook_configs": [{"url": url}]}]})
    assert scrub(f"topic {word} refused") == f"topic {'***' if blanked else word} refused"
