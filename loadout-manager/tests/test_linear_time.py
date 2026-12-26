"""The growth check itself (linear_time.py)."""

import linear_time
import pytest


@pytest.mark.parametrize("ratios, linear", [
    ([8], True), ([23, 8], True), ([23, 23, 8], True), ([23, 23, 23, 8], False)])
def test_only_a_ratio_that_stays_high_fails(monkeypatch, ratios, linear):
    # cpu_seconds measures the full input, then the short one.
    times = iter([seconds for ratio in ratios for seconds in (ratio, 1)])
    monkeypatch.setattr(linear_time, "cpu_seconds", lambda run: next(times))
    monkeypatch.setattr(linear_time, "QUICK", -1)
    if linear:
        linear_time.assert_linear(len, "full", "short")
    else:
        with pytest.raises(AssertionError, match="23 times as long"):
            linear_time.assert_linear(len, "full", "short")


def test_a_quadratic_call_fails(monkeypatch):
    monkeypatch.setattr(linear_time, "QUICK", -1)     # however fast the machine
    def quadratic(text):
        return sum(1 for a in text for b in text if a > b)
    with pytest.raises(AssertionError, match="not linear"):
        linear_time.assert_linear(quadratic, "ab" * 800, "ab" * 100)
