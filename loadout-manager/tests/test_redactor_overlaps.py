"""
Secret values that overlap one another in a text (#559 follow-up). Replaced one
form after another, the first one breaks the match of the next and leaves the
rest of it readable; every form is blanked wherever it is in the text as it came.
"""

import random
import time

import pytest


def _env(api, **values):
    from api import secrets
    secrets.ENV_FILE.write_text("".join(f"{k}_KEY={v}\n" for k, v in values.items()))
    return secrets


def test_a_longer_form_does_not_break_an_older_one(api):
    """A value with an unterminated quote swallows the lines below it: compose
    quotes the file, and one form of it starts inside another."""
    from api import secrets
    text = ('\x1cA_KEY="\u1680\n\x1c\x85é_TOKEN\u200b\u3000=\u1680\'B_KEY=\x0b\u200b\x85\t"'
            "\u2028 #' # c\n")
    secrets.ENV_FILE.write_bytes(text.encode())
    assert secrets.redact(text) == '\x1cA_KEY="\u1680\n\x1c\x85***\n'


@pytest.mark.parametrize("values,text,shown", [
    # one starts in the other, either way round, and a chain of three
    ({"A": "abcdWXYZ", "B": "WXYZefgh"}, "x abcdWXYZefgh y", "x *** y"),
    ({"A": "WXYZefghij", "B": "abcdWXYZ"}, "x abcdWXYZefghij y", "x *** y"),
    ({"A": "abcdWXYZ", "B": "WXYZefgh", "C": "efghQRST"}, "abcdWXYZefghQRST", "***"),
    # a value that overlaps itself
    ({"A": "ab-9-ab"}, "ab-9-ab-9-ab done", "*** done"),
    # inside one another, or only side by side: as before
    ({"A": "abcdWXYZ", "B": "cdWX"}, "abcdWXYZ cdWX", "*** ***"),
    ({"A": "abcdWXYZ", "B": "efghQRST"}, "abcdWXYZefghQRSTabcdWXYZ", "*********"),
    # a value with a "*" also matched a "***" put in
    ({"A": "hunter2x", "B": "qq**"}, "qqhunter2x", "***"),
])
def test_all_of_overlapping_values_is_blanked(api, values, text, shown):
    assert _env(api, **values).redact(text) == shown


def test_the_rules_still_read_what_one_form_at_a_time_leaves(api):
    """Blanking all of "Q_TOKEN" hides the name `...TOKEN=` goes by."""
    secrets = _env(api, A="zzzzzzzzQ", B="Q_TOKEN")
    assert secrets.redact("zzzzzzzzQ_TOKEN=old-9f3a") == "***=***"


@pytest.mark.parametrize("line", [
    "x abcdWXYZefgh y", "abcdWXYZefgh token=old-9f3a ://u:pw-9f3a@h\n", "zzzzzzzzQ_TOKEN=old-9f3a",
])
def test_overlaps_in_a_traced_line(api, line):
    """receiver_mask runs the redactor on a Traced, which may have been
    rewritten before: the same text, each character from the position it says."""
    from api.traced import Traced
    secrets = _env(api, A="abcdWXYZ", B="WXYZefgh", C="zzzzzzzzQ", D="Q_TOKEN")
    redact = secrets.redactor()
    start = Traced.of("<< " + line, bytearray(len(line) + 3)).replace("<<", "***") + "\n"
    out = redact(start)
    assert out.text == redact(start.text)
    assert len(out.at) == len(out.text)
    assert all(("<< " + line)[p] == c for p, c in zip(out.at, out.text) if p >= 0)


def _found(text, value):
    at = text.find(value)
    while at >= 0:
        yield from range(at, at + len(value))
        at = text.find(value, at + 1)


def test_no_secret_more_shows_what_one_alone_would_blank(api, monkeypatch):
    """Random values that are pieces of one another, in random texts: each place
    of each value is blanked, whichever other values there are."""
    from api import secrets
    from api.traced import Traced
    atoms = ["a", "b", "ab", "x", " ", "=", '"', "'", ":", "/", "@", "?", "$", "*", "#", "\n",
             "TOKEN", "_KEY", "://", "password", "sig"]
    rng = random.Random(559)
    for _ in range(3000):
        base = "".join(rng.choice(atoms) for _ in range(rng.randint(6, 20)))
        values = [base[i:i + rng.randint(4, 12)]
                  for i in (rng.randrange(len(base)) for _ in range(rng.randint(1, 5)))]
        values = [v for v in values if len(v) >= 4]
        text = "".join(rng.choice([base, rng.choice(atoms), rng.choice(values or ["a"])])
                       for _ in range(rng.randint(1, 6)))
        monkeypatch.setattr(secrets, "_secret_values", lambda: values)
        redact = secrets.redactor()
        out = redact(Traced.of(text, bytearray(len(text))))
        assert out.text == redact(text), (values, text)
        for value in values:
            left = set(out.at) & set(_found(text, value))
            assert not left, (values, text, value)


@pytest.mark.parametrize("unit", [
    "abcdWXYZefgh ", "token=abcdWXYZefgh&x ://u:p@h ", "a",
])
def test_many_overlaps_are_redacted_in_linear_time(api, monkeypatch, unit):
    from api import secrets
    values = ["abcdWXYZ", "WXYZefgh"] + ["a" * n for n in range(4, 64)]
    monkeypatch.setattr(secrets, "_secret_values", lambda: values)
    text = unit * (200_000 // len(unit))
    started = time.process_time()
    shown = secrets.redact(text)
    assert time.process_time() - started < 5
    assert "abcd" not in shown and "efgh" not in shown and "aaaa" not in shown
