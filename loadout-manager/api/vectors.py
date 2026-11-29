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
