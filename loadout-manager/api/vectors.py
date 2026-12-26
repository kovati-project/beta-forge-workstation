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
    sizes = {v.get("size") for v in vectors.values() if isinstance(v, dict)}
    only = next(iter(sizes)) if len(sizes) == 1 else None
    return only if isinstance(only, int) else None


async def _collection_summary(client: httpx.AsyncClient, name: str) -> Dict:
    """{name, count, dimension} for one collection; count/dimension are None when
    Qdrant's collection info cannot be read (the list itself still worked)."""
    summary = {"name": name, "count": None, "dimension": None}
    if not name.strip("."):  # "." / ".." would be resolved out of the URL path
        return summary
    try:
        response = await client.get(f"{QDRANT_URL}/collections/{quote(name, safe='')}")
        response.raise_for_status()
        info = response.json().get("result") or {}
    except (httpx.HTTPError, ValueError, AttributeError):
        return summary
    count = info.get("points_count")
    summary["count"] = count if isinstance(count, int) else None
    params = (info.get("config") or {}).get("params") or {}
    summary["dimension"] = _vector_size(params.get("vectors"))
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
            listed = (response.json().get("result") or {}).get("collections") or []
            names = [c["name"] for c in listed if isinstance(c, dict) and isinstance(c.get("name"), str)]
            limit = asyncio.Semaphore(_SUMMARY_FANOUT_LIMIT)

            async def _bounded_summary(name: str) -> Dict:
                async with limit:
                    return await _collection_summary(client, name)

            return {"collections": list(await asyncio.gather(
                *(_bounded_summary(name) for name in names)))}
    except Exception as e:
        # The UI renders the 503 detail as-is, so it stays fixed and the real
        # error (which may include Qdrant's URL) goes to the log.
        logger.error("Qdrant unavailable while listing collections: %s", e)
        raise HTTPException(status_code=503, detail="Qdrant unavailable")


@router.delete("/vectors/collections/{name}")
async def delete_collection(name: str) -> Dict:
    """Delete a Qdrant collection and all its points (admin only when enforcement
    is on; the UI asks for the name to be typed first)."""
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
        else:
            # Sent, but no answer came: Qdrant may have deleted it.
            log_event("vector", "delete of a collection may have failed: no answer from Qdrant")
        raise HTTPException(status_code=503, detail="Qdrant unavailable")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Collection {name} not found")
    if response.status_code >= 400:
        # Qdrant's text is its own (it can name storage paths): log it (#364).
        logger.error("Qdrant refused the delete of %s (HTTP %s): %s",
                     name, response.status_code, response.text[:200])
        if response.status_code == 408 or response.status_code >= 500:
            # Qdrant's own time limit or an error inside it: the delete may
            # still go through.
            log_event("vector", "delete of a collection may have failed: "
                                f"Qdrant answered HTTP {response.status_code}")
        else:
            log_event("vector", "delete of a collection failed: "
                                f"Qdrant refused it (HTTP {response.status_code})")
        raise HTTPException(status_code=502,
                            detail=f"Qdrant refused the delete (HTTP {response.status_code}); "
                                   "see the loadout-manager log")
    try:
        deleted = response.json().get("result")
    except (ValueError, AttributeError):
        # Not Qdrant's answer, so nothing says the collection is gone.
        logger.error("Qdrant delete of %s returned a body that is not a JSON object", name)
        log_event("vector", "delete of a collection may have failed: "
                            "Qdrant returned an invalid response")
        raise HTTPException(status_code=502, detail="Qdrant returned an invalid response; reload "
                                                    "the list to see whether the collection is gone")
    # Qdrant answers 200 with result false for a collection that does not exist.
    if deleted is False:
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
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Collection {collection} not found")
    if response.status_code >= 400:
        logger.error("Qdrant search for collection %s returned HTTP %s: %s",
                     collection, response.status_code, response.text[:200])
        raise HTTPException(status_code=502,
                            detail=f"Qdrant search failed (HTTP {response.status_code})")
    try:
        return response.json()
    except ValueError:
        logger.error("Qdrant search for collection %s returned a non-JSON body", collection)
        raise HTTPException(status_code=502, detail="Qdrant returned an invalid response")
