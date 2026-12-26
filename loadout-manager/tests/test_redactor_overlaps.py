"""
Secret values that overlap one another in a text (#559 follow-up). Replaced one
form after another, the first one breaks the match of the next and leaves the
rest of it readable; every form is blanked wherever it is in the text as it came.
"""

import random
import re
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


def _runs_as_one(text):
    """A literal "*" and a "***" put in are told apart on a traced.Traced, not
    on a str: the two can then differ in how long a run of them is."""
    return re.sub(r"\*+", "*", text)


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
        if "*" in text:
            assert _runs_as_one(out.text) == _runs_as_one(redact(text)), (values, text)
        else:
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


# ── psql output and the assistant's scrub() ──────────────────────────────────
# Both replaced their values one after another too.

PAIR = "FAKEheadFAKEmid-partFAKEtail"
FIRST, SECOND = "FAKEheadFAKEmid-part", "FAKEmid-partFAKEtail"     # they share the middle


@pytest.mark.parametrize("value,out,shown", [
    ("abcab", "err abcabcab end", "err *** end"),             # overlaps itself
    ("cd'abcd", "x cd'abcd''abcd y", "x *** y"),              # as it is and as sent
])
def test_psql_output_with_overlapping_forms(api, value, out, shown):
    from api.secrets import _redact_psql
    assert _redact_psql(out, value) == shown


@pytest.mark.parametrize("cfg,also,text,shown", [
    ({"api_key": FIRST}, [SECOND], f"got {PAIR} end", "got *** end"),
    ({"api_key": "ab-9-ab"}, [], "got ab-9-ab-9-ab end", "got *** end"),
    ({"api_key": "FAKEkey-sharedTAIL", "base_url": "http://h/v1?k=sharedTAIL-more"}, [],
     "echo FAKEkey-sharedTAIL-more", "echo ***"),
    # redact() still reads what one value at a time leaves
    ({"api_key": "zzzzzzzzQ"}, ["Q_TOKEN"], "zzzzzzzzQ_TOKEN=old-9f3a", "***=***"),
])
def test_scrub_with_overlapping_values(api, cfg, also, text, shown):
    from api.assistant_providers import scrub
    assert scrub(text, cfg, *also) == shown


@pytest.mark.parametrize("env,cfg,text", [
    # an env value starting in a configured one, or going on past it
    (SECOND, {"api_key": FIRST}, f"got {PAIR} end"),
    ("FAKEkey-1234-FAKEmore", {"api_key": "FAKEkey-1234"}, "got FAKEkey-1234-FAKEmore end"),
    # a query value of base_url inside it
    ("FAKEpw-json-FAKErest", {"base_url": "http://h/v1?format=json"}, "got FAKEpw-json-FAKErest end"),
])
@pytest.mark.parametrize("where", ["docker/.env", "environment"])
def test_scrub_with_an_env_value_that_a_configured_one_overlaps(api, monkeypatch, where,
                                                              env, cfg, text):
    from api.assistant_providers import scrub
    if where == "environment":
        monkeypatch.setenv("FAKE_OVERLAP_API_KEY", env)
    else:
        _env(api, A=env)
    assert scrub(text, cfg) == "got *** end"


def test_scrub_shows_nothing_more_for_blanking_more(api):
    """One "***" for the overlap makes the text shorter than it was: what the
    cut at ERROR_CHARS dropped must not move up into it."""
    from api.assistant_providers import scrub
    text = f"{PAIR} " * 5 + "." * 250 + "MARK"
    assert scrub(text, {"api_key": FIRST}, SECOND) == "*** " * 5 + "." * 240 + "***"


def test_scrub_of_a_huge_text_with_overlaps_shows_nothing(api, monkeypatch):
    from api import assistant_providers as providers
    monkeypatch.setattr(providers, "_SCAN_CHARS", 100)
    assert providers.scrub(f"{PAIR} " + "." * 100, {"api_key": FIRST}, SECOND) == "***"
    # without an overlap its length does not matter
    assert providers.scrub(f"{FIRST} " + "." * 100, {"api_key": FIRST}) == "*** " + "." * 96


def test_scrub_of_a_huge_text_shows_its_start(api, monkeypatch):
    """Only the start of it is searched, and an env value in it, with no
    overlap, hides just itself."""
    from api import assistant_providers as providers
    _env(api, A=SECOND)
    monkeypatch.setattr(providers, "_SCAN_CHARS", 100)
    monkeypatch.setattr(providers, "ERROR_CHARS", 40)
    for length in (50, 1000):       # searched whole, and not
        text = f"said {SECOND} FAKEkey-1234 " + "." * length
        assert providers.scrub(text, {"api_key": "FAKEkey-1234"}) == "said *** *** " + "." * 27


def test_scrub_of_a_huge_text_that_is_mostly_values_shows_nothing(api, monkeypatch):
    """What is searched of it must reach past what is shown: here the cut goes
    through the last value, and half of it would be left to see."""
    from api import assistant_providers as providers
    monkeypatch.setattr(providers, "_SCAN_CHARS", 100)
    assert providers.scrub(FIRST * 9 + " the end " + FIRST, {"api_key": FIRST}) == "***"


def _one_at_a_time(text, forms):
    for form in forms:
        text = text.replace(form, "***")
    return text


def _from(traced, text):
    """The positions of ``text`` shown, but for a "*" in it: that cannot be told
    from one put in."""
    return {p for p in traced.at if p >= 0 and text[p] != "*"}


def test_psql_and_scrub_show_nothing_they_hid_before(api, monkeypatch):
    """Against one form replaced after another, as both did it: every character
    shown is one that was shown then, by its position in the text, and no form
    is. The values of docker/.env are drawn apart from those scrub() is given."""
    from api import assistant_providers as providers, secrets
    from api.traced import Traced
    atoms = ["a", "b", "ab", "x", " ", "=", '"', "'", ":", "/", "@", "?", "$", "#", "\n",
             "TOKEN", "_KEY", "://", "password", "sig"]
    rng = random.Random(584)

    def pieces(base, most):
        found = [base[i:i + rng.randint(4, 12)]
                 for i in (rng.randrange(len(base)) for _ in range(rng.randint(0, most)))]
        return [v for v in found if len(v) >= 4]

    for round_ in range(3000):
        used = atoms + ["*", "*"] if round_ % 3 == 0 else atoms
        base = "".join(rng.choice(used) for _ in range(rng.randint(6, 20)))
        values, env = pieces(base, 4) or ["abab"], pieces(base, 3)
        text = "".join(rng.choice([base, rng.choice(used), rng.choice(values + env)])
                       for _ in range(rng.randint(1, rng.choice([6, 40]))))
        case = (values, env, text)

        def traced():
            return Traced.of(text, bytearray(len(text)))

        def shown_of(new, forms):
            assert not any({p for p in new.at if p >= 0} & set(_found(text, f))
                           for f in forms), case
            return _from(new, text)

        # psql, without the lines and literals it drops first
        forms = [f for v in values for f in (v.replace("'", "''"), v)]
        new = secrets.blank_forms(traced(), forms, lambda t: t)
        assert shown_of(new, forms) <= _from(_one_at_a_time(traced(), forms), text), case

        # scrub(), with cuts short enough to matter
        scan, shown = rng.choice([(100_000, 300), (rng.randint(20, 300), rng.randint(5, 80))])
        monkeypatch.setattr(providers, "_SCAN_CHARS", scan)
        monkeypatch.setattr(providers, "ERROR_CHARS", shown)
        monkeypatch.setattr(secrets, "_secret_values", lambda: env)
        cfg, also = {"api_key": values[0]}, values[1:]
        forms = {f for v in values for f in providers.echo_forms(v) if len(f) >= 4}
        forms = sorted(forms, key=len, reverse=True)
        old = secrets.redact(_one_at_a_time(traced(), forms)[:scan])[:shown]
        new = providers.scrub(traced(), cfg, *also)
        out = providers.scrub(text, cfg, *also)
        every = forms + secrets.known_secrets()[0]
        assert not any(f in out for f in every if "*" not in f), case
        assert len(out) <= shown, case
        # A str is compared without positions: it may come out just as it did
        # where the traced.Traced is blanked further, or given up
        as_before = secrets.redact(_one_at_a_time(text, forms)[:scan])[:shown]
        if len(text) > scan and getattr(new, "text", new) == "***":
            assert out in ("***", as_before), case      # too long, or mostly values
            continue
        assert shown_of(new, every) <= _from(old, text), case
        assert out == as_before or _runs_as_one(out) == _runs_as_one(new.text), case
