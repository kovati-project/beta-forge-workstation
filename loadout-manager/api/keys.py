"""API key management endpoints.

Keys are shown once, at generation. Only a SHA-256 hash and a short display
prefix are stored, in a JSON file under the persisted /data/loadout-manager
mount (mode 0600, written atomically). Older stores holding the raw key are
upgraded to hashes the first time they are read.

verify_api_key() checks a presented key and records its use. api/access.py
calls it when LOADOUT_REQUIRE_AUTH is on (#102).

A key can carry a ``scope`` label (the UI's API Keys page sends one). It is
recorded and listed, not enforced: every valid key is an operator credential
with the same access. POST /keys/bootstrap creates the first key when none
exist and the caller is on loopback (FR-02), so turning enforcement on never
requires an existing credential.
"""

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from typing import Dict, Optional
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()

# /data/loadout-manager is the volume compose.loadout.yml persists; the old
# default (/data/config) was inside the container and lost on every recreate.
KEYS_FILE = os.getenv("API_KEYS_FILE", "/data/loadout-manager/api_keys.json")

KEY_PREFIX = "nk_"
DISPLAY_PREFIX_LEN = 10          # "nk_" + 7 characters, enough to tell keys apart
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# The store is one JSON file that every operation reads, changes and replaces
# whole. Without mutual exclusion two overlapping operations (a generate and a
# touch, or a delete and a touch) each start from the same snapshot and the
# later write silently discards the earlier one: a new key vanishes, or a
# deleted (revoked) key comes back. Hold this lock across every
# load-modify-save, including the legacy upgrade write inside _load_keys.
# It is a plain Lock, so _load_keys/_save_keys must never take it themselves:
# callers do, once, around the whole read-modify-write.
_STORE_LOCK = threading.Lock()


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _load_keys() -> Dict:
    """Read the store, upgrading legacy entries. The caller holds _STORE_LOCK."""
    if not os.path.exists(KEYS_FILE):
        return {}
    try:
        with open(KEYS_FILE, "r") as f:
            store = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(store, dict):
        return {}
    # Upgrade entries written by the old version, which stored the raw key.
    upgraded = False
    for meta in store.values():
        if isinstance(meta, dict) and "key" in meta:
            raw = meta.pop("key") or ""
            meta.setdefault("hash", _hash(raw))
            meta.setdefault("prefix", raw[:DISPLAY_PREFIX_LEN])
            upgraded = True
    if upgraded:
        _save_keys(store)
    return store


def _save_keys(store: Dict) -> None:
    """Write atomically with mode 0600: the file is a credential store.

    The caller holds _STORE_LOCK."""
    directory = os.path.dirname(KEYS_FILE) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".api_keys.", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(store, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, KEYS_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def verify_api_key(presented: str, touch: bool = True) -> Optional[str]:
    """Name of the key matching ``presented``, or None. Updates last_used."""
    if not presented or not presented.startswith(KEY_PREFIX):
        return None
    digest = _hash(presented)
    with _STORE_LOCK:
        store = _load_keys()
        for name, meta in store.items():
            if hmac.compare_digest(meta.get("hash", ""), digest):
                if touch:
                    meta["last_used"] = _now_iso()
                    _save_keys(store)
                return name
    return None


@router.get("/keys")
async def list_api_keys() -> Dict:
    """List all API keys (metadata only; the key itself is never returned)."""
    with _STORE_LOCK:       # reading can write: legacy entries are upgraded
        store = _load_keys()
    keys = [
        {
            "name": name,
            "created": meta.get("created", "unknown"),
            "last_used": meta.get("last_used"),
            "scope": meta.get("scope"),
            "prefix": meta.get("prefix", "") + "...",
        }
        for name, meta in store.items()
    ]
    return {"keys": keys, "count": len(keys)}


def _validate_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail="Key name must be 1-64 characters: letters, digits, '.', '_' or '-'")


def _validate_scope(scope: Optional[str]) -> Optional[str]:
    scope = (scope or "").strip() or None
    if scope is not None and not NAME_RE.match(scope):
        raise HTTPException(
            status_code=400,
            detail="Key scope must be 1-64 characters: letters, digits, '.', '_' or '-'")
    return scope


def create_key(name: str, scope: Optional[str] = None, only_if_empty: bool = False) -> Dict:
    """Generate and persist a key. The raw key is in the result and nowhere else.

    only_if_empty makes the emptiness check and the write one atomic step, so
    two racing bootstrap calls cannot both succeed."""
    _validate_name(name)
    scope = _validate_scope(scope)
    key = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"
    created = _now_iso()
    with _STORE_LOCK:
        store = _load_keys()
        if only_if_empty and store:
            raise HTTPException(status_code=409, detail="API keys already exist; "
                                "bootstrap is only available while there are none")
        if name in store:
            raise HTTPException(status_code=409, detail=f"Key name '{name}' already exists")
        store[name] = {"hash": _hash(key), "prefix": key[:DISPLAY_PREFIX_LEN],
                       "created": created, "last_used": None, "scope": scope}
        _save_keys(store)
    return {"name": name, "key": key, "created": created, "scope": scope}


def key_count() -> int:
    with _STORE_LOCK:       # reading can write: legacy entries are upgraded
        return len(_load_keys())


@router.post("/keys/generate")
async def generate_api_key(name: str, scope: Optional[str] = None) -> Dict:
    """Generate and persist a new API key. Returns the full key once — store it safely."""
    return create_key(name, scope)


class KeyRequest(BaseModel):
    name: str
    scope: Optional[str] = None


@router.post("/keys")
async def create_api_key(body: KeyRequest) -> Dict:
    """Same as /keys/generate with a JSON body (what the API Keys page sends)."""
    return create_key(body.name, body.scope)


# Headers a reverse proxy adds. A request carrying any of them has been relayed,
# so its socket peer (even 127.0.0.1) says nothing about who the real caller is.
_RELAY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded")


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@router.post("/keys/bootstrap")
async def bootstrap_api_key(request: Request, name: str = "bootstrap",
                            scope: Optional[str] = None) -> Dict:
    """Create the first API key, so enforcement can be enabled without a lockout.

    Works only while NO keys exist, and only for a caller connecting from
    loopback inside the container (`docker exec loadout-manager curl ...`) with
    no proxy relay headers. Anyone who can do that already controls the host
    (docker.sock), so this grants nothing new; every other path (LAN, Caddy,
    docker's bridge gateway) gets 403. Once one key exists it returns 409.
    """
    if not _is_loopback(request) or any(h in request.headers for h in _RELAY_HEADERS):
        raise HTTPException(status_code=403, detail="Bootstrap is only available from loopback "
                            "inside the container, e.g.: docker exec loadout-manager curl -sX POST "
                            "'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'")
    return create_key(name, scope, only_if_empty=True)


@router.post("/keys/{name}/touch")
async def touch_api_key(name: str) -> Dict:
    """Update the last_used timestamp for a key."""
    with _STORE_LOCK:
        store = _load_keys()
        if name not in store:
            raise HTTPException(status_code=404, detail="Key not found")
        last_used = store[name]["last_used"] = _now_iso()
        _save_keys(store)
    return {"status": "ok", "name": name, "last_used": last_used}


@router.delete("/keys/{name}")
async def delete_api_key(name: str) -> Dict:
    """Delete an API key permanently."""
    with _STORE_LOCK:
        store = _load_keys()
        if name not in store:
            raise HTTPException(status_code=404, detail="Key not found")
        del store[name]
        _save_keys(store)
    return {"status": "deleted", "name": name}
