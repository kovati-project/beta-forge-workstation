"""
Entry point of the fetch server in mcp-fetch: ``mcp-server-fetch`` with limits.

    /opt/fetch/bin/python /opt/mcp-fetch/fetch_limits.py [mcp-server-fetch options]

The package reads a whole answer into memory and turns HTML into text in the
event loop, so one large or odd page could use up the container's memory or keep
every other call waiting. This module replaces three functions of
``mcp_server_fetch.server`` and then runs the package's own main():

* ``make_client``: the httpx client gets ``LimitedTransport``. It reads at most
  MAX_BODY bytes of an answer, counted after decompression (MAX_ROBOTS for a
  robots.txt), and only a few large answers at a time.
* ``check_may_autonomously_fetch_url`` and ``fetch_url`` (robots.txt, the page):
  a limit on the whole request. httpx only limits each silence.
* ``extract_content_from_html``: runs in a process of its own (``--simplify``)
  with a memory limit, that is killed when it takes too long. If the container
  runs out of memory all the same, the kernel ends that process first.

A page that goes over a limit is a tool error that says so. The server stays up.
Pinned to the package version in requirements.in: install() stops the start when
one of these functions is gone, tests/test_fetch_limits.py runs the real package.
"""

import asyncio
import codecs
import contextlib
import contextvars
import os
import sys
import zlib

MAX_BODY = 5 * 1024 * 1024        # bytes of an answer, after decompression
MAX_ROBOTS = 512 * 1024           # RFC 9309 asks for at least 500 KiB
LARGE_BODY = 1024 * 1024          # an answer above this holds one of the LARGE_BODIES places
LARGE_BODIES = 3
ROBOTS_SECONDS = 10
PAGE_SECONDS = 30                 # redirects and their robots.txt included
SIMPLIFY_SECONDS = 25             # waiting for a place not included
SIMPLIFY_WAIT_SECONDS = 25
SIMPLIFY_PROCESSES = 2
SIMPLIFY_MEMORY = 160 * 1024 * 1024
MAX_TEXT = 2 * MAX_BODY           # Markdown can be longer than its HTML, but not without end

TOO_BIG_TO_SIMPLIFY, TOO_DEEP, TOO_LONG_TEXT = 3, 4, 5      # exit codes of --simplify
SIMPLIFIED_TO_NOTHING = "<error>Page failed to be simplified from HTML</error>"      # the package's words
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
    def __init__(self, large_bodies, max_body):
        self.large_bodies, self.max_body = large_bodies, max_body
        self.holding = self.waiting = False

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


def _inflater(encodings):
    """A decompress(data, max_length) object for the Content-Encoding, or None for no encoding."""
    encodings = [e for e in (part.strip().lower() for part in encodings.split(",")) if e and e != "identity"]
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
    codecs that are not for text at all (zlib_codec would unpack the answer once more)."""
    kept = []
    for part in value.split(";"):
        name, _, charset = part.partition("=")
        if name.strip().lower() == "charset":
            with contextlib.suppress(LookupError, ValueError):
                codec = codecs.lookup(charset.strip().strip("'\""))
                if not codec._is_text_encoding or codec.name.replace("_", "-") in _NOT_A_PAGE_ENCODING:
                    continue
        kept.append(part)
    return ";".join(kept)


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
    return bytes(body)


def limited_transport(httpx, inner, proxy_url=None):
    """An httpx transport around `inner` that hands on answers read by _read()."""

    class LimitedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            call = _call.get()
            try:
                response = await inner.handle_async_request(request)
                try:
                    body = await _read(response, call.max_body if call else MAX_BODY)
                finally:
                    await response.aclose()
            except httpx.TimeoutException:
                raise Refused("the site did not answer in time") from None
            except httpx.ConnectError as exc:
                if not proxy_url:
                    raise
                # Only the connection to the proxy itself fails like this; what the
                # proxy says about a site arrives as an answer.
                raise Refused(f"the proxy for all outgoing requests cannot be reached ({exc}); "
                              "this is not the site's fault") from None
            headers = [(k, v) for k, v in response.headers.multi_items()
                       if k.lower() not in ("content-encoding", "content-length", "transfer-encoding", "content-type")]
            if "content-type" in response.headers:
                headers.append(("content-type", _usable_content_type(response.headers["content-type"])))
            return httpx.Response(response.status_code, headers=headers, content=body, extensions=response.extensions)

        async def aclose(self):
            await inner.aclose()

    return LimitedTransport()


async def simplify(html, places, seconds=None, wait_seconds=None):
    """`html` as Markdown, made by a process of its own. Refused when that does not work out."""
    seconds, wait_seconds = seconds or SIMPLIFY_SECONDS, wait_seconds or SIMPLIFY_WAIT_SECONDS
    try:
        async with asyncio.timeout(wait_seconds):
            await places.acquire()
    except TimeoutError:
        raise Refused("other pages are still being turned into text; try again in a moment") from None
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, os.path.abspath(__file__), "--simplify",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(seconds):
            text, _ = await process.communicate(html.encode("utf-8", "surrogatepass"))
    except TimeoutError:
        raise Refused(f"it could not be turned into text within {seconds} seconds. {RAW_HINT}") from None
    finally:
        # Also when the caller has gone: nothing may go on working for nobody.
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await asyncio.shield(process.wait())
        places.release()
    if process.returncode == 0:
        return text.decode("utf-8", "surrogatepass")
    if process.returncode == TOO_DEEP:
        raise Refused(f"its HTML is nested too deeply to be turned into text. {RAW_HINT}")
    if process.returncode in (TOO_BIG_TO_SIMPLIFY, TOO_LONG_TEXT, -9):       # -9: out of memory, by the kernel
        raise Refused(f"it is too large to be turned into text. {RAW_HINT}")
    raise Refused(f"it could not be turned into text (exit code {process.returncode}). {RAW_HINT}")


def install(server):
    """Put the limits on `server`, the module mcp_server_fetch.server."""
    httpx, tool_error = server.httpx, server.ToolError
    original_client, original_check = server.make_client, server.check_may_autonomously_fetch_url
    original_fetch, original_extract = server.fetch_url, server.extract_content_from_html
    if not all(map(callable, (original_client, original_check, original_fetch, original_extract))):
        raise RuntimeError("mcp-server-fetch has changed; fetch_limits.py does not fit it")
    large_bodies = asyncio.Semaphore(LARGE_BODIES)
    places = asyncio.Semaphore(SIMPLIFY_PROCESSES)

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
            async with asyncio.timeout(seconds):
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
    async def check(url, *args, **kwargs):
        # MAX_ROBOTS is below LARGE_BODY, so this never waits for a place.
        async with limits(_Call(large_bodies, MAX_ROBOTS), server.get_robots_txt_url(url), ROBOTS_SECONDS):
            await original_check(url, *args, **kwargs)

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

    server.make_client = make_client
    server.check_may_autonomously_fetch_url = check
    server.fetch_url = fetch_url
    server.extract_content_from_html = lambda html, *args, **kwargs: _Html(html)


def simplify_main():
    """The process behind simplify(): HTML on stdin, Markdown on stdout. The same steps as
    extract_content_from_html without Node.js, which the image does not have; importing that
    function would also import the whole MCP SDK (a second and 50 MB more for every page)."""
    import resource
    resource.setrlimit(resource.RLIMIT_DATA, (SIMPLIFY_MEMORY, SIMPLIFY_MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (SIMPLIFY_SECONDS + 5, SIMPLIFY_SECONDS + 5))
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as adj:
        adj.write("1000")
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
        return TOO_BIG_TO_SIMPLIFY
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
    import mcp_server_fetch
    import mcp_server_fetch.server
    install(mcp_server_fetch.server)
    return mcp_server_fetch.main()


if __name__ == "__main__":
    sys.exit(main())
