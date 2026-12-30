"""#291: scripts/overseer.py, the overseer's command-line client.

The overseer's port 3004 is bound to loopback (owner decision 2026-12-25), so the client
defaults to the Caddy site, https://overseer.ai.local, with verified TLS against the
system trust store plus OVERSEER_CA_FILE (Caddy's internal root). OVERSEER_URL still
overrides it (http://localhost:3004 on the workstation). No network: urlopen is faked.
"""

import http.client
import importlib.util
import io
import json
import runpy
import socket
import ssl
import urllib.error
from datetime import datetime
from pathlib import Path

import pytest

CLIENT = Path(__file__).resolve().parents[2] / "scripts" / "overseer.py"


@pytest.fixture
def ov(monkeypatch):
    for k in ("OVERSEER_URL", "OVERSEER_CA_FILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OVERSEER_TOKEN", "t0ken")
    spec = importlib.util.spec_from_file_location("overseer_client", CLIENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def sent(ov, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "timeout": timeout, "context": context,
                      "auth": req.get_header("Authorization")})
        return _Resp(json.dumps([]).encode())

    monkeypatch.setattr(ov.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_the_default_is_the_caddy_site_not_a_lan_port(ov):
    assert ov.base_url() == "https://overseer.ai.local"
    assert "192.168." not in CLIENT.read_text(encoding="utf-8")
    assert ":3004" not in ov.DEFAULT_URL


@pytest.mark.parametrize("value,want", [
    ("http://localhost:3004", "http://localhost:3004"),
    ("https://overseer.ai.local/", "https://overseer.ai.local"),
    (" http://localhost:3004\r", "http://localhost:3004"),  # from a file with CRLF line ends
    ("", "https://overseer.ai.local"),            # set but empty: the default
])
def test_overseer_url_overrides_the_default(ov, monkeypatch, value, want):
    monkeypatch.setenv("OVERSEER_URL", value)
    assert ov.base_url() == want


def test_https_calls_send_the_bearer_token_over_verified_tls(ov, sent):
    ov.call("GET", "/tasks")
    (c,) = sent
    assert c["url"] == "https://overseer.ai.local/tasks"
    assert c["auth"] == "Bearer t0ken"
    ctx = c["context"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_a_plain_http_override_still_sends_the_token(ov, sent, monkeypatch):
    monkeypatch.setenv("OVERSEER_URL", "http://localhost:3004")
    ov.call("POST", "/tasks/abc/stop")
    (c,) = sent
    assert c["url"] == "http://localhost:3004/tasks/abc/stop" and c["method"] == "POST"
    assert c["auth"] == "Bearer t0ken" and c["context"] is None


def test_overseer_ca_file_is_added_to_the_trust_store(ov, monkeypatch):
    loaded = []

    class FakeCtx:
        def load_verify_locations(self, cafile=None):
            loaded.append(cafile)

    monkeypatch.setattr(ov.ssl, "create_default_context", lambda: FakeCtx())
    monkeypatch.setenv("OVERSEER_CA_FILE", "/tmp/caddy-root.crt")
    ov.ssl_context()
    assert loaded == ["/tmp/caddy-root.crt"]


def test_without_a_ca_file_only_the_system_store_is_used(ov):
    ctx = ov.ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_a_missing_ca_file_is_named(ov, sent, monkeypatch, tmp_path):
    monkeypatch.setenv("OVERSEER_CA_FILE", str(tmp_path / "nope.crt"))
    with pytest.raises(SystemExit) as e:
        ov.call("GET", "/tasks")
    assert "OVERSEER_CA_FILE" in str(e.value)
    assert sent == []


def test_an_untrusted_certificate_says_how_to_trust_caddys_ca(ov, monkeypatch):
    def fail(req, timeout=None, context=None):
        raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))

    monkeypatch.setattr(ov.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit) as e:
        ov.call("GET", "/tasks")
    msg = str(e.value)
    assert "https://overseer.ai.local" in msg and "OVERSEER_CA_FILE" in msg and "root.crt" in msg


def test_no_token_no_request(ov, sent, monkeypatch):
    monkeypatch.delenv("OVERSEER_TOKEN")
    with pytest.raises(SystemExit):
        ov.call("GET", "/tasks")
    assert sent == []


ESC, BEL, CSI, RLO = "\x1b", "\x07", "\x9b", "\u202e"
AGENT = f"a{ESC}]0;t{BEL}b{ESC}[2J{CSI}c{RLO}d\re\n\tf é"  # what the agent wrote
SHOWN = "a]0;tb[2Jcde\n\tf é"


def test_next_and_show_print_agent_text_without_control_characters(ov, monkeypatch, capsys):
    digest = {"status": "running", "review_due": False, "due_reasons": [], "agent_state": "running",
              "elapsed_minutes": 1, "steers_used": 0, "steers_left": 8, "task": AGENT, "notes": AGENT,
              "risky": [AGENT], "changed_files": [AGENT], "log": AGENT, "cursor": "c:1"}
    task = {"id": "t1", "status": "done", "conversations": ["c"], "task": AGENT, "outcome": AGENT,
            "notes": AGENT, "report": AGENT,
            "decisions": [{"ts": 0, "source": "supervisor", "action": "steer", "reason": AGENT,
                           "message": AGENT, "risk_flags": [AGENT]}]}
    for reply, run in ((digest, lambda: ov.next_review("t1", 0, False)), (task, lambda: ov.show("t1", False))):
        monkeypatch.setattr(ov, "call", lambda *a, **kw: reply)
        run()
        out = capsys.readouterr().out
        assert all(c not in out for c in (ESC, BEL, CSI, RLO, "\r"))
        assert SHOWN in out


@pytest.mark.parametrize("short", [True, False, None])  # None: an older overseer
def test_next_says_when_the_log_is_not_all_of_the_activity(ov, monkeypatch, capsys, short):
    digest = {"status": "running", "review_due": True, "due_reasons": ["x"], "agent_state": "running",
              "elapsed_minutes": 1, "steers_used": 0, "steers_left": 8, "task": "t", "notes": "", "risky": [],
              "changed_files": [], "log": "[#1] RUN: ls", "cursor": "c:1"}
    if short is not None:
        digest["log_stops_short"] = short
    monkeypatch.setattr(ov, "call", lambda *a, **kw: digest)
    ov.next_review("t1", 0, False)
    out = capsys.readouterr().out
    assert ("This is not all of it" in out) is bool(short) and out.rstrip().endswith("--cursor c:1")


# --follow, lost connections and the dates of `list`.

def _task(status="running", decisions=0):
    return {"id": "t1", "status": status, "conversations": ["c"], "task": "the task text", "outcome": "ok",
            "decisions": [{"ts": 0, "source": "supervisor", "action": "continue", "reason": f"r{i}"}
                          for i in range(decisions)]}


def _http(code, body=b'{"detail": "no"}'):
    return urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(body))


class _Cut(_Resp):
    """The connection goes while the body is read."""

    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def read(self, *a):
        raise self.exc


@pytest.fixture
def server(ov, monkeypatch):
    """One scripted answer per request (the last one repeats); sleeping moves a fake clock."""
    class Server:
        script = []
        methods = []
        now = 0.0

    def fake_urlopen(req, timeout=None, context=None):
        Server.methods.append(req.get_method())
        assert len(Server.methods) < 200, "the client never stops polling"
        a = Server.script.pop(0) if len(Server.script) > 1 else Server.script[0]
        if isinstance(a, _Cut):
            return a
        if isinstance(a, BaseException):
            raise a
        return _Resp(a if isinstance(a, bytes) else json.dumps(a).encode())

    def sleep(seconds):
        Server.now += seconds

    monkeypatch.setattr(ov.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(ov.time, "sleep", sleep)
    monkeypatch.setattr(ov.time, "monotonic", lambda: Server.now)
    return Server


def test_follow_prints_the_header_once_then_only_what_is_new(ov, server, capsys):
    server.script = [_task(), _task(), _task(decisions=1), _task(decisions=1), _task("done", 2)]
    ov.show("t1", True)
    out = capsys.readouterr().out
    assert out.count("Task t1 [") == 1 and out.count("the task text") == 1
    assert out.count("r0") == 1 and out.count("r1") == 1
    assert "Outcome: done" in out


FAILURES = [
    urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
    TimeoutError("timed out"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    ConnectionResetError(104, "Connection reset by peer"),
    http.client.BadStatusLine("junk\x1b[2J\nmore"),
    _Cut(http.client.IncompleteRead(b"abc", 10)),
    _Cut(TimeoutError("timed out")),
    b"<html>\n<body>proxy page</body>",
    b"\xff\xfe\x00",
    b"",
    _http(502, b"<html>\nbad gateway\n</html>"),
]


@pytest.mark.parametrize("failure", FAILURES, ids=lambda f: type(f).__name__)
def test_a_failed_request_is_one_line_and_a_non_zero_exit(ov, server, failure):
    server.script = [failure]
    with pytest.raises(SystemExit) as e:
        ov.show("t1", False)
    msg = e.value.code
    assert isinstance(msg, str) and msg and "\n" not in msg and "\x1b" not in msg
    assert server.methods == ["GET"]


@pytest.mark.parametrize("failure", FAILURES, ids=lambda f: type(f).__name__)
def test_follow_outlasts_a_brief_failure_and_says_so_once(ov, server, capsys, failure):
    if isinstance(failure, urllib.error.HTTPError):
        failure = _http(failure.code)  # its body can be read only once
    server.script = [_task(), failure, failure, failure, _task(decisions=1), _task("done", 1)]
    ov.show("t1", True)
    got = capsys.readouterr()
    assert got.err.count("Connection lost") == 1 and got.err.count("Connection restored") == 1
    assert got.out.count("Task t1 [") == 1 and "Outcome: done" in got.out


def test_follow_gives_up_after_minutes_without_an_answer(ov, server, capsys):
    server.script = [_task(), TimeoutError("timed out")]
    with pytest.raises(SystemExit) as e:
        ov.show("t1", True)
    assert "Gave up" in e.value.code and "5 minutes" in e.value.code and "timed out" in e.value.code
    assert server.now == ov.POLL + ov.GIVE_UP
    assert capsys.readouterr().err.count("Connection lost") == 1


def test_the_bound_starts_again_after_an_answer(ov, server, capsys):
    outage = [TimeoutError("timed out")] * 20  # 200 s, twice: more than the bound together
    server.script = [*outage, _task(), *outage, _task("done")]
    ov.show("t1", True)
    assert capsys.readouterr().err.count("Connection lost") == 2


@pytest.mark.parametrize("code", [401, 404])
def test_follow_ends_at_once_on_a_permanent_error(ov, server, capsys, code):
    server.script = [_task(), _http(code), _task("done")]
    with pytest.raises(SystemExit) as e:
        ov.show("t1", True)
    assert f"HTTP {code}" in e.value.code
    assert server.methods == ["GET", "GET"] and server.now == ov.POLL
    assert "Connection lost" not in capsys.readouterr().err


def test_follow_does_not_retry_an_untrusted_certificate(ov, server):
    server.script = [urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))]
    with pytest.raises(SystemExit) as e:
        ov.show("t1", True)
    assert "OVERSEER_CA_FILE" in e.value.code and len(server.methods) == 1


@pytest.mark.parametrize("failure", [TimeoutError("timed out"), _http(502), b"not json"],
                         ids=lambda f: type(f).__name__)
def test_a_post_is_sent_only_once(ov, server, monkeypatch, failure):
    server.script = [failure]
    monkeypatch.setattr(ov.sys, "argv", ["overseer.py", "submit", "add a flag to cli.py", "--follow"])
    with pytest.raises(SystemExit) as e:
        ov.main()
    assert server.methods == ["POST"]
    if not isinstance(failure, urllib.error.HTTPError):
        assert "may have been applied" in e.value.code


def test_ctrl_c_ends_quietly(server, monkeypatch, capsys):
    server.script = [KeyboardInterrupt()]
    monkeypatch.setattr("sys.argv", ["overseer.py", "show", "t1", "--follow"])
    try:
        runpy.run_path(str(CLIENT), run_name="__main__")
    except SystemExit as e:
        assert e.code == 130
    except KeyboardInterrupt:  # would abort the whole pytest run
        pytest.fail("Ctrl-C ended in a traceback")
    else:
        pytest.fail("the client did not stop")
    assert capsys.readouterr() == ("", "")


def test_list_shows_the_creation_date_in_local_time(ov, server, monkeypatch, capsys):
    created = datetime(2026, 3, 4, 5, 6, 7).timestamp()  # local, as the client shows it
    server.script = [[{"id": "t1", "status": "done", "escalated": 0, "reviews": 1, "steers": 0,
                       "created": created, "task": "the task text"}]]
    monkeypatch.setattr(ov.sys, "argv", ["overseer.py", "list"])
    ov.main()
    assert "2026-03-04 05:06  the task text" in capsys.readouterr().out


def _main(ov, monkeypatch, *argv):
    monkeypatch.setattr(ov.sys, "argv", ["overseer.py", *argv])
    with pytest.raises(SystemExit) as e:
        ov.main()
    return e.value.code


@pytest.mark.parametrize("token", ["t0ken\r", "  t0ken\n", "t0ken\r\n"])
def test_whitespace_around_the_token_is_dropped(ov, sent, monkeypatch, token):
    monkeypatch.setenv("OVERSEER_TOKEN", token)
    ov.call("GET", "/tasks")
    assert sent[0]["auth"] == "Bearer t0ken"


@pytest.mark.parametrize("token", ["se\rcret", "se\ncret", "se\u20accret"])
def test_a_token_that_cannot_be_sent_is_not_shown_or_retried(ov, server, monkeypatch, token):
    server.script = [_task("done")]
    monkeypatch.setenv("OVERSEER_TOKEN", token)
    msg = _main(ov, monkeypatch, "show", "t1", "--follow")
    assert "OVERSEER_TOKEN" in msg and "cret" not in msg
    assert server.methods == [] and server.now == 0


@pytest.mark.parametrize("error", [http.client.InvalidURL("Bearer s3cret"), ValueError("Bearer s3cret"),
                                   UnicodeError("Bearer s3cret")], ids=lambda e: type(e).__name__)
def test_an_error_before_sending_is_permanent(ov, server, monkeypatch, error):
    server.script = [error]
    msg = _main(ov, monkeypatch, "submit", "add a flag to cli.py")
    assert "cannot send" in msg and "s3cret" not in msg
    assert "applied" not in msg and "JSON" not in msg
    server.script = [error]
    with pytest.raises(SystemExit) as e:
        ov.show("t1", True)
    assert not isinstance(e.value, ov.Unavailable) and server.now == 0


@pytest.mark.parametrize("url", ["localhost:3004", "overseer.ai.local", "ftp://overseer.ai.local", "https://",
                                 "http://localhost:abc", "http://localhost:99999", "http://localhost:0",
                                 "http://[::1", "http://over seer", "http://u:s3cret@localhost"])
def test_a_bad_url_is_one_permanent_error(ov, server, monkeypatch, url):
    server.script = [_task("done")]
    monkeypatch.setenv("OVERSEER_URL", url)
    msg = _main(ov, monkeypatch, "show", "t1", "--follow")
    assert "OVERSEER_URL" in msg and "\n" not in msg and "s3cret" not in msg
    assert server.methods == [] and server.now == 0


@pytest.mark.parametrize("failure,hint", [
    (_http(500), True), (_http(502), True), (_http(504), True), (_http(409), False), (_http(429), False),
    (urllib.error.URLError(TimeoutError("timed out")), True),
    (urllib.error.URLError(ConnectionResetError(104, "reset")), True),
    (urllib.error.URLError(BrokenPipeError(32, "broken pipe")), True),
    (urllib.error.URLError(ConnectionRefusedError(111, "refused")), False),
    (urllib.error.URLError(socket.gaierror(-2, "Name or service not known")), False),
], ids=str)
def test_which_failed_posts_may_have_been_applied(ov, server, monkeypatch, failure, hint):
    if isinstance(failure, urllib.error.HTTPError):
        failure = _http(failure.code)
    server.script = [failure]
    msg = _main(ov, monkeypatch, "stop", "t1")
    assert ("may have been applied" in msg) is hint
    assert server.methods == ["POST"]


@pytest.mark.parametrize("failure", [_http(502, b"x" * 2000), http.client.BadStatusLine("x" * 2000)],
                         ids=lambda f: type(f).__name__)
def test_a_long_detail_does_not_cut_off_the_hint(ov, server, monkeypatch, failure):
    server.script = [failure]
    msg = _main(ov, monkeypatch, "stop", "t1")
    assert msg.endswith(ov.MAYBE_APPLIED) and len(msg) < 700


@pytest.mark.parametrize("argv,rest", [
    (["show"], ""), (["next"], "/digest?wait=300"), (["stop"], "/stop"), (["say", "hi"], "/message"),
    (["decide", "stop", "--reason", "r"], "/decision"),
], ids=lambda v: v[0] if isinstance(v, list) else "")
def test_a_task_id_is_quoted(ov, monkeypatch, argv, rest):
    paths = []

    def fake(method, path, body=None, timeout=30):
        paths.append(path)
        raise SystemExit(0)

    monkeypatch.setattr(ov, "call", fake)
    _main(ov, monkeypatch, argv[0], "a b/c?d", *argv[1:])
    assert paths == ["/tasks/a%20b%2Fc%3Fd" + rest]


@pytest.mark.parametrize("argv,answer", [
    (["show", "t1"], {"hello": 1}), (["show", "t1", "--follow"], []), (["show", "t1"], None),
    (["show", "t1"], {**_task(), "decisions": [{"ts": "x", "source": "s", "action": "a"}]}),
    (["list"], {}), (["list"], ["a"]), (["next", "t1"], {"ok": True}), (["stop", "t1"], {}),
    (["say", "t1", "hi"], {}), (["submit", "add a flag to cli.py"], "x"),
    (["decide", "t1", "stop", "--reason", "r"], {}),
])
def test_an_answer_of_the_wrong_shape_is_one_line(ov, server, monkeypatch, argv, answer):
    server.script = [answer]
    msg = _main(ov, monkeypatch, *argv)
    assert "does not look like the overseer" in msg and "\n" not in msg
    assert len(server.methods) == 1


def test_ctrl_c_during_a_post_says_it_may_have_been_applied(ov, server, monkeypatch, capsys):
    server.script = [KeyboardInterrupt()]
    monkeypatch.setattr(ov.sys, "argv", ["overseer.py", "stop", "t1"])
    try:
        ov.main()
    except SystemExit as e:
        assert e.code == 130
    except KeyboardInterrupt:  # would abort the whole pytest run
        pytest.fail("no hint for an interrupted POST")
    got = capsys.readouterr()
    assert got.out == "" and got.err.count("\n") == 1 and "may have been applied" in got.err
