"""What the Monitor page is told when Prometheus or Langfuse gives no usable answer.

The same words for the same fault on every panel. No address and no free text of the
upstream's own reaches the browser: only the kind of error and the HTTP status.
"""

import asyncio
import logging
import re
from typing import Any, Dict, List

import httpx

logger = logging.getLogger(__name__)


def _ssl_context():
    """Built once and shared by the clients (verify=)."""
    try:
        return httpx.create_ssl_context()
    except OSError as e:        # SSL_CERT_FILE or SSL_CERT_DIR names no usable file
        logger.warning("SSL_CERT_FILE or SSL_CERT_DIR cannot be used (%s); it is ignored for "
                       "Prometheus, Langfuse and the Authentik status", type(e).__name__)
        return httpx.create_ssl_context(trust_env=False)


SSL_CONTEXT = _ssl_context()


def no_answer(name: str, error: Exception) -> str:
    """The reason when asking ``name`` raised ``error``."""
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"{name} is unreachable; check that the {name.lower()} container is running"
    if isinstance(error, (httpx.TimeoutException, asyncio.TimeoutError)):
        return f"{name} timed out"
    if isinstance(error, httpx.HTTPError):
        return f"{name} closed the connection without a complete answer"
    return f"{name} query failed; see the loadout-manager log"


def bad_status(name: str, status: int, setting: str) -> str:
    """The reason when ``name`` answered with ``status``. ``setting``: the variable
    that holds its address."""
    if status == 429:
        return f"{name} is busy (HTTP 429); try again in a moment"
    if status in (502, 503, 504):
        return f"{name} returned HTTP {status}; it may still be starting"
    if status == 404 or 300 <= status < 400:
        return f"{name} returned HTTP {status}; check its address ({setting})"
    return f"{name} returned HTTP {status}"


class PrometheusUnavailable(Exception):
    """Prometheus could not give a usable answer. str() is the reason shown to the user."""


def _query_error(kind: Any) -> str:
    """The reason for Prometheus' own ``errorType``."""
    if kind == "timeout":
        return no_answer("Prometheus", asyncio.TimeoutError())
    if kind == "unavailable":
        return "Prometheus is not ready; it may still be starting"
    if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,30}", kind):
        return f"Prometheus query failed ({kind})"
    return "Prometheus query failed"


async def ask_prometheus(client: httpx.AsyncClient, url: str, params: Dict[str, Any],
                         result_type: str, seconds: float) -> List[Any]:
    """The ``result`` list of a query, which has ``seconds`` for its whole answer (httpx's
    own timeouts are per read). Raises PrometheusUnavailable."""
    try:
        r = await asyncio.wait_for(client.get(url, params=params), seconds)
    except Exception as e:
        if not isinstance(e, (httpx.HTTPError, asyncio.TimeoutError)):
            logger.warning("Asking Prometheus failed: %s: %s", type(e).__name__, e)
        raise PrometheusUnavailable(no_answer("Prometheus", e)) from e
    try:
        body = r.json()
    except (ValueError, RecursionError):
        body = None
    if isinstance(body, dict) and body.get("status") == "error":
        raise PrometheusUnavailable(_query_error(body.get("errorType")))
    if r.status_code != 200:
        raise PrometheusUnavailable(bad_status("Prometheus", r.status_code, "PROMETHEUS_URL"))
    data = body.get("data") if isinstance(body, dict) and body.get("status") == "success" else None
    if not isinstance(data, dict) or data.get("resultType") != result_type:
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    result = data.get("result") or []
    if not isinstance(result, list):
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    return result
