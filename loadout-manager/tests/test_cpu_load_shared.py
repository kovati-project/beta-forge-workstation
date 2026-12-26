"""
GET /api/metrics/system hands every client the same CPU reading.

psutil.cpu_percent(interval=None) measures since the previous call, so a second
client a moment after the first got a few milliseconds of noise, and the first
poll after a pause got the average of the whole pause.

The fake psutil below reports, as the load of core 0, the number of seconds its
answer covers (core 1: twice that), on a clock only the test moves. Like psutil
it remembers the previous call per thread and answers 0.0 without one.
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest


@pytest.fixture
def host(lm, monkeypatch):
    from api import metrics

    real_sleep = asyncio.sleep
    host = SimpleNamespace(now=1000.0, calls=0, previous={})

    def cpu_percent(interval=None, percpu=False):
        assert interval is None and percpu         # a blocking interval stalls every request
        host.calls += 1
        thread = threading.get_ident()
        window = host.now - host.previous.get(thread, host.now)
        host.previous[thread] = host.now
        return [window, 2 * window]

    async def sleep(seconds):
        host.now += seconds
        await real_sleep(0)                        # let the other requests run

    monkeypatch.setattr(metrics.psutil, "cpu_percent", cpu_percent)
    monkeypatch.setattr(metrics, "time", SimpleNamespace(
        monotonic=lambda: host.now, time=lambda: host.now))
    monkeypatch.setattr(metrics, "asyncio", SimpleNamespace(
        sleep=sleep, to_thread=asyncio.to_thread))
    # a lock stays with the event loop that first made it wait
    monkeypatch.setattr(metrics, "_cpu_lock", asyncio.Lock(), raising=False)

    async def read(after=0.0):
        host.now += after
        body = await metrics.get_system_metrics()
        return body["cpu_cores"], body["cpu_load_pct"]

    host.read = read
    return host


def test_the_first_reading_is_a_measured_one(host):
    async def run():
        assert await host.read() == ([0.2, 0.4], 0.3)

    asyncio.run(run())


def test_clients_close_together_get_the_same_reading(host):
    async def run():
        await host.read()
        first = await host.read(after=5)
        assert first == ([5.0, 10.0], 7.5)
        assert await host.read(after=0.002) == first        # another client
        assert await host.read(after=0.9) == first
        # the next one covers everything since that measurement, not since the last client
        assert await host.read(after=5) == ([5.9, 11.8], 8.9)

    asyncio.run(run())


def test_after_a_pause_the_reading_is_current_not_the_average_of_the_pause(host):
    async def run():
        await host.read()
        assert (await host.read(after=15))[0] == [15.0, 30.0]     # a regular poll
        assert (await host.read(after=3600))[0] == [0.2, 0.4]

    asyncio.run(run())


@pytest.mark.parametrize("pause, window", [(None, 0.2), (5, 5.0), (3600, 0.2)])
def test_requests_that_arrive_together_measure_once(host, pause, window):
    async def run():
        if pause is not None:
            await host.read()
            host.now += pause
        before = host.calls
        answers = await asyncio.gather(*(host.read() for _ in range(5)))
        assert [cores for cores, _ in answers] == [[window, 2 * window]] * 5
        assert host.calls - before == (1 if window == pause else 2)     # a sample has two

    asyncio.run(run())
