"""
A saved URL with an unencoded "/", "?" or "#" in its password, from an older
version or a hand edit; the signed URLs a model download is redirected to; and
alerts dropped for an unusable webhook URL.

All secrets here are made up.
"""

import logging

import httpx
import pytest

from test_alert_notify import notify  # noqa: F401
from test_assistant_url_credentials import KEY, _form, _models, _serve, _store_keyed

# api modules are imported inside the tests: conftest must set up their paths and
# stubs first.
INVALID_URL = "The saved URL is not valid. Re-enter it."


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
]
# Saved URLs no request can be made to.
UNREQUESTABLE = [
    f"http://u:{HEAD}/{TAIL}@h/v1",
    f"http://u:{HEAD}#{TAIL}@10.0.0.5/v1",
    f"http://u:{HEAD}?{TAIL}@10.0.0.5:8000/v1",
    f"http://u:{HEAD}[{TAIL}@h/v1",
    f"http://u:{HEAD}＠{TAIL}@h/v1",
    f"u:{HEAD}@h/{TAIL}",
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
])
def test_an_at_sign_in_a_path_is_not_userinfo(url):
    assert _url_mask().userinfo_of(url) is None and _url_mask().mask_url(url) == url


@pytest.mark.parametrize("url,shown", [
    ("http://10.0.0.5:8000/v1?to=a@example.com&k=FAKE", "http://10.0.0.5:8000/v1?***"),
    ("http://10.0.0.5:8000/v1#a@example.com", "http://10.0.0.5:8000/v1#***"),
    ("http://10.0.0.5:8000/v1?#", "http://10.0.0.5:8000/v1?#"),
])
def test_an_at_sign_in_a_query_is_blanked_with_it(url, shown):
    assert _url_mask().mask_url(url) == shown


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
    _serve(monkeypatch, _unreachable)
    r = lm.client.post("/api/assistant/test")
    assert r.status_code == 200 and "the model server unreachable" in r.json()["error"], r.text
    _no_secret(r.text)


# These parse, with the user name as the host: the request goes there.
PARSEABLE = [
    (f"http://u:12/{TAIL}@h/v1", "u"),
    (f"http://u:12#{TAIL}@h/v1", "u"),
    (f"http://u:12?{TAIL}@h/v1", "u"),
    (f"http://{HEAD}/{TAIL}@h/v1", HEAD),
    (f"http://{HEAD}#{TAIL}@h/v1", HEAD),
]


def _unreachable(request):
    raise httpx.ConnectError(f"cannot connect for {request.url}", request=request)


@pytest.mark.parametrize("handler", [
    _unreachable,
    lambda request: httpx.Response(404, text=f"no route {request.url.raw_path.decode()}"),
    _models,
], ids=["unreachable", "echoing 404", "ok"])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("url,host", PARSEABLE)
def test_a_misread_url_that_parses_is_not_shown_in_errors_or_the_log(
        lm, monkeypatch, caplog, handler, provider, url, host):
    _store_keyed(lm, provider, url)
    _serve(monkeypatch, handler)
    with caplog.at_level(logging.INFO, logger="httpx"):
        r = lm.client.post("/api/assistant/test")
        chat = lm.client.post("/api/assistant/chat",
                              json={"messages": [{"role": "user", "content": "hi"}]})
        config = lm.client.get("/api/assistant/config")
    assert r.status_code == config.status_code == 200 and chat.status_code in (200, 502)
    lines = [x.getMessage() for x in caplog.records
             if x.name == "httpx" and "testserver" not in x.getMessage()]
    for text in (r.text, chat.text, config.text, "\n".join(lines)):
        _no_secret(text)
    if host == "u":
        assert "://u:12" not in r.text + chat.text + "".join(lines)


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


@pytest.mark.parametrize("url", [f"https://{HEAD}/{TAIL}@hooks.example.org/x",
                                 f"https://u:12#{TAIL}@hooks.example.org/x"])
def test_a_misread_webhook_url_is_not_named(notify, monkeypatch, caplog, url):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", url)
    with caplog.at_level(logging.INFO):
        r = notify.client.post("/api/alerts/channels/test")
        state = notify.client.get("/api/alerts/channels")
    assert state.json()["channels"]["webhook"]["host"] == "***"
    _no_secret(r.text + state.text + caplog.text)
