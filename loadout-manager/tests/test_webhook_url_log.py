"""
A webhook URL is often the whole credential, in its path or query. httpx logs
each request's URL at INFO; for the alert webhook only scheme://host is written.

All tokens here are made up.
"""

import asyncio
import logging

import httpx
import pytest

from test_alert_notify import notify  # noqa: F401

SECRET = "FAKEHOOKTOKEN0123"

URLS = [
    (f"https://hooks.slack.example/services/T000/B000/{SECRET}",
     "https://hooks.slack.example/***"),
    (f"https://discord.com/api/webhooks/123456789/{SECRET}", "https://discord.com/***"),
    (f"http://10.0.0.9:8080/notify?token={SECRET}", "http://10.0.0.9:8080/***"),
    (f"https://user:{SECRET}@hooks.example.org/{SECRET}", "https://hooks.example.org/***"),
    (f"https://hooks.example.org/x?path=a/{SECRET}#{SECRET}", "https://hooks.example.org/***"),
    (f"http://[fd00::5]:80/{SECRET}", "http://[fd00::5]:80/***"),
]


def _lines(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "httpx" and "testserver" not in r.getMessage()]


@pytest.mark.parametrize("url,shown", URLS)
@pytest.mark.parametrize("status", [200, 404, 503])
def test_the_webhook_url_is_not_logged(notify, monkeypatch, caplog, url, shown, status):
    net = notify.net
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    net.responses = [status] * 3
    with caplog.at_level(logging.DEBUG, logger="httpx"), caplog.at_level(logging.INFO):
        r = notify.client.post("/api/alerts/channels/test")
    assert r.status_code == 200 and r.json()["results"]["webhook"]["ok"] is (status == 200)
    assert SECRET not in r.text and SECRET not in caplog.text
    assert _lines(caplog) and all(f"POST {shown} " in line for line in _lines(caplog))
    # still sent to the real URL
    assert net.requests[0].url.path == httpx.URL(url).path
    assert net.requests[0].url.query == httpx.URL(url).query


def test_requests_running_beside_the_webhook_are_logged_as_usual(monkeypatch, caplog):
    from api import url_mask

    async def answer(request):
        await asyncio.sleep(0.01)
        return httpx.Response(200)

    async def send(url, shown=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as c:
            if shown is None:
                return await c.get(url)
            with url_mask.request_logged_as(shown):
                await c.get(url)

    async def both():
        await asyncio.gather(send(f"http://hook/{SECRET}", "http://hook/***"),
                             send("http://prometheus:9090/api/v1/query"))

    with caplog.at_level(logging.INFO, logger="httpx"):
        asyncio.run(both())
    text = "\n".join(_lines(caplog))
    assert "http://prometheus:9090/api/v1/query " in text and "http://hook/***" in text
    assert SECRET not in text


@pytest.mark.parametrize("url", [f"https://[{SECRET}/x", f"ftp://h/{SECRET}"])
def test_an_unusable_url_is_reported_without_it(notify, monkeypatch, caplog, url):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    r = notify.client.get("/api/alerts/channels")
    assert r.status_code == 200, r.text
    assert "not an http" in r.json()["channels"]["webhook"]["error"]
    assert SECRET not in r.text and SECRET not in caplog.text
