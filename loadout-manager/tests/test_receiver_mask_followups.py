"""Follow-ups to the masking of receiver secrets (#530, #536): numbers, header
and OAuth2 parameter maps, nothing shown that was blanked before, a config that
cannot be read, and the live log stream. All values here are fake; the secrets carry
"9f3a" or are the digit runs 7351 / 8642."""

import logging
import random
import re
from urllib.parse import urlsplit

import pytest
import yaml
from linear_time import MOST, SHRINK, assert_linear, built, cpu_seconds

from test_logs_and_storage_summary import (  # noqa: F401
    _no_leaked_stream_slots, _wait_streams_drained)
from test_mutating_endpoints import am  # noqa: F401  (fixture)
from test_service_gates_and_storage_delete import FakeContainer

URL = "/api/operations/alert-routing"
ROUTE = {"receiver": "r"}

# Written as YAML: how a number is written is part of what is tested
NUMBERS = """\
global:
  smtp_auth_password: 73519246
route:
  receiver: r
receivers:
- name: r
  pagerduty_configs:
  - routing_key: 007351
    service_key: 86420.50
  webhook_configs:
  - url: http://gw.example.com/
    max_alerts: 5
    send_resolved: true
    http_config:
      basic_auth:
        username: u
        password: 7351:8642
      http_headers:
        X-Api:
          values: [86427351]
time_intervals:
- name: office
  time_intervals:
  - times:
    - start_time: 09:00
      end_time: 17:00
"""
NUMBER_TEXTS = ["73519246", "007351", "86420.50", "7351:8642", "86427351"]


def test_numbers_are_masked_in_alert_routing(am):
    am.path.write_text(NUMBERS)
    r = am.client.get(URL)
    assert r.status_code == 200, r.text
    receiver = r.json()["receivers"][0]
    assert receiver["pagerduty_configs"][0] == {"routing_key": "••••••", "service_key": "••••••"}
    hook = receiver["webhook_configs"][0]
    assert hook["max_alerts"] == 5 and hook["send_resolved"] is True      # not secrets
    assert hook["http_config"]["basic_auth"]["password"] == "••••••"
    assert hook["http_config"]["http_headers"]["X-Api"]["values"] == ["••••••"]


def test_numbers_are_blanked_in_the_log_as_written(api, tmp_path):
    from api import receiver_mask
    path = tmp_path / "alertmanager.yml"
    path.write_text(NUMBERS)
    redact = receiver_mask.log_redactor("alertmanager", str(path))
    for text in NUMBER_TEXTS:
        assert redact(f"auth failed for {text} REASON\n") == "auth failed for *** REASON\n"


@pytest.mark.parametrize("changed", [False, True])
def test_a_patch_saves_numbers_as_they_were_written(am, changed):
    am.path.write_text(NUMBERS)
    body = am.client.get(URL).json()
    if changed:                         # an entry added: matched by look, not place
        body["receivers"][0]["webhook_configs"].insert(0, {"url": "http://new.example.com/"})
    r = am.client.patch(URL, json=body)
    assert r.status_code == 200, r.text
    saved = am.path.read_text()
    for line in ("smtp_auth_password: 73519246\n", "routing_key: 007351\n",
                 "service_key: 86420.50\n", "password: 7351:8642\n", "- 86427351\n",
                 "start_time: 09:00\n", "end_time: 17:00\n", "max_alerts: 5\n"):
        assert line in saved, saved


def test_a_date_is_saved_as_it_was_written(am):
    am.path.write_text("route: {receiver: r}\nreceivers:\n- name: r\nglobal:\n"
                       "  2020-1-1: 2020-01-02\n  t: 2020-12-25t10:00:00.5+02:00\n")
    assert am.client.patch(URL, json={"route": ROUTE}).status_code == 200
    saved = am.path.read_text()
    assert "  2020-1-1: 2020-01-02\n" in saved and "  t: 2020-12-25t10:00:00.5+02:00\n" in saved


# A date key and the same date in quotes are two keys: neither may drop the other
SAME_DATE = ("route: {receiver: r}\nreceivers:\n- name: r\nglobal:\n"
             "  2020-01-01: {smtp_auth_password: fake-9f3a}\n  '2020-01-01': {}\n")


def test_a_date_key_and_its_text_are_two_keys(am, api, tmp_path):
    from api import receiver_mask
    am.path.write_text(SAME_DATE)
    redact = receiver_mask.log_redactor("alertmanager", str(am.path))
    assert redact("x fake-9f3a y\n") == "x *** y\n"
    assert receiver_mask.scrub_error("x fake-9f3a y", receiver_mask.load_config(SAME_DATE)) == "x *** y"
    assert am.client.patch(URL, json={"route": ROUTE}).status_code == 200
    assert yaml.safe_load(am.path.read_text())["global"] == yaml.safe_load(SAME_DATE)["global"]


def test_a_new_number_replaces_a_stored_one(am):
    am.path.write_text(NUMBERS)
    body = am.client.get(URL).json()
    body["receivers"][0]["pagerduty_configs"][0]["routing_key"] = 99887766
    assert am.client.patch(URL, json=body).status_code == 200
    saved = yaml.safe_load(am.path.read_text())["receivers"][0]["pagerduty_configs"][0]
    assert saved["routing_key"] == 99887766 and saved["service_key"] == 86420.5


# ── proxy_connect_header and oauth2.endpoint_params ──────────────────────────
PROXY = "Basic ZmFrZTpwcm94eS05ZjNh"
MAPS = {
    "route": ROUTE,
    "receivers": [{"name": "r", "webhook_configs": [{
        "url": "http://gw.example.com/",
        "http_config": {
            "proxy_connect_header": {"Proxy-Authorization": [PROXY], "X-Extra": ["extra-9f3a"]},
            "oauth2": {
                "client_id": "workstation",
                "endpoint_params": {"audience": "aud-9f3a", "assertion": "assert-9f3a"},
                "proxy_connect_header": {"X-Token-Proxy": ["oauthproxy-9f3a"]},
            },
        },
    }]}],
}
MAP_SECRETS = [PROXY, PROXY.split()[1], "extra-9f3a", "aud-9f3a", "assert-9f3a", "oauthproxy-9f3a"]


def _http_config(path):
    return yaml.safe_load(path.read_text())["receivers"][0]["webhook_configs"][0]["http_config"]


def test_header_and_parameter_maps_are_masked_and_round_trip(am):
    am.path.write_text(yaml.safe_dump(MAPS))
    body = am.client.get(URL).json()
    assert "9f3a" not in str(body) and "ZmFrZT" not in str(body)
    hc = body["receivers"][0]["webhook_configs"][0]["http_config"]
    assert hc["proxy_connect_header"]["Proxy-Authorization"] == ["••••••"]
    assert hc["oauth2"]["endpoint_params"] == {"audience": "••••••", "assertion": "••••••"}
    assert hc["oauth2"]["client_id"] == "workstation"

    assert am.client.patch(URL, json=body).status_code == 200
    assert _http_config(am.path) == MAPS["receivers"][0]["webhook_configs"][0]["http_config"]

    hc["oauth2"]["endpoint_params"]["audience"] = "other"       # one edited, the rest kept
    assert am.client.patch(URL, json=body).status_code == 200
    saved = _http_config(am.path)
    assert saved["oauth2"]["endpoint_params"] == {"audience": "other", "assertion": "assert-9f3a"}
    assert saved["proxy_connect_header"]["Proxy-Authorization"] == [PROXY]


def test_a_renamed_parameter_cannot_take_a_masked_value(am):
    am.path.write_text(yaml.safe_dump(MAPS))
    body = am.client.get(URL).json()
    params = body["receivers"][0]["webhook_configs"][0]["http_config"]["oauth2"]["endpoint_params"]
    params["renamed"] = params.pop("audience")
    before = am.path.read_text()
    r = am.client.patch(URL, json=body)
    assert r.status_code == 422 and "endpoint_params.renamed" in r.text
    assert am.path.read_text() == before


@pytest.mark.parametrize("secret", MAP_SECRETS)
def test_header_and_parameter_maps_are_blanked_in_logs(api, secret):
    from api import receiver_mask
    scrubbed = receiver_mask.scrubber(MAPS)(f"proxy said {secret} REASON")
    assert scrubbed == "proxy said *** REASON"
    assert secret not in receiver_mask.scrub_error(f"bad {secret}", MAPS)


# ── What was blanked before stays blanked ────────────────────────────────────
ORDINARY = {"receivers": [{
    "name": "r",
    "pagerduty_configs": [{"routing_key": "critical"}],
    "opsgenie_configs": [{"api_key": "changeme"}],
    "webhook_configs": [
        {"url": "https://alert@gw.example.com/api/v1/notify?priority=high&send=true#warning"}],
}]}


@pytest.mark.parametrize("word", ["critical", "changeme", "alert", "high", "true", "warning"])
def test_an_ordinary_word_that_is_configured_is_blanked(api, word):
    from api import receiver_mask
    assert receiver_mask.scrubber(ORDINARY)(f"refused {word} REASON") == "refused *** REASON"


# A secret that starts with a character no URL starts with: the URL is one only
# once the secret is taken out.
@pytest.mark.parametrize("first", ['`', '"', "'", "<", "\\"])
def test_a_url_that_starts_with_a_secret_shows_no_path(api, tmp_path, first):
    from api import receiver_mask
    password = first + "abc-9f3a"
    config = _one(basic_auth={"password": password})
    for url, shown in ((f"https://{password}@h.example/TAILxyz?x=TAILxyz",
                        "https://h.example/••••••"),
                       (f"https://{password}/TAILxyz", "https://***/••••••")):
        line = f"Post {url} failed"
        assert _view(api, tmp_path, config, line) == f"Post {shown} failed"
        assert receiver_mask.scrub_error(line, config) == f"Post {shown} failed"


def test_a_host_that_starts_like_a_configured_url_is_not_shown(api, tmp_path):
    config = _one("https://nddz0@gcmfz")
    assert _view(api, tmp_path, config, "https://nddz0@gcmfzhdkcf") == "https://gcmfz/••••••"


def test_the_stamp_and_the_line_ending_stay(api, tmp_path):
    config = _one(basic_auth={"password": "abc-9f3a"})
    text = f"{STAMP}one abc-9f3a\r\n{STAMP}two\n\nabc-9f3a"
    assert _view(api, tmp_path, config, text) == f"{STAMP}one ***\r\n{STAMP}two\n\n***"


def test_a_long_answer_is_cut_no_later_than_before(api):
    from api import receiver_mask
    config = _one(proxy_connect_header={"X": ["long-header-value-9f3a"]})
    text = "long-header-value-9f3a " + "a" * 270 + " END-OF-LINE"
    shown = receiver_mask.scrub_error(text, config)
    assert shown == "*** " + "a" * 270 + " END-OF"         # as far as character 300 of ``text``


# ── A config that cannot be read ─────────────────────────────────────────────
# PyYAML raises more than YAMLError, and several of those messages quote a value.
BROKEN = [
    b"a: !!int fake-9f3a\n",            # ValueError
    b"a: !!float fake-9f3a\n",          # ValueError
    b"a: !!bool fake-9f3a\n",           # KeyError
    b"a: !!timestamp fake-9f3a\n",      # AttributeError
    b"password: fake-9f3a\n\xff\n",     # UnicodeDecodeError
    b'password: "fake-9f3a" oops\n',    # YAMLError
]


@pytest.mark.parametrize("doc", BROKEN)
def test_a_patch_over_an_unreadable_config_is_a_clean_500(am, caplog, doc):
    am.path.write_bytes(doc)
    with caplog.at_level(logging.DEBUG):
        for body in ({"route": ROUTE}, {"receivers": [{"name": "r"}]}):
            r = am.client.patch(URL, json=body)         # raises if the route does
            assert r.status_code == 500
            assert r.json()["detail"]["message"].startswith("Failed to read")
            assert "9f3a" not in r.text
        assert am.client.get(URL).status_code == 500
    assert "Failed to read the Alertmanager config" in caplog.text
    assert "9f3a" not in caplog.text and "Traceback" not in caplog.text
    assert am.path.read_bytes() == doc and am.fake.calls == []


@pytest.mark.parametrize("doc", BROKEN)
def test_the_log_view_survives_any_config(api, tmp_path, caplog, doc):
    from api import receiver_mask
    path = tmp_path / "alertmanager.yml"
    path.write_bytes(doc)
    with caplog.at_level(logging.DEBUG):
        redact = receiver_mask.log_redactor("alertmanager", str(path))
        shown = redact(f"{STAMP}get https://h.example.com/tok-9f3a REASON\n")
    if b"!!bool" in doc or b"!!timestamp" in doc:       # not one of the usual errors
        assert shown.startswith(f"{STAMP}(not shown: scrubbing it failed with ")
        assert "9f3a" not in shown and "REASON" not in shown and shown.endswith("\n")
    else:
        assert shown == f"{STAMP}get https://h.example.com/•••••• REASON\n"
    assert "9f3a" not in caplog.text


# A lone surrogate parses, and then fails where the secrets' encoded forms are
# made (a ValueError): that is no reason to mask only URLs.
UNUSABLE = [
    'oauth2: {endpoint_params: {audience: "\\uD800"}}',
    'proxy_connect_header: {X: ["\\uD83D\\uDE00"]}',
    'oauth2: {client_secret: "\\uD800"}',
]


@pytest.mark.parametrize("extra", UNUSABLE)
def test_a_value_the_scrubber_cannot_take_shows_nothing(api, tmp_path, extra):
    from api import receiver_mask
    path = tmp_path / "alertmanager.yml"
    path.write_text("receivers:\n- name: a\n  webhook_configs:\n  - url: http://h.example/\n"
                    "    http_config:\n      basic_auth: {password: fake-9f3a}\n"
                    f"      {extra}\n")
    note = "(not shown: scrubbing it failed with UnicodeEncodeError)"
    view = receiver_mask.log_redactor("alertmanager", str(path))
    assert view(f"{STAMP}pw=fake-9f3a\nmore fake-9f3a\n") == f"{STAMP}{note}\n{note}\n"
    config = receiver_mask.load_config(path.read_text())
    assert receiver_mask.scrub_error("pw=fake-9f3a", config) == note


@pytest.mark.parametrize("where", ["_rewriter", "_finder"])
@pytest.mark.parametrize("error", [ValueError, OSError, yaml.YAMLError, RecursionError])
def test_a_failure_to_build_the_scrubber_shows_nothing(api, tmp_path, monkeypatch, where, error):
    from api import receiver_mask

    def fail(configs):
        if any(c is not None for c in configs):
            raise error("fake-9f3a")
        return lambda text: text

    monkeypatch.setattr(receiver_mask, where, fail)
    shown = _view(api, tmp_path, _one(basic_auth={"password": "fake-9f3a"}), "pw=fake-9f3a")
    assert shown == f"(not shown: scrubbing it failed with {error.__name__})"


def test_a_failure_to_scrub_a_line_shows_nothing_of_it(api, tmp_path, monkeypatch):
    from api import traced

    def fail(self, limit=None):
        raise ValueError("fake-9f3a")

    monkeypatch.setattr(traced.Traced, "shown", fail)
    shown = _view(api, tmp_path, _one(), f"{STAMP}pw=fake-9f3a\n")
    assert shown == f"{STAMP}(not shown: scrubbing it failed with ValueError)\n"


@pytest.mark.parametrize("receivers", ["5", "[{name: [x]}]", "nonsense"])
def test_new_receivers_can_replace_broken_ones(am, receivers):
    am.path.write_text(f"route: {{receiver: r}}\nreceivers: {receivers}\n")
    r = am.client.patch(URL, json={"receivers": [{"name": "r"}]})
    assert r.status_code == 200, r.text
    assert yaml.safe_load(am.path.read_text())["receivers"] == [{"name": "r"}]


# ── The live stream ──────────────────────────────────────────────────────────
SLACK = "https://hooks.slack.example/services/T000/B000/XyZslack9f3a"
STAMP = "2026-12-25T10:00:00.123456789Z "


class Chunks(FakeContainer):
    """A container whose log stream yields ``chunks()``."""

    def __init__(self, chunks):
        super().__init__("alertmanager", "exited")
        self.chunks = chunks

    def start(self):
        self.status = "exited"

    def logs(self, **kw):
        return self.chunks()


@pytest.fixture
def stream(api, monkeypatch, tmp_path):
    """stream(chunks): the data lines of GET /logs/stream."""
    from api import operations, services
    path = tmp_path / "alertmanager.yml"
    path.write_text(yaml.safe_dump({"receivers": [{"name": "r", "slack_configs": [{"api_url": SLACK}]}]}))
    monkeypatch.setattr(operations, "ALERTMANAGER_CONFIG", str(path))

    def run(chunks):
        monkeypatch.setattr(services, "_get_container", lambda name: Chunks(chunks))
        r = api.client.get("/api/services/alertmanager/logs/stream")
        assert r.status_code == 200
        _wait_streams_drained()
        return [e[len("data: "):] for e in r.text.split("\n\n") if e]

    run.config = path
    return run


@pytest.mark.parametrize("piece", ["XyZslack9f3a", "services/T000", "https://hooks", "com/"])
def test_a_url_split_across_chunks_is_masked(stream, piece):
    line = f"{STAMP}Post {SLACK}: REASON\n".encode()
    at = max(line.find(piece.encode()), 0) + 4
    lines = stream(lambda: iter([line[:at], line[at:]]))
    # "***" after the mask: the rest of a path that the first read cut in two
    assert lines in ([f"{STAMP}Post https://hooks.slack.example/•••••• REASON"],
                     [f"{STAMP}Post https://hooks.slack.example/••••••*** REASON"])
    assert not any(secret in lines[0] for secret in ("T000", "B000", "XyZ", "9f3a"))


def test_one_byte_chunks_give_whole_lines(stream):         # as for a tty container
    text = f"{STAMP}é path /services/T000/B000/XyZslack9f3a\n{STAMP}last, no newline".encode()
    lines = stream(lambda: (text[i:i + 1] for i in range(len(text))))
    # (the two bytes of the é came apart: each read is decoded alone)
    assert lines == [f"{STAMP} path /***", f"{STAMP}last, no newline"]


def test_lines_that_share_a_chunk_are_not_held(stream):
    lines = stream(lambda: iter([b"one\ntwo\nthr", b"ee\n"]))
    assert lines == ["one", "two", "three"]


def test_a_carriage_return_sends_what_is_held(stream):
    lines = stream(lambda: iter([b"10%\r20%", b"\r30% /services/T000/B000/XyZsl", b"ack9f3a\r",
                                 b"\ndone\r", b"\n", b"\nlast"]))
    assert lines == ["10%", "20%", "30% /***", "done", "", "last"]


def test_an_endless_line_is_sent_in_pieces(stream, monkeypatch):
    from api import services
    monkeypatch.setattr(services, "MAX_HELD_LOG_BYTES", 10)
    lines = stream(lambda: iter([b"0123456", b"789abc", b"def\n"]))
    assert lines == ["0123456789abc", "def"]


def test_a_config_changed_during_a_stream_is_picked_up(stream):
    new = {"receivers": [{"name": "r", "pagerduty_configs": [{"routing_key": "added-9f3a"}]}]}

    def chunks():
        yield b"first added-9f3a\n"                     # not a secret yet
        stream.config.write_text(yaml.safe_dump(new))
        yield b"then added-"                            # and split over the change
        yield b"9f3a\n"

    assert stream(chunks) == ["first added-9f3a", "then ***"]


# ── Under a map, the user chooses the names ──────────────────────────────────
# The scrubber before #540 went by the name of a map's key: it blanked a value
# under a name like a secret's, and took apart one under a name like a URL's.
# Whatever it blanked there is still blanked: these cover every such case.
MAP_NAMES = ["api_key", "routing_key", "service_key", "user_key", "password", "token",
             "client_secret", "credentials", "X-Api-Key", "audience", "url", "redirect_url",
             "token_url", "x_file"]
MAP_VALUES = ["hunterzz", "critical", "Zq9xKw2m", "12345678", "longlettersonlytoken"]


def _in_maps(name, value):
    """The configs that hold ``value`` under ``name`` in each map."""
    for http in ({"proxy_connect_header": {name: [value]}},
                 {"oauth2": {"endpoint_params": {name: value}}},
                 {"oauth2": {"proxy_connect_header": {name: [value]}}}):
        yield {"receivers": [{"name": "r", "webhook_configs": [{"http_config": http}]}]}


@pytest.mark.parametrize("name", MAP_NAMES)
def test_every_value_in_a_map_is_blanked(api, name):
    from api import receiver_mask
    for value in MAP_VALUES:
        for config in _in_maps(name, value):
            scrub = receiver_mask.scrubber(config)
            assert re.fullmatch(r"refused (\*\*\*|••••••) REASON",
                                scrub(f"refused {value} REASON")), config


URL_PARTS = ["https://{}@h.example/x", "https://u:{}@h.example/x", "https://h.example/a?x={}",
             "https://h.example/a?token={}", "https://h.example/a#{}", "https://h.example/a?{}",
             "https://h.example/{}", "https://h.example/cb/{}"]


@pytest.mark.parametrize("name", ["redirect_url", "audience", "X-Url"])
@pytest.mark.parametrize("template", URL_PARTS)
def test_the_parts_of_a_url_in_a_map_are_blanked(api, name, template):
    from api import receiver_mask
    for value in MAP_VALUES:
        # a short plain last segment behind others is no token, here as anywhere
        if "/cb/" in template and not (len(value) >= 16 or any(c.isdigit() for c in value)):
            continue
        for config in _in_maps(name, template.format(value)):
            scrub = receiver_mask.scrubber(config)
            assert re.fullmatch(r"unknown code (\*\*\*|••••••) REASON",
                                scrub(f"unknown code {value} REASON")), config


def test_a_url_in_a_map_under_a_url_name_needs_no_scheme(api):
    from api import receiver_mask
    for config in _in_maps("redirect_url", "h.example/cb/Zq9xKw2m"):
        assert receiver_mask.scrubber(config)("code Zq9xKw2m") == "code ***"


def test_a_pagerduty_detail_named_like_a_key_is_blanked(api):
    from api import receiver_mask
    config = {"receivers": [{"name": "r", "pagerduty_configs": [{"details": {"api_key": "hunterzz"}}]}]}
    assert receiver_mask.scrubber(config)("refused hunterzz") == "refused ***"


def test_a_stream_that_fails_sends_the_held_line_first(stream):
    def chunks():
        yield b"one\ncut off at /services/T000/B000/"
        yield b"XyZslack9f3a"
        raise RuntimeError("read timed out")

    assert stream(chunks) == [
        "one", "cut off at /***",
        "Error: could not read the logs of alertmanager; see the loadout-manager log"]


# ── Parts of a URL ───────────────────────────────────────────────────────────
PUNCTUATED = ["sk-abcd-efgh", "my-pass-word!", "p@ssword", "abc_def.ghi", "correct+horse",
              "a=bcdefgh", "tok%20en"]
PLACES = ["https://{}@h.example/x", "https://h.example/a#{}", "https://h.example/a?x={}",
          "https://h.example/a?{}"]


@pytest.mark.parametrize("value", PUNCTUATED)
@pytest.mark.parametrize("place", PLACES)
def test_a_part_of_a_url_is_blanked(api, place, value):
    from api import receiver_mask
    scrub = receiver_mask.scrubber({"receivers": [{"webhook_configs": [{"url": place.format(value)}]}]})
    assert scrub(f"refused {value} REASON") == "refused *** REASON"


@pytest.mark.parametrize("url,value", [
    ("https://h.example/a?sesame", "sesame"),                 # a bare ?value may be a token
    ("https://h.example/a?b=1&sesame", "sesame"),
    ("https://h.example/a#token=sesame", "sesame"),
    ("https://h.example/a#x=1&api_key=sesame", "sesame"),
    ("https://h.example/a#token=p@ssword", "p@ssword"),
])
def test_bare_queries_and_named_fragment_values_are_blanked(api, url, value):
    from api import receiver_mask
    scrub = receiver_mask.scrubber({"receivers": [{"webhook_configs": [{"url": url}]}]})
    assert scrub(f"refused {value} REASON") == "refused *** REASON"


def test_stored_numbers_written_differently_are_not_one(am):
    am.path.write_text("route: {receiver: r}\nreceivers:\n- name: r\n  pagerduty_configs:\n"
                       "  - {routing_key: 007, send_resolved: true}\n"
                       "  - {routing_key: 7, send_resolved: false}\n")
    body = am.client.get(URL).json()
    entries = body["receivers"][0]["pagerduty_configs"]
    assert am.client.patch(URL, json=body).status_code == 200       # unchanged: by place
    saved = am.path.read_text()
    assert "routing_key: 007\n" in saved and "routing_key: 7\n" in saved
    # moved, and looking like the first: it may mean either number
    body["receivers"][0]["pagerduty_configs"] = [{"routing_key": "new-9f3a"}, entries[0]]
    r = am.client.patch(URL, json=body)
    assert r.status_code == 422, r.text
    assert am.path.read_text() == saved


# ── One value inside another ─────────────────────────────────────────────────
# Everything is looked for in the text as it came, so that blanking a short value
# cannot leave the rest of what holds it.
SLACK_PATH = "https://hooks.example/services/T0AB12/B0CD34/Xy1234ZzQqRrSsTt"
GONE = "old url https://hooks.example/services/removed/SECRETpath99 failed"


def _one(url=SLACK_PATH, **http):
    return {"receivers": [{"name": "a", "webhook_configs": [{"url": url, "http_config": http}]}]}


@pytest.mark.parametrize("config,text,shown", [
    (_one(proxy_connect_header={"X-Forwarded-Proto": ["https"]}), GONE,
     "old url ***://hooks.example/•••••• failed"),
    (_one(oauth2={"endpoint_params": {"resource": "https"}}), GONE,
     "old url ***://hooks.example/•••••• failed"),
    (_one(basic_auth={"password": 1234}), "unknown token Xy1234ZzQqRrSsTt", "unknown token ***"),
    (_one(proxy_connect_header={"X-A": ["1234"]}), "unknown token Xy1234ZzQqRrSsTt",
     "unknown token ***"),
    (_one("https://ntfy.sh/acme-prod-alerts-9", proxy_connect_header={"X-Env": ["prod"]}),
     "topic acme-prod-alerts-9 denied", "topic *** denied"),
    (_one(proxy_connect_header={"P": ["Token Xy1234Zz"]}), "unknown Xy1234ZzQqRrSsTt",
     "unknown ***"),
    (_one(basic_auth={"password": 8080}), "dial https://u:p@h:8080/secretpath",
     "dial https://h:***/••••••"),
    (_one(proxy_connect_header={"X-Env": ["example"]}), GONE,
     "old url https://hooks.***/•••••• failed"),
    (_one(basic_auth={"password": "ab cd"}), "get https://h.example/a?p=ab cd&q=rest-9f3a x",
     "get https://h.example/•••••• x"),
])
def test_a_value_inside_another_leaves_nothing_of_it(api, config, text, shown):
    from api import receiver_mask
    assert receiver_mask.scrubber(config)(text) == shown


def test_quoted_values_are_blanked_however_the_backticks_pair(api):
    from api import receiver_mask
    scrub = receiver_mask.scrubber()
    assert "9f3a" not in scrub("!!str `x !!str ` y-9f3a !!str `")


def _view(api, tmp_path, config, line):
    from api import receiver_mask
    path = tmp_path / "am.yml"
    path.write_text(yaml.safe_dump(config))
    return receiver_mask.log_redactor("alertmanager", str(path))(line)


@pytest.mark.parametrize("word", ["password", "token", "PASSWORD"])
def test_a_value_that_names_a_secret_does_not_unhide_it(api, tmp_path, word):
    config = _one(oauth2={"endpoint_params": {"grant_type": word}})
    for text in (f"login failed {word}=stale-9f3a", f'bad {word}: "stale-9f3a"',
                 f"get /x?sig=stale-9f3a {word}"):
        assert "9f3a" not in _view(api, tmp_path, config, text), text


def test_a_value_inside_a_secret_of_docker_env_leaves_nothing_of_it(api, tmp_path):
    from api import secrets
    secrets.ENV_FILE.write_text("POSTGRES_PASSWORD=abc1234def\n")
    config = _one(basic_auth={"password": 1234})
    assert _view(api, tmp_path, config, "auth abc1234def REASON") == "auth *** REASON"


# Pieces that overlap one another and what the rules go by
ATOMS = ["https", "http", "prod", "1234", "8080", "Xy1234Zz", "Xy1234ZzQqRrSsTt", "password",
         "token", "example", "hooks", "removed", "ab cd", 'qu"ote', "acme-prod-9", "SECRETpath99",
         "://", "@", "****", "sig"]
GLUE = ["", " ", "/", ":", "-", "=", '"', ".", "?", "&", "#"]


def _text(rng, pieces=8):
    out = []
    for _ in range(rng.randint(1, pieces)):
        out.append(rng.choice(ATOMS + ["https://", "password=", "?sig=", "!!str `"]))
        out.append(rng.choice(GLUE))
    return "".join(out)


def _random_config(rng):
    pick = lambda: rng.choice(ATOMS) + rng.choice(["", rng.choice(ATOMS)])    # noqa: E731
    url = rng.choice(["https://{0}.example/{1}/{2}?q={3}#{4}", "https://u:{0}@{1}.example/{2}",
                      "http://{0}@h.example:8080/{1}", "https://h.example/{0}?{1}"])
    url = url.format(*(pick() for _ in range(5)))
    http = rng.choice([{"basic_auth": {"password": pick()}},
                       {"proxy_connect_header": {"H": [pick()]}},
                       {"oauth2": {"endpoint_params": {"p": rng.choice([pick(), url])}}}])
    return _one(url, **http)


def _visible(trace):
    """The positions of the line that are shown."""
    return {p for p in trace.at if p >= 0 and not trace.hidden[p]}


def test_one_more_value_never_shows_more(api):
    """A header or parameter value more in the config shows nothing that was
    hidden without it; and no configured secret is left showing."""
    from api import receiver_mask, secrets
    known = secrets.redactor()
    rng = random.Random(540)
    for _ in range(1500):
        base = _random_config(rng)
        extra = _one("http://gw.example.com/", proxy_connect_header={
            "H": [rng.choice(ATOMS) + rng.choice(["", rng.choice(ATOMS)])]})
        text = _text(rng) + _random_config(rng)["receivers"][0]["webhook_configs"][0]["url"]
        text = rng.choice([text, text + rng.choice(GLUE) + _text(rng)])
        url = base["receivers"][0]["webhook_configs"][0]["url"]
        text = rng.choice([text, f"{text} {url}"])
        before = _visible(receiver_mask.scrubber(base).trace(text, known))
        after = _visible(receiver_mask.scrubber(base, extra).trace(text, known))
        assert after <= before, (base, extra, text)
        for config in (base, extra):
            http = config["receivers"][0]["webhook_configs"][0]["http_config"]
            secret = (http.get("basic_auth", {}).get("password")
                      or http.get("proxy_connect_header", {}).get("H", [None])[0])
            if secret and len(secret) >= 4:
                at = text.find(secret)
                while at >= 0:
                    assert after.isdisjoint(range(at, at + len(secret))), (secret, text)
                    at = text.find(secret, at + 1)


# ── Never more than before ───────────────────────────────────────────────────
def _before(config):
    """The scrubber as it was, step by step on a str: what it blanked is the
    least that must stay blanked (scrub(line), or with the line's stamp and end
    around). Kept here as the measure; do not share code with the one under
    test."""
    from api import secrets
    from api.receiver_mask import mask_url
    from api.url_mask import echo_forms, url_secrets

    def values(node, kind=None):
        if isinstance(node, str):
            if kind is not None:
                yield kind, node
        elif isinstance(node, dict):
            for k, v in node.items():
                k = str(k).lower()
                named = (None if k.endswith(("_file", "_files")) or k == "files"
                         else "url" if "url" in k
                         else "secret" if re.search("token|secret|passw|credential|key", k)
                         or k == "values" else None)
                yield from values(v, named)
        elif isinstance(node, list):
            for v in node:
                yield from values(v, kind)

    whole, parts = {}, set()
    for kind, value in values(config):
        if kind != "url":
            for text in (value, *value.splitlines()):
                whole.update((form, "***") for form in echo_forms(text.strip()))
            continue
        shown = mask_url(value)
        if shown != value:
            whole.update((form, shown) for form in echo_forms(value))
        found = url_secrets(value)
        path = urlsplit(value).path
        segments = [s for s in path.split("/") if s]
        if segments:
            found.append(path.strip("/"))
            if len(segments[-1]) >= 16 or any(c.isdigit() for c in segments[-1]):
                found.append(segments[-1])
            found += [s for s in segments if len(s) >= 6 and any(c.isdigit() for c in s)]
        for part in found:
            if part:
                parts.update(echo_forms(part))

    def scrub(line, stamp="", end=""):
        for form in sorted(whole, key=len, reverse=True):
            if len(form) >= 4:
                line = line.replace(form, whole[form])
        line = re.sub(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>`\\]+""",
                      lambda m: mask_url(m.group()), line)
        for form in sorted(parts, key=len, reverse=True):
            if len(form) >= 4:
                left = r"(?<![\w-])" if re.match(r"\w", form) else ""
                line = re.sub(left + re.escape(form) + r"(?![\w-])", "***", line)
        line = re.sub(r"(!!\w+ )`[^`]*`", r"\1`***`", line)
        return secrets.redact_log(stamp + line + end)

    return scrub


def _only_blanks_more(ours, before):
    """Is ``ours`` what ``before`` shows with nothing but more of it "***"?"""
    reach = [set() for _ in range(len(ours) + 3)]   # where in ``before``, at each of ``ours``
    reach[0] = {0}
    for i, char in enumerate(ours):
        if reach[i] and ours.startswith("***", i):      # it may stand for anything
            reach[i + 3].update(range(min(reach[i]), len(before) + 1))
        reach[i + 1].update(j + 1 for j in reach[i] if before[j:j + 1] == char)
    return len(before) in reach[len(ours)]


# Characters that end a URL or a quoted value, first and inside a secret
ODD = ["`abc1def", '"abc1def', "'abc1def", "<abc1def", "\\abc1def", "pa`ss", 'pa"ss', "pa ss",
       "pa&ss", "critical", "abcdefghijklmno", "nddz0", "gcmfz", "primary", "sort", '="pw']


def test_nothing_is_shown_that_was_blanked_before(api):
    from api import receiver_mask, secrets
    secrets.ENV_FILE.write_text("A_PASSWORD=envpw`qzzv\nB_SECRET=Xy1234Zz\n")
    redact = secrets.redactor()
    rng = random.Random(541)
    words = ATOMS + ODD + ["envpw`qzzv", "TAILxyz"]
    pick = lambda: rng.choice(words) + rng.choice(["", "", rng.choice(words)])    # noqa: E731
    for _ in range(3000):
        url = rng.choice(["https://{0}.example/{1}/{2}?q={3}#{4}", "https://u:{0}@{1}.example/{2}",
                          "https://{0}@{1}", "http://{0}@h.example:8080/{1}",
                          "https://h.example/{0}?token={1}&x={2}", "https://{0}{1}/{2}"])
        url = url.format(*(pick() for _ in range(5)))
        try:
            urlsplit(url)
        except ValueError:
            continue
        http = rng.choice([{"basic_auth": {"password": pick()}},
                           {"basic_auth": {"password": pick(), "username": "u"}},
                           {"proxy_connect_header": {"H": [pick()]}},
                           {"oauth2": {"endpoint_params": {"redirect_url": url}}}])
        config = _one(url, **http)
        if rng.random() < 0.5:
            config["receivers"][0]["pagerduty_configs"] = [{"routing_key": pick()}]
        secret = pick()
        line = "".join(rng.choice([pick(), url, secret, f"https://{secret}@", "https://",
                                   "password=", "token: ", '"', "'", "?sig=", "!!str `", "`"])
                       + rng.choice(GLUE) for _ in range(rng.randint(1, 8)))
        line = line.rstrip()
        ours = receiver_mask.scrubber(config).trace(line, redact).shown()
        before = _before(config)(line)
        assert _only_blanks_more(ours, before), (config, line, ours, before)


@pytest.mark.parametrize("line", [
    'password="a" token=b sig=c', "password=true x", "apiKey: null", "  - secret: hunter2",
    'DB_PASSWORD="ab cd" y', "token=a&token=b&token='c'", "?sig=abc&x=1", 'token="abc',
    "Post HTTPS://u:p@ss@h.example/x ://t0ken@h ://a:1@b.example", 'The "pw9f3a" variable is not set',
    "v envpw$pw9f3a token=envpw$pw9f3a",
])
def test_the_rules_read_a_traced_line_as_they_read_a_str(api, line):
    """receiver_mask runs secrets.redactor() on a Traced: it must give the same
    text, each character of it from the position it says."""
    from api import secrets
    from api.traced import Traced
    secrets.ENV_FILE.write_text("A_PASSWORD=envpw$pw9f3a\n")
    redact = secrets.redactor()
    out = redact(Traced.of(line, bytearray(len(line))))
    assert out.text == redact(line)
    assert all(line[p] == c for p, c in zip(out.at, out.text) if p >= 0)
    assert len(out.at) == len(out.text)


# ── Names ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("line", [
    'token=abcdefgh&api_key="other-9f3a"',
    'token=abcdefgh;password="other-9f3a"',
    'token=abcdefgh&"password": "other-9f3a"',
    'token=abcdefgh&secret:"other-9f3a"',
    'sig=1&token=abcdefgh|client_secret="other-9f3a"',
    "?sig=;secret:'secret:'other-9f3a@x",
])
def test_a_name_that_ends_a_blanked_value_still_counts(api, tmp_path, line):
    config = _one("https://h.example/x?token=abcdefgh")
    shown = _view(api, tmp_path, config, line)
    assert "9f3a" not in shown and "abcdefgh" not in shown, shown


@pytest.mark.parametrize("secret,line", [
    ("pa`ss", "line 3: cannot unmarshal !!str `pa`ss/TAILxyz` into int"),
    ('pa"ss', 'login token=pa"ssTAILxyz refused'),
    ("pa ss", "login token=pa ssTAILxyz refused"),
    ("pa&ss", "get /x?sig=pa&ssTAILxyz refused"),
    ("primary", "primary_key=TAILxyz refused"),
    ('pa"ss', 'password="abc-pa"ss-TAILxyz" refused'),
    ("ab cd", "password: TAILxyz-ab cd"),
    ("pa ss", "get https://u:pa ssTAILxyz@h.example/x refused"),
    ('="pw', 'token=="pwTAILxyz refused'),                  # starts with its quote
    ("sort", "sort_key=TAILxyz refused"),
    ("pa ss", "apiKey: TAILxyz-pa ss"),
    ("pa ss", "dial ://u:TAILxyz,token=pa ss@host"),        # a URL without a scheme
    ('pa"ss', 'dial ://u:TAILxyz,pa"ss:x@host'),
])
def test_a_secret_that_ends_a_value_does_not_leave_the_rest(api, tmp_path, secret, line):
    shown = _view(api, tmp_path, _one(basic_auth={"password": secret}), line)
    assert "TAILxyz" not in shown, shown


# ── Time ─────────────────────────────────────────────────────────────────────
# Alertmanager's answer to a reload is searched up to 100,000 characters, and a
# log line has no limit: the time must grow with the line and no faster
# (tests/linear_time.py).
@pytest.mark.parametrize("url,parts", [
    ("https://h.example/x?token=-ab1", (("-ab1", 25_000),)),    # each bounds the one before
    ("https://h.example/x?token=ab1-", (("ab1-", 25_000),)),    # and the one after
    ("https://h.example/x?token=abc1", (("abc1", 25_000),)),
    ('https://h.example/a"b', (("https%3A%2F%2Fh.example%2Fa%22b", 3_300),)),
    ("https://h.example/x?token=abc1", (("a", 100_000), "://x")),
    ("https://h.example/x?token=abc1", (("a", 100_000), " ://x")),  # a long word, then no URL
    ("https://h.example/x?token=abc1", (("token=", 16_000),)),
    ("https://h.example/x?token=abc1", (("token=abc1&", 9_000),)),
    ("https://h.example/x?token=abc1", (("https://h.example/x?token=abc1 ", 3_200),)),
    ("https://h.example/x?token=abc1", (("://u:abc1@h ", 8_000),)),    # many replacements
    ("https://h.example/x?token=abc1", (("!!str `abc1` ", 7_600),)),
])
def test_a_long_line_is_scrubbed_in_time(api, url, parts):
    from api import receiver_mask, secrets
    redact = secrets.redactor()
    scrub = receiver_mask.scrubber(_one(url))
    assert_linear(lambda line: scrub.trace(line, redact).shown(),
                  built(parts), built(parts, SHRINK))


@pytest.mark.parametrize("config,piece", [
    (lambda v: _one(basic_auth={"password": v}), "a"),
    (lambda v: _one(f"https://h.example/x?t={v}"), "a"),
    (lambda v: _one(f"https://h.example/x?t={v.replace('aaaa', '-ab1')}"), "-ab1"),
])
def test_many_overlapping_secrets_are_scrubbed_in_time(api, config, piece):
    from api import receiver_mask, secrets
    redact = secrets.redactor()
    parts = ((piece, 100_000 // len(piece)),)
    line = built(parts)

    def scrubber_of(lengths):
        return receiver_mask.scrubber(*(config("a" * n) for n in lengths))

    def shown(scrub, text):
        scrub.trace(text, redact).shown()

    one, sixty = scrubber_of([4]), scrubber_of(range(4, 64))
    # Sixty secrets that overlap all along the line may not cost sixty times one:
    # not each of their occurrences is looked at. That took 13 to 50 times as long
    # as one secret; as it is, it takes less than 5 times.
    base, many = cpu_seconds(lambda: shown(one, line)), cpu_seconds(lambda: shown(sixty, line))
    assert many < 9 * base, f"sixty secrets took {many / base:.0f} times as long as one"
    # and the sixty take no more than the line's length allows
    short = built(parts, SHRINK)
    assert many < MOST * cpu_seconds(lambda: shown(sixty, short)), "the time is not linear"


def test_overlapping_occurrences_are_covered_as_each_would_be():
    from api.receiver_mask import _covered
    rng = random.Random(542)
    for _ in range(3000):
        text = "".join(rng.choice("aab-") for _ in range(rng.randint(0, 40)))
        form = "".join(rng.choice("aab-") for _ in range(rng.randint(1, 6)))
        each = {i for at in range(len(text)) if text.startswith(form, at)
                for i in range(at, at + len(form))}
        assert {i for a, b in _covered(text, form) for i in range(a, b)} == each, (text, form)


# ── A stream's frames ────────────────────────────────────────────────────────
# Docker cuts a long line into frames, each with its own stamp. The stream used
# to redact each as a text of its own, so a rule for the end of a line also
# applied at the end of a frame.
def _by_frame(rewrite, frames):
    """What the stream sent before: each frame redacted on its own."""
    from api import secrets
    out = []
    for frame in frames:
        for part in frame.splitlines(keepends=True):
            stamp = secrets.LOG_STAMP.match(part)
            head = stamp.end() if stamp else 0
            body = part[head:].rstrip("\r\n")
            out.append(rewrite(body, part[:head], part[head + len(body):]))
    return "".join(out)


@pytest.mark.parametrize("chunks,shown", [
    ([f"{STAMP}token: =fake-9f3a ", f"{STAMP}next\n"],                # Docker's frames
     [f"{STAMP}token: *** {STAMP}next"]),
    (["x\rtoken: =fake-9f3a ", "next\n"],                            # after a "\r"
     ["x", "token: *** next"]),
    ([f"{STAMP}a\r{STAMP}token: =fake-9f3a ", f"{STAMP}next\r", "\n"],
     [f"{STAMP}a", f"{STAMP}token: *** {STAMP}next"]),
])
def test_the_end_of_a_frame_counts_as_the_end_of_a_line(stream, chunks, shown):
    assert stream(lambda: (c.encode() for c in chunks)) == shown


def test_a_secret_that_frames_cut_in_two_is_blanked(api, tmp_path):
    from api import receiver_mask
    path = tmp_path / "am.yml"
    path.write_text(yaml.safe_dump(_one(basic_auth={"password": "abc-9f3a"})))
    view = receiver_mask.log_redactor("alertmanager", str(path))
    assert view(f"{STAMP}pw abc-", f"{STAMP}9f3a REASON\n") == f"{STAMP}pw ***{STAMP}*** REASON\n"
    # and a stamp that reads cut in two leave the rules for a line's start at work
    assert view(STAMP[:9], STAMP[9:] + "  secret: ", "abcdef\n") == f"{STAMP}  secret: ***\n"


def test_a_frame_too_short_to_be_read_alone_holds_nothing_the_rules_find(api):
    """log_redactor leaves a part of under 4 characters to the whole line."""
    from api import receiver_mask, secrets
    secrets.ENV_FILE.write_text("A_PASSWORD=ab$cd\n")
    trace = receiver_mask.scrubber(_one("https://u:a@h/x", basic_auth={"password": "abcd"})).trace
    redact = secrets.redactor()
    rng = random.Random(545)
    for _ in range(20000):
        part = "".join(rng.choice(["a", "b", "k", "e", "y", "=", ":", "/", "@", "?", '"', "`", "!",
                                   " ", "-", "$"]) for _ in range(receiver_mask._SHORTEST - 1))
        assert trace(part, redact).shown() == part, part


@pytest.mark.parametrize("doc", [b"a: !!bool fake-9f3a\n", None])
def test_one_byte_frames_of_a_long_line_are_scrubbed_in_time(api, tmp_path, doc):
    from api import receiver_mask
    path = tmp_path / "am.yml"
    path.write_bytes(doc or yaml.safe_dump(_one(basic_auth={"password": "abc-9f3a"})).encode())
    view = receiver_mask.log_redactor("alertmanager", str(path))
    parts = (STAMP, ("pw abc-9f3a ok ", 1000), "\n")
    line = built(parts)
    shown = view(*line)
    assert "9f3a" not in shown and ("pw" in shown) == (doc is None)
    assert_linear(lambda text: view(*text), line, built(parts, SHRINK))


def test_the_stream_hands_every_frame_over_whole(stream, monkeypatch):
    """Frames are only cut after a line end, never put together."""
    from api import services
    given: list = []
    real = services._redact_logs_of
    monkeypatch.setattr(services, "_redact_logs_of",
                        lambda name, *frames: given.extend(frames) or real(name, *frames))
    rng = random.Random(543)
    for _ in range(200):
        chunks = ["".join(rng.choice(["a", "b", " ", "\n", "\r", "cd"])
                          for _ in range(rng.randint(1, 6))) for _ in range(rng.randint(1, 8))]
        given.clear()
        stream(lambda: (c.encode() for c in chunks))
        expected, after_cr = [], False      # the "\n" of a "\r\n" cut apart is dropped
        for i, chunk in enumerate(chunks):
            if after_cr:
                chunk = chunk.removeprefix("\n")
            end = max(chunk.rfind("\n"), chunk.rfind("\r"))
            after_cr = end >= 0 and chunk.endswith("\r")
            expected += [piece for piece in (chunk[:end + 1], chunk[end + 1:]) if piece]
        assert [f for f in given if f] == expected, chunks


@pytest.mark.parametrize("container", ["alertmanager", "qdrant"])
def test_frames_show_nothing_that_was_blanked_frame_by_frame(api, tmp_path, container):
    from api import receiver_mask, secrets
    secrets.ENV_FILE.write_text("A_PASSWORD=envpw`qzzv\nB_SECRET=Xy1234Zz\n")
    rng = random.Random(544)
    words = ATOMS + ODD + ["envpw`qzzv", "=fake9f3a", "password=", "token: ", "token: =", "secret: ",
                           "DB_PASSWORD: ", "://u:", "?sig=", "  ", "\n", "\r", STAMP]
    path = tmp_path / "am.yml"
    for i in range(1500):
        if not i % 10:
            config = _one(rng.choice(["https://h.example/{0}?q={1}", "https://u:{0}@{1}.example/x"])
                          .format(rng.choice(ATOMS), rng.choice(ATOMS)),
                          basic_auth={"password": rng.choice(ODD + ATOMS)})
            path.write_text(yaml.safe_dump(config))
            receiver_mask._config_scrubber.clear()
            view = receiver_mask.log_redactor(container, str(path))
            if container == "alertmanager":
                rewrite = _before(config)
            else:
                def rewrite(body, stamp, end):
                    return secrets.redact_log(stamp + body + end)
        text = STAMP + "".join(rng.choice(words) + rng.choice(GLUE) for _ in range(rng.randint(1, 8)))
        cuts = sorted(rng.sample(range(1, len(text)), min(rng.randint(1, 5), len(text) - 1)))
        frames = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)])]
        frames = [rng.choice(["", STAMP]) + f if n else f for n, f in enumerate(frames)]
        ours, before = view(*frames), _by_frame(rewrite, frames)
        assert _only_blanks_more(ours, before), (config, frames, ours, before)


def test_a_value_quoted_across_frames_is_blanked(api):
    """As GET /logs blanks it: the second frame's stamp is inside the quotes."""
    from api import receiver_mask
    view = receiver_mask.log_redactor("qdrant", "unused")
    shown = view(f'{STAMP}password="abc ', f'{STAMP}TAILxyz" refused\n')
    assert "abc" not in shown and "TAILxyz" not in shown and shown.endswith(" refused\n")


def test_only_what_is_a_secret_is_shown_masked(am):
    """Unset values stay what they are, so the form does not claim one is set,
    and a secret that reads like a URL does not keep its host."""
    am.path.write_text("route:\n  receiver: r\nreceivers:\n- name: r\n  email_configs:\n"
                       "  - to: a@example.com\n    auth_password: ''\n    auth_secret:\n"
                       "    auth_identity: x\n"
                       "  pagerduty_configs:\n  - routing_key: http://fake-9f3a.example.com/\n")
    r = am.client.get(URL)
    assert r.status_code == 200, r.text
    receiver = r.json()["receivers"][0]
    email = receiver["email_configs"][0]
    assert (email["auth_password"], email["auth_secret"]) == ("", None)
    assert receiver["pagerduty_configs"][0]["routing_key"] == "••••••"
