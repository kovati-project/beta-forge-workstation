"""Byte sizes from the storage and backup APIs are labelled in binary units.

`api.storage._fmt` and `api.backup._human` divide by 1024 at each step, so the
labels are KiB, MiB, GiB, TiB (and PiB), not KB, MB, GB, TB (found in #730).
These tests pin both the divisor and the label: a change to / 1000 fails here.
"""

import pytest

KIB = 1024
MIB = 1024 ** 2
GIB = 1024 ** 3
TIB = 1024 ** 4
PIB = 1024 ** 5


@pytest.mark.parametrize("n, label", [
    (0, "0.0 B"),
    (512, "512.0 B"),
    (KIB, "1.0 KiB"),
    (8 * MIB, "8.0 MiB"),
    (int(1.5 * GIB), "1.5 GiB"),
    (7 * TIB, "7.0 TiB"),
    (2 * PIB, "2.0 PiB"),
    (1000 ** 3, "953.7 MiB"),   # a decimal GB is less than a GiB
])
def test_storage_fmt_is_binary(lm, n, label):
    from api.storage import _fmt
    assert _fmt(n) == label


@pytest.mark.parametrize("n, label", [
    (0, "0 B"),
    (1023, "1023 B"),
    (KIB, "1.0 KiB"),
    (MIB, "1.0 MiB"),
    (13207024435, "12.3 GiB"),
    (3 * TIB, "3.0 TiB"),
    (1000 ** 4, "931.3 GiB"),   # a decimal TB is less than a TiB
])
def test_backup_human_is_binary(lm, n, label):
    from api.backup import _human
    assert _human(n) == label
