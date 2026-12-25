"""Outbound URLs that may hold a secret: how they are shown, and what httpx logs.

httpx logs every request at INFO with its full URL, and this container's log can
be read in the UI. A secret can be in any part of a URL: userinfo and the query
of an assistant base_url saved before those were refused, the path of a webhook.
"""

import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, Optional, Union
from urllib.parse import urlsplit

import httpx


# A URL saved by hand, or by an older version, may hold a password with an
# unencoded "/", "?" or "#". urlsplit ends the authority at the first of those,
# so the rest of the password reads as a path, query or fragment, and its errors
# can quote it. The functions here therefore work on the text.
_PREFIX = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*:)?//")
_AUTHORITY_END = re.compile(r"[/?#]")
# An authority that is a server and not the start of "user:password": a dotted
# name or address, [IPv6] or localhost, with a port number if any.
_SERVER = re.compile(r"(?:\[[0-9A-Fa-f:.]+(?:%[\w.-]+)?\]|localhost|[\w-]+(?:\.[\w-]+)+\.?)"
                     r"(?::(\d{1,5}))?")


def _start(url: str) -> int:
    """Where the authority starts: after "scheme://"; 0 without one."""
    prefix = _PREFIX.match(url)
    return prefix.end() if prefix else 0


def userinfo_of(url: str) -> Optional[str]:
    """What is, or may be, the userinfo of ``url``: everything between "//" and
    the last "@". None when no "@" can be the end of userinfo, which is only so
    after a server address, with nothing like a host following an "@" of the path.
    Anything doubtful counts as userinfo."""
    body = url[_start(url):]
    if "@" not in body:
        return None
    authority = _AUTHORITY_END.split(body, maxsplit=1)[0]
    server = _SERVER.fullmatch(authority)
    if server and int(server.group(1) or 0) <= 65535:
        path = re.split(r"[?#]", body, maxsplit=1)[0]       # a query is blanked anyway
        following = (part.split("/", 1)[0] for part in path.split("@")[1:])
        if not any("." in host or ":" in host or host.lower() == "localhost"
                   for host in following):
            return None
    return body.rpartition("@")[0]


def misread_userinfo(url: str) -> bool:
    """Does the userinfo reach past what urlsplit and httpx read as the
    authority? Then the host, port and path they report may be pieces of it."""
    userinfo = userinfo_of(url)
    return userinfo is not None and _AUTHORITY_END.search(userinfo) is not None


def _blank_tail(text: str) -> str:
    """``text`` with its query and fragment blanked."""
    head, hash_mark, fragment = text.partition("#")
    head, question_mark, query = head.partition("?")
    return (head + question_mark + ("***" if query else "")
            + hash_mark + ("***" if fragment else ""))


def mask_url(url: str) -> str:
    """A URL as a reader may see it: userinfo, query and fragment blanked, also
    in a URL too malformed to parse. The "@", "?" and "#" stay, so a form that
    sends the shown value back is refused instead of saving the mask over the
    real URL."""
    start = _start(url)
    userinfo = userinfo_of(url)
    if userinfo is None:
        return url[:start] + _blank_tail(url[start:])
    if "?" in userinfo or "#" in userinfo:
        # the last "@" may be inside a query: what follows it need not be a host
        return url[:start] + "***@***"
    return url[:start] + "***@" + _blank_tail(url[start + len(userinfo) + 1:])


def shown_request(base_url: str, url: str) -> str:
    """What a log line or an error names for ``url``, built from ``base_url``.
    Joining a path to a misread base moves pieces of the password around, so the
    mask of the base is used for those."""
    return mask_url(base_url if misread_userinfo(base_url) else url)


def parseable(url: str) -> bool:
    """Can urlsplit read ``url``, its port included? To be asked before reading a
    saved URL's parts: the errors of urlsplit quote pieces of it."""
    try:
        urlsplit(url).port                  # raises unless a number up to 65535
    except ValueError:
        return False
    return True


def requestable(url: str) -> bool:
    """Can ``url`` be turned into a request at all? httpx is stricter than
    urlsplit, and its errors quote the URL too."""
    try:
        return parseable(url) and bool(httpx.URL(url).host)
    except (ValueError, httpx.InvalidURL):
        return False


Shown = Union[str, Callable[[str], str]]
_shown: ContextVar[Optional[Shown]] = ContextVar("url_shown_in_log", default=None)


@contextmanager
def request_logged_as(shown: Shown) -> Iterator[None]:
    """A request sent inside this block is logged with ``shown`` for its URL.
    Where redirects are followed every hop is logged, each with its own URL:
    pass a function of that URL (mask_url) then. Per task and thread: requests
    running at the same time are not affected."""
    token = _shown.set(shown)
    try:
        yield
    finally:
        _shown.reset(token)


class _MaskLoggedURL(logging.Filter):
    """Rewrites httpx's request line. Inside request_logged_as() the URL is
    replaced; elsewhere only a URL with userinfo, a fragment, or a query with a
    "/" in it is masked (queries built from parameters have "/" encoded)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple):
            return True
        shown = _shown.get()
        if shown is None:
            record.args = tuple(
                mask_url(str(a)) if isinstance(a, httpx.URL)
                and (a.userinfo or a.fragment or b"/" in a.query) else a
                for a in record.args)
            return True
        # (method, URL, HTTP version, status, reason phrase). Anything else is
        # not the line this knows how to clean, so it is not written.
        if len(record.args) != 5 or not isinstance(record.args[1], httpx.URL):
            return False
        method, url, version, status, reason = record.args
        if callable(shown):
            shown = shown(str(url))
        if shown != str(url):
            reason = ""                 # the server's text; it may repeat the URL
        record.args = (method, shown, version, status, reason)
        return True


logging.getLogger("httpx").addFilter(_MaskLoggedURL())
