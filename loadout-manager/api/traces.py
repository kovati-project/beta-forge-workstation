"""LLM trace and observability API endpoints."""

import logging
import os
from typing import Dict, Optional
import httpx
from fastapi import APIRouter, HTTPException, Query

try:
    from config import LANGFUSE_URL
except ImportError:
    from ..config import LANGFUSE_URL

from . import limits
from . import secrets as secrets_api  # owns ENV_FILE (docker/.env, written by the Settings page)
from .envfile import read_env
from .errors import unavailable
from .log_limit import warn_env_unreadable

logger = logging.getLogger(__name__)

router = APIRouter()

# Start-up snapshot from the container environment (compose passes them in). The
# live value is _langfuse_auth(): docker/.env wins, so keys saved on the Settings page
# apply without recreating the container.
LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")

_TIMEOUT = 10.0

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
    traces); a key absent from it falls back to the start-up environment."""
    try:
        file_env = read_env(secrets_api.ENV_FILE)
    except OSError as e:
        warn_env_unreadable(e)
        file_env = {}
    public = _clean(file_env["LANGFUSE_PUBLIC_KEY"]) if "LANGFUSE_PUBLIC_KEY" in file_env \
        else LANGFUSE_PUBLIC_KEY
    secret = _clean(file_env["LANGFUSE_SECRET_KEY"]) if "LANGFUSE_SECRET_KEY" in file_env \
        else LANGFUSE_SECRET_KEY
    if public and secret:
        return (public, secret)
    return None


def _read_page(resp: httpx.Response):
    """(traces, total) of Langfuse's answer. 503 when it is not a page of traces:
    a start-up or proxy page, or JSON of another shape."""
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        body = None
    traces = body.get("data") if isinstance(body, dict) else None
    if not isinstance(traces, list) or not all(isinstance(t, dict) for t in traces):
        # Not the body itself: traces hold prompts.
        logger.error("Langfuse at %s answered 200 without a list of traces", LANGFUSE_URL)
        raise unavailable(
            "Langfuse did not answer with a list of traces; it may still be starting, "
            "check the langfuse container"
        )
    meta = body.get("meta")
    return traces, meta.get("totalItems") if isinstance(meta, dict) else None


def _latency(trace: Dict) -> float:
    value = trace.get("latency")
    return value if isinstance(value, (int, float)) else 0


@router.get("/traces")
async def get_traces(
    model: Optional[str] = Query(default=None, max_length=limits.MAX_SEARCH_TEXT),
    min_latency: Optional[float] = None,
    max_latency: Optional[float] = None,
    start_date: Optional[str] = Query(default=None, max_length=limits.MAX_ID,
                                      description="ISO8601 date, e.g. 2026-06-01"),
    end_date: Optional[str] = Query(default=None, max_length=limits.MAX_ID,
                                    description="ISO8601 date, e.g. 2026-06-06"),
    status: Optional[str] = Query(default=None, max_length=limits.MAX_ID,
                                  description="Filter by status: success | error"),
    limit: int = Query(default=50, ge=1, le=500),
    page: int = Query(default=1, ge=1),
) -> Dict:
    """
    Get LLM traces from Langfuse with server-side filtering.
    All filter params are pushed to the Langfuse API directly — not post-filtered.

    503 {"detail": {"message": ...}} when Langfuse cannot be queried (no API
    keys, keys rejected, unreachable, or an answer that is not a list of
    traces); until #289 that was 200 {"available": false, "reason": ...}.
    """
    auth = _langfuse_auth()
    if auth is None:
        raise unavailable(f"Langfuse API keys are not configured: {_KEYS_HELP}")

    params: Dict = {"limit": limit, "page": page}

    if model:
        params["model"] = model
    if start_date:
        params["fromTimestamp"] = start_date
    if end_date:
        params["toTimestamp"] = end_date

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(
                f"{LANGFUSE_URL}/api/public/traces",
                params=params,
                auth=auth,
            )
            if resp.status_code == 401:
                raise unavailable(f"Langfuse rejected the API keys (401): {_KEYS_HELP}")
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Langfuse returned {resp.status_code}")

            traces, total = _read_page(resp)

            # Apply latency filters — not a native Langfuse query param
            if min_latency is not None:
                traces = [t for t in traces if _latency(t) >= min_latency]
            if max_latency is not None:
                traces = [t for t in traces if _latency(t) <= max_latency]
            if status:
                traces = [t for t in traces if str(t.get("status") or "").lower() == status.lower()]

            return {
                "available": True,
                "traces": traces,
                "count": len(traces),
                "total": total,
                "page": page,
                "filters": {k: v for k, v in {"model": model, "min_latency": min_latency,
                            "max_latency": max_latency, "start_date": start_date,
                            "end_date": end_date, "status": status}.items() if v is not None},
            }
    except HTTPException:
        raise
    except httpx.HTTPError as e:
        logger.error("Langfuse is unreachable at %s: %s: %s", LANGFUSE_URL, type(e).__name__, e)
        raise unavailable(
            "Langfuse is unreachable; check that the langfuse container is running"
        )
