"""#291: scripts/overseer.py, the overseer's command-line client.

The overseer's port 3004 is bound to loopback (owner decision 2026-12-25), so the client
defaults to the Caddy site, https://overseer.ai.local, with verified TLS against the
system trust store plus OVERSEER_CA_FILE (Caddy's internal root). OVERSEER_URL still
overrides it (http://localhost:3004 on the workstation). No network: urlopen is faked.
"""

import importlib.util
import io
import json
import ssl
import urllib.error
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
