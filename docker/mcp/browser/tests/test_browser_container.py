"""
mcp-browser container checks (issue #164). Need the built, running container, so
they are skipped unless MCP_BROWSER_URL is set (the CI workflow sets it up, see
.github/workflows/mcp-code-exec.yml; run it locally the same way):

  MCP_BROWSER_URL   http://127.0.0.1:3101/mcp  (a loopback port of mcp-relay, published for the test)
  MCP_AUTH_TOKEN    the token the container was started with
  MCP_BROWSER_CONTAINER   container name, default mcp-browser
  MCP_EGRESS_CONTAINER    container name, default mcp-egress

Covers what the stub-based tests cannot: the real Playwright MCP behind the
proxy works with the token, and Playwright's own port is not reachable except
from inside the container.
"""

import asyncio
import json
import os
import subprocess
import urllib.error
import urllib.request

import pytest

URL = os.environ.get("MCP_BROWSER_URL")
TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")
CONTAINER = os.environ.get("MCP_BROWSER_CONTAINER", "mcp-browser")
EGRESS = os.environ.get("MCP_EGRESS_CONTAINER", "mcp-egress")
pytestmark = pytest.mark.skipif(not URL, reason="MCP_BROWSER_URL not set (needs the running container)")

INIT = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}).encode()


def _status(method, auth):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if auth is not None:
        headers["Authorization"] = auth
    req = urllib.request.Request(URL, data=INIT if method == "POST" else None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer wrong-token-wrong-token", "Bearer " + TOKEN[:-1],
                                  "Bearer " + TOKEN + "x", "Basic " + TOKEN, TOKEN])
def test_requests_without_the_right_token_get_401(method, auth):
    assert _status(method, auth) == 401


def test_the_token_opens_a_working_browser_session():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                nav = await s.call_tool("browser_navigate", {"url": "data:text/html,<title>kovati-164</title><h1>hello</h1>"})
                return tools, "\n".join(getattr(c, "text", "") for c in nav.content), nav.isError

    tools, text, is_error = asyncio.run(asyncio.wait_for(go(), 120))
    assert "browser_navigate" in tools
    assert not is_error, text
    assert "kovati-164" in text                    # the real Chromium loaded the page


def test_without_the_token_the_mcp_client_cannot_connect():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()

    with pytest.raises(BaseException):
        asyncio.run(asyncio.wait_for(go(), 30))


# Run inside the container (the image has node, no python): can Playwright's own
# port (3102) be reached on the container's network address, and on loopback?
_PROBE = """
const net = require('node:net'), os = require('node:os');
const ips = Object.values(os.networkInterfaces()).flat().filter(i => !i.internal && i.family === 'IPv4').map(i => i.address);
const open = (host) => new Promise(res => {
  const s = net.connect({host, port: 3102, timeout: 3000}, () => { s.destroy(); res(true); });
  s.on('error', () => res(false)); s.on('timeout', () => { s.destroy(); res(false); });
});
(async () => console.log(JSON.stringify({
  ips, loopback: await open('127.0.0.1'),
  network: await Promise.all(ips.map(open)),
})))();
"""


def test_playwright_listens_on_loopback_only():
    out = subprocess.run(["docker", "exec", "-i", CONTAINER, "node", "-"], input=_PROBE,
                         capture_output=True, text=True, timeout=60, check=True).stdout
    seen = json.loads(out)
    assert seen["ips"], "no network interface found, the check proves nothing"
    assert seen["loopback"] is True            # Playwright is there...
    assert seen["network"] and not any(seen["network"])   # ...but not on the Docker network address


def test_playwright_host_check_still_applies_behind_the_proxy():
    req = urllib.request.Request(URL, data=INIT, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {TOKEN}", "Host": "evil.example:3101"})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=30)
    assert err.value.code == 403


# ── egress (#272): Chromium only reaches public addresses ──────────────────
# Addresses, and names the browser's container can look up, are refused by the
# filter in it; every other name by mcp-egress, its only way out (#68).

def _navigate(url, *, body=False):
    """(tool text, isError); with body=True also the page's innerText (this Playwright MCP
    writes the snapshot to a file, so the tool text carries the status but not the page)."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                nav = await s.call_tool("browser_navigate", {"url": url})
                text = "\n".join(getattr(c, "text", "") for c in nav.content)
                if not body:
                    return text, nav.isError
                ev = await s.call_tool("browser_evaluate", {"function": "() => document.body.innerText"})
                return text, nav.isError, "\n".join(getattr(c, "text", "") for c in ev.content)

    return asyncio.run(asyncio.wait_for(go(), 120))


@pytest.mark.parametrize("url", [
    "http://mcp-filesystem:3100/mcp",          # another container, by name
    "http://127.0.0.1:3101/mcp",               # loopback: this container's own auth proxy
    "http://localhost:3102/mcp",               # loopback: Playwright MCP itself
    "http://169.254.169.254/latest/meta-data/",
])
def test_the_browser_cannot_load_internal_http_urls(url):
    text, _, page = _navigate(url, body=True)
    assert "HTTP status: 403" in text, text
    assert "egress policy (#272)" in page, page      # the proxy's refusal, not the target's answer
    assert "unauthorized" not in page


def test_the_browser_cannot_open_internal_https_or_websocket_tunnels():
    text, is_error = _navigate("https://mcp-filesystem:3100/")
    assert is_error or "ERR_TUNNEL_CONNECTION_FAILED" in text, text
    assert "unauthorized" not in text


@pytest.mark.skipif(os.environ.get("MCP_EGRESS_SKIP_PUBLIC") == "1", reason="no internet access")
def test_the_browser_still_loads_public_pages():
    text, is_error = _navigate("https://example.com/")
    assert not is_error, text
    assert "Example Domain" in text


def _session(calls):
    """Run ``calls(session)`` in one authenticated MCP session and return its result."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await calls(s)

    return asyncio.run(asyncio.wait_for(go(), 120))


def _text(result):
    return "\n".join(getattr(c, "text", "") for c in result.content)


def test_tools_that_run_code_outside_the_page_are_not_served():
    # Code in Playwright's Node process would not go through the egress filter.
    async def calls(s):
        tools = {t.name for t in (await s.list_tools()).tools}
        try:
            res = await s.call_tool("browser_run_code_unsafe", {"code": "async (page) => 1"})
            refused = res.isError
        except Exception:
            refused = True
        return tools, refused

    tools, refused = _session(calls)
    assert "browser_navigate" in tools and "browser_evaluate" in tools   # the list is real
    assert "browser_run_code_unsafe" not in tools
    assert refused


def test_file_urls_are_not_opened():
    async def calls(s):
        res = await s.call_tool("browser_navigate", {"url": "file:///etc/passwd"})
        return _text(res), res.isError

    text, is_error = _session(calls)
    assert "root:" not in text
    assert is_error or "not allowed" in text.lower() or "blocked" in text.lower(), text


def test_a_fetch_from_a_data_page_goes_through_the_filter():
    # A page's own requests (here from a data: URL, which has no origin to
    # block) reach the proxy and are refused there.
    marker = "kovati-272-data-fetch"

    async def calls(s):
        await s.call_tool("browser_navigate", {"url": f"data:text/html,<title>{marker}</title>"})
        res = await s.call_tool("browser_evaluate", {"function": (
            "async () => { try { await fetch('http://mcp-filesystem:3199/" + marker + "', "
            "{mode: 'no-cors'}); return 'sent'; } catch (e) { return 'failed'; } }")})
        return _text(res)

    _session(calls)
    logs = subprocess.run(["docker", "logs", EGRESS], capture_output=True, text=True, timeout=30)
    assert "egress: refused mcp-filesystem:3199" in logs.stdout + logs.stderr   # a port no other test uses


# WebRTC does not use the HTTP proxy for UDP (egress-browser.json turns that
# off). The network would stop it as well (#68), so to test the setting itself the
# UDP listener is in mcp-egress, on the browser's own network.
_UDP_LISTENER = """
const s = require('node:dgram').createSocket('udp4');
s.on('message', (m) => console.log(m.toString('latin1') === 'kovati-control' ? 'control' : 'from-webrtc'));
s.bind(34780, () => console.log('listening'));
setTimeout(() => process.exit(0), 90000);
"""

# STUN, TURN over UDP and TCP, and a connectivity check to a private "peer".
_WEBRTC = """async () => {
  const auth = { username: 'u', credential: 'p' };
  const a = new RTCPeerConnection({ iceServers: [
    { urls: 'stun:HOST:34780' }, { urls: 'turn:HOST:34780', ...auth },
    { urls: 'turn:HOST:34781?transport=tcp', ...auth }] });
  a.createDataChannel('x');
  await a.setLocalDescription(await a.createOffer());
  const b = new RTCPeerConnection();
  await b.setRemoteDescription(a.localDescription);
  await b.setLocalDescription(await b.createAnswer());
  const sdp = b.localDescription.sdp.split('\\r\\n').filter((l) => !l.startsWith('a=candidate')).join('\\r\\n');
  await a.setRemoteDescription({ type: 'answer', sdp });
  await a.addIceCandidate({ candidate: 'candidate:1 1 udp 2130706431 HOST 34780 typ host',
                            sdpMid: '0', sdpMLineIndex: 0 });
  await new Promise((r) => setTimeout(r, 5000));
  return 'webrtc-ran';
}"""


def test_webrtc_sends_nothing_to_internal_addresses():
    networks = json.loads(subprocess.run(
        ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", EGRESS],
        capture_output=True, text=True, timeout=30, check=True).stdout)
    host = next(net["IPAddress"] for name, net in networks.items() if name.endswith("mcp-isolated"))
    listener = subprocess.Popen(["docker", "exec", EGRESS, "node", "-e", _UDP_LISTENER],
                                stdout=subprocess.PIPE, text=True)
    try:
        assert listener.stdout.readline().strip() == "listening"

        async def calls(s):
            await s.call_tool("browser_navigate", {"url": "data:text/html,<title>webrtc</title>"})
            res = await s.call_tool("browser_evaluate", {"function": _WEBRTC.replace("HOST", host)})
            return _text(res)

        assert "webrtc-ran" in _session(calls)
        # Control: the listener does hear the browser container when it sends directly.
        subprocess.run(["docker", "exec", CONTAINER, "node", "-e",
                        "const s = require('node:dgram').createSocket('udp4');"
                        f"s.send('kovati-control', 34780, '{host}', () => s.close())"], timeout=30, check=True)
        heard = []
        for line in listener.stdout:          # ends when the listener exits, at the latest
            heard.append(line.strip())
            if heard[-1] == "control":
                break
        assert heard == ["control"], f"{len(heard) - 1} WebRTC datagrams reached an internal address"
    finally:
        listener.kill()
        listener.wait(10)
        listener.stdout.close()
    # TURN over TCP goes through the proxy, which refuses it.
    logs = subprocess.run(["docker", "logs", CONTAINER], capture_output=True, text=True, timeout=30)
    assert f"egress: refused {host}:34781" in logs.stdout + logs.stderr
