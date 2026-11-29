"""Vector database API endpoints."""

import re
from typing import Dict, List
from urllib.parse import quote
import httpx
from fastapi import APIRouter, HTTPException

try:
    from config import QDRANT_URL
except ImportError:
    from ..config import QDRANT_URL

router = APIRouter()

# The collection name is interpolated into a Qdrant URL path; allow only safe names.
# Dots are fine inside a name (Qdrant allows them: "my.docs"), but a name made of
# dots only is "." / ".." in a URL path, so it is refused, as is anything with
# "/", "?", "#", "%" or a space. The segment is also quoted when it is used.
_COLLECTION_RE = re.compile(r"^(?!\.+$)[A-Za-z0-9_.-]{1,64}$")


@router.get("/vectors/collections")
async def list_collections() -> Dict:
    """List all Qdrant collections."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{QDRANT_URL}/collections")
            response.raise_for_status()
            return response.json()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Qdrant unavailable: {e}")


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
        raise HTTPException(status_code=503, detail=f"Qdrant unavailable: {e}")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Collection {name} not found")
    if response.status_code >= 400:
        raise HTTPException(status_code=502,
                            detail=f"Qdrant refused the delete (HTTP {response.status_code}): "
                                   f"{response.text[:200]}")
    try:
        deleted = response.json().get("result")
    except ValueError:
        deleted = None
    # Qdrant answers 200 with result false for a collection that does not exist.
    if deleted is False:
        raise HTTPException(status_code=404, detail=f"Collection {name} not found")
    return {"status": "deleted", "collection": name}


@router.post("/vectors/search")
async def search_vectors(collection: str, query: List[float], limit: int = 10) -> Dict:
    """Search vectors in a collection."""
    if not _COLLECTION_RE.fullmatch(collection):
        raise HTTPException(status_code=400, detail="invalid collection name")
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{QDRANT_URL}/collections/{quote(collection, safe='')}/points/search",
                json={"vector": query, "limit": limit}
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
