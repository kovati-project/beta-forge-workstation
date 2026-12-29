"""
A saved URL with an unencoded "/", "?" or "#" in its password, from an older
version or a hand edit; the signed URLs a model download is redirected to; and
alerts dropped for an unusable webhook URL.

All secrets here are made up.
"""

import errno
import logging
import random
import socket
import ssl
from urllib.parse import urlsplit

import httpx
import pytest
import yaml

from test_alert_notify import notify  # noqa: F401
from test_api_shapes_289 import am  # noqa: F401
from test_assistant_url_credentials import KEY, _form, _models, _serve, _store_keyed

# api modules are imported inside the tests: conftest must set up their paths and
# stubs first.
INVALID_URL = ("The saved URL is not valid. Re-enter it without a user name or password, "
               "and write any '@' in its path as %40.")


def _url_mask():
    from api import url_mask
    return url_mask


def _hf():
    from api import hf_download
    return hf_download


def _providers():
    from api import assistant_providers
    return assistant_providers


# Pieces of it must not show either, so each half is checked on its own.
HEAD, TAIL = "Zq7HEADFAKE", "Xv9TAILFAKE"

# (stored URL, what a reader may see of it)
MALFORMED = [
    (f"http://u:{HEAD}/{TAIL}@h/v1", "http://***@h/v1"),
    (f"http://u:{HEAD}#{TAIL}@10.0.0.5/v1", "http://***@***"),
    (f"http://u:{HEAD}?{TAIL}@10.0.0.5:8000/v1", "http://***@***"),
    (f"http://u:{HEAD}@{TAIL}/more@h/v1", "http://***@h/v1"),
    (f"http://{HEAD}/{TAIL}@h.example.com/v1", "http://***@h.example.com/v1"),
    (f"http://{HEAD}#{TAIL}@10.0.0.5/v1", "http://***@***"),
    (f"http://u:{HEAD}[{TAIL}@h/v1", "http://***@h/v1"),
    (f"http://u:{HEAD}＠{TAIL}@h/v1", "http://***@h/v1"),
    (f"http://john.doe:12/{TAIL}@llm.example.com/v1", "http://***@llm.example.com/v1"),
    (f"http://u:{HEAD}@vllm/v1?pw={HEAD}@{TAIL}", "http://***@***"),
    (f"http://vllm:8000/v1?password={HEAD}@{TAIL}", "http://***@***"),
    (f"u:{HEAD}@h/{TAIL}", "***@h/" + TAIL),
    # the user name looks like a host, and "name:1234" like host:port
    (f"http://john.doe:1234/{HEAD}?x@vllm.lan:8000/v1", "http://***@***"),
    (f"http://john.doe:12/{HEAD}#x@10.0.0.5:8000/v1", "http://***@***"),
    (f"http://john.doe:12?{HEAD}@vllm/v1", "http://***@***"),
    (f"http://john.doe:1234/{HEAD}@vllm/v1", "http://***@vllm/v1"),
    (f"http://john.doe:1234/{HEAD}@vllm", "http://***@vllm"),
    (f"http://john.doe/x:{TAIL}@vllm/v1", "http://***@vllm/v1"),
    (f"http://u:aa@{HEAD}/{TAIL}@vllm/v1", "http://***@vllm/v1"),
]
# Saved URLs no request can be made to.
UNREQUESTABLE = [
    f"http://u:{HEAD}/{TAIL}@h/v1",
    f"http://u:{HEAD}#{TAIL}@10.0.0.5/v1",
    f"http://u:{HEAD}?{TAIL}@10.0.0.5:8000/v1",
    f"http://u:{HEAD}[{TAIL}@h/v1",
    f"http://u:{HEAD}＠{TAIL}@h/v1",
    f"u:{HEAD}@h/{TAIL}",
    f"http://john.doe:1234/{HEAD}?x@vllm.lan:8000/v1",
    f"http://john.doe:12/{HEAD}#x@10.0.0.5:8000/v1",
    f"http://john.doe:1234/{HEAD}@vllm/v1",
    f"http://u:aa@{HEAD}/{TAIL}@vllm/v1",
]


def _no_secret(text):
    for piece in (HEAD, HEAD[:6], TAIL):
        assert piece not in text, text


@pytest.mark.parametrize("url,shown", MALFORMED)
def test_no_character_of_the_password_is_shown(url, shown):
    assert _url_mask().mask_url(url) == shown
    assert _url_mask().mask_url(shown) == shown


@pytest.mark.parametrize("url", [
    "http://10.0.0.5:8000/proxy/a@b/v1",
    "https://gw.example.com/models/claude@20240229",
    "http://[fd00::5]:8000/v1/a@b",
    "http://localhost:8000/@scope/x",
    "http://10.0.0.5:8000/v1",
    "http://api.example.com:8443/v1",
    "http://api.example.com:8443/models/claude@20240229",     # digits are no host name
    "http://gw.example.com/a/x@latest",                        # no ":", so no password
])
def test_an_at_sign_in_a_path_is_not_userinfo(url):
    assert _url_mask().userinfo_of(url) is None and _url_mask().mask_url(url) == url
    assert _url_mask().requestable(url)


@pytest.mark.parametrize("url,shown", [
    ("http://10.0.0.5:8000/v1?to=a@example.com&k=FAKE", "http://10.0.0.5:8000/v1?***"),
    ("http://10.0.0.5:8000/v1#a@example.com", "http://10.0.0.5:8000/v1#***"),
    ("http://10.0.0.5:8000/v1?#", "http://10.0.0.5:8000/v1?#"),
    ("https://ntfy.sh/topic?email=me@example.com", "https://ntfy.sh/topic?***"),
    ("https://hooks.example.org/x?at=12:00&to=a@example.com", "https://hooks.example.org/x?***"),
])
def test_an_at_sign_in_a_query_is_blanked_with_it(url, shown):
    assert _url_mask().mask_url(url) == shown
    assert _url_mask().requestable(url)


@pytest.mark.parametrize("url,shown", MALFORMED)
def test_config_reads_show_nothing_of_the_password(lm, url, shown):
    _store_keyed(lm, "openai", url)
    for path in ("/api/assistant/config", "/api/assistant/configs"):
        r = lm.client.get(path)
        assert r.status_code == 200, r.text
        _no_secret(r.text.replace("***@h/" + TAIL, ""))     # without "//", the path stays


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("path", ["/api/assistant/config", "/api/assistant/configs/old"])
@pytest.mark.parametrize("url,shown", MALFORMED)
def test_the_shown_url_sent_back_keeps_the_stored_one(lm, provider, path, url, shown):
    _store_keyed(lm, provider, url)
    r = lm.client.put(path, json=_form(provider, shown, model="other"))
    assert r.status_code == 200, r.text
    saved = lm.main.assistant_api.load_config()
    assert (saved["base_url"], saved["api_key"], saved["model"]) == (url, KEY, "other")


@pytest.mark.parametrize("sent", ["http://***@h/v2", "http://***/v1", "http://***",
                                  "http://***@***/v1", "http://***@other/v1"])
def test_an_edited_mask_of_a_malformed_url_is_refused(lm, sent):
    url = f"http://u:{HEAD}/{TAIL}@h/v1"
    _store_keyed(lm, "openai", url)
    r = lm.client.put("/api/assistant/config", json=_form("openai", sent))
    assert r.status_code == 422, r.text
    _no_secret(r.text)
    assert lm.main.assistant_api.load_config()["base_url"] == url


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("url", [
    f"http://u:{HEAD}/{TAIL}@h/v1",
    f"http://u:12/{TAIL}@h/v1",
    f"http://u:{HEAD}#{TAIL}@10.0.0.5/v1",
    f"http://10.0.0.5:{HEAD}/v1",
    f"http://u:{HEAD}[{TAIL}@h/v1",
    f"http://u:{HEAD}＠{TAIL}@h/v1",
    f"http://john.doe:1234/{HEAD}?x@vllm.lan:8000/v1",
    f"http://john.doe:12/{HEAD}#x@10.0.0.5:8000/v1",
    f"http://john.doe:1234/{HEAD}@vllm/v1",
    f"http://u:aa@{HEAD}/{TAIL}@vllm/v1",
])
def test_a_new_url_of_this_shape_is_refused_without_being_repeated(lm, provider, url):
    for r in (lm.client.put("/api/assistant/config", json=_form(provider, url)),
              lm.client.post("/api/assistant/test", json=_form(provider, url))):
        assert r.status_code == 422, r.text
        _no_secret(r.text)
    assert not lm.main.assistant_api.CONFIG_PATH.exists()


@pytest.mark.parametrize("path", ["/api/assistant/test", "/api/assistant/configs/old/test"])
@pytest.mark.parametrize("form", [False, True], ids=["empty body", "form"])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("url", UNREQUESTABLE)
def test_testing_an_unusable_saved_url_says_so(lm, monkeypatch, caplog, path, form, provider, url):
    _store_keyed(lm, provider, url)
    seen = _serve(monkeypatch, _models)
    assert not _url_mask().requestable(url)
    body = _form(provider, _url_mask().mask_url(url)) if form else None
    with caplog.at_level(logging.DEBUG):
        r = lm.client.post(path, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False and r.json()["error"] == INVALID_URL
    assert not seen
    _no_secret((r.text + caplog.text).replace("***@h/" + TAIL, ""))


@pytest.mark.parametrize("model", ["m", ""], ids=["completion", "model list"])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("url", UNREQUESTABLE)
def test_chat_with_an_unusable_saved_url_says_so(lm, monkeypatch, caplog, model, provider, url):
    _store_keyed(lm, provider, url)
    assert lm.client.put("/api/assistant/config", json={"model": model}).status_code == 200
    seen = _serve(monkeypatch, _models)
    with caplog.at_level(logging.DEBUG):
        r = lm.client.post("/api/assistant/chat",
                           json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502 and INVALID_URL in r.text, r.text
    assert not seen
    _no_secret((r.text + caplog.text).replace("***@h/" + TAIL, ""))


def test_a_mask_that_does_not_parse_is_still_a_clean_error(lm, monkeypatch):
    _store_keyed(lm, "anthropic", f"http://u:12/{TAIL}@[zz/v1")
    seen = _serve(monkeypatch, _unreachable)
    r = lm.client.post("/api/assistant/test")
    assert r.status_code == 200 and r.json()["error"] == INVALID_URL, r.text
    assert not seen
    _no_secret(r.text)


# These parse, with the user name or a piece of the password as the host.
PARSEABLE = [
    f"http://u:12/{TAIL}@h/v1",
    f"http://u:12#{TAIL}@h/v1",
    f"http://u:12?{TAIL}@h/v1",
    f"http://{HEAD}/{TAIL}@h/v1",
    f"http://{HEAD}#{TAIL}@h/v1",
    f"http://u:aa@{HEAD}/{TAIL}@h/v1",
]


def _unreachable(request):
    raise httpx.ConnectError(f"cannot connect for {request.url}", request=request)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("url", PARSEABLE)
def test_nothing_is_sent_to_a_misread_url_that_parses(lm, monkeypatch, caplog, provider, url):
    _store_keyed(lm, provider, url)
    seen = _serve(monkeypatch, _models)
    with caplog.at_level(logging.DEBUG):
        r = lm.client.post("/api/assistant/test")
        chat = lm.client.post("/api/assistant/chat",
                              json={"messages": [{"role": "user", "content": "hi"}]})
        config = lm.client.get("/api/assistant/config")
    assert r.json()["error"] == INVALID_URL and chat.status_code == 502, r.text
    assert config.status_code == 200 and not seen
    _no_secret(r.text + chat.text + config.text + caplog.text)


@pytest.mark.parametrize("url", UNREQUESTABLE)
def test_self_protection_copes_with_an_unusable_url(lm, url):
    a = lm.main.assistant_api
    me = a.resolve_self({"provider": "openai", "base_url": url, "runs_on": "auto"}, {})
    assert me["service"] is None
    _no_secret(me["reason"])


@pytest.mark.parametrize("sent", [f"%2f{TAIL}", "ab%2fcd", "ab%3Fcd"])
def test_lower_case_percent_encoding_of_a_secret_is_scrubbed(sent):
    cfg = {"api_key": "FAKE/KEY?value"}
    text = _providers().scrub("echo FAKE%2fKEY%3fvalue and FAKE%2FKEY%3Fvalue", cfg)
    assert text == "echo *** and ***"


@pytest.mark.parametrize("url", [
    f"http://admin:aa@{HEAD}/{TAIL}@vllm/v1",
    f"http://john.doe:1234/{HEAD}@vllm/v1",
])
def test_no_name_lookup_or_request_for_a_piece_of_the_password(lm, monkeypatch, url):
    """check_target resolves the host, and its refusal names it."""
    _store_keyed(lm, "openai", url)
    looked_up = []
    monkeypatch.setattr(lm.main.assistant_api, "_resolve",
                        lambda host, port: looked_up.append(host) or ["169.254.169.254"])
    seen = _serve(monkeypatch, _models)
    shown = _url_mask().mask_url(url)
    saved = lm.client.put("/api/assistant/config", json=_form("openai", shown))
    tested = lm.client.post("/api/assistant/test", json=_form("openai", shown))
    assert saved.status_code == 200 and tested.json()["error"] == INVALID_URL, tested.text
    assert not looked_up and not seen
    _no_secret(saved.text + tested.text)


# ── Alertmanager receivers ───────────────────────────────────────────────────

@pytest.mark.parametrize("url,shown", [
    (f"https://u:{HEAD}/{TAIL}@h/x", "https://***/••••••"),
    (f"https://u:{HEAD}?{TAIL}@h/x", "https://***/••••••"),
    (f"https://u:{HEAD}#{TAIL}@h/x", "https://***/••••••"),
    (f"https://u:{HEAD}[{TAIL}@h/x", "••••••"),
    (f"http://john.doe:1234/{HEAD}@vllm", "http://***/••••••"),
    (f"https://u:{HEAD}@h/x", "https://h/••••••"),
    (f"u:{HEAD}@h", "••••••"),
    (f"{HEAD}:pa/{TAIL}@h", "••••••"),                 # no "//": that is no scheme
    # a token of the path or query behind an "@" is not a host
    (f"http://gotify/u@{TAIL}/x", "http://***/••••••"),
    (f"https://hooks.example.com:8443/services/a@{TAIL}", "https://***/••••••"),
    (f"https://u:p@ntfy.example.com/a@{TAIL}", "https://***/••••••"),
    (f"https://acme.webhook.office.com:443/webhookb2/aaaa@{TAIL}/IncomingWebhook/c",
     "https://***/••••••"),
    ("http://n8n:5678/webhook/x?to=ops@corp.com", "http://***/••••••"),
    (f"http://10.0.0.5:8000/proxy/a@{TAIL}", "http://10.0.0.5:8000/••••••"),
    (f"https://hooks.example.org/x?to=a@{TAIL}.example", "https://hooks.example.org/••••••"),
])
def test_an_alert_receiver_url_shows_nothing_of_the_password(url, shown):
    from api import operations
    assert operations._mask_url(url) == shown
    assert operations._mask_url(shown) == shown


def test_a_masked_receiver_url_with_a_misread_password_round_trips(am):
    url = f"https://u:{HEAD}/{TAIL}@h.example.org/x"
    stored = yaml.safe_load(am.path.read_text())
    stored["receivers"].append({"name": "odd", "webhook_configs": [{"url": url}]})
    am.path.write_text(yaml.safe_dump(stored, sort_keys=False))
    got = am.client.get("/api/operations/alert-routing")
    _no_secret(got.text)
    r = am.client.patch("/api/operations/alert-routing", json={"receivers": got.json()["receivers"]})
    assert r.status_code == 200, r.text
    assert yaml.safe_load(am.path.read_text())["receivers"] == stored["receivers"]


def test_receivers_that_look_alike_once_masked_keep_their_own_urls(am):
    """Misread URLs all show as scheme://***: receivers are told apart by name,
    entries of one receiver by position while the list is unchanged."""
    one, two, three = (f"http://gotify/u@{HEAD}{n}/x" for n in "123")
    stored = yaml.safe_load(am.path.read_text())
    stored["receivers"] += [{"name": "odd", "webhook_configs": [{"url": one}, {"url": two}]},
                            {"name": "odder", "webhook_configs": [{"url": three}]}]
    am.path.write_text(yaml.safe_dump(stored, sort_keys=False))
    got = am.client.get("/api/operations/alert-routing")
    _no_secret(got.text)
    body = got.json()["receivers"]
    r = am.client.patch("/api/operations/alert-routing", json={"receivers": body[::-1]})
    assert r.status_code == 200, r.text
    saved = yaml.safe_load(am.path.read_text())["receivers"]
    assert saved == stored["receivers"][::-1]
    # one of two look-alikes removed: which is left cannot be told, so refused
    odd = next(x for x in body if x["name"] == "odd")
    del odd["webhook_configs"][0]
    r = am.client.patch("/api/operations/alert-routing", json={"receivers": body})
    assert r.status_code == 422, r.text
    assert yaml.safe_load(am.path.read_text())["receivers"] == saved
    _no_secret(r.text)


# ── Generated URL shapes ─────────────────────────────────────────────────────

MARK = "Zq7FAKE"


def _generated(count):
    """(URL whose password holds MARK, the host it is meant for). Left out: a
    user name that is an IP address or localhost, which reads as the server, and
    "user://..." without a scheme, where the user name is the scheme."""
    rng = random.Random(518)
    users = ["admin", "u", "john.doe", "john.doe@corp.example", "tok.en", "us%40er", "a.b.c"]
    starts = ["", "aa", "12", "1234", "8000", "65536", "[::1]", "%2F", "x.y"]
    between = ["/", "?", "#", "@", ":", "", "%", "\\", "[", "]", "=", "&", "//"]
    hosts = ["vllm", "vllm:8000", "10.0.0.5", "10.0.0.5:8000", "api.example.com",
             "localhost", "[::1]:8000", "ollama", "host.docker.internal:11434"]
    paths = ["", "/", "/v1", "/v1?k=1", "/a@b/v1", "/a@b.example/v1", "#f"]
    for _ in range(count):
        password = rng.choice(starts)
        for _ in range(rng.randint(1, 3)):
            password += rng.choice(between) + MARK + rng.choice(starts)
        password += rng.choice(["", "", *between])
        host, scheme = rng.choice(hosts), rng.choice(["http://", "https://", "//", ""])
        if not scheme and password.startswith("//"):
            continue
        yield scheme + rng.choice(users) + ":" + password + "@" + host + rng.choice(paths), host


def test_the_password_of_a_generated_url_is_never_shown_or_sent_to():
    from api import operations
    leaks = []
    for url, host in _generated(20000):
        shown = _url_mask().mask_url(url)
        receiver = operations._mask_url(url)
        if MARK.lower() in (shown + receiver).lower():
            leaks.append((url, shown, receiver))
        elif _url_mask().requestable(url):
            meant = urlsplit("//" + host).hostname
            if not (httpx.URL(url).host == urlsplit(url).hostname == meant):
                leaks.append((url, "requestable", httpx.URL(url).host))
    assert not leaks, (len(leaks), leaks[:10])


# ── Model downloads ──────────────────────────────────────────────────────────

SIGNATURE = "FAKESIGNATURE0123"
CDN = f"https://cdn.example/blob/abc?X-Amz-Signature={SIGNATURE}&token={SIGNATURE}#{SIGNATURE}"


class _Never:
    def is_set(self):
        return False


def _download(tmp_path, cdn):
    """One file, redirected twice to a signed URL answered by ``cdn``."""
    def handler(request):
        if request.url.host == "cdn.example":
            return cdn(request)
        if request.url.path.startswith("/o/m/resolve/"):
            return httpx.Response(302, headers={
                "location": f"/api/resolve-cache/x?signature={SIGNATURE}"})
        return httpx.Response(302, headers={"location": CDN})

    hf_download = _hf()
    rf = hf_download.RemoteFile(path="config.json", size=2)
    with hf_download.client("hf_FAKE", transport=httpx.MockTransport(handler)) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)


def test_signed_redirect_urls_are_not_logged(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger="httpx"):
        _download(tmp_path, lambda request: httpx.Response(200, content=b"{}"))
    lines = [x.getMessage() for x in caplog.records if x.name == "httpx"]
    assert len(lines) == 3 and SIGNATURE not in caplog.text, lines
    assert "https://cdn.example/blob/abc?***#***" in lines[-1]
    # outside a download, requests are logged as before
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="httpx"):
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
            c.get("http://prometheus:9090/api/v1/query?query=up")
    assert "query=up" in caplog.text


def _fails(request):
    raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)


@pytest.mark.parametrize("cdn,message", [
    (lambda request: httpx.Response(403), "HTTP 403"),
    (lambda request: httpx.Response(500), "HTTP 500"),
    (_fails, "Network error talking to Hugging Face (ConnectError)"),
], ids=["refused", "server error", "unreachable"])
def test_a_failed_download_does_not_log_the_signed_url(tmp_path, caplog, cdn, message):
    """models.py logs the traceback of what comes out of fetch_file."""
    with caplog.at_level(logging.DEBUG, logger="httpx"), caplog.at_level(logging.INFO):
        try:
            _download(tmp_path, cdn)
        except Exception as e:
            logging.getLogger("api.models").exception("Download of %s failed", "o/m")
            shown = _hf().describe_error(e)
        else:
            pytest.fail("the download did not fail")
    assert message in shown and SIGNATURE not in shown
    assert "Download of o/m failed" in caplog.text and SIGNATURE not in caplog.text


# ── Alerts that cannot be sent ───────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    f"ftp://h/{TAIL}",
    f"https://u:{HEAD}/{TAIL}@h/hook",
    f"https://u:{HEAD}#{TAIL}@h/hook",
])
def test_a_dropped_alert_is_logged_and_recorded(notify, monkeypatch, caplog, url):
    events = []
    monkeypatch.setattr("api.notify.log_event", lambda kind, detail: events.append((kind, detail)))
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    with caplog.at_level(logging.INFO):
        r = notify.client.post("/api/alerts/channels/test")
        state = notify.client.get("/api/alerts/channels")
    assert r.status_code == 200 and not r.json()["results"]["webhook"]["ok"], r.text
    assert any(kind == "alert_notify" and "webhook notification not sent" in detail
               for kind, detail in events), events
    assert any(x.levelno == logging.WARNING and "webhook not sent" in x.getMessage()
               for x in caplog.records), caplog.text
    _no_secret(r.text + state.text + caplog.text + str(events))


def test_a_webhook_url_file_that_is_not_text_does_not_stop_the_other_channel(
        notify, monkeypatch, tmp_path):
    path = tmp_path / "url"
    path.write_bytes(b"\xff\xfe\x00")
    monkeypatch.setenv("ALERT_WEBHOOK_URL_FILE", str(path))
    r = notify.client.get("/api/alerts/channels")
    assert r.status_code == 200, r.text
    assert "not readable" in r.json()["channels"]["webhook"]["error"]


@pytest.mark.parametrize("url", [
    f"https://{HEAD}/{TAIL}@hooks.example.org/x",
    f"https://u:12#{TAIL}@hooks.example.org/x",
    f"https://u:aa@{HEAD}/{TAIL}@hooks.example.org/x",
])
def test_nothing_is_sent_to_a_misread_webhook_url(notify, monkeypatch, caplog, url):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    monkeypatch.setenv("ALERT_WEBHOOK_BEARER_TOKEN", "FAKEBEARER")
    with caplog.at_level(logging.INFO):
        r = notify.client.post("/api/alerts/channels/test")
        state = notify.client.get("/api/alerts/channels")
    error = state.json()["channels"]["webhook"]["error"]
    assert "not a valid URL" in error and "%40" in error
    assert not notify.net.requests
    _no_secret(r.text + state.text + caplog.text)


def _generated_after_at(count):
    """URLs with MARK in the path, query or fragment behind an "@", and in no
    part of the authority."""
    rng = random.Random(523)
    users = ["", "u@", "u:p@", "john.doe@", "a%40b:p%2Fw@"]
    hosts = ["gotify", "n8n:5678", "10.0.0.5", "10.0.0.5:8000", "api.example.com",
             "hooks.example.com:8443", "localhost", "[::1]:8000"]
    before = ["/u", "/a", "/services/a", "/webhookb2/aaaa", "/x?to=a", "/x?k=1&b=", "/x#a",
              "?to=a", "#", "/@bot:example.org/a", "/p:1/q", "/"]
    after = ["", "/x", "/IncomingWebhook/c", ".example", ":1", "?q=1", "#f", "@b", "-bbbb"]
    for _ in range(count):
        tail = "".join(rng.choice(before) + "@" + rng.choice(["", "tenant-"]) + MARK
                       + rng.choice(after) for _ in range(rng.randint(1, 2)))
        yield rng.choice(["http://", "https://"]) + rng.choice(users) + rng.choice(hosts) + tail


def test_a_token_behind_an_at_sign_is_never_shown_for_a_host():
    """An alert receiver shows no path, query or fragment."""
    from api import operations
    leaks = []
    for url in _generated_after_at(10000):
        shown = operations._mask_url(url)
        if MARK.lower() in shown.lower() or operations._mask_url(shown) != shown:
            leaks.append((url, shown))
    assert not leaks, (len(leaks), leaks[:10])


@pytest.mark.parametrize("cause,named", [
    (ConnectionRefusedError(errno.ECONNREFUSED, CDN), "ConnectionRefusedError ECONNREFUSED"),
    (OSError(errno.ENETUNREACH, CDN), "OSError ENETUNREACH"),
    (socket.gaierror(socket.EAI_NONAME, CDN), "name resolution failed"),
    (ssl.SSLCertVerificationError(1, CDN), "certificate verify failed"),
    (ssl.SSLError(1, CDN), "TLS error"),
    (TimeoutError(CDN), "TimeoutError"),
    (ValueError(CDN), None),
])
def test_a_network_error_names_its_cause_without_the_url(tmp_path, caplog, cause, named):
    def fails(request):
        try:
            raise cause
        except Exception as under:
            raise httpx.ConnectError(f"cannot connect to {request.url}", request=request) from under

    with caplog.at_level(logging.INFO):
        try:
            _download(tmp_path, fails)
        except Exception as e:
            logging.getLogger("api.models").exception("Download failed")
            shown = _hf().describe_error(e)
        else:
            pytest.fail("the download did not fail")
    inside = f"ConnectError: {named}" if named else "ConnectError"
    assert shown == f"Network error talking to Hugging Face ({inside})"
    assert shown in caplog.text and SIGNATURE not in caplog.text + shown


def test_a_certificate_failure_says_which_check_failed():
    under = ssl.SSLCertVerificationError(1, f"Hostname mismatch for {SIGNATURE}")
    under.verify_code = 62
    e = httpx.ConnectError(CDN)
    e.__cause__ = under
    assert _hf().describe_error(e).endswith("(ConnectError: certificate verify failed, code 62)")


@pytest.mark.parametrize("cause,named", [
    (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "ConnectionRefusedError ECONNREFUSED"),
    (socket.gaierror(socket.EAI_NONAME, "unknown"), "name resolution failed"),
])
def test_the_cause_is_found_under_what_httpx_really_raises(monkeypatch, cause, named):
    def refuse(*a, **k):
        raise cause

    monkeypatch.setattr(socket, "create_connection", refuse)        # nothing is sent
    with httpx.Client(transport=httpx.HTTPTransport()) as http:
        with pytest.raises(httpx.ConnectError) as raised:
            http.get("http://cdn.example/x")
    assert _hf().describe_error(raised.value).endswith(f"(ConnectError: {named})")


# ── what decides that an "@" may end a password ──────────────────────────────

@pytest.mark.parametrize("url", [
    f"http://john.doe/{HEAD}@localhost/v1",           # no ":" before the "@"
    f"http://john.doe/{HEAD}@llm.example.com/v1",
])
def test_an_at_sign_in_the_path_with_a_host_behind_it_is_masked(api, url):
    assert HEAD not in _url_mask().mask_url(url)


def test_the_pieces_of_a_misread_password_are_blanked_in_an_echo(api):
    cfg = {"base_url": f"http://john:ab/{TAIL}@models.example.com/v1"}
    shown = _providers().scrub(f"tried {TAIL} as john:ab", cfg)
    assert TAIL not in shown and "john:ab" not in shown


def test_a_query_is_blanked_as_httpx_sends_it(api):
    cfg = {"base_url": f"http://models.example.com/v1?k={HEAD} a/{TAIL}"}
    sent = httpx.URL(cfg["base_url"]).query.decode()
    shown = _providers().scrub(f"no such path /v1?{sent}", cfg)
    assert HEAD not in shown and TAIL not in shown


# ── the request lines httpx writes ───────────────────────────────────────────

def _get_logged(caplog, url, reason="OK", shown=None):
    """Send a GET that answers with ``reason``; returns what httpx logged."""
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, extensions={"reason_phrase": reason.encode()})))
    with caplog.at_level(logging.INFO, logger="httpx"), client:
        if shown is None:
            client.get(url)
        else:
            with _url_mask().request_logged_as(shown):
                client.get(url)
    return caplog.text


@pytest.mark.parametrize("url", [
    f"http://user:{HEAD}@models.example.com/v1",
    f"http://models.example.com/v1#{HEAD}",
    f"http://models.example.com/v1?sig=a/{HEAD}",
])
def test_the_password_fragment_and_slashed_query_of_any_request_are_not_logged(api, caplog, url):
    text = _get_logged(caplog, url)
    assert "models.example.com" in text and HEAD not in text


def test_the_servers_reason_is_not_logged_beside_a_replaced_url(api, caplog):
    text = _get_logged(caplog, f"http://models.example.com/{HEAD}", reason=f"no {HEAD} here",
                       shown="http://models.example.com/***")
    assert "models.example.com/***" in text and HEAD not in text


def test_an_httpx_line_of_an_unknown_shape_is_not_written_for_a_named_request(api, caplog):
    with caplog.at_level(logging.INFO, logger="httpx"), _url_mask().request_logged_as("x"):
        logging.getLogger("httpx").info("redirected to %s", f"http://h/{HEAD}")
    assert HEAD not in caplog.text


@pytest.mark.parametrize("host", ["xn--ls8h.example.com", "①.example.com"],
                         ids=["idna label", "not idna"])
def test_a_saved_host_httpx_cannot_read_is_an_invalid_url_not_a_crash(lm, monkeypatch, host):
    """urlsplit takes these; httpx refuses them, each with another exception."""
    _store_keyed(lm, "openai", f"http://{host}/v1")
    seen = _serve(monkeypatch, _models)
    r = lm.client.post("/api/assistant/test", json={})
    assert r.status_code == 200, r.text
    assert r.json()["error"] == INVALID_URL and seen == []
