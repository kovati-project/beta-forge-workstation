"""
fetch_limits.py: no page can stop mcp-fetch or keep other calls waiting.

The tests from `client` on start the real mcp-server-fetch through fetch_limits.py and
call its tool over stdio, against a web server in this process. They need a Python with
fetch/requirements.txt installed, named in FETCH_PYTHON (the CI workflow makes one), and
Linux, and are skipped without it. The others only need httpx.
"""

import asyncio
import contextlib
import gzip
import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import types
import zlib
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent / "fetch_limits.py"
sys.path.insert(0, str(HERE.parent))

import fetch_limits as fl  # noqa: E402

FETCH_PYTHON = os.environ.get("FETCH_PYTHON")
real = pytest.mark.skipif(not FETCH_PYTHON or sys.platform == "win32",
                          reason="FETCH_PYTHON (a venv with fetch/requirements.txt) is not set, or not Linux")

PAGE = b"<html><body><h1>Hello</h1>" + b"<p>Some made up text for <a href='/x'>the reader</a>.</p>" * 20 + b"</body></html>"
MB = 1024 * 1024


# ── reading an answer ──────────────────────────────────────────────────────────

class Answer(httpx.AsyncBaseTransport):
    """An inner transport that answers with these headers and chunks (or what chunks() yields), or raises."""

    def __init__(self, chunks=(), headers=(), error=None, status=200):
        self.chunks, self.headers, self.error, self.status, self.closed = chunks, headers, error, status, False

    async def handle_async_request(self, request):
        if self.error:
            raise self.error
        answer = self

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                if callable(answer.chunks):
                    async for chunk in answer.chunks():
                        yield chunk
                    return
                for chunk in answer.chunks:
                    yield chunk

            async def aclose(self):
                answer.closed = True

        return httpx.Response(self.status, headers=list(self.headers), stream=Stream())


def get(inner, call=None, proxy_url=None):
    async def run():
        token = fl._call.set(call)
        try:
            async with httpx.AsyncClient(transport=fl.limited_transport(httpx, inner, proxy_url)) as client:
                return await client.get("http://site.test/")
        finally:
            fl._call.reset(token)
    return asyncio.run(run())


def test_an_ordinary_answer_arrives_unchanged():
    inner = Answer([b"he", b"llo"], [("Content-Type", "text/plain; charset=latin-1"), ("X-A", "1"), ("X-A", "2")])
    response = get(inner)
    assert response.text == "hello" and response.headers["content-type"] == "text/plain; charset=latin-1"
    assert response.headers.get_list("x-a") == ["1", "2"] and inner.closed


@pytest.mark.parametrize("encoding, packed", [
    ("gzip", gzip.compress(PAGE)), ("GZip , identity", gzip.compress(PAGE)), ("deflate", zlib.compress(PAGE)),
    ("deflate", zlib.compress(PAGE)[2:-4]), ("identity", PAGE), ("", PAGE),
    ("UTF-8", PAGE), ("none", PAGE), ("aws-chunked", PAGE), ("aws-chunked, gzip", gzip.compress(PAGE))])
def test_compressed_answers_are_unpacked(encoding, packed):
    response = get(Answer([packed[:50], packed[50:]], [("Content-Encoding", encoding), ("Content-Length", str(len(packed)))]))
    assert response.content == PAGE and "content-encoding" not in response.headers


def test_the_limit_counts_what_an_answer_unpacks_to():
    inner = Answer([gzip.compress(bytes(200 * MB))], [("Content-Encoding", "gzip")])
    with pytest.raises(fl.Refused, match="larger than 5 MB"):
        get(inner)
    assert inner.closed


def test_exactly_the_limit_is_allowed_and_one_byte_more_is_not():
    call = fl._Call(None, 1000)
    for wrap, headers in ((bytes, []), (gzip.compress, [("Content-Encoding", "gzip")])):
        assert len(get(Answer([wrap(bytes(1000))], headers), call).content) == 1000
        with pytest.raises(fl.Refused, match="larger than 0 KB"):
            get(Answer([wrap(bytes(1001))], headers), call)


@pytest.mark.parametrize("encoding, body, said", [
    ("br", b"x", r"not supported \(br\)"), ("utf-8, br", b"x", r"not supported \(br\)"), ("gzip, gzip", b"x", r"not supported \(gzip, gzip\)"),
    ("gzip", b"no gzip at all", "could not be decompressed"), ("deflate", b"\xff\xff\xff", "could not be decompressed")])
def test_an_answer_that_cannot_be_unpacked_says_so(encoding, body, said):
    with pytest.raises(fl.Refused, match=said):
        get(Answer([body], [("Content-Encoding", encoding)]))


@pytest.mark.parametrize("given, used", [
    ("text/html; charset=utf-8", "text/html; charset=utf-8"),
    ("text/html; charset=made-up", "text/html; charset=made-up"),        # the package copes with an unknown one
    ('text/html; charset="Punycode"; a=b', "text/html"),
    ("text/plain;charset=raw_unicode_escape", "text/plain"),
    ("text/plain; charset*=us-ascii'en'punycode", "text/plain"), ("text/plain; charset*0=puny; charset*1=code", "text/plain"),
    ("text/plain; charset=zlib_codec", "text/plain"), ("text/plain", "text/plain")])
def test_a_charset_that_is_no_page_encoding_is_dropped(given, used):
    assert get(Answer([b"x"], [("Content-Type", given)])).headers["content-type"] == used


def test_what_follows_a_compressed_answer_is_not_read():
    async def endless():
        yield gzip.compress(PAGE) + b"more"
        while True:
            await asyncio.sleep(0)
            yield bytes(1000)
    response = types.SimpleNamespace(headers={"content-encoding": "gzip"}, stream=endless())
    assert asyncio.run(asyncio.wait_for(fl._read(response, MB), 5)) == PAGE


def test_headers_may_have_other_characters_than_ascii():
    name = 'inline; filename="caf\u00e9.html"'
    for coding in ("utf-8", "latin-1"):
        answer = get(Answer([PAGE], [(b"Content-Disposition", name.encode(coding)), (b"Content-Type", b"text/html; x=\xc3\xa9")]))
        assert (b"Content-Disposition", name.encode(coding)) in answer.headers.raw and answer.content == PAGE
        assert (b"content-type", b"text/html; x=\xc3\xa9") in answer.headers.raw


@pytest.mark.parametrize("status, headers", [(404, []), (500, []), (302, [("Location", "/x")])])
def test_the_body_of_an_error_or_a_redirect_is_not_read(status, headers):
    inner = Answer([bytes(6 * MB)], headers, status=status)

    async def run():
        async with httpx.AsyncClient(transport=fl.limited_transport(httpx, inner)) as client:
            return await client.get("http://site.test/")
    response = asyncio.run(run())
    assert (response.status_code, response.content, inner.closed) == (status, b"", True)


def test_no_answer_in_time_and_a_dead_proxy_are_told_apart():
    with pytest.raises(fl.Refused, match="did not answer in time"):
        get(Answer(error=httpx.ReadTimeout("")))
    with pytest.raises(fl.Refused, match="proxy for all outgoing requests cannot be reached.*not the site's fault"):
        get(Answer(error=httpx.ConnectError("refused")), proxy_url="http://proxy.test:3128")
    with pytest.raises(fl.Refused, match="no connection in time"):
        get(Answer(error=httpx.ConnectTimeout("")), proxy_url="http://proxy.test:3128")
    certificate = httpx.ConnectError("certificate verify failed")
    certificate.__context__ = OSError()
    certificate.__context__.__cause__ = ssl.SSLError()
    with pytest.raises(httpx.ConnectError, match="certificate"):         # the site's, seen through the proxy
        get(Answer(error=certificate), proxy_url="http://proxy.test:3128")
    with pytest.raises(httpx.ConnectError):        # without a proxy it is the site: the package's own message
        get(Answer(error=httpx.ConnectError("refused")))


OWN_502 = b"mcp-egress egress proxy: upstream unreachable or invalid response\n"
OWN_403 = b"Blocked by the mcp-egress egress policy (#272): site.test does not resolve. Only public internet addresses can be reached.\n"


@pytest.mark.parametrize("status, body, said", [(502, OWN_502, fl.UNREACHABLE), (403, OWN_403, fl.NOT_PUBLIC)])
def test_an_answer_of_the_egress_proxy_is_not_passed_off_as_the_site(status, body, said):
    inner = Answer([body[:20], body[20:]], status=status)
    with pytest.raises(fl.Refused) as refused:
        get(inner, proxy_url="http://proxy.test:3128")
    assert str(refused.value) == said.format(host="site.test") and inner.closed
    assert get(Answer([body], status=status)).status_code == status                  # without a proxy it is the site
    for own in (b"", b"Forbidden", bytes(MB)):
        assert get(Answer([own], status=status), proxy_url="http://proxy.test:3128").status_code == status
    with pytest.raises(fl.Refused) as refused:                                      # an https site
        get(Answer(error=httpx.ProxyError(f"{status} Something")), proxy_url="http://proxy.test:3128")
    assert str(refused.value) == said.format(host="site.test")
    other = {502: 403, 403: 502}[status]                                            # the text belongs to the status
    assert get(Answer([body], status=other), proxy_url="http://proxy.test:3128").status_code == other


@pytest.mark.parametrize("status", [403, 502])
@pytest.mark.parametrize("kind", ["endless", "slow", "cut off"])
def test_an_odd_error_page_of_the_site_stays_an_error_of_the_site(monkeypatch, status, kind):
    taken = []

    async def body():
        yield b"no"
        while kind == "endless":
            await asyncio.sleep(0)
            taken.append(1)
            yield bytes(1000)
        if kind == "slow":
            await asyncio.sleep(60)
        raise httpx.RemoteProtocolError("peer closed connection")

    monkeypatch.setattr(fl, "EGRESS_TEXT_SECONDS", 0.5)
    assert get(Answer(body, status=status), proxy_url="http://proxy.test:3128").status_code == status
    assert len(taken) <= 1                                                          # no more than it takes to tell


def test_an_https_site_cannot_pass_for_the_egress_proxy():
    """Its answer comes through a tunnel, so the proxy has no part in it."""
    async def run():
        transport = fl.limited_transport(httpx, Answer([OWN_403], status=403), "http://proxy.test:3128")
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.get("https://site.test/")
    assert asyncio.run(run()).status_code == 403


OWN_504 = b"mcp-egress egress proxy: site.test did not accept a connection within 10 s\n"
UPSTREAM_504 = (b"mcp-browser egress proxy: the upstream proxy (on the way to site.test) did not accept "
                b"a connection within 10 s\n")


@pytest.mark.parametrize("body, said", [(OWN_504, fl.NO_CONNECTION), (UPSTREAM_504, fl.PROXY_NO_CONNECTION)],
                         ids=["site", "upstream-proxy"])
def test_a_site_that_did_not_accept_the_connection_is_named_as_such(body, said):
    inner = Answer([body[:30], body[30:]], status=504)
    with pytest.raises(fl.Refused) as refused:
        get(inner, proxy_url="http://proxy.test:3128")
    assert str(refused.value) == said.format(host="site.test") and inner.closed
    assert get(Answer([body], status=504)).status_code == 504                       # without a proxy it is the site
    for own in (b"", b"Gateway Timeout", b"x egress proxy: did not accept a connection"[2:]):
        assert get(Answer([own], status=504), proxy_url="http://proxy.test:3128").status_code == 504
    assert get(Answer([body], status=502), proxy_url="http://proxy.test:3128").status_code == 502


def test_the_upstream_proxy_is_not_blamed_on_the_site():
    assert "site" not in fl.PROXY_NO_CONNECTION.split(";")[0] and "{host}" not in fl.PROXY_NO_CONNECTION


@pytest.mark.parametrize("line, said", [("504 Gateway Timeout", fl.NO_CONNECTION),
                                        ("504 Upstream Proxy Timeout", fl.PROXY_NO_CONNECTION)])
def test_a_tunnel_that_did_not_open_in_time_is_named_as_such(line, said):
    with pytest.raises(fl.Refused) as refused:                                      # an https site
        get(Answer(error=httpx.ProxyError(line)), proxy_url="http://proxy.test:3128")
    assert str(refused.value) == said.format(host="site.test")


def test_another_answer_to_a_tunnel_is_named():
    with pytest.raises(fl.Refused, match="the egress proxy answered 400 Bad Request"):
        get(Answer(error=httpx.ProxyError("400 Bad Request")), proxy_url="http://proxy.test:3128")


def test_a_refused_private_address_comes_without_the_advice_to_allow_it():
    async def refuse(request):
        if request:
            raise ToolError("Refused to fetch x: it is not a public address. Start the server with --allow-private-ips to allow it.")
    server = fake_server(_refuse_private_destination=refuse)
    fl.install(server)
    with pytest.raises(ToolError) as refused:
        asyncio.run(server._refuse_private_destination("request"))
    assert str(refused.value) == "Refused to fetch x: it is not a public address. This server only fetches public ones."
    asyncio.run(server._refuse_private_destination(None))


def test_only_a_few_large_answers_are_held_at_a_time():
    async def run():
        places = asyncio.Semaphore(1)
        first, second = fl._Call(places, 5 * MB), fl._Call(places, 5 * MB)
        response = types.SimpleNamespace(headers={}, stream=None)

        async def read(call, size):
            async def stream():
                for _ in range(size):
                    yield bytes(MB // 2)
            fl._call.set(call)
            response.stream = stream()
            return len(await fl._read(response, call.max_body))

        assert await asyncio.create_task(read(first, 6)) == 3 * MB and first.holding
        assert await asyncio.create_task(read(second, 2)) == MB and not second.holding     # small: no place needed
        waiting = asyncio.create_task(read(second, 6))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        first.release()
        first.release()                                                                    # once is enough
        assert await waiting == 3 * MB
    asyncio.run(run())


# ── the parts of install() ─────────────────────────────────────────────────────

class ToolError(Exception):
    pass


class Rules:
    """A stand-in for Protego: a robots.txt that says "no" forbids everything."""
    parsed = []

    @classmethod
    def parse(cls, text):
        cls.parsed.append(text)
        rules = cls()
        rules.text = text
        return rules

    def can_fetch(self, url, user_agent):
        return "no" not in self.text


def fake_server(**changes):
    async def nothing(*args, **kwargs):
        return "text", ""
    server = types.SimpleNamespace(
        httpx=httpx, ToolError=ToolError, make_client=lambda proxy_url: httpx.AsyncClient(proxy=proxy_url),
        check_may_autonomously_fetch_url=nothing, fetch_url=nothing, extract_content_from_html=lambda *a: "never",
        get_robots_txt_url=lambda url: url + "robots.txt", Protego=Rules, _refuse_private_destination=nothing)
    vars(server).update(changes)
    return server


def test_a_changed_package_stops_the_start():
    with pytest.raises(RuntimeError, match="does not fit"):
        fl.install(fake_server(fetch_url=None))
    with pytest.raises(RuntimeError, match="does not fit"):
        fl.install(fake_server(_refuse_private_destination=None))
    server = fake_server()
    del server.make_client
    with pytest.raises(AttributeError):
        fl.install(server)


def test_every_client_gets_the_limits_with_and_without_a_proxy():
    server = fake_server()
    fl.install(server)
    assert type(server.make_client(None)._transport).__name__ == "LimitedTransport"
    mounts = server.make_client("http://proxy.test:3128")._mounts
    assert mounts and all(type(t).__name__ == "LimitedTransport" for t in mounts.values())


def test_the_whole_request_has_a_time_limit(monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.sleep(30)
    monkeypatch.setattr(fl, "ROBOTS_SECONDS", 0.05)
    monkeypatch.setattr(fl, "PAGE_SECONDS", 0.05)
    server = fake_server(check_may_autonomously_fetch_url=slow, fetch_url=slow)
    fl.install(server)
    with pytest.raises(ToolError, match=r"http://a/robots.txt: no complete answer within 0.05 seconds"):
        asyncio.run(server.check_may_autonomously_fetch_url("http://a/", "bot"))
    with pytest.raises(ToolError, match=r"http://a/: no complete answer"):
        asyncio.run(server.fetch_url("http://a/"))
    assert fl._call.get() is None


def test_waiting_for_our_own_places_is_not_blamed_on_the_site(monkeypatch):
    async def large(*args, **kwargs):
        await fl._call.get().hold()
        return "text", ""
    monkeypatch.setattr(fl, "PAGE_SECONDS", 0.05)
    monkeypatch.setattr(fl, "LARGE_BODIES", 0)
    server = fake_server(fetch_url=large)
    fl.install(server)
    with pytest.raises(ToolError, match="http://a/: other large pages are still being worked on"):
        asyncio.run(server.fetch_url("http://a/"))


def test_robots_txt_is_judged_before_the_package_asks():
    server = fake_server()
    answers = iter([Answer([b"# no\nyes"]), Answer([b"no"]), Answer([b"no"], status=404)])

    async def package(url, user_agent):
        async with server.make_client(None) as client:
            client._transport = fl.limited_transport(httpx, next(answers))
            text = (await client.get("http://a/robots.txt")).text
        return outcome.append(server.Protego.parse(text).can_fetch(url, user_agent))
    outcome = []
    server.check_may_autonomously_fetch_url = package
    fl.install(server)
    for _ in range(3):
        asyncio.run(server.check_may_autonomously_fetch_url("http://a/", "bot"))
    assert outcome == [True, False, False] and "yes" in Rules.parsed          # the comment is left out


@pytest.mark.parametrize("code, outcome", [
    ("print('allowed', end='')", True), ("print('refused', end='')", False), (f"sys.exit({fl.TOO_BIG})", None), ("time.sleep(60)", None)])
def test_a_long_robots_txt_is_judged_by_a_process(monkeypatch, tmp_path, code, outcome):
    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text(f"import json, sys, time\nassert json.load(sys.stdin)[1:] == ['http://a/', 'bot']\n{code}", encoding="utf-8")
    monkeypatch.setattr(fl, "__file__", str(stand_in))
    monkeypatch.setattr(fl, "JUDGE_SECONDS", 1 if "sleep" in code else 20)

    async def run():
        return await fl.robots_allow(None, asyncio.Semaphore(1), "Disallow: /x\n" * (fl.ROBOTS_LINES + 1), "http://a/", "bot")
    if outcome is None:
        with pytest.raises(fl.Refused, match="too many rules"):
            asyncio.run(run())
    else:
        assert asyncio.run(run()) is outcome


def test_judging_a_robots_txt_does_not_use_up_the_time_of_the_site(monkeypatch):
    async def slow(*args):
        await asyncio.sleep(1)
        return True

    async def package(url, user_agent):
        async with server.make_client(None) as client:
            client._transport = fl.limited_transport(httpx, Answer([b"yes"]))
            await client.get("http://a/robots.txt")
        assert server.Protego.parse("").can_fetch(url, user_agent)
    monkeypatch.setattr(fl, "ROBOTS_SECONDS", 0.5)
    monkeypatch.setattr(fl, "robots_allow", slow)
    server = fake_server(check_may_autonomously_fetch_url=package)
    fl.install(server)
    asyncio.run(server.check_may_autonomously_fetch_url("http://a/", "bot"))


def simplify_with(monkeypatch, tmp_path, code, **limits):
    """simplify() with a stand-in for the process it starts."""
    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text("import os, sys, time\n" + code, encoding="utf-8")
    monkeypatch.setattr(fl, "__file__", str(stand_in))

    async def run():
        places = asyncio.Semaphore(1)
        try:
            return await fl.simplify("<p>\u00e9</p>", places, **limits)
        finally:
            assert not places.locked()       # given back whatever happened
    return asyncio.run(run())


def test_simplify_returns_what_its_process_writes(monkeypatch, tmp_path):
    assert simplify_with(monkeypatch, tmp_path, "sys.stdout.buffer.write(sys.stdin.buffer.read().upper())") == "<P>\u00e9</P>"


@pytest.mark.parametrize("code, said", [
    ("time.sleep(60)", "within 1 seconds. Fetch it with raw=true"),
    (f"sys.exit({fl.TOO_DEEP})", "nested too deeply"), (f"sys.exit({fl.TOO_BIG})", "too large"),
    (f"sys.exit({fl.TOO_LONG_TEXT})", "too large"), ("sys.exit(77)", "exit code 77"),
    pytest.param("os.kill(os.getpid(), 9)", "too large", marks=pytest.mark.skipif(sys.platform == "win32", reason="signals"))])
def test_a_page_that_cannot_be_simplified_says_why(monkeypatch, tmp_path, code, said):
    with pytest.raises(fl.Refused, match=said):
        simplify_with(monkeypatch, tmp_path, code, seconds=1 if "sleep" in code else 20)


async def gone(pid_file):
    """Waits until the stand-in that wrote its process id has been killed, which is long before it would end."""
    if sys.platform == "win32":
        return
    with pytest.raises(ProcessLookupError):
        for _ in range(100):
            os.kill(int(pid_file.read_text()), 0)
            await asyncio.sleep(0.05)


def test_a_process_that_takes_too_long_is_killed(monkeypatch, tmp_path):
    started = tmp_path / "pid"
    with pytest.raises(fl.Refused, match="within 2 seconds"):
        simplify_with(monkeypatch, tmp_path, f"open({str(started)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)", seconds=2)
    asyncio.run(gone(started))


def test_a_full_house_says_so_and_a_caller_that_leaves_stops_the_work(monkeypatch, tmp_path):
    stand_in, started = tmp_path / "stand_in.py", tmp_path / "pid"
    stand_in.write_text(f"import os, time\nopen({str(started)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)", encoding="utf-8")
    monkeypatch.setattr(fl, "__file__", str(stand_in))

    async def run():
        places = asyncio.Semaphore(1)
        first = asyncio.create_task(fl.simplify("x", places))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if started.exists() and started.read_text():
                break
        with pytest.raises(fl.Refused, match="other pages are still"):
            await fl.simplify("x", places, wait_seconds=0.05)
        while not first.done():          # as the SDK does it: again and again
            first.cancel()
            await asyncio.sleep(0)
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not places.locked()
        await gone(started)
    asyncio.run(run())


@pytest.fixture
def stand_ins(tmp_path):
    """fetch_limits.py as a program, with stand-ins for the packages it imports."""
    (tmp_path / "readabilipy").mkdir()
    (tmp_path / "readabilipy" / "__init__.py").write_text("")
    (tmp_path / "readabilipy" / "simple_json.py").write_text(
        "def simple_json_from_html_string(html, use_readability):\n"
        "    assert use_readability is False\n"
        "    if html in ('MemoryError', 'RecursionError', 'IndexError'):\n"
        "        raise getattr(__import__('builtins'), html)()\n"
        "    if html == 'hog':\n"
        "        html = str(len(bytes(400 << 20)))\n"
        "    if html == 'limits':\n"
        "        import resource\n"
        "        assert resource.getrlimit(resource.RLIMIT_DATA)[0] == 160 << 20\n"
        "        html = f'{resource.getrlimit(resource.RLIMIT_CPU)[0]} ' + open('/proc/self/oom_score_adj').read().strip()\n"
        "    return {'content': None if html == 'none' else html}\n")
    (tmp_path / "protego.py").write_text(
        "class Protego:\n"
        "    @classmethod\n"
        "    def parse(cls, text):\n"
        "        if text == 'MemoryError':\n"
        "            raise MemoryError\n"
        "        rules = cls()\n"
        "        rules.can_fetch = lambda url, user_agent: text == 'yes'\n"
        "        return rules\n")
    (tmp_path / "markdownify.py").write_text(
        "ATX = 'atx'\n"
        "def markdownify(html, heading_style):\n"
        f"    return 'x' * {fl.MAX_TEXT + 1} if html == 'long' else ' ' if html == 'blank' else heading_style + html\n")
    (tmp_path / "mcp_server_fetch").mkdir()
    (tmp_path / "mcp_server_fetch" / "__init__.py").write_text(
        "import asyncio, sys\n"
        "def main():\n"
        "    from . import server\n"
        "    print(sys.argv[1:], asyncio.run(server.fetch_url('http://a/')))\n")
    (tmp_path / "mcp_server_fetch" / "server.py").write_text(
        "import httpx\n"
        "from protego import Protego\n"
        "class ToolError(Exception): pass\n"
        "def make_client(proxy_url): pass\n"
        "def get_robots_txt_url(url): return url\n"
        "async def check_may_autonomously_fetch_url(url, user_agent): pass\n"
        "async def _refuse_private_destination(request): pass\n"
        "def extract_content_from_html(html, use_readability_js=True): raise AssertionError('in the event loop')\n"
        "async def fetch_url(url):\n"
        "    await check_may_autonomously_fetch_url(url, 'bot')\n"
        "    return extract_content_from_html('<p>'), 'prefix'\n")

    def run(*args, stdin=b""):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])}
        return subprocess.run([sys.executable, str(ENTRY), *args], input=stdin, capture_output=True, env=env, timeout=60)
    return run


@pytest.mark.skipif(sys.platform == "win32", reason="the resource module")
@pytest.mark.parametrize("html, code, text", [
    ("<p>\u00e9", 0, "atx<p>\u00e9"), ("none", 0, fl.SIMPLIFIED_TO_NOTHING), ("blank", 0, fl.SIMPLIFIED_TO_NOTHING),
    ("IndexError", 0, fl.SIMPLIFIED_TO_NOTHING), ("MemoryError", fl.TOO_BIG, ""), ("hog", fl.TOO_BIG, ""),
    ("limits", 0, f"atx{fl.SIMPLIFY_SECONDS + 5} 1000"), ("RecursionError", fl.TOO_DEEP, ""), ("long", fl.TOO_LONG_TEXT, "")])
def test_the_process_that_simplifies(stand_ins, html, code, text):
    done = stand_ins("--simplify", stdin=html.encode())
    assert (done.returncode, done.stdout.decode()) == (code, text), done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="the resource module")
@pytest.mark.parametrize("text, code, out", [("yes", 0, "allowed"), ("no", 0, "refused"), ("MemoryError", fl.TOO_BIG, "")])
def test_the_process_that_judges_robots_txt(stand_ins, text, code, out):
    done = stand_ins("--robots", stdin=json.dumps([text, "http://a/", "bot"]).encode())
    assert (done.returncode, done.stdout.decode()) == (code, out), done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="the resource module")
def test_the_program_runs_the_package_with_the_limits_in_place(stand_ins):
    done = stand_ins("--proxy-url=x")
    assert done.stdout.decode().strip() == "['--proxy-url=x'] ('atx<p>', 'prefix')", done.stderr


def test_a_page_that_is_too_much_for_the_process_is_a_tool_error(monkeypatch):
    async def refuse(html, places):
        assert html == "<p>"
        raise fl.Refused("it is too large")
    monkeypatch.setattr(fl, "simplify", refuse)
    server = fake_server()

    async def page(url):
        return server.extract_content_from_html("<p>", False), ""
    server.fetch_url = page
    fl.install(server)
    with pytest.raises(ToolError, match="Fetched http://a/, but it is too large"):
        asyncio.run(server.fetch_url("http://a/"))


def test_an_answer_above_the_limit_is_a_tool_error():
    async def page(url):
        raise fl.Refused("its answer is larger than 5 MB")
    server = fake_server(fetch_url=page)
    fl.install(server)
    with pytest.raises(ToolError, match="Failed to fetch http://a/: its answer is larger"):
        asyncio.run(server.fetch_url("http://a/"))


# ── the real package ───────────────────────────────────────────────────────────

DEEP = b"<html><body>" + b"<div>" * 60000 + b"x" + b"</div>" * 60000 + b"</body></html>"
DENSE = b"<html><body>" + b"<div><p>Some <b>made up</b> text <a href='/x'>here</a></p><i>a</i></div>\n" * 60000 + b"</body></html>"


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, body, kind="text/html", **headers):
        self.send_response(200)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        with contextlib.suppress(OSError):
            if self.path == "/robots.txt":
                self.answer(self.server.robots, "text/plain", X_Title="caf\u00c3\u00a9")
            elif self.path == "/huge":
                self.answer(PAGE * 20000)
            elif self.path == "/bomb":
                self.answer(gzip.compress(bytes(300 * MB)), Content_Encoding="gzip")
            elif self.path == "/deep":
                self.answer(DEEP)
            elif self.path == "/dense":
                self.answer(DENSE)
            elif self.path == "/punycode":
                self.answer(b"abc-" + b"a9" * 2 * MB, "text/plain; charset=punycode")
            elif self.path == "/punycode-2231":
                self.answer(b"abc-" + b"a9" * 2 * MB, "text/plain; charset*=us-ascii'en'punycode")
            elif self.path == "/big-text":
                self.answer(b"made up words\n" * 300000, "text/plain")
            elif self.path == "/nothing":
                self.answer(b"<html><body></body></html>")
            elif self.path == "/hidden":
                self.answer(b"<html><body><p>Loading</p><div style='display:none'><p>" + b"The real text. " * 50 + b"</p></div></body></html>")
            elif self.path == "/named":
                self.answer(PAGE, Content_Disposition="inline; filename=caf\u00c3\u00a9.html")        # UTF-8 on the wire
            elif self.path == "/moved":
                self.send_response(302)
                self.send_header("Location", "/caf\u00c3\u00a9")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/drip":
                self.send_response(200)
                self.end_headers()
                while True:
                    self.wfile.write(b"x")
                    time.sleep(0.5)
            else:
                self.answer(PAGE)


@pytest.fixture
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    server.daemon_threads, server.robots = True, b"User-agent: *\nDisallow: /private\n"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@contextlib.asynccontextmanager
async def client(site, entry=None, private=True):
    """Calls the real fetch tool: `await fetch(path)` is (is it an error, its text)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    command = [*(entry or [str(ENTRY)]), *["--allow-private-ips"] * private]
    async with stdio_client(StdioServerParameters(command=FETCH_PYTHON, args=command)) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def fetch(path, **arguments):
            url = path if "://" in path else f"http://127.0.0.1:{site.server_address[1]}{path}"
            result = await session.call_tool("fetch", {"url": url, "max_length": 100000, **arguments})
            return result.isError, "\n".join(c.text for c in result.content)
        fetch.session = session
        yield fetch


@real
def test_pages_come_out_as_the_package_makes_them(site):
    async def pages(entry=None):
        async with client(site, entry) as fetch:
            return [await fetch(path, **a) for path, a in (
                ("/", {}), ("/", {"raw": True}), ("/nothing", {}), ("/hidden", {}), ("/private", {}), ("/named", {}), ("/moved", {}), ("/", {"start_index": 100, "max_length": 50}))]
    # The image has no Node.js, which the package would use for this if it were there.
    limited, plain = asyncio.run(pages()), asyncio.run(pages(["-m", "mcp_server_fetch", "--no-readability-js"]))
    assert limited == plain
    assert "# Hello" in limited[0][1] and "The real text" in limited[3][1]
    assert "# Hello" in limited[5][1] and "# Hello" in limited[6][1]
    assert limited[4][0] and "autonomous fetching of this page is not allowed" in limited[4][1]


@real
def test_no_page_stops_the_server_or_the_other_calls(site):
    async def run():
        async with client(site) as fetch:
            for path, said in (("/huge", "larger than 5 MB"), ("/bomb", "larger than 5 MB")):
                failed, text = await fetch(path)
                assert failed and said in text, text[:300]
            failed, text = await fetch("/punycode", max_length=20)
            assert not failed and "abc-a9a9" in text
            failed, text = await asyncio.wait_for(fetch("/punycode-2231", max_length=20), 10)
            assert not failed and "abc-a9a9" in text
            failed, text = await fetch("/big-text", start_index=4_100_000)
            assert not failed and "made up words" in text
            slow = [asyncio.create_task(fetch(path)) for path in ("/deep", "/drip")]
            await asyncio.sleep(1)
            for _ in range(5):
                assert not (await asyncio.wait_for(fetch("/"), 10))[0]
            assert not any(task.done() for task in slow)
            (deep_failed, deep), (drip_failed, drip) = await asyncio.gather(*slow)
            assert deep_failed and "Fetch it with raw=true" in deep
            assert drip_failed and "no complete answer within 30 seconds" in drip
            failed, text = await fetch("/dense")             # more than its time or its memory
            assert failed and "Fetch it with raw=true" in text
            failed, text = await fetch("/deep", raw=True, max_length=100)
            assert not failed and "<div><div>" in text
            site.robots = b"Disallow: /private\n" * 100000
            failed, text = await fetch("/")
            assert failed and "/robots.txt: its answer is larger than 512 KB" in text
            site.robots = b"".join(b"User-agent: a%d\n" % i for i in range(3000)) + b"Allow: /a\n" * 3000
            many = asyncio.create_task(fetch("/"))
            await asyncio.sleep(0.5)
            await asyncio.wait_for(fetch.session.list_tools(), 3)
            failed, text = await many
            assert failed and "/robots.txt: it has too many rules" in text
            site.robots = b"User-agent: *\n" + b"Disallow: /no\n" * 1000 + b"Disallow: /private\n"
            assert not (await fetch("/"))[0]
            failed, text = await fetch("/private")
            assert failed and "autonomous fetching of this page is not allowed" in text
    asyncio.run(run())


@real
def test_a_private_address_is_refused_without_a_way_around_it(site):
    async def run():
        async with client(site, private=False) as fetch:
            return await fetch("/")
    failed, text = asyncio.run(run())
    assert failed and "resolves to 127.0.0.1, which is not a public address. This server only fetches public ones." in text
    assert "allow-private" not in text


EGRESS = """
import net from 'node:net';
import { createEgressProxy } from %s;
const policy = process.argv.at(-1);
const open = policy !== 'strict';
// `silent`: a connection to port 9 never opens (a site that does not react); `silent-upstream`:
// the same for the proxy after this one. Both with a limit of 1 s.
const silent = policy.startsWith('silent') ? {
  connectTimeoutMs: 1000,
  connect: (port, host) => (port === 9 ? Object.assign(new net.Socket(), { connecting: true }) : net.connect(port, host)),
  ...(policy === 'silent-upstream' ? { upstream: { host: '127.0.0.1', port: 9 } } : {}),
} : {};
const server = createEgressProxy({ name: 'mcp-egress', log: () => {}, ...(open ? { isBlocked: () => false } : {}), ...silent });
server.listen(0, '127.0.0.1', () => console.log(server.address().port));
"""


@real
@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
@pytest.mark.parametrize("policy, said", [("open", fl.UNREACHABLE), ("strict", fl.NOT_PUBLIC)])
def test_the_real_egress_proxy_is_understood(site, tmp_path, policy, said):
    """`open`: it may connect to this machine, where nothing listens. `strict`: its own rules, which refuse that."""
    script = tmp_path / "egress.mjs"
    script.write_text(EGRESS % json.dumps((HERE.parents[1] / "browser" / "egress-proxy.mjs").as_uri()), encoding="utf-8")
    proxy = subprocess.Popen(["node", str(script), policy], stdout=subprocess.PIPE, text=True)
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))           # bound, but it does not listen
        try:
            address = f"http://127.0.0.1:{int(proxy.stdout.readline())}"

            async def run():
                async with client(site, [str(ENTRY), f"--proxy-url={address}"]) as fetch:
                    for scheme in ("http", "https"):
                        failed, text = await fetch(f"{scheme}://127.0.0.1:{unused.getsockname()[1]}/")
                        assert failed and said.format(host="127.0.0.1") in text, text
                    if policy == "open":
                        assert not (await fetch("/"))[0]
            asyncio.run(run())
        finally:
            proxy.kill()
            proxy.communicate()


@real
@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
@pytest.mark.parametrize("policy, said", [("silent", fl.NO_CONNECTION), ("silent-upstream", fl.PROXY_NO_CONNECTION)])
def test_the_real_egress_proxy_connect_limit_is_understood(site, tmp_path, policy, said):
    """A site (or the proxy after the egress proxy) that never accepts the connection."""
    script = tmp_path / "egress.mjs"
    script.write_text(EGRESS % json.dumps((HERE.parents[1] / "browser" / "egress-proxy.mjs").as_uri()), encoding="utf-8")
    proxy = subprocess.Popen(["node", str(script), policy], stdout=subprocess.PIPE, text=True)
    try:
        address = f"http://127.0.0.1:{int(proxy.stdout.readline())}"

        async def run():
            async with client(site, [str(ENTRY), f"--proxy-url={address}"]) as fetch:
                for scheme in ("http", "https"):
                    started = time.monotonic()
                    failed, text = await fetch(f"{scheme}://127.0.0.1:9/")
                    assert failed and said.format(host="127.0.0.1") in text, text
                    assert "status code 504" not in text and "answered 504" not in text, text
                    assert time.monotonic() - started < 10
                    if policy == "silent-upstream":
                        assert "127.0.0.1 did not accept" not in text, text
        asyncio.run(run())
    finally:
        proxy.kill()
        proxy.communicate()


@real
def test_a_dead_proxy_is_not_blamed_on_the_site(site):
    async def run():
        async with client(site, [str(ENTRY), "--proxy-url=http://127.0.0.1:1"]) as fetch:
            return await fetch("/")
    failed, text = asyncio.run(run())
    assert failed and "proxy for all outgoing requests cannot be reached" in text
