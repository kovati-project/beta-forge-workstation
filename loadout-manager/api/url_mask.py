"""Outbound URLs that may hold a secret: how they are shown, and what httpx logs.

httpx logs every request at INFO with its full URL, and this container's log can
be read in the UI. A secret can be in any part of a URL: userinfo and the query
of an assistant base_url saved before those were refused, the path of a webhook.
"""

import base64
import html
import json
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, List, Optional, Set, Union
from urllib.parse import quote, unquote, unquote_plus, urlsplit

import httpx


# A URL saved by hand, or by an older version, may hold a password with an
# unencoded "/", "?" or "#". urlsplit ends the authority at the first of those,
# so the rest of the password reads as a path, query or fragment, and its errors
# can quote it. The functions here therefore work on the text.
_PREFIX = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*:)?//")
_AUTHORITY_END = re.compile(r"[/?#]")
_PATH_END = re.compile(r"[?#]")
_HOST_END = re.compile(r"[/?#@\\]")
# An authority that reads as a server: an address ([IPv6], IPv4) or localhost,
# or a dotted name, with a port number if any. A dotted name can also be a user
# name, and ":1234" the start of its password ("john.doe:1234"); an address or
# localhost is taken not to be one.
_SERVER = re.compile(r"(?:(?P<address>\[[0-9A-Fa-f:.]+(?:%[\w.-]+)?\]|localhost"
                     r"|(?:[0-9]{1,3}\.){3}[0-9]{1,3})"
                     r"|[\w-]+(?:\.[\w-]+)+\.?)(?::(?P<port>[0-9]{1,5}))?")
# A host with no dot and no port: a name with a letter in it ("vllm", but not
# the "20240229" of "claude@20240229").
_BARE_NAME = re.compile(r"[\w-]*[^\W\d_][\w-]*")


def _start(url: str) -> int:
    """Where the authority starts: after "scheme://"; 0 without one."""
    prefix = _PREFIX.match(url)
    return prefix.end() if prefix else 0


def _host_after_at(body: str, may_be_user: bool) -> bool:
    """After an authority that reads as a server, is there an "@" with something
    like a host behind it, which may then be the end of userinfo?

    A dotted name, a name with a port and localhost count behind an "@" of the
    path. Where the authority may be a user name (``may_be_user``) and a ":"
    comes before the "@", as in "user:password@", a name without a dot counts
    too, and so does an "@" of the query or fragment: the password may hold the
    "?" or "#" that seems to start them."""
    path = _PATH_END.split(body, maxsplit=1)[0]
    at = body.find("@")
    while at >= 0:
        password = may_be_user and ":" in path[:at]
        if at < len(path) or password:
            host = _HOST_END.split(body[at + 1:], maxsplit=1)[0].strip()
            if ("." in host or ":" in host or host.lower() == "localhost"
                    or (password and _BARE_NAME.fullmatch(host))):
                return True
        at = body.find("@", at + 1)
    return False


def userinfo_of(url: str) -> Optional[str]:
    """What is, or may be, the userinfo of ``url``: everything between "//" and
    the last "@". None when no "@" can be the end of userinfo, which is only so
    after a server address, with nothing like a host following an "@" (see
    _host_after_at). Anything doubtful counts as userinfo."""
    body = url[_start(url):]
    if "@" not in body:
        return None
    server = _SERVER.fullmatch(_AUTHORITY_END.split(body, maxsplit=1)[0])
    if (server and int(server.group("port") or 0) <= 65535
            and not _host_after_at(body, may_be_user=not server.group("address"))):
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
        urlsplit(url).port      # noqa: B018  (raises unless a number up to 65535)
    except ValueError:
        return False
    return True


def requestable(url: str) -> bool:
    """May a request be made to ``url``? Not where its userinfo is misread: the
    host it would go to, key and all, may be a piece of the password. Nor where
    httpx, which is stricter than urlsplit and whose errors quote the URL too,
    cannot read it."""
    try:
        return (not misread_userinfo(url) and parseable(url)
                and bool(httpx.URL(url).host))
    except (ValueError, httpx.InvalidURL):
        return False


# For taking a secret out of text that may repeat it.
_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")


def echo_forms(value: str) -> Set[str]:
    """``value`` as sent, decoded or encoded again, and as JSON or HTML write it."""
    decoded = unquote(value)
    plain = {value, decoded, unquote_plus(value), quote(decoded, safe=""), html.escape(decoded)}
    plain |= {_ESCAPE.sub(lambda m: m.group().lower(), v) for v in plain}       # %2f as %2F
    in_json = {json.dumps(v)[1:-1] for v in plain}
    return plain | in_json | {v.replace("/", "\\/") for v in in_json}      # PHP writes "\\/"


def url_secrets(url: str) -> List[str]:
    """The userinfo, query and fragment of a saved URL, whole and in parts."""
    found: List[str] = []
    if misread_userinfo(url):       # a password that urlsplit reads as path or query
        hidden = userinfo_of(url)
        found += [hidden, *re.split(r"[/?#:@]", hidden)]
    try:
        parts = urlsplit(url)
    except ValueError:
        return found
    if misread_userinfo(url):
        found.append(parts.netloc)      # "user:start-of-password"
    found.append(parts.fragment)
    userinfo = parts.netloc.rpartition("@")[0]
    if userinfo:
        user, _, password = userinfo.partition(":")
        basic = f"{unquote(user)}:{unquote(password)}".encode()     # how httpx sends it
        found += [userinfo, user, password, base64.b64encode(basic).decode()]
    queries = [parts.query]
    try:
        queries.append(httpx.URL(url).query.decode("ascii"))        # as httpx sends it
    except (httpx.InvalidURL, UnicodeError):
        pass
    for query in queries:
        for item in query.split("&"):
            found += [item, item.partition("=")[2]]
        found.append(query)
    return found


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
