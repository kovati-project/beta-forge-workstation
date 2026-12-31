"""Vector database API endpoints."""

import asyncio
import logging
import re
from typing import Dict, List
from urllib.parse import quote
import httpx
from fastapi import APIRouter, HTTPException, Query

try:
    from config import QDRANT_URL
except ImportError:
    from ..config import QDRANT_URL
from .activity import log_event
from .errors import error_body

logger = logging.getLogger(__name__)

router = APIRouter()

# How many collection-info requests list_collections may have in flight at once
# (issue #243): an unbounded asyncio.gather would fan out one request per
# collection against a large Qdrant.
_SUMMARY_FANOUT_LIMIT = 8

# The collection name is interpolated into a Qdrant URL path; allow only safe names.
# Dots are fine inside a name (Qdrant allows them: "my.docs"), but a name made of
# dots only is "." / ".." in a URL path, so it is refused, as is anything with
# "/", "?", "#", "%" or a space. The segment is also quoted when it is used.
_COLLECTION_RE = re.compile(r"^(?!\.+$)[A-Za-z0-9_.-]{1,64}$")


INVALID_ANSWER = "Qdrant returned an invalid response"


def result_of(response: httpx.Response, kind: type):
    """``result`` of a Qdrant answer. ValueError when the body is not Qdrant's (a
    proxy's page, other JSON) or ``result`` is not a ``kind``: an answer that makes
    no sense must not read as "nothing there"."""
    body = response.json()
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, kind):
        raise ValueError(f"Qdrant's answer has no {kind.__name__} in result")
    return result


def collection_names(response: httpx.Response) -> List[str]:
    """The names in an answer to GET /collections; ValueError as for result_of."""
    listed = result_of(response, dict).get("collections")
    if not isinstance(listed, list):
        raise ValueError("Qdrant's answer has no list of collections")
    names = [c["name"] for c in listed if isinstance(c, dict) and isinstance(c.get("name"), str)]
    if listed and not names:
        raise ValueError("Qdrant's list of collections has no names")
    return names


def says_not_found(response: httpx.Response) -> bool:
    """Qdrant's own 404 ({"status": {"error": ...}}): no such collection. The 404 page
    of another server at Qdrant's address says nothing about the collection."""
    if response.status_code != 404:
        return False
    try:
        body = response.json()
    except (ValueError, RecursionError):    # or too deep for the parser
        return False
    return isinstance(body, dict) and isinstance(body.get("status"), dict) and "error" in body["status"]


def point_count(info: Dict):
    """The number of points in a collection's info; None when it does not say."""
    count = info.get("points_count")
    return count if isinstance(count, int) else None


def collection_params(info: Dict) -> Dict:
    """``config.params`` of a collection's info; {} when it has none."""
    config = info.get("config")
    params = config.get("params") if isinstance(config, dict) else None
    return params if isinstance(params, dict) else {}


def _vector_size(vectors):
    """The vector dimension from a collection's `config.params.vectors`, or None.

    Qdrant reports either one unnamed config ({size, distance}) or a mapping of
    named configs ({"text": {size, distance}, ...}). With several named vectors of
    different sizes there is no single dimension, so that is unknown too.
    """
    if not isinstance(vectors, dict):
        return None
    if "size" in vectors:
        size = vectors["size"]
        return size if isinstance(size, int) else None
    sizes = [v.get("size") for v in vectors.values() if isinstance(v, dict)]
    if not sizes or not isinstance(sizes[0], int):
        return None
    return sizes[0] if all(size == sizes[0] for size in sizes) else None


async def _collection_summary(client: httpx.AsyncClient, name: str) -> Dict:
    """{name, count, dimension} for one collection; count/dimension are None when
    Qdrant's collection info cannot be read (the list itself still worked)."""
    summary = {"name": name, "count": None, "dimension": None}
    if not name.strip("."):  # "." / ".." would be resolved out of the URL path
        return summary
    try:
        response = await client.get(f"{QDRANT_URL}/collections/{quote(name, safe='')}")
        response.raise_for_status()
        info = result_of(response, dict)
    except (httpx.HTTPError, ValueError):
        return summary
    summary["count"] = point_count(info)
    summary["dimension"] = _vector_size(collection_params(info).get("vectors"))
    return summary


@router.get("/vectors/collections")
async def list_collections() -> Dict:
    """List the Qdrant collections as {"collections": [{name, count, dimension}]}.

    count (points) and dimension (vector size) come from each collection's info and
    are null when that cannot be read. Disk size is not in Qdrant's collection info,
    so it is not reported.
    """
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{QDRANT_URL}/collections")
            response.raise_for_status()
            names = collection_names(response)
            limit = asyncio.Semaphore(_SUMMARY_FANOUT_LIMIT)

            async def _bounded_summary(name: str) -> Dict:
                async with limit:
                    return await _collection_summary(client, name)

            return {"collections": list(await asyncio.gather(
                *(_bounded_summary(name) for name in names)))}
    except ValueError as e:
        logger.error("Qdrant's list of collections cannot be used: %s", e)
        raise HTTPException(status_code=502, detail=INVALID_ANSWER)
    except Exception as e:
        # The UI renders the 503 detail as-is, so it stays fixed and the real
        # error (which may include Qdrant's URL) goes to the log.
        logger.error("Qdrant unavailable while listing collections: %s", e)
        raise HTTPException(status_code=503, detail="Qdrant unavailable")


def _not_confirmed(status: int, what: str) -> HTTPException:
    """The error for a delete that Qdrant may have made, or may still make.
    ``detail.outcome_unknown`` says so to a client, as in api/admin.py."""
    return HTTPException(status_code=status, detail=error_body(
        f"{what}; the collection may or may not have been deleted", outcome_unknown=True))


@router.delete("/vectors/collections/{name}")
async def delete_collection(name: str) -> Dict:
    """Delete a Qdrant collection and all its points (admin only when enforcement
    is on; the UI asks for the name to be typed first).

    404: Qdrant has no such collection. An error with ``detail.outcome_unknown``
    true: it is not known whether the collection was deleted. Any other error:
    it was not."""
    if not _COLLECTION_RE.fullmatch(name):
        raise HTTPException(status_code=400, detail="invalid collection name")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.delete(f"{QDRANT_URL}/collections/{quote(name, safe='')}")
    except httpx.HTTPError as e:
        logger.error("Qdrant unavailable while deleting collection %s: %s", name, e)
        if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
            # No connection, so the request was never sent.
            log_event("vector", "delete of a collection failed: Qdrant unavailable")
            raise HTTPException(status_code=503, detail="Qdrant unavailable")
        # Sent, but no answer came: Qdrant may have deleted it.
        log_event("vector", "delete of a collection may have failed: no answer from Qdrant")
        raise _not_confirmed(503, "No answer from Qdrant")
    if says_not_found(response):
        raise HTTPException(status_code=404, detail=f"Collection {name} not found")
    if response.status_code >= 400 and response.status_code != 404:
        # Qdrant's text is its own (it can name storage paths): log it (#364).
        logger.error("Qdrant answered the delete of %s with HTTP %s: %s",
                     name, response.status_code, response.text[:200])
        if response.status_code == 408 or response.status_code >= 500:
            # Qdrant's own time limit or an error inside it: the delete may
            # still go through.
            log_event("vector", "delete of a collection may have failed: "
                                f"Qdrant answered HTTP {response.status_code}")
            raise _not_confirmed(502, f"Qdrant answered HTTP {response.status_code} "
                                      "(see the loadout-manager log)")
        log_event("vector", "delete of a collection failed: "
                            f"Qdrant refused it (HTTP {response.status_code})")
        raise HTTPException(status_code=502,
                            detail=f"Qdrant refused the delete (HTTP {response.status_code}); "
                                   "see the loadout-manager log")
    try:
        if response.status_code == 404:
            raise ValueError("HTTP 404 that is not Qdrant's")
        deleted = result_of(response, bool)
    except (ValueError, RecursionError) as e:
        # Not Qdrant's answer, so nothing says the collection is gone.
        logger.error("Qdrant delete of %s: the answer cannot be used: %s", name, e)
        log_event("vector", "delete of a collection may have failed: "
                            "Qdrant returned an invalid response")
        raise _not_confirmed(502, INVALID_ANSWER)
    # Qdrant answers 200 with result false for a collection that does not exist.
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Collection {name} not found")
    log_event("vector", "deleted a collection")
    return {"status": "deleted", "collection": name}


# Upper bound on /vectors/search `limit` and its Qdrant timeout (#289).
SEARCH_LIMIT_MAX = 100
SEARCH_TIMEOUT_S = 30.0


@router.post("/vectors/search")
async def search_vectors(collection: str, query: List[float],
                         limit: int = Query(10, ge=1, le=SEARCH_LIMIT_MAX)) -> Dict:
    """Search vectors in a collection. `limit` is 1-100 (422 otherwise).
    404 for an unknown collection; 502 when Qdrant fails or cannot be reached."""
    if not _COLLECTION_RE.fullmatch(collection):
        raise HTTPException(status_code=400, detail="invalid collection name")
    try:
        async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT_S) as client:
            response = await client.post(
                f"{QDRANT_URL}/collections/{quote(collection, safe='')}/points/search",
                json={"vector": query, "limit": limit}
            )
    except httpx.HTTPError as e:
        logger.error("Qdrant search failed for collection %s: %s", collection, e)
        raise HTTPException(status_code=502, detail="Qdrant unreachable")
    if says_not_found(response):
        raise HTTPException(status_code=404, detail=f"Collection {collection} not found")
    if response.status_code == 404:
        logger.error("Qdrant search for collection %s: HTTP 404 that is not Qdrant's", collection)
        raise HTTPException(status_code=502, detail=INVALID_ANSWER)
    if response.status_code >= 400:
        logger.error("Qdrant search for collection %s returned HTTP %s: %s",
                     collection, response.status_code, response.text[:200])
        raise HTTPException(status_code=502,
                            detail=f"Qdrant search failed (HTTP {response.status_code})")
    try:
        result_of(response, list)
        return response.json()
    except ValueError as e:
        logger.error("Qdrant search for collection %s: the answer cannot be used: %s", collection, e)
        raise HTTPException(status_code=502, detail=INVALID_ANSWER)
