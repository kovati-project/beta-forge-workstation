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
import os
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
    """An inner transport that answers with these headers and chunks, or raises."""

    def __init__(self, chunks=(), headers=(), error=None):
        self.chunks, self.headers, self.error, self.closed = chunks, headers, error, False

    async def handle_async_request(self, request):
        if self.error:
            raise self.error
        answer = self

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for chunk in answer.chunks:
                    yield chunk

            async def aclose(self):
                answer.closed = True

        return httpx.Response(200, headers=list(self.headers), stream=Stream())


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
    ("deflate", zlib.compress(PAGE)[2:-4]), ("identity", PAGE), ("", PAGE)])
def test_compressed_answers_are_unpacked(encoding, packed):
    response = get(Answer([packed[:50], packed[50:]], [("Content-Encoding", encoding), ("Content-Length", str(len(packed)))]))
    assert response.content == PAGE and "content-encoding" not in response.headers


def test_the_limit_counts_what_an_answer_unpacks_to():
    inner = Answer([gzip.compress(bytes(200 * MB))], [("Content-Encoding", "gzip")])
    with pytest.raises(fl.Refused, match="larger than 5 MB"):
        get(inner)
    assert inner.closed


def test_exactly_the_limit_is_allowed_and_one_byte_more_is_not():
    call = types.SimpleNamespace(max_body=1000)
    for wrap, headers in ((bytes, []), (gzip.compress, [("Content-Encoding", "gzip")])):
        assert len(get(Answer([wrap(bytes(1000))], headers), call).content) == 1000
        with pytest.raises(fl.Refused, match="larger than 0 KB"):
            get(Answer([wrap(bytes(1001))], headers), call)


@pytest.mark.parametrize("encoding, body, said", [
    ("br", b"x", r"not supported \(br\)"), ("gzip, gzip", b"x", r"not supported \(gzip, gzip\)"),
    ("gzip", b"no gzip at all", "could not be decompressed"), ("deflate", b"\xff\xff\xff", "could not be decompressed")])
def test_an_answer_that_cannot_be_unpacked_says_so(encoding, body, said):
    with pytest.raises(fl.Refused, match=said):
        get(Answer([body], [("Content-Encoding", encoding)]))


@pytest.mark.parametrize("given, used", [
    ("text/html; charset=utf-8", "text/html; charset=utf-8"),
    ("text/html; charset=made-up", "text/html; charset=made-up"),        # the package copes with an unknown one
    ('text/html; charset="Punycode"; a=b', "text/html; a=b"),
    ("text/plain;charset=raw_unicode_escape", "text/plain"),
    ("text/plain; charset=zlib_codec", "text/plain"), ("text/plain", "text/plain")])
def test_a_charset_that_is_no_page_encoding_is_dropped(given, used):
    assert get(Answer([b"x"], [("Content-Type", given)])).headers["content-type"] == used


def test_no_answer_in_time_and_a_dead_proxy_are_told_apart():
    with pytest.raises(fl.Refused, match="did not answer in time"):
        get(Answer(error=httpx.ReadTimeout("")))
    with pytest.raises(fl.Refused, match="proxy for all outgoing requests cannot be reached.*not the site's fault"):
        get(Answer(error=httpx.ConnectError("refused")), proxy_url="http://proxy.test:3128")
    with pytest.raises(httpx.ConnectError):        # without a proxy it is the site: the package's own message
        get(Answer(error=httpx.ConnectError("refused")))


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


def fake_server(**changes):
    async def nothing(*args, **kwargs):
        return "text", ""
    server = types.SimpleNamespace(
        httpx=httpx, ToolError=ToolError, make_client=lambda proxy_url: httpx.AsyncClient(proxy=proxy_url),
        check_may_autonomously_fetch_url=nothing, fetch_url=nothing, extract_content_from_html=lambda *a: "never",
        get_robots_txt_url=lambda url: url + "robots.txt")
    vars(server).update(changes)
    return server


def test_a_changed_package_stops_the_start():
    with pytest.raises(RuntimeError, match="does not fit"):
        fl.install(fake_server(fetch_url=None))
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
        asyncio.run(server.check_may_autonomously_fetch_url("http://a/"))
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
    (f"sys.exit({fl.TOO_DEEP})", "nested too deeply"), (f"sys.exit({fl.TOO_BIG_TO_SIMPLIFY})", "too large"),
    (f"sys.exit({fl.TOO_LONG_TEXT})", "too large"), ("sys.exit(77)", "exit code 77"),
    pytest.param("os.kill(os.getpid(), 9)", "too large", marks=pytest.mark.skipif(sys.platform == "win32", reason="signals"))])
def test_a_page_that_cannot_be_simplified_says_why(monkeypatch, tmp_path, code, said):
    with pytest.raises(fl.Refused, match=said):
        simplify_with(monkeypatch, tmp_path, code, seconds=1 if "sleep" in code else 20)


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
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not places.locked()
        if sys.platform != "win32":
            with pytest.raises(ProcessLookupError):
                os.kill(int(started.read_text()), 0)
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
        "    return {'content': None if html == 'none' else html}\n")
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
        "class ToolError(Exception): pass\n"
        "def make_client(proxy_url): pass\n"
        "def get_robots_txt_url(url): return url\n"
        "async def check_may_autonomously_fetch_url(url): pass\n"
        "def extract_content_from_html(html, use_readability_js=True): raise AssertionError('in the event loop')\n"
        "async def fetch_url(url):\n"
        "    await check_may_autonomously_fetch_url(url)\n"
        "    return extract_content_from_html('<p>'), 'prefix'\n")

    def run(*args, stdin=b""):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])}
        return subprocess.run([sys.executable, str(ENTRY), *args], input=stdin, capture_output=True, env=env, timeout=60)
    return run


@pytest.mark.skipif(sys.platform == "win32", reason="the resource module")
@pytest.mark.parametrize("html, code, text", [
    ("<p>\u00e9", 0, "atx<p>\u00e9"), ("none", 0, fl.SIMPLIFIED_TO_NOTHING), ("blank", 0, fl.SIMPLIFIED_TO_NOTHING),
    ("IndexError", 0, fl.SIMPLIFIED_TO_NOTHING), ("MemoryError", fl.TOO_BIG_TO_SIMPLIFY, ""),
    ("RecursionError", fl.TOO_DEEP, ""), ("long", fl.TOO_LONG_TEXT, "")])
def test_the_process_that_simplifies(stand_ins, html, code, text):
    done = stand_ins("--simplify", stdin=html.encode())
    assert (done.returncode, done.stdout.decode()) == (code, text), done.stderr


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
                rules = b"User-agent: *\nDisallow: /private\n"
                self.answer(rules * (100000 if self.server.huge_robots else 1), "text/plain")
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
            elif self.path == "/big-text":
                self.answer(b"made up words\n" * 300000, "text/plain")
            elif self.path == "/nothing":
                self.answer(b"<html><body></body></html>")
            elif self.path == "/hidden":
                self.answer(b"<html><body><p>Loading</p><div style='display:none'><p>" + b"The real text. " * 50 + b"</p></div></body></html>")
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
    server.daemon_threads, server.huge_robots = True, False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@contextlib.asynccontextmanager
async def client(site, entry=None):
    """Calls the real fetch tool: `await fetch(path)` is (is it an error, its text)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    command = [*(entry or [str(ENTRY)]), "--allow-private-ips"]
    async with stdio_client(StdioServerParameters(command=FETCH_PYTHON, args=command)) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def fetch(path, **arguments):
            url = f"http://127.0.0.1:{site.server_address[1]}{path}"
            result = await session.call_tool("fetch", {"url": url, "max_length": 100000, **arguments})
            return result.isError, "\n".join(c.text for c in result.content)
        yield fetch


@real
def test_pages_come_out_as_the_package_makes_them(site):
    async def pages(entry=None):
        async with client(site, entry) as fetch:
            return [await fetch(path, **a) for path, a in (
                ("/", {}), ("/", {"raw": True}), ("/nothing", {}), ("/hidden", {}), ("/private", {}), ("/", {"start_index": 100, "max_length": 50}))]
    limited, plain = asyncio.run(pages()), asyncio.run(pages(["-m", "mcp_server_fetch"]))
    assert limited == plain
    assert "# Hello" in limited[0][1] and "The real text" in limited[3][1]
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
            site.huge_robots = True
            failed, text = await fetch("/")
            assert failed and "/robots.txt: its answer is larger than 512 KB" in text
    asyncio.run(run())


@real
def test_a_dead_proxy_is_not_blamed_on_the_site(site):
    async def run():
        async with client(site, [str(ENTRY), "--proxy-url=http://127.0.0.1:1"]) as fetch:
            return await fetch("/")
    failed, text = asyncio.run(run())
    assert failed and "proxy for all outgoing requests cannot be reached" in text
