"""
Check how a call's time grows with its input, not how many seconds it takes.

A limit in seconds depends on the machine, its load and coverage tracing (CI
runs with --cov): it fails on a slow run and can pass a slow algorithm on a fast
machine. Two runs in the same process share all of that, so their ratio does
not. For an input SHRINK times longer, a linear algorithm takes about SHRINK
times as long and a quadratic one about SHRINK**2 times; MOST lies between.

The time is the CPU time of this thread, so other processes do not count.
"""

import gc
import time

SHRINK = 8      # the short input is this many times shorter than the full one
MOST = 20       # linear: about 8; quadratic: about 64
# A call on the full input that is this quick is not measured further: the inputs
# are long enough that a quadratic algorithm takes far longer on any machine.
# This can only let a test pass, never fail it. A test with slower calls passes its
# own `quick`: then it costs one call where the machine is fast enough, and its
# growth is measured where not.
QUICK = 0.02
# A busy machine can still slow the full input more than the short one (they share
# its caches), so only a ratio that is too high every time counts.
TRIES = 3


def cpu_seconds(run) -> float:
    """CPU seconds that one call of ``run`` takes: the best of three rounds, each
    of as many calls as fill 50 ms (fewer rounds for a slow call)."""
    best, total = float("inf"), 0.0
    gc.collect()
    gc.disable()        # a collection would be charged to whichever run it fell in
    try:
        for _ in range(3):
            calls, spent, start = 0, 0.0, time.thread_time()
            while spent < 0.05:
                run()
                calls += 1
                spent = time.thread_time() - start
            best, total = min(best, spent / calls), total + spent
            if total > 1.0:
                break
    finally:
        gc.enable()
    return best


def assert_linear(run, full, short, what: str = "", quick: float | None = None) -> None:
    """``run(full)`` takes no more than its length allows, given that ``short``
    is ``full`` SHRINK times shorter."""
    start = time.thread_time()
    run(full)
    first = time.thread_time() - start
    if first < (QUICK if quick is None else quick):
        return
    if first > 1:       # a slow call far beyond linear: say so now, not after nine more calls
        short_time = cpu_seconds(lambda: run(short))
        if first > 2 * MOST * short_time:
            raise AssertionError(
                f"{what} {SHRINK} times the input took {first / short_time:.0f} times as long "
                f"({short_time:.4f} s and {first:.4f} s): the time is not linear")
    for _ in range(TRIES):
        long_time, short_time = cpu_seconds(lambda: run(full)), cpu_seconds(lambda: run(short))
        if long_time < MOST * short_time:
            return
    raise AssertionError(
        f"{what} {SHRINK} times the input took {long_time / short_time:.0f} times as long "
        f"({short_time:.4f} s and {long_time:.4f} s): the time is not linear")


def built(parts: tuple, shrink: int = 1) -> str:
    """The text of ``parts``: each a string as it is, or (unit, count) for ``unit``
    repeated ``count // shrink`` times. So a test can state an input and build it
    at full length or SHRINK times shorter."""
    return "".join(p if isinstance(p, str) else p[0] * (p[1] // shrink) for p in parts)
