"""Alert messages that a channel does not take at first (api/alert_queue.py and the
workers in api/notify.py): kept, tried again, only the newest news of an alert.

Time is simulated: a pause moves the clock and takes no time."""

import asyncio
import json
import smtplib

import httpx
import pytest

from test_alert_notify import (SECRET_URL, _alert, _email_env, _payload,  # noqa: F401
                               _webhook_env, anyio_backend, notify)

pytestmark = pytest.mark.anyio
HOUR = 3600


@pytest.fixture
def q(notify, monkeypatch):  # noqa: F811
    """The notify fixture with simulated time, and an ntfy-like text webhook."""
    from api import alert_queue
    _webhook_env(monkeypatch, ALERT_WEBHOOK_FORMAT="text")
    mod, now = notify.mod, [1_800_000_000.0]
    notify.queue, notify.now, notify.pauses = alert_queue, now, []

    async def pause(wake, seconds):
        notify.pauses.append(seconds)
        await asyncio.sleep(0)
        if not wake.is_set():
            now[0] += seconds

    async def sleep(seconds):
        now[0] += seconds
        await asyncio.sleep(0)
    monkeypatch.setattr(mod, "_pause", pause)
    monkeypatch.setattr(mod, "_sleep", sleep)
    monkeypatch.setattr(mod, "_clock", lambda: now[0])
    monkeypatch.setattr(mod.time, "time", lambda: now[0])
    return notify


def _down(q, until):
    """The webhook answers 503 until the simulated time ``until``."""
    q.sent, q.tries = [], []

    def handler(request):
        q.tries.append(q.now[0])
        if q.now[0] < until:
            return httpx.Response(503)
        q.sent.append(request.content.decode())
        return httpx.Response(200)
    q.net.handler = handler


async def _finish(q):
    await asyncio.gather(*(task for task, _ in q.mod._workers.values()))


async def _until(true):
    while not true():
        await asyncio.sleep(0)


def _file(q):
    return json.loads(q.queue.ALERT_QUEUE_PATH.read_text())["waiting"]


def _feed(q):
    return [e["detail"] for e in q.activity.activity_log if e["type"] == "alert_notify"]


def _restart(q):
    """As a new process: nothing in memory."""
    q.mod._workers.clear()
    q.queue._waiting.clear()
    q.queue._loaded = False


async def test_a_message_is_sent_once_the_channel_works_again(q):
    _down(q, q.now[0] + 20 * 60)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1
    assert q.sent[0].splitlines()[0] == "Sent late: this is from 2027-01-15 08:00 UTC"
    assert "FIRING critical: GPUHighTemperature" in q.sent[0]
    assert q.pauses == [60, 120, 300, 300, 300, 300]
    assert len(q.tries) == 3 + len(q.pauses)        # three quick ones, then one each time
    assert _file(q) == [] and q.mod.channel_states()["webhook"]["last_result"]["ok"] is True
    # the feed has the first failure and the late success, not each attempt
    late, failed = _feed(q)
    assert failed == "webhook notification failed: HTTP 503 (will be tried again)"
    assert late.startswith("webhook notification sent ") and late.endswith(" min late")


async def test_a_message_that_goes_out_at_once_does_not_say_late(q):
    _down(q, 0)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and "late" not in q.sent[0] and _feed(q) == []
    assert _file(q) == []


async def test_the_end_replaces_a_start_that_was_not_sent(q):
    _down(q, q.now[0] + HOUR)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.pauses)
    q.mod.schedule(_payload(_alert(status="resolved")))
    await _finish(q)
    assert len(q.sent) == 1 and "RESOLVED" in q.sent[0] and "FIRING" not in q.sent[0]


async def test_a_start_is_not_tried_again_once_the_end_came_in_between_two_tries(q, monkeypatch):
    """The end comes during the quick retries: the next one must not send the start."""
    _down(q, q.now[0] + 1)
    sleep = q.mod._sleep

    async def end_comes_in(seconds):
        monkeypatch.setattr(q.mod, "_sleep", sleep)
        q.mod.schedule(_payload(_alert(status="resolved")))
        await sleep(seconds)
    monkeypatch.setattr(q.mod, "_sleep", end_comes_in)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and "RESOLVED" in q.sent[0]
    assert q.mod.channel_states()["webhook"]["last_result"]["ok"] is True and _feed(q) == []


async def test_the_end_waits_for_a_start_that_is_being_sent(q, monkeypatch):
    order, go = [], asyncio.Event()

    async def post(cfg, payload, alerts, late=""):
        order.append(alerts[0]["status"])
        if len(order) == 1:
            await go.wait()
            order.append("sent")
    monkeypatch.setattr(q.mod, "_post_webhook", post)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: order)
    q.mod.schedule(_payload(_alert(status="resolved")))
    for _ in range(10):
        await asyncio.sleep(0)
    assert order == ["firing"]
    go.set()
    await _finish(q)
    assert order == ["firing", "sent", "resolved"] and _file(q) == []


async def test_only_the_newer_alert_is_taken_out_of_a_message_with_two(q):
    _down(q, q.now[0] + HOUR)
    q.mod.schedule(_payload(_alert(gpu="0"), _alert(gpu="1")))
    await _until(lambda: q.pauses)
    q.mod.schedule(_payload(_alert(gpu="0", status="resolved")))
    await _finish(q)
    assert sorted(line.split(": GPU")[0] + line[-8:] for text in q.sent for line in text.splitlines()
                  if "GPUHighTemperature" in line) == ["FIRING critical (gpu 1)", "RESOLVED critical (gpu 0)"]


async def test_an_end_that_is_not_to_be_sent_still_takes_back_the_start(q, monkeypatch):
    monkeypatch.setenv("ALERT_NOTIFY_RESOLVED", "false")
    _down(q, q.now[0] + HOUR)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.pauses)
    q.mod.schedule(_payload(_alert(status="resolved")))
    await _finish(q)
    assert q.sent == [] and _file(q) == []


async def test_a_message_waits_on_disk_through_a_restart(q):
    _down(q, q.now[0] + 5)
    q.mod.schedule(_payload(_alert()))
    assert [(m["channel"], len(m["payload"]["alerts"])) for m in _file(q)] == [("webhook", 1)]
    await asyncio.sleep(0)      # the first attempt is on its way
    await q.mod.stop()
    assert q.sent == []
    _restart(q)
    q.now[0] += 600
    q.mod.start()
    await _finish(q)
    assert len(q.sent) == 1 and q.sent[0].startswith("Sent late") and _file(q) == []


async def test_the_app_starts_and_stops_the_queue(q, monkeypatch):
    calls = []

    async def stop():
        calls.append("stop")
    monkeypatch.setattr(q.mod, "start", lambda: calls.append("start"))
    monkeypatch.setattr(q.mod, "stop", stop)
    handlers = {f.__name__: f for f in (*q.lm.main.app.router.on_startup, *q.lm.main.app.router.on_shutdown)}
    await handlers["_start_alert_queue"]()
    await handlers["_stop_alert_queue"]()
    assert calls == ["start", "stop"]


async def test_it_gives_up_after_a_day(q):
    start = q.now[0]
    _down(q, start + 1000 * HOUR)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert 24 * HOUR < q.now[0] - start < 24.2 * HOUR and _file(q) == []
    assert _feed(q)[0] == "webhook notification given up: not sent within 24 hours"
    assert len(_feed(q)) == 2


async def test_a_refusal_for_good_is_not_kept(q):
    q.net.responses = [404]
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.net.requests) == 1 and _file(q) == []
    assert _feed(q) == ["webhook notification failed: HTTP 404"]


async def test_a_new_message_does_not_wait_for_an_old_one(q):
    """And once it is through, the old ones are not left to their next time."""
    _down(q, q.now[0] + 13)
    q.mod.schedule(_payload(_alert(gpu="0")))
    await _until(lambda: q.pauses)
    q.now[0] += 1
    q.mod.schedule(_payload(_alert(gpu="1")))
    await _finish(q)
    assert ["(gpu 1)" in text for text in q.sent] == [True, False]
    assert q.pauses == [60] and q.tries[-1] - q.tries[0] == 13      # it did not wait for the 60


async def test_one_channel_being_down_does_not_hold_up_the_other(q, monkeypatch):
    _email_env(monkeypatch)
    _down(q, q.now[0] + HOUR)
    pause = q.mod._pause

    async def pause_until_the_mail_is_out(wake, seconds):
        await _until(lambda: not q.queue.waiting("email"))      # sent from a thread
        assert [m["channel"] for m in _file(q)] == ["webhook"]
        await pause(wake, seconds)
    monkeypatch.setattr(q.mod, "_pause", pause_until_the_mail_is_out)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and len(q.net.smtp) == 1


async def test_a_later_mail_goes_only_to_those_without_it(q, monkeypatch):
    """A server that wants a long wait before it accepts (greylisting)."""
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    _email_env(monkeypatch)
    q.net.smtp_refusals = [{"you@example.org": (451, b"later")}] * 4
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert [s["to"] for s in q.net.smtp] == [["me@example.org", "you@example.org"]] + [["you@example.org"]] * 4
    assert "Sent late" in q.net.smtp[-1]["messages"][0].get_content()


async def test_a_mail_server_that_is_down_is_tried_again(q, monkeypatch):
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    _email_env(monkeypatch)
    q.net.smtp_errors = [smtplib.SMTPServerDisconnected("gone")] * 5
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.net.smtp) == 6 and len(q.net.smtp[-1]["messages"]) == 1


async def test_a_setting_that_is_wrong_keeps_the_message_for_the_next_start(q, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "ftp://x/y")
    _down(q, 0)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.pauses)
    await q.mod.stop()
    assert "not configured" in _feed(q)[0]
    monkeypatch.setenv("ALERT_WEBHOOK_URL", SECRET_URL)
    _restart(q)
    q.mod.start()
    await _finish(q)
    assert len(q.sent) == 1


async def test_what_waits_for_a_channel_that_was_switched_off_is_dropped(q, monkeypatch):
    q.queue.load()
    q.queue.add("webhook", _payload(_alert()))
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    q.mod.start()
    await _finish(q)
    assert _file(q) == [] and q.net.requests == []


async def test_the_queue_is_bounded(q, caplog):
    q.queue.load()
    for n in range(q.queue.MAX_WAITING + 2):
        q.queue.add("webhook", _payload(_alert(gpu=str(n))))
    q.queue.add("email", _payload(_alert()))
    kept = q.queue.waiting("webhook")
    assert len(kept) == q.queue.MAX_WAITING and kept[0].alerts[0]["labels"]["gpu"] == "2"
    assert len(q.queue.waiting("email")) == 1 and "oldest are dropped" in caplog.text


async def test_a_full_disk_does_not_stop_the_message(q, monkeypatch, caplog):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(q.queue.state_files, "replace_durably", full)
    _down(q, q.now[0] + HOUR)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and "Could not write the waiting alert messages" in caplog.text


async def test_a_fault_in_the_queue_does_not_fail_the_webhook_call(q, monkeypatch, caplog):
    def broken(payload):
        raise RuntimeError("secret")
    monkeypatch.setattr(q.queue, "supersede", broken)
    q.mod.schedule(_payload(_alert()))
    assert "dispatch failed: RuntimeError" in caplog.text and "secret" not in caplog.text


# ── the file ─────────────────────────────────────────────────────────────────

GOOD = {"channel": "webhook", "at": 1.0, "payload": _payload(_alert())}


@pytest.mark.parametrize("bad", [
    "no JSON", "[]", '{"waiting": 3}', "[" * 100_000,
    *({"waiting": [GOOD, entry]} for entry in (
        3, {**GOOD, "channel": "fax"}, {**GOOD, "at": None}, {**GOOD, "at": True},
        {**GOOD, "at": float("nan")}, {**GOOD, "payload": []}, {**GOOD, "payload": {"alerts": []}},
        {**GOOD, "payload": {"alerts": ["x"]}},
        {**GOOD, "payload": {"alerts": [{"fingerprint": 3}]}},
        {**GOOD, "payload": {"alerts": [{"labels": ["x"]}]}},
        {**GOOD, "payload": {"alerts": [{"annotations": {"summary": 3}}]}},
        {**GOOD, "payload": {"alerts": [{"labels": {}, "x": json.loads("[" * 50 + "]" * 50)}]}},
    ))], ids=lambda bad: str(bad)[-40:])
async def test_a_damaged_file_is_kept_and_what_is_good_is_used(q, bad):
    text = bad if isinstance(bad, str) else json.dumps(bad)
    q.queue.ALERT_QUEUE_PATH.write_text(text)
    q.queue.load()
    assert len(q.queue.waiting("webhook")) == (not isinstance(bad, str))
    copy = q.queue.ALERT_QUEUE_PATH.with_name("alert-queue.json.damaged")
    assert copy.read_text() == text
    assert len(_file(q)) == (not isinstance(bad, str))


@pytest.mark.parametrize("text", ["", " \n"])
async def test_an_empty_file_holds_nothing(q, text):
    q.queue.ALERT_QUEUE_PATH.write_text(text)
    q.queue.load()
    assert q.queue._loaded and q.queue.waiting("webhook") == []


async def test_a_file_that_cannot_be_read_is_not_written_over(q, monkeypatch, caplog):
    """The alerts with newer news are taken out of it once it can be read."""
    path = q.queue.ALERT_QUEUE_PATH
    old = {"waiting": [{**GOOD, "payload": _payload(_alert(gpu="0"), _alert(gpu="1"))}]}
    path.write_text(json.dumps(old))
    real = type(path).read_bytes

    def refused(self):
        raise PermissionError(13, "no")
    monkeypatch.setattr(type(path), "read_bytes", refused)
    q.queue.load()
    q.queue.supersede(_payload(_alert(gpu="0")))
    q.queue.add("webhook", _payload(_alert(gpu="0", status="resolved")))
    q.queue.save()
    assert json.loads(path.read_text()) == old and "cannot be read (PermissionError)" in caplog.text
    monkeypatch.setattr(type(path), "read_bytes", real)
    q.queue.load()
    assert [[(a["labels"]["gpu"], a["status"]) for a in m["payload"]["alerts"]] for m in _file(q)] \
        == [[("1", "firing")], [("0", "resolved")]]


async def test_a_damaged_file_with_no_free_name_is_left_alone(q, caplog):
    path = q.queue.ALERT_QUEUE_PATH
    for name in ("", ".damaged", ".damaged-2", ".damaged-3"):
        path.with_name(path.name + name).write_text("x")
    q.queue.load()
    q.queue.add("webhook", _payload(_alert()))
    q.queue.save()
    assert path.read_text() == "x" and "cannot be read" in caplog.text


async def test_an_alert_without_a_fingerprint_is_known_by_its_labels(q):
    def alert(**kw):
        return {**_alert(**kw), "fingerprint": ""}
    q.queue.load()
    q.queue.add("webhook", _payload(alert(gpu="0"), alert(gpu="1")))
    q.queue.supersede(_payload(alert(gpu="1", status="resolved")))
    assert [a["labels"]["gpu"] for a in q.queue.waiting("webhook")[0].alerts] == ["0"]


async def test_the_real_pause_ends_with_the_time_or_a_new_message(notify):  # noqa: F811
    wake = asyncio.Event()
    await notify.mod._pause(wake, 0.001)
    wake.set()
    await asyncio.wait_for(notify.mod._pause(wake, 3600), 30)
