"""What the Monitor page is told when Prometheus or Langfuse gives no usable answer.

The same words for the same fault on every panel. No address and no text of the
upstream's own reaches the browser: only the kind of error and the HTTP status.
"""

import asyncio
from typing import Any, Dict, List

import httpx

# Loading the CA certificates blocks the event loop for a moment, for http:// addresses
# too: once here, not for each client.
SSL_CONTEXT = httpx.create_ssl_context()

TIMEOUTS = (httpx.TimeoutException, asyncio.TimeoutError)


def no_answer(name: str, error: Exception) -> str:
    """The reason when asking ``name`` raised ``error``."""
    if isinstance(error, TIMEOUTS):
        return f"{name} timed out"
    if isinstance(error, httpx.HTTPError):
        return f"{name} is unreachable ({type(error).__name__})"
    return f"{name} query failed ({type(error).__name__})"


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


async def ask_prometheus(client: httpx.AsyncClient, url: str, params: Dict[str, Any],
                         result_type: str, seconds: float) -> List[Any]:
    """The ``result`` list of a query, which has ``seconds`` for its whole answer (httpx's
    own timeouts are per read). Raises PrometheusUnavailable."""
    try:
        r = await asyncio.wait_for(client.get(url, params=params), seconds)
    except Exception as e:
        raise PrometheusUnavailable(no_answer("Prometheus", e)) from e
    try:
        body = r.json()
    except (ValueError, RecursionError):
        body = None
    if isinstance(body, dict) and body.get("status") == "error":
        raise PrometheusUnavailable(f"Prometheus query failed ({body.get('errorType') or 'error'})")
    if r.status_code != 200:
        raise PrometheusUnavailable(bad_status("Prometheus", r.status_code, "PROMETHEUS_URL"))
    data = body.get("data") if isinstance(body, dict) and body.get("status") == "success" else None
    if not isinstance(data, dict) or data.get("resultType") != result_type:
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    result = data.get("result") or []
    if not isinstance(result, list):
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    return result
