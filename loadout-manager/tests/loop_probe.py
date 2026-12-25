"""
A deterministic stand-in for slow blocking work, to prove it runs off the
event loop (#320).

The old tests made the fake blocking call `time.sleep(x)` and had a heartbeat
measure the longest event-loop stall against a wall-clock threshold. On a busy
shared CI runner a healthy loop can stall past any small threshold, so those
tests failed now and then (#320).

`LoopProbe.block()` instead asks the loop itself: it schedules a callback on the
loop and waits for the loop to run it. Called from a worker thread (where
blocking work belongs) the loop runs the callback while the call is still in
progress, however slow the runner. Called on the loop thread, or from a thread
the loop is synchronously waiting on, the callback cannot run until block()
returns, so block() gives up after `timeout` and records that the loop was
blocked. The timeout only bounds how long a broken build takes to fail; a
passing run never waits for it.
"""

import threading


class LoopProbe:
    def __init__(self, loop, timeout: float = 5.0):
        self.loop = loop
        self.timeout = timeout
        self.calls = []      # what was probed, in order
        self.blocked = []    # calls during which the loop could not run

    def block(self, what: str = "blocking call") -> None:
        """Return once the event loop has run while this call was in progress."""
        self.calls.append(what)
        if self.blocked:
            return  # already proven; a broken build need not wait again per call
        ran = threading.Event()
        self.loop.call_soon_threadsafe(ran.set)
        if not ran.wait(self.timeout):
            self.blocked.append(what)

    def assert_loop_stayed_free(self) -> None:
        assert self.calls, "the probe was never called: the test exercised nothing"
        assert not self.blocked, f"the event loop was blocked during: {self.blocked}"
