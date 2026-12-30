"""LLM trace and observability API endpoints."""

import asyncio
import json
import logging
import os
import re
from datetime import date
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

try:
    from config import LANGFUSE_URL
except ImportError:
    from ..config import LANGFUSE_URL

from . import limits
from . import secrets as secrets_api  # owns ENV_FILE (docker/.env, written by the Settings page)
from .envfile import EnvUnreadableError, read_env
from .errors import unavailable
from .json_depth import MAX_DEPTH, TOO_DEEP, too_deep
from .log_limit import warn_env_unreadable
from .upstream import SSL_CONTEXT, TIMEOUTS, bad_status

logger = logging.getLogger(__name__)

router = APIRouter()

# Start-up snapshot from the container environment (compose passes them in). The
# live value is _langfuse_auth(): docker/.env wins, so keys saved on the Settings page
# apply without recreating the container.
LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")

_TIMEOUT = 10.0         # for the whole answer to one request to Langfuse

# The latency filters are applied here, so matches are looked for
# across Langfuse's pages: this many traces per request (the most Langfuse
# takes), at most this many requests per answer (2000 traces, newest first).
SCAN_PAGE_SIZE = 100
MAX_SCAN_PAGES = 20

# Refused, not passed on or ignored: Langfuse has no such query parameter and
# drops it without an error, and its traces have no such field.
_NO_SUCH_FILTER = (
    "The model and status filters are not supported: Langfuse's traces have neither. "
    "Filter with name=<the exact trace name> instead."
)

# Langfuse 2.95.11's fromTimestamp and toTimestamp are
# z.string().datetime({ offset: true }) of zod 3.23.8, the version it locks. This
# is that pattern; date.fromisoformat checks the day (and refuses year 0000,
# which Langfuse's database does).
_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})",
    re.ASCII)
_DATETIME_HELP = (
    "must be a full date and time with an offset, such as 2026-06-01T00:00:00Z or "
    "2026-06-01T00:00:00+02:00 (in a URL, write + as %2B)"
)

_KEYS_HELP = (
    "set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in docker/.env "
    "(Langfuse UI: project settings -> API keys) or save them on the Settings page"
)


def _clean(value: str) -> str:
    # read_env unquotes as compose does (#408); no second pass (#429).
    return (value or "").strip()


def _langfuse_auth():
    """(public, secret) when both are set, else None.

    docker/.env is read on every call, so keys saved through the Settings page
    (PATCH /api/config/{key}) take effect without recreating the container. A key
    present in the file wins, even when empty (clearing it in Settings disables
    traces); a key absent from it falls back to the start-up environment.
    While the file cannot be read: the start-up keys, else EnvUnreadableError
    (a 503 that says so, not "not configured")."""
    try:
        file_env = read_env(secrets_api.ENV_FILE)
    except (OSError, UnicodeError) as e:
        warn_env_unreadable(e)
        if not (LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY):
            raise EnvUnreadableError() from None
        file_env = {}
    public = _clean(file_env["LANGFUSE_PUBLIC_KEY"]) if "LANGFUSE_PUBLIC_KEY" in file_env \
        else LANGFUSE_PUBLIC_KEY
    secret = _clean(file_env["LANGFUSE_SECRET_KEY"]) if "LANGFUSE_SECRET_KEY" in file_env \
        else LANGFUSE_SECRET_KEY
    if public and secret:
        return (public, secret)
    return None


# A field of a trace nested more than MAX_DEPTH levels deep is replaced by this
# text: whatever was logged, FastAPI cannot write it into the answer (a 500 for
# the whole page from about 100 levels on), and nobody reads it on the page.
DEEP_FIELD = f"(not shown: {TOO_DEEP})"

# Arrays and objects that open deeper than this in Langfuse's answer are cut out
# before it is parsed, when it is too deep for the parser itself. Deeper than
# any field that is kept: the answer, its data, a trace and MAX_DEPTH + 1 more.
_PARSE_DEPTH = MAX_DEPTH + 8

# A JSON string (with its escapes) or a bracket: the brackets in strings are text.
_JSON_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}]', re.DOTALL)


def _cut_deep(text: str, depth: int) -> str:
    """`text`, JSON, with each array or object that opens more than `depth`
    levels deep replaced by null. Does not recurse."""
    pieces: List[str] = []
    start, level = 0, 0
    for token in _JSON_TOKEN.finditer(text):
        char = token.group()[0]
        at, after = token.span()
        if char in "[{":
            level += 1
            if level == depth + 1:
                pieces.append(text[start:at])
        elif char in "]}":
            if level == depth + 1:
                pieces.append("null")
                start = after
            level -= 1
    pieces.append(text[start:])
    return "".join(pieces)


def _parse(resp: httpx.Response) -> Any:
    """Langfuse's answer, parsed; None when it is not JSON. One trace nested
    too deeply for the parser is cut, not the end of all of them."""
    try:
        return resp.json()
    except ValueError:
        return None
    except RecursionError:
        pass
    try:
        return json.loads(_cut_deep(resp.text, _PARSE_DEPTH))
    except (ValueError, RecursionError):
        return None


def _shown(trace: Dict) -> Dict:
    """`trace` with each field nested too deeply replaced by DEEP_FIELD."""
    deep = [key for key, value in trace.items() if too_deep(value)]
    if not deep:
        return trace
    logger.warning("Langfuse trace %.80r: %d of its fields nested more than %d levels "
                   "deep, not shown", trace.get("id"), len(deep), MAX_DEPTH)
    return {**trace, **{key: DEEP_FIELD for key in deep}}


def _read_page(resp: httpx.Response):
    """(traces, meta) of Langfuse's answer. 503 when it is not a page of traces:
    a start-up or proxy page, or JSON of another shape."""
    body = _parse(resp)
    traces = body.get("data") if isinstance(body, dict) else None
    if not isinstance(traces, list) or not all(isinstance(t, dict) for t in traces):
        # Not the body itself: traces hold prompts.
        logger.error("Langfuse at %s answered 200 without a list of traces", LANGFUSE_URL)
        raise unavailable(
            "Langfuse did not answer with a list of traces; it may still be starting, "
            "check the langfuse container"
        )
    meta = body.get("meta")
    return [_shown(t) for t in traces], meta if isinstance(meta, dict) else {}


def _is_datetime(value: str) -> bool:
    if not _DATETIME.fullmatch(value):
        return False
    try:
        date.fromisoformat(value[:10])      # not 2026-02-30
    except ValueError:
        return False
    return True


def _latency(trace: Dict) -> float:
    value = trace.get("latency")
    return value if isinstance(value, (int, float)) else 0


async def _get_page(client: httpx.AsyncClient, params: Dict, auth):
    # httpx's own timeouts are per read: an answer that trickles in has no end
    resp = await asyncio.wait_for(
        client.get(f"{LANGFUSE_URL}/api/public/traces", params=params, auth=auth), _TIMEOUT)
    if resp.status_code == 401:
        raise unavailable(f"Langfuse rejected the API keys (401): {_KEYS_HELP}")
    if resp.status_code != 200:
        logger.error("Langfuse at %s answered with HTTP %d", LANGFUSE_URL, resp.status_code)
        raise unavailable(bad_status("Langfuse", resp.status_code, "LOADOUT_LANGFUSE_URL"))
    return _read_page(resp)


async def _scan(client: httpx.AsyncClient, params: Dict, auth,
                matches: Callable[[Dict], bool], wanted: int,
                first: int = 1) -> Tuple[List[Dict], bool, Dict, int]:
    """(found, complete, meta, read): the matching traces of Langfuse's pages
    from page `first` on, until there are `wanted` of them, Langfuse has no more,
    or MAX_SCAN_PAGES were read. complete is True when Langfuse had no more, so
    `found` is every match from there. meta is that of the last page read, and
    read the number of traces read."""
    found: List[Dict] = []
    seen = set()
    read = 0
    for number in range(first, first + MAX_SCAN_PAGES):
        traces, meta = await _get_page(
            client, {**params, "page": number, "limit": SCAN_PAGE_SIZE}, auth)
        read += len(traces)
        for trace in traces:
            # A trace logged during the scan pushes older ones to the next page.
            key = trace.get("id")
            if isinstance(key, str):
                if key in seen:
                    continue
                seen.add(key)
            if matches(trace):
                found.append(trace)
        pages = meta.get("totalPages")
        last = number >= pages if isinstance(pages, int) else len(traces) < SCAN_PAGE_SIZE
        if last or not traces:
            return found, True, meta, read
        if len(found) >= wanted:
            break
    return found, False, meta, read


class _CallerLeft(Exception):
    """The caller disconnected before the answer was ready."""


async def _caller_gone(request: Request) -> None:
    """Returns once the caller has disconnected (a GET has no body to read)."""
    try:
        while (await request.receive())["type"] != "http.disconnect":
            pass
    except Exception as e:      # says nothing about the caller: never give up on it
        logger.warning("traces: cannot watch for a disconnect: %s", type(e).__name__)
        await asyncio.get_running_loop().create_future()


async def _unless_gone(request: Request, work: Awaitable[Dict]) -> Dict:
    """The result of `work`; _CallerLeft, with `work` cancelled (and the request
    to Langfuse it was waiting for closed), once the caller has gone. A latency
    filter can read 20 of Langfuse's pages, and a filter typed in the UI starts
    a new search at each pause, cancelling the one before."""
    answer = asyncio.ensure_future(work)
    gone = asyncio.ensure_future(_caller_gone(request))
    try:
        await asyncio.wait((answer, gone), return_when=asyncio.FIRST_COMPLETED)
        if not answer.done():
            raise _CallerLeft()
        return answer.result()
    finally:
        gone.cancel()
        answer.cancel()     # if already done, this only keeps asyncio from logging it
        await asyncio.wait((answer, gone))


@router.get("/traces")
async def get_traces(
    request: Request,
    name: Optional[str] = Query(default=None, max_length=limits.MAX_SEARCH_TEXT,
                                description="Only traces of exactly this name"),
    min_latency: Optional[float] = None,
    max_latency: Optional[float] = None,
    start_date: Optional[str] = Query(
        default=None, max_length=limits.MAX_ID,
        description="Traces from this time on: ISO8601 date and time with offset, "
                    "e.g. 2026-06-01T00:00:00Z"),
    end_date: Optional[str] = Query(
        default=None, max_length=limits.MAX_ID,
        description="Traces before this time: ISO8601 date and time with offset, "
                    "e.g. 2026-06-07T00:00:00+02:00"),
    model: Optional[str] = Query(default=None, max_length=limits.MAX_SEARCH_TEXT,
                                 deprecated=True, description="Not supported (400): use name"),
    status: Optional[str] = Query(default=None, max_length=limits.MAX_ID,
                                  deprecated=True, description="Not supported (400)"),
    limit: int = Query(default=50, ge=1, le=500),
    page: int = Query(default=1, ge=1),
) -> Dict:
    """
    Get LLM traces from Langfuse, newest first.

    name (the whole name, case-sensitive) and the dates are sent to Langfuse,
    which then does the paging and the count (a limit above 100, the most it
    takes, is read as several of its pages). min_latency (above 0) and
    max_latency are applied here: Langfuse's pages are read until page `page`
    of the matches is full, at most MAX_SCAN_PAGES of them. total counts the
    matches; with total_is_lower_bound true the scan stopped early and there may
    be more. searched_only_newest is the number of traces read when the scan
    stopped at MAX_SCAN_PAGES before the page was full: the matches counted are
    those among the newest that many, and older traces were not searched (null
    otherwise).

    The search stops when the caller disconnects.

    A field of a trace nested more than MAX_DEPTH levels deep is replaced by
    DEEP_FIELD; the other fields and traces are answered as they are.

    503 {"detail": {"message": ...}} when Langfuse cannot be queried (no API
    keys, keys rejected, unreachable, no answer in time, another HTTP status, or
    an answer that is not a list of traces); until #289 that was 200
    {"available": false, "reason": ...}, and another HTTP status used to be a 502.

    400 for model or status, and for a start_date or end_date that is not a
    full date and time with offset (a plain date was a 502). An empty value asks
    for no filter and is accepted: a panel loaded before name replaced model
    sends model= with every request.
    """
    if model or status:
        raise HTTPException(status_code=400, detail=_NO_SUCH_FILTER)
    for field, value in (("start_date", start_date), ("end_date", end_date)):
        if value and not _is_datetime(value):
            raise HTTPException(status_code=400, detail=f"{field} {_DATETIME_HELP}")
    auth = _langfuse_auth()
    if auth is None:
        raise unavailable(f"Langfuse API keys are not configured: {_KEYS_HELP}")

    params: Dict = {}

    if name:
        params["name"] = name
    if start_date:
        params["fromTimestamp"] = start_date
    if end_date:
        params["toTimestamp"] = end_date

    # The UI sends min_latency=0 by default, which every trace passes.
    floor = None if min_latency is not None and min_latency <= 0 else min_latency

    def matches(trace: Dict) -> bool:
        return ((floor is None or _latency(trace) >= floor)
                and (max_latency is None or _latency(trace) <= max_latency))

    async def answer() -> Dict:
        async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CONTEXT) as client:
            searched_only = None
            if floor is None and max_latency is None:
                if limit <= SCAN_PAGE_SIZE:
                    traces, meta = await _get_page(
                        client, {**params, "limit": limit, "page": page}, auth)
                else:
                    # Start at the Langfuse page that holds this page's first trace.
                    before, skip = divmod((page - 1) * limit, SCAN_PAGE_SIZE)
                    found, _, meta, _ = await _scan(client, params, auth, matches,
                                                    skip + limit, first=before + 1)
                    traces = found[skip:skip + limit]
                total, lower_bound = meta.get("totalItems"), False
            else:
                wanted = page * limit
                found, complete, _, read = await _scan(client, params, auth, matches, wanted)
                traces = found[(page - 1) * limit:wanted]
                total, lower_bound = len(found), not complete
                if not complete and len(found) < wanted:
                    searched_only = read

            return {
                "available": True,
                "traces": traces,
                "count": len(traces),
                "total": total,
                "total_is_lower_bound": lower_bound,
                "searched_only_newest": searched_only,
                "page": page,
                "filters": {k: v for k, v in {"name": name, "min_latency": min_latency,
                            "max_latency": max_latency, "start_date": start_date,
                            "end_date": end_date}.items() if v is not None},
            }

    try:
        return await _unless_gone(request, answer())
    except _CallerLeft:
        logger.info("traces: the caller left, search stopped")
        return Response(status_code=499)
    except HTTPException:
        raise
    except TIMEOUTS as e:
        logger.error("Langfuse at %s timed out: %s", LANGFUSE_URL, type(e).__name__)
        raise unavailable(
            "Langfuse timed out: it is there but does not answer; check the langfuse container's log")
    except httpx.HTTPError as e:
        logger.error("Langfuse is unreachable at %s: %s: %s", LANGFUSE_URL, type(e).__name__, e)
        raise unavailable(
            "Langfuse is unreachable; check that the langfuse container is running"
        )
