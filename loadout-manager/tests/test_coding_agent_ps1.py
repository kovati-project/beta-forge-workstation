"""scripts/test-coding-agent.ps1 against a fake stable endpoint and a fake OpenHands.

Needs PowerShell (`pwsh`, on GitHub's Linux runners; else Windows' own).
"""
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
    embed = True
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
            data = [{"id": "kovati-chat", "root": "real-model", "max_model_len": 131072}]
            if self.embed:
                data.append({"id": "nomic-embed-text", "max_model_len": 8192})
            return self._send({"data": data})
        if self.path == "/health":
            return self._send({"status": "OK"})
        return self._send({"llm_model": "openai/kovati-chat",
                           "llm_base_url": "http://loadout-manager:8801/v1"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.path, body["model"]))
        if self.path == "/v1/embeddings":
            return self._send({"data": [{"embedding": [0.5] * 768}]})
        if self.path == "/v1/completions":
            return self._send({"choices": [{"text": "return a + b"}]})
        if body.get("stream"):
            chunk = json.dumps({"choices": [{"delta": {"tool_calls": CALL}}]})
            return self._send(f"data: {chunk}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
        return self._send({"choices": [{"message": {"content": "", "tool_calls": CALL}, "finish_reason": "tool_calls"}],
                           "usage": {"completion_tokens": 100000, "prompt_tokens": 10}})


@pytest.fixture
def fake():
    handler = type("Handler", (_Fake,), {"seen": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _run(url, *args, key="k"):
    r = subprocess.run([SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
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
def test_what_is_not_there_is_skipped_and_named(fake):
    handler, url = fake
    handler.embed = False
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    rc, out = _run(url, "-OpenHandsUrl", f"http://127.0.0.1:{closed}")
    assert rc == 0, out
    assert "All checks passed. Not checked: embeddings, OpenHands." in out


@needs_powershell
def test_a_wrong_key_and_a_small_window_fail(fake):
    _, url = fake
    rc, out = _run(url, key="wrong")
    assert rc == 1 and "no model list from" in out
    rc, out = _run(url, "-OpenHandsUrl", url, "-MinContext", "262144")
    assert rc == 1 and "max_model_len 131072, expected at least 262144" in out


def test_the_defaults_fit_every_chat_loadout():
    """The window of the server that kovati-chat means: the first one that is not vllm-embed."""
    import yaml
    text = SCRIPT.read_text(encoding="utf-8")
    assert '$Model = "kovati-chat"' in text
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
