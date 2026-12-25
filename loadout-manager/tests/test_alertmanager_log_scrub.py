"""What the log holds when Alertmanager rejects a reload, or the config cannot
be parsed: both messages can quote the config. All values here are fake and
carry the marker "9f3a"."""

import logging

import httpx
import pytest
import yaml

from test_mutating_endpoints import am, FakeAlertmanager, GOOD_ROUTE  # noqa: F401  (fixture)

HOOK = "https://ntfy.example.com/hooks/topic-9f3a?auth=query-9f3a"
BASIC = "https://bob:pass-9f3a@gw.example.com/in"
SLACK = "https://hooks.slack.example/services/T000/B000/slack-9f3a"
RECEIVER = {
    "name": "secret",
    "webhook_configs": [
        {"url": HOOK, "http_config": {"http_headers": {"X-Api": {"values": ["header-9f3a"]}}}},
        {"url": BASIC, "http_config": {"basic_auth": {"username": "u", "password": "basic-9f3a"}}}],
    "slack_configs": [{"api_url": SLACK}],
    "pagerduty_configs": [{"routing_key": "routing-9f3a"}],
    "opsgenie_configs": [{"api_key": "opsgenie-9f3a"}],
}

QUOTED = [
    f'Post "{HOOK}": dial tcp: no such host',
    f"unsupported URL {BASIC}",
    f'Post \\"{SLACK}\\": context deadline exceeded',
    "bad userinfo bob:pass-9f3a",
    "no route for path /services/T000/B000/slack-9f3a",
    "unknown topic topic-9f3a, auth=query-9f3a",
    "header-9f3a basic-9f3a routing-9f3a opsgenie-9f3a",
    "yaml: unmarshal errors: cannot unmarshal !!str `routing...` into int",
    # not in the config: only the URL rules can know these
    "Get https://other.example.com/path/tok-9f3a?k=v-9f3a failed",
    "proxy http://carol:pw-9f3a@proxy.example.com:3128 refused",
]


def _add_receiver(am):
    config = yaml.safe_load(am.path.read_text())
    config["receivers"].append(RECEIVER)
    am.path.write_text(yaml.safe_dump(config, sort_keys=False))


@pytest.mark.parametrize("text", QUOTED)
def test_a_rejected_reload_is_logged_without_secrets(am, caplog, text):
    _add_receiver(am)
    am.fake.status, am.fake.body = 500, f"failed to reload config: {text}"
    with caplog.at_level(logging.DEBUG):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 502
    assert "failed to reload config" in caplog.text            # still says what happened
    for secret in ("9f3a", "routing..."):
        assert secret not in caplog.text and secret not in r.text


def test_the_scrubbed_text_keeps_hosts_and_field_names(am, caplog):
    _add_receiver(am)
    am.fake.status = 500
    am.fake.body = f'receiver "secret": webhook_configs: Post "{SLACK}": 404'
    with caplog.at_level(logging.ERROR):
        am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert ('receiver "secret": webhook_configs: Post "https://hooks.slack.example/••••••": 404'
            in caplog.text)


def test_a_secret_the_update_removes_is_still_blanked(am, caplog):
    _add_receiver(am)
    receivers = am.client.get("/api/operations/alert-routing").json()["receivers"][:-1]
    am.fake.status, am.fake.body = 500, "old key routing-9f3a"
    with caplog.at_level(logging.ERROR):
        r = am.client.patch("/api/operations/alert-routing", json={"receivers": receivers})
    assert r.status_code == 502 and "old key ***" in caplog.text


def test_the_log_is_cut_after_scrubbing(am, caplog):
    _add_receiver(am)
    am.fake.status, am.fake.body = 500, "x" * 295 + " routing-9f3a"
    with caplog.at_level(logging.ERROR):
        am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert "xxx ***" in caplog.text and "rout" not in caplog.text.split("xxx ")[-1]


def test_a_reload_error_is_scrubbed_too(am, caplog):
    am.fake.error = httpx.ConnectError(f"cannot connect to {SLACK}")
    with caplog.at_level(logging.ERROR):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 502
    assert "cannot connect to" in caplog.text and "9f3a" not in caplog.text


@pytest.mark.parametrize("method", ["get", "patch"])
def test_a_parse_error_does_not_log_the_line_it_failed_on(am, caplog, method):
    am.path.write_text(f'receivers:\n- url: "{SLACK}" oops\n')
    kwargs = {"json": {"route": GOOD_ROUTE}} if method == "patch" else {}
    with caplog.at_level(logging.DEBUG):
        r = getattr(am.client, method)("/api/operations/alert-routing", **kwargs)
    assert r.status_code == 500
    assert "ParserError at line 2" in caplog.text
    assert "9f3a" not in caplog.text and "9f3a" not in r.text
