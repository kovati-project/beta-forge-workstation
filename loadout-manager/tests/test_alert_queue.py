"""Alert messages that a channel does not take at first (api/alert_queue.py and the
workers in api/notify.py): kept, tried again, only the newest news of an alert.

Time is simulated: a pause moves the clock and takes no time."""

import asyncio
import json
import smtplib
import socket
import threading
import time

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
    # Its own count, as the real one: setting the clock (time.time) does not move it
    monkeypatch.setattr(mod, "_clock", lambda: now[0] - 1_700_000_000)
    monkeypatch.setattr(alert_queue, "_clock", mod._clock)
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
    end = time.monotonic() + 60
    while not true():
        assert time.monotonic() < end, "it did not come to that"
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
    assert q.sent[0].splitlines()[0] == "Sent late: this message is from 2027-01-15 08:00 UTC"
    assert "FIRING critical: GPUHighTemperature" in q.sent[0]
    assert q.pauses == [60, 120, 300, 300, 300, 300]
    assert len(q.tries) == 3 + len(q.pauses)        # three quick ones, then one each time
    assert _file(q) == [] and q.mod.channel_states()["webhook"]["last_result"]["ok"] is True
    # the feed has the first failure and the recovery, not each attempt
    assert _feed(q) == ["webhook notifications work again",
                        "webhook notification failed: HTTP 503 (will be tried again)"]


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
    assert q.mod.channel_states()["webhook"]["last_result"]["error"] == "HTTP 503"
    await _finish(q)
    assert q.sent == [] and _file(q) == []
    q.mod.schedule(_payload(_alert()))      # the next failure is news again
    await _finish(q)
    assert _feed(q).count("webhook notification failed: HTTP 503 (will be tried again)") == 2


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
    assert _feed(q) == ["webhook notification failed: given up, not sent within 24 hours",
                        "webhook notification failed: HTTP 503 (will be tried again)"]
    # and the page does not promise another try
    assert q.mod.channel_states()["webhook"]["last_result"]["error"] == "given up, not sent within 24 hours"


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
    assert _feed(q) == ["webhook is switched off; messages that waited for it: 1, dropped"]


async def test_the_queue_is_bounded(q, caplog):
    q.queue.load()
    for n in range(q.queue.MAX_WAITING + 2):
        q.queue.add("webhook", _payload(_alert(gpu=str(n))))
    q.queue.add("email", _payload(_alert()))
    kept = q.queue.waiting("webhook")
    assert len(kept) == q.queue.MAX_WAITING and kept[0].alerts[0]["labels"]["gpu"] == "2"
    assert len(q.queue.waiting("email")) == 1 and "old ones are dropped" in caplog.text


async def test_a_full_queue_drops_an_end_before_a_start(q):
    q.queue.load()
    q.queue.add("webhook", _payload(_alert(gpu="on")))
    for n in range(q.queue.MAX_WAITING):
        q.queue.add("webhook", _payload(_alert(gpu=str(n), status="resolved")))
    assert [m.alerts[0]["labels"]["gpu"] for m in q.queue.waiting("webhook")][:2] == ["on", "1"]


async def test_a_full_queue_counts_a_message_with_a_firing_alert_as_a_start(q):
    q.queue.load()
    q.queue.add("webhook", _payload(_alert(gpu="first")))
    q.queue.add("webhook", _payload(_alert(gpu="mixed", status="resolved"), _alert(gpu="on")))
    for n in range(q.queue.MAX_WAITING - 1):
        q.queue.add("webhook", _payload(_alert(gpu=str(n))))
    assert [m.alerts[0]["labels"]["gpu"] for m in q.queue.waiting("webhook")][:2] == ["mixed", "0"]


async def test_an_unexpected_error_writing_the_file_does_not_stop_the_message(q, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("not an OSError")
    monkeypatch.setattr(q.queue.state_files, "replace_durably", broken)
    _down(q, 0)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and "Could not write the waiting alert messages" in caplog.text
    assert "(RuntimeError)" in caplog.text and "not an OSError" not in caplog.text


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


async def test_a_message_after_a_quiet_time_is_sent_too(q):
    """The worker ended when nothing waited; it is started again."""
    for gpu in ("0", "1"):
        q.mod.schedule(_payload(_alert(gpu=gpu)))
        await _finish(q)
    assert len(q.net.requests) == 2


async def test_a_replaced_message_that_got_through_counts_as_a_delivery(q, monkeypatch):
    monkeypatch.setenv("ALERT_NOTIFY_RESOLVED", "false")

    async def post(cfg, payload, alerts, late=""):
        q.mod.schedule(_payload(_alert(status="resolved")))
    monkeypatch.setattr(q.mod, "_post_webhook", post)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert q.mod.channel_states()["webhook"]["last_result"]["ok"] is True and _file(q) == []


async def test_setting_the_clock_does_not_give_a_message_up(q, monkeypatch):
    _down(q, q.now[0] + 600)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.pauses)
    monkeypatch.setattr(q.mod.time, "time", lambda: q.now[0] + 300 * 24 * HOUR)
    await _finish(q)
    assert len(q.sent) == 1


async def test_a_message_from_the_future_is_as_old_as_now(q):
    q.queue.ALERT_QUEUE_PATH.write_text(json.dumps(
        {"waiting": [{**GOOD, "at": q.now[0] + 90 * 24 * HOUR}]}))
    q.queue.load()
    message, = q.queue.waiting("webhook")
    assert message.at == q.now[0] and message.age == 0


async def test_a_local_fault_that_passes_does_not_lose_the_message(q, monkeypatch):
    faults, real = [OSError(24, "Too many open files")] * 4, q.mod._post_webhook

    async def post(*args):
        if faults:
            raise faults.pop()
        await real(*args)
    monkeypatch.setattr(q.mod, "_post_webhook", post)
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.net.requests) == 1


async def test_an_empty_secret_file_keeps_the_messages(q, monkeypatch, tmp_path):
    """A rewrite empties the file for a moment."""
    url = tmp_path / "url"
    url.write_text("")
    monkeypatch.setenv("ALERT_WEBHOOK_URL_FILE", str(url))
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.pauses)
    assert q.mod.channel_states()["webhook"]["error"] == "the file ALERT_WEBHOOK_URL_FILE names is empty"
    url.write_text(SECRET_URL)
    await _finish(q)
    assert len(q.net.requests) == 1


async def test_settings_that_hang_do_not_stop_the_app(q, monkeypatch):
    q.queue.load()
    q.queue.add("webhook", _payload(_alert()))
    go, real = threading.Event(), q.mod._config
    monkeypatch.setattr(q.mod, "_config", lambda name: go.wait(60) and real(name))
    monkeypatch.setattr(q.mod, "CONFIG_READ_TIMEOUT_S", 0.05)
    q.mod.start()
    await _until(lambda: q.pauses)      # the event loop goes on
    assert q.mod._last["webhook"]["error"] == "the settings could not be read in time"
    monkeypatch.setattr(q.mod, "CONFIG_READ_TIMEOUT_S", 60)
    go.set()
    await _finish(q)
    assert len(q.net.requests) == 1


async def test_a_test_message_that_gets_through_sends_what_waits(q):
    _down(q, q.now[0] + 40)
    woken = []

    async def pause(wake, seconds):
        woken.append(wake)
        await wake.wait()
    q.mod._pause, real = pause, q.mod._pause
    try:
        q.mod.schedule(_payload(_alert()))
        await _until(lambda: woken)
        q.now[0] += 30      # it works again, and the next try is still 30 s away
        assert (await q.mod.test_channels())["results"]["webhook"]["ok"] is True
        await _finish(q)
    finally:
        q.mod._pause = real
    assert ["TestNotification" in text for text in q.sent] == [True, False]


# ── answers that never end ───────────────────────────────────────────────────

@pytest.fixture
def endless():
    """A server that greets with ``first`` and then sends ``more`` again and again to
    the first who connects. Later ones are closed at once."""
    server, stop, seen = socket.create_server(("127.0.0.1", 0)), threading.Event(), []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                seen.append(conn)
                if len(seen) > 1:
                    continue
                try:
                    conn.sendall(endless.first)
                    while not stop.wait(0.02):
                        conn.sendall(endless.more)
                except OSError:
                    endless.cut.set()
    endless.port, endless.seen, endless.cut = server.getsockname()[1], seen, threading.Event()
    threading.Thread(target=serve, daemon=True).start()
    yield endless
    stop.set()
    server.close()


async def test_a_webhook_answer_that_never_ends_is_given_up(monkeypatch, endless, lm):
    from api import notify as mod
    endless.first = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    endless.more = b"1\r\nx\r\n"
    monkeypatch.setattr(mod, "ATTEMPT_LIMIT_S", 0.3)
    monkeypatch.setenv("ALERT_WEBHOOK_URL", f"http://127.0.0.1:{endless.port}/x")
    result = await asyncio.wait_for(mod.deliver(_payload(_alert()), attempts=1), 30)
    assert result["webhook"]["error"] == "TimeoutError"


async def test_a_mail_server_that_never_stops_greeting_is_cut_off(monkeypatch, endless, lm):
    from api import notify as mod
    endless.first = endless.more = b"220-wait\r\n"
    monkeypatch.setattr(mod, "ATTEMPT_LIMIT_S", 0.3)
    _email_env(monkeypatch, ALERT_SMTP_HOST="127.0.0.1", ALERT_SMTP_PORT=str(endless.port))
    result = await asyncio.wait_for(mod.deliver(_payload(_alert()), attempts=1), 30)
    assert result["email"]["ok"] is False
    assert await asyncio.to_thread(endless.cut.wait, 30)        # the connection is gone too
    assert not [t for t in threading.enumerate() if t.name == "alert-mail-limit"]


async def test_a_mail_is_not_sent_after_its_time(notify, monkeypatch):  # noqa: F811
    """The limit passed while there was no connection to end."""
    _email_env(monkeypatch)
    monkeypatch.setattr(notify.mod, "_cut_off", lambda smtp, ended, cut: cut.set())
    real = notify.mod.smtplib.SMTP.starttls

    def slow(self, context=None):
        real(self, context)
        for thread in threading.enumerate():
            if thread.name == "alert-mail-limit":
                thread.join()
    monkeypatch.setattr(notify.mod.smtplib.SMTP, "starttls", slow)
    result = await notify.mod.deliver(_payload(_alert()), attempts=1)
    assert result["email"]["error"] == "TimeoutError" and notify.net.smtp[0]["messages"] == []


async def test_a_mail_whose_login_outlasts_the_limit_is_not_sent(notify, monkeypatch):  # noqa: F811
    """The real _cut_off, with no connection to end: the limit alone stops the mail."""
    _email_env(monkeypatch, ALERT_SMTP_USER="me@example.org", ALERT_SMTP_PASSWORD="pw")
    monkeypatch.setattr(notify.mod, "ATTEMPT_LIMIT_S", 0.05)
    real = notify.mod.smtplib.SMTP.login

    def slow(self, user, password):
        real(self, user, password)
        time.sleep(0.5)
    monkeypatch.setattr(notify.mod.smtplib.SMTP, "login", slow)
    result = await notify.mod.deliver(_payload(_alert()), attempts=1)
    assert result["email"]["error"] == "TimeoutError" and notify.net.smtp[0]["messages"] == []


async def test_a_cut_off_leaves_the_tls_object_alone(notify, monkeypatch):  # noqa: F811
    """The thread that sends is still using it."""
    a, b = socket.socketpair()
    monkeypatch.setattr(notify.mod, "ATTEMPT_LIMIT_S", 0)

    class Tls(socket.socket):
        def shutdown(self, how):
            raise AssertionError("an SSLSocket drops its TLS object here")
    sock, ended = Tls(fileno=a.detach()), threading.Event()
    with sock, b:
        thread = threading.Thread(target=notify.mod._cut_off, args=(
            type("Smtp", (), {"sock": sock}), ended, threading.Event()))
        thread.start()
        b.settimeout(30)
        assert await asyncio.to_thread(b.recv, 1) == b""        # the connection has ended
        ended.set()
        thread.join()


async def test_no_thread_to_be_had_does_not_end_the_worker(q, monkeypatch):
    _down(q, 0)
    real, calls = q.mod._read_config, []

    async def read(name):
        calls.append(name)
        if len(calls) < 3:
            raise RuntimeError("can't start new thread")
        return await real(name)
    monkeypatch.setattr(q.mod, "_read_config", read)
    began = q.now[0]
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and q.now[0] - began == 120
    assert _feed(q) == ["webhook notifications work again",
                        "webhook notification failed: RuntimeError (will be tried again)"]


async def test_a_mail_that_got_no_thread_is_sent_once_and_not_after_newer_news(q, monkeypatch):
    """A pool would keep it in its queue and send it later all the same."""
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    _email_env(monkeypatch)
    real, short = threading.Thread.start, [True]
    # the settings have their thread already
    assert await q.mod._read_config("email")

    def start(self):
        if short[0]:
            raise RuntimeError("can't start new thread")
        real(self)
    monkeypatch.setattr(threading.Thread, "start", start)
    q.mod.schedule(_payload(_alert()))
    await _until(lambda: q.queue.waiting("email")[0].failures == 1)
    q.mod.schedule(_payload(_alert(status="resolved")))
    await _until(lambda: q.queue.waiting("email")[0].failures == 2)
    short[0] = False
    await _finish(q)
    await asyncio.to_thread(lambda: None)       # what the pool might still hold is done
    mails = [m for s in q.net.smtp for m in s["messages"]]
    assert len(mails) == 1 and "RESOLVED" in mails[0]["Subject"]
    assert "RuntimeError (will be tried again)" in _feed(q)[-1]


async def test_no_thread_to_look_up_the_webhook_keeps_the_message(q):
    _down(q, 0)
    answer, tries = q.net.handler, []

    def handler(request):
        tries.append(1)
        if len(tries) < 5:
            raise RuntimeError("can't start new thread")
        return answer(request)
    q.net.handler = handler
    q.mod.schedule(_payload(_alert()))
    await _finish(q)
    assert len(q.sent) == 1 and len(tries) == 5


async def test_a_mail_nobody_waits_for_any_more_does_no_harm(q):
    go, ended = threading.Event(), threading.Event()

    def work():
        go.wait()
        ended.set()
    task = asyncio.create_task(q.mod._in_a_thread(work))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    go.set()
    assert await asyncio.to_thread(ended.wait, 30)
    await asyncio.sleep(0.05)       # its answer arrives and is ignored
    assert task.cancelled()


async def test_a_test_message_without_a_thread_says_so(q, monkeypatch):
    async def read(name):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(q.mod, "_read_config", read)
    result = await q.mod.deliver(_payload(_alert()), attempts=1)
    assert set(result) == {"webhook", "email"}
    assert result["webhook"]["error"] == "the settings could not be read: no thread to be had"


async def test_a_file_that_hangs_holds_up_only_its_own_channel(q, monkeypatch):
    _down(q, 0)
    _email_env(monkeypatch)
    monkeypatch.setattr(q.mod, "CONFIG_READ_TIMEOUT_S", 0.3)
    real, free = q.mod._config, threading.Event()

    def config(name):
        if name == "webhook":
            assert threading.current_thread() is not threading.main_thread()
            free.wait()
        return real(name)
    monkeypatch.setattr(q.mod, "_config", config)
    try:
        for n in range(2):
            q.mod.schedule(_payload(_alert(f"A{n}")))
            await _until(lambda: not q.queue.waiting("email"))
            # each round would take another thread, if they were shared
            await _until(lambda: q.queue.waiting("webhook")[0].failures >= 3)
        assert len([m for s in q.net.smtp for m in s["messages"]]) == 2
        assert len(q.queue.waiting("webhook")) == 2 and q.sent == []
    finally:
        free.set()
    result = await q.mod.deliver(_payload(_alert()), attempts=1)
    assert result["webhook"]["ok"] is True


async def test_a_test_message_says_when_the_settings_hang(q, monkeypatch):
    monkeypatch.setattr(q.mod, "CONFIG_READ_TIMEOUT_S", 0.1)
    free = threading.Event()
    monkeypatch.setattr(q.mod, "_config", lambda name: free.wait(30) and None)
    try:
        result = await q.mod.deliver(_payload(_alert()), attempts=1)
    finally:
        free.set()
    assert result["webhook"]["error"] == "the settings could not be read in time"
    assert "webhook notification not sent: the settings could not be read in time" in _feed(q)


async def test_one_message_that_keeps_failing_does_not_fill_the_feed(q):
    _down(q, 0)

    def handler(request):
        text = request.content.decode()
        if "Poison" in text:
            return httpx.Response(500)
        q.sent.append(text)
        return httpx.Response(200)
    q.net.handler = handler
    for n in range(20):
        q.mod.schedule(_payload(_alert("Poison" if n == 0 else f"A{n}")))
    await _finish(q)
    assert len(q.sent) == 19
    assert _feed(q) == ["webhook notification failed: given up, not sent within 24 hours",
                        "webhook notification failed: HTTP 500 (will be tried again)"]


async def test_a_real_outage_is_reported_although_one_message_kept_failing(q):
    down = []

    def handler(request):
        if down or "Poison" in request.content.decode():
            return httpx.Response(500 if not down else 502)
        return httpx.Response(200)
    q.net.handler = handler
    q.mod.schedule(_payload(_alert("Poison")))
    q.mod.schedule(_payload(_alert("A1")))
    await _until(lambda: len(q.queue.waiting("webhook")) == 1)
    down.append(1)
    for n in range(2, 5):
        q.mod.schedule(_payload(_alert(f"A{n}")))
    await _until(lambda: all(m.failures for m in q.queue.waiting("webhook")))
    assert _feed(q) == ["webhook notification failed: HTTP 502 (will be tried again)",
                        "webhook notification failed: HTTP 500 (will be tried again)"]


@pytest.mark.parametrize("env, used", [
    ({}, []), ({"ALERT_WEBHOOK_URL": " "}, []), ({"ALERT_WEBHOOK_URL": "x"}, ["webhook"]),
    ({"ALERT_WEBHOOK_URL_FILE": "/not/there"}, ["webhook"]), ({"ALERT_EMAIL_TO": " , "}, []),
    ({"ALERT_EMAIL_TO": ",\t,"}, []), ({"ALERT_EMAIL_TO": "a@example.com"}, ["email"]), ({"ALERT_SMTP_HOST": "mail"}, ["email"]),
])
async def test_a_channel_in_use_is_one_that_is_not_off(q, monkeypatch, env, used):
    """_channels_in_use() reads no file, and has to agree with _config()."""
    monkeypatch.delenv("ALERT_WEBHOOK_URL")
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    def on(name):
        try:
            return q.mod._config(name) is not None
        except q.mod.ConfigError:
            return True
    assert q.mod._channels_in_use() == [n for n in q.queue.CHANNELS if on(n)] == used


# ── the file ─────────────────────────────────────────────────────────────────

GOOD = {"channel": "webhook", "at": 1.0, "payload": _payload(_alert())}


@pytest.mark.parametrize("bad", [
    "no JSON", "[]", '{"waiting": 3}', "[" * 100_000,
    *({"waiting": [GOOD, entry]} for entry in (
        3, {**GOOD, "channel": "fax"}, {**GOOD, "at": None}, {**GOOD, "at": True},
        {**GOOD, "at": float("nan")}, {**GOOD, "at": -1},
        {**GOOD, "at": 10 ** 400}, {**GOOD, "payload": []}, {**GOOD, "payload": {"alerts": []}},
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


async def test_a_file_of_blanks_is_not_kept_as_damaged(q, caplog):
    path = q.queue.ALERT_QUEUE_PATH
    path.write_text(" \n")
    assert q.queue.load()
    assert list(path.parent.glob(path.name + ".*")) == [] and "damaged" not in caplog.text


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


async def test_an_alert_without_a_fingerprint_is_known_by_its_labels_in_any_order(q):
    start = {**_alert(), "fingerprint": ""}
    end = {**start, "status": "resolved", "labels": dict(reversed(start["labels"].items()))}
    q.queue.load()
    q.queue.add("webhook", _payload(start))
    q.queue.supersede(_payload(end))
    assert q.queue.waiting("webhook") == []


async def test_the_real_pause_ends_with_the_time_or_a_new_message(notify):  # noqa: F811
    wake = asyncio.Event()
    await notify.mod._pause(wake, 0.001)
    wake.set()
    await asyncio.wait_for(notify.mod._pause(wake, 3600), 30)


async def test_a_file_that_cannot_be_read_at_start_up_is_read_later(q, monkeypatch):
    path = q.queue.ALERT_QUEUE_PATH
    path.write_text(json.dumps({"waiting": [{**GOOD, "at": q.now[0]}]}))
    real, tries = type(path).read_bytes, []

    def refused_twice(self):
        tries.append(q.now[0])
        if len(tries) < 3:
            raise OSError(5, "I/O error")
        return real(self)
    monkeypatch.setattr(type(path), "read_bytes", refused_twice)
    q.mod.start()
    await _until(lambda: q.net.requests)
    await q.mod.stop()
    assert [t - tries[0] for t in tries] == [0, 60, 120] and q.mod._workers == {}


async def test_what_a_late_read_took_out_does_not_come_back_after_a_restart(q, monkeypatch):
    """The end was sent while the file with the start could not be read."""
    _down(q, 0)
    q.queue.ALERT_QUEUE_PATH.write_text(json.dumps({"waiting": [{**GOOD, "at": q.now[0]}]}))
    real = type(q.queue.ALERT_QUEUE_PATH).read_bytes
    monkeypatch.setattr(type(q.queue.ALERT_QUEUE_PATH), "read_bytes",
                        lambda self: (_ for _ in ()).throw(PermissionError()))
    q.mod.schedule(_payload(_alert(status="resolved")))
    await _finish(q)
    assert len(q.sent) == 1 and "RESOLVED" in q.sent[0]
    monkeypatch.setattr(type(q.queue.ALERT_QUEUE_PATH), "read_bytes", real)
    assert q.queue.load() and q.queue.waiting("webhook") == [] and _file(q) == []


async def test_a_fault_at_start_up_does_not_keep_the_app_from_starting(q, monkeypatch, caplog):
    def broken():
        raise RuntimeError
    monkeypatch.setattr(q.queue, "load", broken)
    q.mod.start()
    assert "were not taken up: RuntimeError" in caplog.text
