"""scripts/test-coding-agent.ps1 against a fake stable endpoint and a fake OpenHands.

Needs PowerShell (`pwsh`, on GitHub's Linux runners; else Windows' own).
"""
import contextlib
import errno
import json
import re
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "test-coding-agent.ps1"
SHELL = shutil.which("pwsh") or shutil.which("powershell")
needs_powershell = pytest.mark.skipif(SHELL is None, reason="PowerShell is not installed")

CALL = [{"index": 0, "id": "1", "type": "function",
         "function": {"name": "execute_bash", "arguments": '{"command": "ls /tmp"}'}}]


class _Fake(BaseHTTPRequestHandler):
    wrong = False            # every answer is well-formed, and not what the script wants
    embeddings = True
    openhands = "ok"         # or "500", "drop" (a tunnel with nothing behind it), "settings"
    models_status = 200
    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, body, kind="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/v1/models":
            if self.headers.get("Authorization") != "Bearer k":
                return self._send({"error": {}}, status=401)
            return self._send({"data": [
                {"id": "kovati-chat", "root": "real-model", "max_model_len": 131072},
                {"id": "nomic-embed-text", "max_model_len": 8192}]}, status=self.models_status)
        if self.path == "/health":
            if self.openhands == "drop":
                self.close_connection = True
                return None
            return self._send({"status": "OK"}, status=500 if self.openhands == "500" else 200)
        return self._send({"llm_model": "openai/other" if self.openhands == "settings" else "openai/kovati-chat",
                           "llm_base_url": "http://loadout-manager:8801/v1"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.path, body["model"]))
        if self.headers.get("Authorization") != "Bearer k":
            return self._send({"error": {}}, status=401)
        if self.path == "/v1/embeddings":
            if not self.embeddings:
                return self._send({"error": {"code": "model_not_active"}}, status=404)
            return self._send({"data": [{"embedding": [0.5] * (3 if self.wrong else 768)}]})
        if self.path == "/v1/completions":
            return self._send({"choices": [{"text": "pass" if self.wrong else "return a + b"}]})
        if body.get("stream"):
            # wrong: a call, but its raw text leaked into the content as well
            delta = {"tool_calls": CALL, **({"content": "<tool_call>"} if self.wrong else {})}
            chunk = json.dumps({"choices": [{"delta": delta}]})
            return self._send(f"data: {chunk}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
        message = {"content": "ls /tmp"} if self.wrong else {"content": "", "tool_calls": CALL}
        return self._send({"choices": [{"message": message, "finish_reason": "stop"}],
                           "usage": {"completion_tokens": 0 if self.wrong else 100000, "prompt_tokens": 10}})


@pytest.fixture
def fake():
    handler = type("Handler", (_Fake,), {"seen": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@contextlib.contextmanager
def _held_port():
    """A socket bound to a free port and not listening.

    While it is held, the port refuses connections on 127.0.0.1 and ::1 (`localhost` is either)
    and no other process can take it. The caller may make the yielded IPv4 socket listen.
    """
    in_use = (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE))
    for _ in range(100):
        with socket.socket() as v4, contextlib.ExitStack() as stack:
            v4.bind(("127.0.0.1", 0))
            try:
                v6 = stack.enter_context(socket.socket(socket.AF_INET6))
                v6.bind(("::1", v4.getsockname()[1]))
            except OSError as e:
                if e.errno in in_use:
                    continue        # taken on ::1: try another port
                # no IPv6 here, so `localhost` cannot lead there
            yield v4
            return
    pytest.fail("no port is free on both 127.0.0.1 and ::1")


@pytest.fixture
def default_openhands(tmp_path):
    """A copy of the script whose default OpenHands port is one this test holds, not 3003.

    So neither another test run nor a real tunnel on this machine is in the way.
    Yields the copy and the held socket. test_the_defaults_fit_every_chat_loadout checks the real default.
    """
    default = b'$OpenHandsUrl = "http://localhost:3003"'
    text = SCRIPT.read_bytes()
    assert text.count(default) == 1
    with _held_port() as held:
        script = tmp_path / SCRIPT.name
        script.write_bytes(text.replace(default, default.replace(b"3003", str(held.getsockname()[1]).encode())))
        yield script, held


def _run(url, *args, key="k", script=SCRIPT):
    r = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                        "-BaseUrl", f"{url}/v1", "-ApiKey", key, *args],
                       capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


@needs_powershell
def test_a_healthy_workstation_passes(fake):
    handler, url = fake
    rc, out = _run(url, "-OpenHandsUrl", url)
    assert rc == 0, out
    assert "FAIL" not in out and "SKIP" not in out
    assert "kovati-chat = real-model served at" in out
    assert "OpenHands uses openai/kovati-chat" in out
    assert {m for p, m in handler.seen if p != "/v1/embeddings"} == {"kovati-chat"}


@needs_powershell
def test_wrong_answers_fail_every_check(fake):
    handler, url = fake
    handler.wrong, handler.openhands = True, "settings"
    rc, out = _run(url, "-OpenHandsUrl", url)
    assert rc == 1
    for text in ("answered without a tool call", "streamed tool calls: only 0/3", "FIM autocomplete returned: pass",
                 "have 3 dims, expected 768", "generation 0 tok/s", "OpenHands LLM settings: model=openai/other"):
        assert re.search("FAIL  .*" + re.escape(text), out), out
    assert "6 check(s) failed." in out


@needs_powershell
def test_a_loadout_without_an_embedding_server_fails_unless_told(fake):
    handler, url = fake
    handler.embeddings = False
    rc, out = _run(url, "-OpenHandsUrl", url)
    assert rc == 1 and re.search("FAIL  .*embeddings", out) and "1 check(s) failed." in out, out
    rc, out = _run(url, "-OpenHandsUrl", url, "-NoEmbeddings")
    assert rc == 0 and "All checks passed. Not checked: embeddings." in out, out


@needs_powershell
@pytest.mark.parametrize("how", ["500", "drop"])
def test_an_openhands_that_does_not_answer_properly_fails(fake, how):
    handler, url = fake
    handler.openhands = how
    rc, out = _run(url, "-OpenHandsUrl", url)
    assert rc == 1 and "FAIL  OpenHands at" in out and "1 check(s) failed." in out, out


@needs_powershell
def test_openhands_is_skipped_only_when_nothing_listens_at_the_default_address(fake, default_openhands):
    _, url = fake
    script, held = default_openhands
    address = held.getsockname()
    rc, out = _run(url, "-NoEmbeddings", script=script)
    assert rc == 0, out
    assert "All checks passed. Not checked: embeddings, OpenHands." in out
    # A tunnel is open there, but OpenHands behind it is down.
    dropping = ThreadingHTTPServer(address, type("Drop", (_Fake,), {"openhands": "drop"}), bind_and_activate=False)
    dropping.socket.close()
    dropping.socket = held          # listen on the held port itself: it is never free in between
    dropping.server_activate()
    threading.Thread(target=dropping.serve_forever, daemon=True).start()
    try:
        rc, out = _run(url, script=script)
    finally:
        dropping.shutdown()
        dropping.server_close()
    assert rc == 1 and f"FAIL  OpenHands at http://localhost:{address[1]}" in out, out
    with _held_port() as closed:
        rc, out = _run(url, "-OpenHandsUrl", f"http://127.0.0.1:{closed.getsockname()[1]}", script=script)
    assert rc == 1 and "FAIL  OpenHands at" in out, out


@needs_powershell
def test_a_wrong_key_a_failing_endpoint_and_a_small_window_fail(fake, default_openhands):
    handler, url = fake
    script, _ = default_openhands
    rc, out = _run(url, key="wrong", script=script)
    assert rc == 1 and "no model list from" in out and "key is wrong or missing" in out
    for handler.models_status, hint in ((503, True), (500, False)):
        rc, out = _run(url, script=script)
        assert rc == 1 and ("still loading" in out) is hint and "key is wrong" not in out
    handler.models_status = 200
    rc, out = _run(url, "-OpenHandsUrl", url, "-MinContext", "262144", script=script)
    assert rc == 1 and "max_model_len 131072, expected at least 262144" in out


def test_the_defaults_fit_every_chat_loadout():
    """The window of the server that kovati-chat means: the first one that is not vllm-embed."""
    import yaml
    text = SCRIPT.read_text(encoding="utf-8")
    assert '$Model = "kovati-chat"' in text
    assert '$BaseUrl = "https://ai.local/v1"' in text
    assert '$OpenHandsUrl = "http://localhost:3003"' in text
    assert '$EmbedModel = "nomic-embed-text"' in text
    minimum = int(re.search(r"\$MinContext = (\d+)", text).group(1))
    services = yaml.safe_load((REPO / "docker/compose.inference.yml").read_text(encoding="utf-8"))["services"]
    profiles = yaml.safe_load((REPO / "loadout-manager/profiles.yaml").read_text(encoding="utf-8"))["profiles"]
    windows = {}
    for name, profile in profiles.items():
        chat = [s for s in profile.get("services") or [] if s.startswith("vllm-") and s != "vllm-embed"]
        if chat:
            command = services[chat[0]]["command"]
            command = command if isinstance(command, str) else " ".join(command)
            windows[name] = int(re.search(r"--max-model-len[ =](\d+)", command).group(1))
    assert min(windows.values()) == minimum, windows
