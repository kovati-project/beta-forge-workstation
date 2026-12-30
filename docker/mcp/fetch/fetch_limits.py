"""
Entry point of the fetch server in mcp-fetch: ``mcp-server-fetch`` with limits.

    /opt/fetch/bin/python /opt/mcp-fetch/fetch_limits.py [mcp-server-fetch options]

The package reads a whole answer into memory, and turns HTML into text and applies
robots.txt in the event loop, so one large or odd page could use up the container's
memory or keep every other call waiting. This module replaces parts of
``mcp_server_fetch.server`` and then runs the package's own main():

* ``make_client``: the httpx client gets ``LimitedTransport``. It reads at most
  MAX_BODY bytes of an answer, counted after decompression (MAX_ROBOTS for a
  robots.txt), and only a few large answers at a time. The body of a redirect or
  of an error is not read: the package does not use it.
* ``check_may_autonomously_fetch_url`` and ``fetch_url`` (robots.txt, the page):
  a limit on the whole request. httpx only limits each silence.
* ``extract_content_from_html``: runs in a process of its own (``--simplify``)
  with a memory limit, that is killed when it takes too long. If the container
  runs out of memory all the same, the kernel ends that process first.
* ``Protego``, the robots.txt parser: a file of more than a few lines is judged in
  such a process too (``--robots``), because rules times user agents can be a lot.

Two messages of the package are corrected as well: an answer of the egress proxy
(mcp-egress: a refusal, an unreachable site, a site that does not accept a connection in
time) is not passed off as one of the site, and a refused private address no
longer comes with the advice to switch that rule off.

A page that goes over a limit is a tool error that says so. The server stays up.
Pinned to the package version in requirements.in: install() stops the start when
one of these functions is gone, tests/test_fetch_limits.py runs the real package.
"""

import asyncio
import codecs
import contextlib
import contextvars
import email.message
import json
import os
import ssl
import sys
import zlib

MAX_BODY = 5 * 1024 * 1024        # bytes of an answer, after decompression
MAX_ROBOTS = 512 * 1024           # RFC 9309 asks for at least 500 KiB
LARGE_BODY = 1024 * 1024          # an answer above this holds one of the LARGE_BODIES places
LARGE_BODIES = 3
ROBOTS_SECONDS = 10
JUDGE_SECONDS = 10                # to apply a long robots.txt, and as long to wait for a place
EGRESS_TEXT_SECONDS = 2           # to see whether a 403 or 502 is our own proxy speaking
PAGE_SECONDS = 30                 # redirects and their robots.txt included
SIMPLIFY_SECONDS = 25             # waiting for a place not included
SIMPLIFY_WAIT_SECONDS = 25
SIMPLIFY_PROCESSES = 2
ROBOTS_PROCESSES = 2              # places of their own: slow pages must not hold up every other site
ROBOTS_LINES = 300                # up to here robots.txt is judged on the spot, at worst in some 0.1 s
PROCESS_MEMORY = 160 * 1024 * 1024
MAX_TEXT = 2 * MAX_BODY           # Markdown can be longer than its HTML, but not without end

TOO_BIG, TOO_DEEP, TOO_LONG_TEXT = 3, 4, 5      # exit codes of the processes
SIMPLIFIED_TO_NOTHING = "<error>Page failed to be simplified from HTML</error>"      # the package's words
UNREACHABLE = "{host} cannot be reached, or its answer is not valid HTTP"
NOT_PUBLIC = "the name {host} cannot be looked up, or it is not a public internet address, and this server only fetches those"
NO_CONNECTION = "{host} did not accept a connection in time"
PROXY_NO_CONNECTION = ("the proxy for all outgoing requests could not reach the proxy after it in time; "
                       "this is not the site's fault")
RAW_HINT = "Fetch it with raw=true to get the HTML itself."

# Text codecs that Python knows but no page is written in. punycode takes minutes for
# a few MB, and decoding happens in the event loop.
_NOT_A_PAGE_ENCODING = {"punycode", "idna", "unicode-escape", "raw-unicode-escape", "undefined"}


class Refused(Exception):
    """A limit was reached. Not an httpx error, so the package does not reword it."""


class _Html(str):
    """HTML that still has to be simplified: what the replaced extract function returns."""


# The _Call of the request under way: its size limit, and its place among the LARGE_BODIES.
_call = contextvars.ContextVar("fetch_limits_call", default=None)


class _Call:
    def __init__(self, large_bodies, max_body, judge=None):
        self.large_bodies, self.max_body = large_bodies, max_body
        self.judge, self.allowed = judge, None       # for a robots.txt: how to judge it, and the outcome
        self.holding = self.waiting = False
        self.timeout = None                          # the asyncio.timeout() of this request

    async def hold(self):
        if not self.holding:
            self.waiting = True          # stays set when the time runs out here
            await self.large_bodies.acquire()
            self.waiting, self.holding = False, True

    def release(self):
        if self.holding:
            self.holding = False
            self.large_bodies.release()


def _size(count):
    return f"{count // (1024 * 1024)} MB" if count >= 1024 * 1024 else f"{count // 1024} KB"


_COMPRESSIONS = {"gzip", "x-gzip", "deflate", "br", "zstd", "compress", "x-compress"}


def _inflater(encodings):
    """A decompress(data, max_length) object for the Content-Encoding, or None for no encoding."""
    # Anything else ("utf-8", "none") is a mistake of the site: httpx ignores it too.
    encodings = [e for e in (part.strip().lower() for part in encodings.split(",")) if e in _COMPRESSIONS]
    if not encodings:
        return None
    if len(encodings) > 1 or encodings[0] not in ("gzip", "x-gzip", "deflate"):
        raise Refused(f"its answer is compressed in a way that is not supported ({', '.join(encodings)[:60]})")
    return _Inflater(raw_allowed=encodings[0] == "deflate")


class _Inflater:
    """gzip or zlib; for "deflate" also the raw form some servers send."""

    def __init__(self, raw_allowed):
        self._inflate = zlib.decompressobj(zlib.MAX_WBITS | 32)      # 32: gzip or zlib, by the header
        self._raw_allowed = raw_allowed

    @property
    def done(self):
        return self._inflate.eof

    def feed(self, data, room):
        """The bytes `data` unpacks to, at most `room` + 1 of them."""
        try:
            out = self._inflate.decompress(data, room + 1)
        except zlib.error as exc:
            if not self._raw_allowed:
                raise Refused(f"its answer could not be decompressed ({exc})") from exc
            self._inflate = zlib.decompressobj(-zlib.MAX_WBITS)
            self._raw_allowed = False
            return self.feed(data, room)
        self._raw_allowed = False
        return out


def _usable_content_type(value):
    """The Content-Type without a charset that is no page encoding: the slow ones, and
    codecs that are not for text at all (zlib_codec would unpack the answer once more).
    Read as httpx reads it, because the charset can be written in several ways."""
    message = email.message.Message()
    message["content-type"] = value
    with contextlib.suppress(LookupError, ValueError):
        codec = codecs.lookup(message.get_content_charset() or "utf-8")
        if not codec._is_text_encoding or codec.name.replace("_", "-") in _NOT_A_PAGE_ENCODING:
            return message.get_content_type()
    return value


async def _read(response, limit):
    """The unpacked body of `response`, at most `limit` bytes; Refused for more."""
    inflate = _inflater(response.headers.get("content-encoding", ""))
    call, body = _call.get(), bytearray()
    async for data in response.stream:
        body += inflate.feed(data, limit - len(body)) if inflate else data
        if len(body) > limit:
            raise Refused(f"its answer is larger than {_size(limit)}")
        if len(body) > LARGE_BODY and call is not None:
            await call.hold()
        if inflate and inflate.done:
            break                   # what follows a compressed answer is not part of it
    return bytes(body)


def _is_about_tls(exc):
    while exc is not None and not isinstance(exc, ssl.SSLError):
        exc = exc.__cause__ or exc.__context__
    return exc is not None


async def _egress_refusal(httpx, response):
    """What is wrong when a 403, 502 or 504 comes from the egress proxy itself, which it says in
    its text (message(), badGateway() and timedOutText() in browser/egress-proxy.mjs). None for
    the site's own."""
    start = bytearray()
    with contextlib.suppress(httpx.HTTPError, TimeoutError):        # the proxy's own text comes whole and at once
        async with asyncio.timeout(EGRESS_TEXT_SECONDS):
            async for data in response.stream:
                start += data
                if len(start) > 600:                                # a host name is 253 bytes at most
                    break
    if response.status_code == 502 and b" egress proxy: upstream unreachable" in start[:100]:
        return UNREACHABLE
    if response.status_code == 403 and start.startswith(b"Blocked by the ") and b" egress policy" in start[:100]:
        return NOT_PUBLIC
    first = bytes(start[:600]).split(b"\n", 1)[0]
    if response.status_code == 504 and b" egress proxy: " in first[:40] and b" did not accept a connection" in first:
        return PROXY_NO_CONNECTION if b" egress proxy: the upstream proxy " in first else NO_CONNECTION
    return None


def limited_transport(httpx, inner, proxy_url=None):
    """An httpx transport around `inner` that hands on answers read by _read()."""

    class LimitedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            call = _call.get()
            try:
                response = await inner.handle_async_request(request)
                try:
                    if proxy_url and request.url.scheme == "http" and response.status_code in (403, 502, 504):
                        refusal = await _egress_refusal(httpx, response)
                        if refusal:
                            raise Refused(refusal.format(host=request.url.host))
                    unused = response.has_redirect_location or response.status_code >= 400
                    body = b"" if unused else await _read(response, call.max_body if call else MAX_BODY)
                finally:
                    await response.aclose()
            except httpx.ProxyError as exc:                 # the proxy opens no tunnel to an https site
                # Only the status line comes with it; the proxy names a timeout of the proxy after
                # it in the reason phrase (connectAnswer() in browser/egress-proxy.mjs).
                refusal = PROXY_NO_CONNECTION if str(exc).startswith("504 Upstream Proxy Timeout") else {
                    "502": UNREACHABLE, "403": NOT_PUBLIC, "504": NO_CONNECTION}.get(str(exc)[:3])
                raise Refused(refusal.format(host=request.url.host) if refusal else f"the egress proxy answered {exc}") from None
            except httpx.ConnectTimeout:
                raise Refused("no connection in time") from None
            except httpx.TimeoutException:
                raise Refused("the site did not answer in time") from None
            except httpx.ConnectError as exc:
                if not proxy_url or _is_about_tls(exc):
                    raise
                # Apart from TLS, which is between us and the site, only the connection to
                # the proxy itself fails like this: what it says about a site is an answer.
                raise Refused(f"the proxy for all outgoing requests cannot be reached ({exc}); "
                              "this is not the site's fault") from None
            # As bytes: a header value may have other characters than ASCII, which httpx reads but does not write.
            headers = [(k, v) for k, v in response.headers.raw
                       if k.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding", b"content-type")]
            if "content-type" in response.headers:
                kind = _usable_content_type(response.headers["content-type"])
                headers.append((b"content-type", kind.encode(response.headers.encoding)))
            answer = httpx.Response(response.status_code, headers=headers, content=body, extensions=response.extensions)
            if call and call.judge and not unused:
                if call.timeout:
                    call.timeout.reschedule(None)       # the site has answered; judging has limits of its own
                call.allowed = await call.judge(answer.text)
            return answer

        async def aclose(self):
            await inner.aclose()

    return LimitedTransport()


async def _process(mode, data, places, seconds, wait_seconds):
    """What this file, started with `mode` and given `data`, writes to stdout, and its exit code.
    TimeoutError when it takes too long, Refused when none of the `places` gets free."""
    try:
        async with asyncio.timeout(wait_seconds):
            await places.acquire()
    except TimeoutError:
        raise Refused("other pages are still being worked on; try again in a moment") from None
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, os.path.abspath(__file__), mode,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(seconds):
            out, _ = await process.communicate(data)
        return out, process.returncode
    finally:
        # Also when this call was cancelled: nothing may go on working for nobody. The SDK
        # cancels again and again until the call has ended, so the wait can be cut short too.
        try:
            if process is not None and process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await asyncio.shield(process.wait())
        finally:
            places.release()


async def simplify(html, places, seconds=None, wait_seconds=None):
    """`html` as Markdown, made by a process of its own. Refused when that does not work out."""
    seconds, wait_seconds = seconds or SIMPLIFY_SECONDS, wait_seconds or SIMPLIFY_WAIT_SECONDS
    try:
        text, code = await _process("--simplify", html.encode("utf-8", "surrogatepass"), places, seconds, wait_seconds)
    except TimeoutError:
        raise Refused(f"it could not be turned into text within {seconds} seconds. {RAW_HINT}") from None
    if code == 0:
        return text.decode("utf-8", "surrogatepass")
    if code == TOO_DEEP:
        raise Refused(f"its HTML is nested too deeply to be turned into text. {RAW_HINT}")
    if code in (TOO_BIG, TOO_LONG_TEXT, -9):                 # -9: out of memory, by the kernel
        raise Refused(f"it is too large to be turned into text. {RAW_HINT}")
    raise Refused(f"it could not be turned into text (exit code {code}). {RAW_HINT}")


def _robots_allow(protego, text, url, user_agent):
    """The package's own steps with a robots.txt."""
    rules = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
    return protego.parse(rules).can_fetch(url, user_agent)


async def robots_allow(protego, places, text, url, user_agent):
    """Whether the robots.txt `text` lets `user_agent` fetch `url`."""
    if len(text) < 50 * ROBOTS_LINES and len(text.splitlines()) <= ROBOTS_LINES:
        return _robots_allow(protego, text, url, user_agent)
    data = json.dumps([text, url, user_agent]).encode()
    try:
        out, code = await _process("--robots", data, places, JUDGE_SECONDS, JUDGE_SECONDS)
    except TimeoutError:
        code = TOO_BIG
    if code != 0:
        raise Refused("it has too many rules to be applied, so whether the page may be fetched is not known")
    return out == b"allowed"


def install(server):
    """Put the limits on `server`, the module mcp_server_fetch.server."""
    httpx, tool_error, protego = server.httpx, server.ToolError, server.Protego
    original_client, original_check = server.make_client, server.check_may_autonomously_fetch_url
    original_fetch, original_extract = server.fetch_url, server.extract_content_from_html
    original_refuse = server._refuse_private_destination
    if not all(map(callable, (original_refuse, original_client, original_check, original_fetch, original_extract, protego.parse))):
        raise RuntimeError("mcp-server-fetch has changed; fetch_limits.py does not fit it")
    large_bodies = asyncio.Semaphore(LARGE_BODIES)
    places, robots_places = asyncio.Semaphore(SIMPLIFY_PROCESSES), asyncio.Semaphore(ROBOTS_PROCESSES)

    class Judged:
        """In place of Protego: hands on what the transport has already found out."""

        @classmethod
        def parse(cls, text):
            return cls()

        def can_fetch(self, url, user_agent):
            return _call.get().allowed is True

    def make_client(proxy_url):
        client = original_client(proxy_url)          # it words a bad proxy setting
        client._transport = limited_transport(httpx, client._transport)
        client._mounts = {pattern: limited_transport(httpx, transport, proxy_url) if transport else None
                          for pattern, transport in client._mounts.items()}
        return client

    @contextlib.asynccontextmanager
    async def limits(call, what, seconds):
        """The time and size limits for one request with its redirects, and their messages."""
        token = _call.set(call)
        try:
            async with asyncio.timeout(seconds) as call.timeout:
                yield
        except TimeoutError:
            why = ("other large pages are still being worked on; try again in a moment" if call.waiting
                   else f"no complete answer within {seconds} seconds")
            raise tool_error(f"Failed to fetch {what}: {why}") from None
        except Refused as exc:
            raise tool_error(f"Failed to fetch {what}: {exc}") from None
        finally:
            _call.reset(token)

    # For the page, and again for each site it redirects to.
    async def check(url, user_agent, *args, **kwargs):
        # MAX_ROBOTS is below LARGE_BODY, so this never waits for a LARGE_BODIES place.
        call = _Call(large_bodies, MAX_ROBOTS, lambda text: robots_allow(protego, robots_places, text, str(url), user_agent))
        async with limits(call, server.get_robots_txt_url(url), ROBOTS_SECONDS):
            await original_check(url, user_agent, *args, **kwargs)

    async def fetch_url(url, *args, **kwargs):
        call = _Call(large_bodies, MAX_BODY)
        try:
            async with limits(call, url, PAGE_SECONDS):
                content, prefix = await original_fetch(url, *args, **kwargs)
            if isinstance(content, _Html):
                content = await simplify(content, places)
        except Refused as exc:
            raise tool_error(f"Fetched {url}, but {exc}") from None
        finally:
            call.release()
        return content, prefix

    async def refuse_private_destination(request):
        try:
            await original_refuse(request)
        except tool_error as exc:
            raise tool_error(str(exc).split(" Start the server with ")[0] + " This server only fetches public ones.") from None

    server._refuse_private_destination = refuse_private_destination
    server.make_client, server.Protego = make_client, Judged
    server.check_may_autonomously_fetch_url = check
    server.fetch_url = fetch_url
    server.extract_content_from_html = lambda html, *args, **kwargs: _Html(html)


def _limit_this_process():
    import resource
    resource.setrlimit(resource.RLIMIT_DATA, (PROCESS_MEMORY, PROCESS_MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (SIMPLIFY_SECONDS + 5, SIMPLIFY_SECONDS + 5))
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as adj:
        adj.write("1000")           # the first to go when the container runs out of memory


def robots_main():
    """The process behind robots_allow()."""
    _limit_this_process()
    try:
        from protego import Protego
        allowed = _robots_allow(Protego, *json.load(sys.stdin.buffer))
    except (MemoryError, RecursionError):
        return TOO_BIG
    sys.stdout.write("allowed" if allowed else "refused")
    return 0


def simplify_main():
    """The process behind simplify(): HTML on stdin, Markdown on stdout. The same steps as
    extract_content_from_html without Node.js, which the image does not have; importing that
    function would also import the whole MCP SDK (a second and 50 MB more for every page)."""
    _limit_this_process()
    try:
        import markdownify
        import readabilipy.simple_json
        html = sys.stdin.buffer.read().decode("utf-8", "surrogatepass")
        try:
            content = readabilipy.simple_json.simple_json_from_html_string(html, use_readability=False)["content"]
        except IndexError:           # a page that simplifies to nothing, see _readability_content
            content = ""
        text = markdownify.markdownify(content, heading_style=markdownify.ATX) if content else ""
        data = (text if text.strip() else SIMPLIFIED_TO_NOTHING).encode("utf-8", "surrogatepass")
    except MemoryError:
        return TOO_BIG
    except RecursionError:
        return TOO_DEEP
    if len(data) > MAX_TEXT:
        return TOO_LONG_TEXT
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def main():
    if sys.argv[1:] == ["--simplify"]:
        return simplify_main()
    if sys.argv[1:] == ["--robots"]:
        return robots_main()
    import mcp_server_fetch
    import mcp_server_fetch.server
    install(mcp_server_fetch.server)
    return mcp_server_fetch.main()


if __name__ == "__main__":
    sys.exit(main())
