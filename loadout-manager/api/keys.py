"""API key management endpoints.

Keys are shown once, at generation. Only a SHA-256 hash and a short display
prefix are stored, in a JSON file under the persisted /data/loadout-manager
mount (mode 0600, written atomically). Older stores holding the raw key are
upgraded to hashes, and retired scope labels to ``read-only``, the first time
they are read.

verify_api_key() checks a presented key and records its use. api/access.py
calls it when LOADOUT_REQUIRE_AUTH is on (#102).

A key carries a ``scope`` (the UI's API Keys page sends one) and the scope is
enforced by api/access.py: ``admin`` (or no scope, which is what every key
created before scopes existed has) is a full operator credential;
``read-only`` can only read the Loadout API.
POST /keys/bootstrap makes an admin key while there is none, for a caller on
loopback (FR-02), so turning enforcement on never requires an existing
credential. While sign-in is on the last admin key is not revoked.
"""

import contextlib
import copy
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Iterator, Optional, Tuple
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import state_files
from .errors import DISK_FULL_ADVICE, disk_full, unavailable
from .filecache import FileCache
from .log_limit import warn_occasionally

router = APIRouter()
logger = logging.getLogger(__name__)

# /data/loadout-manager is the volume compose.loadout.yml persists; the old
# default (/data/config) was inside the container and lost on every recreate.
KEYS_FILE = os.getenv("API_KEYS_FILE", "/data/loadout-manager/api_keys.json")

KEY_PREFIX = "nk_"
DISPLAY_PREFIX_LEN = 10          # "nk_" + 7 characters, enough to tell keys apart
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# ── Scopes ───────────────────────────────────────────────────────────────────
# What a key may do on the Loadout Manager API (enforced in api/access.py).
#   admin      full operator access: every route, including /api/keys, /api/secrets,
#              /api/config. Also what a key with NO scope gets: all keys created
#              before scopes were enforced have none, so they keep working.
#   read-only  GET/HEAD on non-admin routes only. Any write, and every admin
#              route (even a GET, e.g. /api/secrets), is refused with 403.
# Scopes say nothing about the model servers: vLLM and friends take no keys.
ACCESS_ADMIN = "admin"
ACCESS_READ_ONLY = "read-only"
ACCESS_FOR_SCOPE = {
    ACCESS_ADMIN: ACCESS_ADMIN,
    ACCESS_READ_ONLY: ACCESS_READ_ONLY,
}
# Labels the UI offered until #214. They named an inference target but only ever
# meant read-only here. Stored keys carrying one are rewritten on load, and a
# create request naming one still works and gets a read-only key: the same
# access as before, so existing scripts neither break nor gain anything.
RETIRED_SCOPES = ("all-inference", "vllm-4gpu", "vllm-embed", "vllm-pair-a")


def access_for_scope(scope: Optional[str]) -> str:
    """"admin" or "read-only" for a stored scope label.

    No scope is admin (legacy keys). A label this code does not know, which
    only a hand-edited store can contain, fails closed to read-only."""
    if not scope:
        return ACCESS_ADMIN
    return ACCESS_FOR_SCOPE.get(scope, ACCESS_READ_ONLY)


def holds_admin_key(store: Dict) -> bool:
    """Whether ``store`` has a key that is accepted with admin access."""
    return any(meta.get("hash") and access_for_scope(meta.get("scope")) == ACCESS_ADMIN
               for meta in store.values())

# The store is one JSON file that every operation reads, changes and replaces
# whole. Without mutual exclusion two overlapping operations (a generate and a
# touch, or a delete and a touch) each start from the same snapshot and the
# later write silently discards the earlier one: a new key vanishes, or a
# deleted (revoked) key comes back. Hold this lock across every
# load-modify-save, including the legacy upgrade write inside _load_keys.
# It is a plain Lock, so _load_keys/_save_keys must never take it themselves:
# callers do, once, around the whole read-modify-write.
_STORE_LOCK = threading.Lock()

# verify_api_key records last_used at most once per key per this many seconds,
# so a busy client does not rewrite the whole store on every request. The
# throttle is in memory (a restart just allows one more write), keyed by key
# (store path, hash) so a deleted-and-recreated name is not suppressed.
def _touch_interval() -> float:
    raw = os.getenv("API_KEYS_TOUCH_INTERVAL", "60")
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning("Ignoring invalid API_KEYS_TOUCH_INTERVAL=%r; using 60", raw)
        return 60.0


TOUCH_INTERVAL_SECONDS = _touch_interval()
_LAST_TOUCH: Dict[tuple, float] = {}


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


_store_cache = FileCache()
# The keys the store accepted when it was last read, {hash: (name, access)}: what
# open connections are judged by while the file cannot be read.
_accepted: Dict[str, Tuple[str, str]] = {}


def _remember(store: Dict) -> None:
    global _accepted
    _accepted = {meta["hash"]: (name, access_for_scope(meta.get("scope")))
                 for name, meta in store.items() if meta.get("hash")}


def _read_store_file(path: str):
    with open(path, "r") as f:
        return json.load(f)


class _StoreUnreadable(Exception):
    """The key file is there and its keys cannot all be had from it.

    ``bad_entry``: it was read, but not every entry can be used; ``usable`` are
    those that can. Otherwise nothing in it can be had and ``usable`` is empty."""

    def __init__(self, reason: str, usable: Optional[Dict] = None):
        super().__init__(reason)
        self.bad_entry = usable is not None
        self.usable = usable or {}


def _is_entry(name: str, meta) -> bool:
    """Can every use of the store handle this entry? Only a hand edit or damage
    makes one that cannot: the API writes no other kind."""
    if not state_files.is_text(name) or not isinstance(meta, dict):
        return False
    # compare_digest takes ASCII only, and prefix is joined to a string
    if "hash" in meta and not (isinstance(meta["hash"], str) and meta["hash"].isascii()):
        return False
    if "prefix" in meta and not state_files.is_text(meta["prefix"]):
        return False
    return all(meta.get(field) is None or state_files.is_text(meta[field])
               for field in ("created", "last_used", "scope", "key"))


def _open_store() -> Dict:
    """_read_store, noting what it accepts (_accepted). The caller holds _STORE_LOCK."""
    try:
        store = _read_store()
    except _StoreUnreadable as e:
        if e.bad_entry:
            _remember(e.usable)
        raise
    _remember(store)
    return store


def _read_store() -> Dict:
    """Read the store, upgrading legacy entries. The caller holds _STORE_LOCK.

    {} for a missing or empty file (a fresh install). _StoreUnreadable for one
    that cannot be opened or does not hold a JSON object, as saving over that
    would destroy keys that may still be recoverable, and for one with an entry
    that cannot be used. Nothing is written to such a file."""
    path = KEYS_FILE
    try:
        # Parsed again only when the file changes: every API-key request reads
        # the store (#274). A copy, because callers update last_used in it.
        store = copy.deepcopy(_store_cache.get([path], lambda: _read_store_file(path)))
    except FileNotFoundError:
        return {}
    # ValueError: not JSON, not text, or a number of more digits than Python reads.
    # RecursionError: nested too deeply to read or copy.
    except (ValueError, RecursionError, OSError) as e:
        if os.path.isfile(path) and os.path.getsize(path) == 0:
            warn_occasionally(logger, "The API key file %s is empty: it is read as holding "
                              "no keys", path)
            return {}
        raise _StoreUnreadable(type(e).__name__)
    if not isinstance(store, dict):
        raise _StoreUnreadable("not a JSON object")
    # Upgrade entries written by old versions: a stored raw key, or a retired
    # scope label (kept as former_scope, so the operator's intent is not lost).
    usable, bad = {}, []
    for number, (name, meta) in enumerate(store.items(), 1):
        if _is_entry(name, meta):
            usable[name] = meta
        else:
            bad.append(number)      # by position: a name is file content
    upgraded = False
    for meta in usable.values():
        if "key" in meta:
            raw = meta.pop("key") or ""
            meta.setdefault("hash", _hash(raw))
            meta.setdefault("prefix", raw[:DISPLAY_PREFIX_LEN])
            upgraded = True
        if meta.get("scope") in RETIRED_SCOPES:
            meta["former_scope"] = meta["scope"]
            meta["scope"] = ACCESS_READ_ONLY
            upgraded = True
    if bad:
        raise _StoreUnreadable("entry number " + ", ".join(map(str, bad[:10]))
                               + (", ..." if len(bad) > 10 else ""), usable)
    if upgraded:
        try:
            _save_keys(store)
        except OSError as e:     # the in-memory upgrade still verifies; retry next read
            logger.warning("Could not persist API key store upgrade: %s", e)
    return store


def _warn_unreadable(error: _StoreUnreadable) -> None:
    if error.bad_entry:
        warn_occasionally(logger, "The API key file %s holds an entry that cannot be used (%s): "
                          "that key is not accepted, the others still are, and the file is not "
                          "changed until it is repaired", KEYS_FILE, str(error))
    else:
        warn_occasionally(logger, "The API key file %s cannot be read (%s): no API key is "
                          "accepted until it is repaired", KEYS_FILE, str(error))


class KeysUnreadable(Exception):
    """Nothing can be had from the key file, so a presented key can be neither
    accepted nor said to be wrong."""


def _load_keys() -> Optional[Dict]:
    """For key_count and admin_key_check: the keys that can be had from the file
    (the trouble is logged), or None when it is there and none can. Not to be
    saved: it may not be all of the file. The caller holds _STORE_LOCK."""
    try:
        return _open_store()
    except _StoreUnreadable as e:
        _warn_unreadable(e)
        return e.usable or None


def _readable_keys() -> Dict:
    """_open_store for the routes that show or change the store, where "no keys"
    would be a false answer: 503. The caller holds _STORE_LOCK."""
    try:
        return _open_store()
    except _StoreUnreadable as e:
        _warn_unreadable(e)
        what = ("has an entry that cannot be used" if e.bad_entry else "cannot be read")
        raise unavailable(f"The API key file {what}, so it is left as it is; "
                          "see the loadout-manager log")


def _save_keys(store: Dict) -> None:
    """Write atomically with mode 0600: the file is a credential store.

    The caller holds _STORE_LOCK."""
    os.makedirs(os.path.dirname(KEYS_FILE) or ".", exist_ok=True)
    state_files.replace_durably(KEYS_FILE, json.dumps(store, indent=2), prefix=".api_keys.",
                                before_replace=lambda tmp: os.chmod(tmp, 0o600))


def _save_requested(store: Dict, outcome: str) -> None:
    """_save_keys for a change a caller asked for: 500, with ``outcome``, when the
    file cannot be written. It is then as it was (replace_durably), so that can be
    said. The caller holds _STORE_LOCK."""
    try:
        _save_keys(store)
    except OSError as e:
        logger.error("Could not write the API key file %s: %s", KEYS_FILE, e)
        why = DISK_FULL_ADVICE if disk_full(e) else "See the loadout-manager log."
        raise HTTPException(status_code=500, detail=(
            f"The API key file could not be written, so {outcome} and nothing was changed. {why}"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lookup_api_key(presented: str, touch: bool = True) -> Optional[Tuple[str, str]]:
    """(name, access) of the key matching ``presented``, or None. Updates last_used.
    KeysUnreadable when the key file is there and nothing can be had from it.

    ``access`` is "admin" or "read-only" (access_for_scope of the stored scope)."""
    if not presented or not presented.startswith(KEY_PREFIX):
        return None
    digest = _hash(presented)
    with _STORE_LOCK:
        try:
            store, whole = _open_store(), True
        except _StoreUnreadable as e:
            _warn_unreadable(e)
            if not e.bad_entry:
                raise KeysUnreadable() from None
            store, whole = e.usable, False      # saving these would drop the rest
        for name, meta in store.items():
            if hmac.compare_digest(meta.get("hash", ""), digest):
                if touch and whole:
                    now = time.monotonic()
                    slot = (KEYS_FILE, digest)
                    last = _LAST_TOUCH.get(slot)
                    if last is None or now - last >= TOUCH_INTERVAL_SECONDS:
                        meta["last_used"] = _now_iso()
                        try:
                            _save_keys(store)
                            _LAST_TOUCH[slot] = now
                        except OSError as e:     # a valid key must not 500 on a read-only volume
                            # Throttle the retry (and the warning) like a success.
                            _LAST_TOUCH[slot] = now
                            logger.warning("Could not record last_used for API key %r: %s", name, e)
                return name, access_for_scope(meta.get("scope"))
    return None


def lookup_for_open_connections() -> Callable[[str], Optional[Tuple[str, str]]]:
    """lookup_api_key for looking again at connections that are already open. The
    store is read here, once for however many keys are then asked for; no use is
    recorded, and while the file cannot be read the answers are as last read."""
    with _STORE_LOCK:
        try:
            _open_store()
        except _StoreUnreadable as e:
            _warn_unreadable(e)
        accepted = _accepted
    return lambda presented: accepted.get(_hash(presented))


def verify_api_key(presented: str, touch: bool = True) -> Optional[str]:
    """Name of the key matching ``presented``, or None. Updates last_used."""
    try:
        found = lookup_api_key(presented, touch)
    except KeysUnreadable:
        return None
    return found[0] if found else None


@router.get("/keys")
async def list_api_keys() -> Dict:
    """List all API keys (metadata only; the key itself is never returned).

    503 when the key file cannot be read or holds an entry that cannot be used,
    as for creating, touching and deleting a key (bootstrap answers 409)."""
    with _STORE_LOCK:       # reading can write: legacy entries are upgraded
        store = _readable_keys()
    keys = [
        {
            "name": name,
            "created": meta.get("created", "unknown"),
            "last_used": meta.get("last_used"),
            "scope": meta.get("scope"),
            "access": access_for_scope(meta.get("scope")),
            "prefix": meta.get("prefix", "") + "...",
        }
        for name, meta in store.items()
    ]
    return {"keys": keys, "count": len(keys)}


def _validate_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        raise HTTPException(
            status_code=400,
            detail="Key name must be 1-64 characters: letters, digits, '.', '_' or '-'")


def _validate_scope(scope: Optional[str]) -> Optional[str]:
    """None (full access) or one of ACCESS_FOR_SCOPE; a retired label becomes
    read-only. Unknown labels are refused: a typo must not silently produce an
    admin key, or a key that can do nothing."""
    scope = (scope or "").strip() or None
    if scope in RETIRED_SCOPES:
        logger.warning("API key scope %r is retired; creating a read-only key instead", scope)
        return ACCESS_READ_ONLY
    if scope is not None and scope not in ACCESS_FOR_SCOPE:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown key scope {scope!r}. Valid scopes: {', '.join(ACCESS_FOR_SCOPE)}. "
                   "Leave it out for an admin key.")
    return scope


def create_key(name: str, scope: Optional[str] = None, bootstrap: bool = False) -> Dict:
    """Generate and persist a key. The raw key is in the result and nowhere else.

    bootstrap: only while there is no admin key, and beside other keys only an
    admin one. The check and the write are one atomic step, so two racing
    bootstrap calls cannot both succeed."""
    _validate_name(name)
    scope = _validate_scope(scope)
    key = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"
    created = _now_iso()
    with _STORE_LOCK:
        if bootstrap:
            try:
                store = _open_store()
            except _StoreUnreadable as e:
                # Writing over it would destroy keys that may still be recoverable,
                # and would let bootstrap replace an existing credential store.
                if e.usable:
                    _warn_unreadable(e)
                    raise HTTPException(
                        status_code=409, detail="API keys already exist, and part of the key file "
                        "cannot be read, so bootstrap is refused. Repair the file on the host (its "
                        "path is in the loadout-manager log), then retry.")
                logger.warning("Bootstrap refused: %s exists but holds no readable keys", KEYS_FILE)
                raise HTTPException(
                    status_code=409, detail="The API key file exists but holds no readable keys; "
                    "refusing to overwrite it. Inspect or remove the file on the host (its path is "
                    "in the loadout-manager log), then retry.")
            if holds_admin_key(store):
                raise HTTPException(status_code=409, detail="An admin API key already exists; "
                                    "bootstrap is only available while there is none. Make more "
                                    "keys with an admin key, or signed in as an admin through "
                                    "https://ai.local/loadout/.")
            if store and access_for_scope(scope) != ACCESS_ADMIN:
                raise HTTPException(status_code=409, detail="API keys exist but none is an admin "
                                    "key: bootstrap makes an admin key then, so leave scope out")
        else:
            store = _readable_keys()
        if name in store:
            raise HTTPException(status_code=409, detail=f"Key name '{name}' already exists")
        store[name] = {"hash": _hash(key), "prefix": key[:DISPLAY_PREFIX_LEN],
                       "created": created, "last_used": None, "scope": scope}
        _save_requested(store, "no key was created")
    return {"name": name, "key": key, "created": created, "scope": scope,
            "access": access_for_scope(scope)}


def key_count() -> Optional[int]:
    """How many keys are accepted. None, not 0, when the file is there and no key
    can be had from it: POST /keys/bootstrap does not replace such a file."""
    with _STORE_LOCK:       # reading can write: legacy entries are upgraded
        store = _load_keys()
    return None if store is None else len(store)


@contextlib.contextmanager
def admin_key_check() -> Iterator[Optional[bool]]:
    """holds_admin_key of the key file, or None when no key can be had from it:
    not known, so not to be taken for one.

    No key is created or revoked until the block ends, for a step that depends
    on the answer. The block must not await."""
    with _STORE_LOCK:       # reading can write: legacy entries are upgraded
        store = _load_keys()
        yield None if store is None else holds_admin_key(store)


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
    """Create an admin API key while there is none, so enforcement can be enabled
    without a lockout and undone without editing files.

    Works only while NO admin key exists, and only for a caller connecting from
    loopback inside the container (`docker exec loadout-manager curl ...`) with
    no proxy relay headers. Anyone who can do that already controls the host
    (docker.sock) and could remove the key file, so this grants nothing new;
    every other path (LAN, Caddy, docker's bridge gateway) gets 403. While an
    admin key exists it returns 409. The first key may be read-only.
    """
    if not _is_loopback(request) or any(h in request.headers for h in _RELAY_HEADERS):
        raise HTTPException(status_code=403, detail="Bootstrap is only available from loopback "
                            "inside the container, e.g.: docker exec loadout-manager curl -sX POST "
                            "'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'")
    return create_key(name, scope, bootstrap=True)


@router.post("/keys/{name}/touch")
async def touch_api_key(name: str) -> Dict:
    """Update the last_used timestamp for a key."""
    with _STORE_LOCK:
        store = _readable_keys()
        if name not in store:
            raise HTTPException(status_code=404, detail="Key not found")
        last_used = store[name]["last_used"] = _now_iso()
        _save_requested(store, "the time was not recorded")
    return {"status": "ok", "name": name, "last_used": last_used}


def _keep_a_way_in(request: Optional[Request]) -> None:
    """409 for the removal of the last admin key while sign-in is on, unless
    Authentik vouches for the caller as an admin, who can make a new one."""
    from . import access      # here: access imports this module
    if not access.auth_enforced() or (request is not None and access.signs_in_as_admin(request)):
        return
    raise HTTPException(status_code=409, detail=(
        "Revoking the last admin API key is refused while sign-in is on: create another admin "
        "key first (scope Full access), then revoke this one, or revoke it signed in through "
        f"https://ai.local/loadout/ as a member of '{access.admin_group()}'."))


@router.delete("/keys/{name}")
async def delete_api_key(name: str, request: Request = None) -> Dict:
    """Delete an API key permanently.

    409, with nothing removed, for the last admin key while sign-in is on
    (_keep_a_way_in)."""
    with _STORE_LOCK:       # also keeps sign-in from being turned on meanwhile
        store = _readable_keys()
        if name not in store:
            raise HTTPException(status_code=404, detail="Key not found")
        revoked = {name: store.pop(name)}
        if holds_admin_key(revoked) and not holds_admin_key(store):
            _keep_a_way_in(request)
        _save_requested(store, "the key was not revoked")
    return {"status": "deleted", "name": name}
