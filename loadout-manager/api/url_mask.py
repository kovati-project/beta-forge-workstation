"""Outbound URLs that may hold a secret: how they are shown, and what httpx logs.

httpx logs every request at INFO with its full URL, and this container's log can
be read in the UI. A secret can be in any part of a URL: userinfo and the query
of an assistant base_url saved before those were refused, the path of a webhook.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx


def mask_url(url: str) -> str:
    """A URL as a reader may see it: userinfo, query and fragment blanked. The
    "@", "?" and "#" stay, so a form that sends the shown value back is refused
    instead of saving the mask over the real URL."""
    parts = urlsplit(url)
    _, at, host = parts.netloc.rpartition("@")
    if not (at or parts.query or parts.fragment):
        return url
    return urlunsplit((parts.scheme, f"***@{host}" if at else host, parts.path,
                       "***" if parts.query else "", "***" if parts.fragment else ""))


_shown: ContextVar[Optional[str]] = ContextVar("url_shown_in_log", default=None)


@contextmanager
def request_logged_as(shown: str) -> Iterator[None]:
    """A request sent inside this block is logged with ``shown`` for its URL.
    Per task: requests running at the same time are not affected."""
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
        if shown != str(url):
            reason = ""                 # the server's text; it may repeat the URL
        record.args = (method, shown, version, status, reason)
        return True


logging.getLogger("httpx").addFilter(_MaskLoggedURL())
