#!/usr/bin/env python3
"""
Create the Qdrant collections used for RAG (documents, code, research, security).

Idempotent: existing collections are left alone, and checked to be usable by
ingest-documents.py (one unnamed vector of 768, Cosine, float32 or float16),
so deploy-phase09.sh runs it on every deploy. Uses only the standard library
and Qdrant's REST API, so it runs on the host without `pip install`.

Usage: python3 scripts/setup-qdrant.py [--check] [--url URL]
  --check   report missing collections and exit 1 if any; change nothing
  --url     Qdrant REST URL (default $QDRANT_URL or http://localhost:6333)

Exit: 0 ok, 1 missing (--check), a failed create or a collection that does not match,
      2 usage, 3 Qdrant unreachable, at the start or on the way, an answer
      that is not Qdrant's, or no access (HTTP 401 or 403)
"""
import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

EMBEDDING_DIM = 768  # nomic-embed-text
DISTANCE = "Cosine"
DATATYPES = (None, "float32", "float16")    # None: not given, which is float32
NOT_QDRANT = "the answer doesn't look like Qdrant"
BUSY_WAIT = 10.0    # seconds to ask again about a collection that answers 500

# (name, description)
COLLECTIONS = [
    ("documents", "General document knowledge base"),
    ("code", "Code repository, documentation, and snippets"),
    ("research", "Research papers, technical content, whitepapers"),
    ("security", "Security research, CVEs, threat intelligence"),
]


class NoAnswer(Exception):
    """No usable answer: refused, dropped, timed out, or a 200 that isn't Qdrant's."""


class NotQdrant(NoAnswer):
    """Something answered, but not as Qdrant does: the URL is probably wrong."""


class NoAccess(NoAnswer):
    """HTTP 401 or 403: a Qdrant with an API key, or another server with a login."""


def request(method, url, body=None, timeout=10):
    """(status, parsed JSON or None). Raises NoAnswer when Qdrant can't be reached."""
    try:
        status, answer = _request(method, url, body, timeout)
    except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
        # a first line that is not HTTP; a connection closed without one is also an OSError
        garbled = isinstance(e, http.client.BadStatusLine) and not isinstance(e, OSError)
        why = str(getattr(e, "reason", "") or e).strip() or type(e).__name__
        raise (NotQdrant if garbled else NoAnswer)(why) from e
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise NotQdrant("the answer is not JSON; is this Qdrant?") from e
    if status == 200 and not isinstance(answer, dict):
        raise NotQdrant("the answer is not a JSON object; is this Qdrant?")
    return status, answer


def _request(method, url, body, timeout):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        with e:     # an unclosed one is a warning on stderr with Python 3.14
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, None


def dig(answer, *keys):
    """answer[key1][key2]...; NoAnswer when the answer is not shaped like that."""
    for key in keys:
        if not isinstance(answer, dict) or key not in answer:
            raise NotQdrant(NOT_QDRANT)
        answer = answer[key]
    return answer


def wait_for_qdrant(base, timeout):
    """None once Qdrant answers, or what was wrong with the last try: a NoAnswer."""
    deadline = time.time() + timeout
    while True:
        try:
            status, answer = request("GET", f"{base}/collections", timeout=5)
            if status == 200:
                if not isinstance(dig(answer, "result", "collections"), list):
                    raise NotQdrant(NOT_QDRANT)
                return None
            # a 5xx can be a Qdrant in trouble; below that, another server or the wrong path
            kind = NoAnswer if status >= 500 else NoAccess if status in (401, 403) else NotQdrant
            problem = kind(f"HTTP {status}")
        except NoAnswer as e:
            problem = e
        if time.time() >= deadline:
            return problem
        time.sleep(2)


def read_collection(url):
    """(status, answer) of GET /collections/{name}. While another run is creating the
    collection, Qdrant 1.20 answers 500 for a moment, so a 500 is asked about again."""
    deadline = time.monotonic() + BUSY_WAIT
    while True:
        status, info = request("GET", url)
        if status != 500 or time.monotonic() >= deadline:
            return status, info
        time.sleep(0.2)


def differences(info):
    """What keeps ingest-documents.py from using the collection that a
    GET /collections/{name} answer describes; an empty list if nothing does."""
    params = dig(info, "result", "config", "params")
    vectors = params.get("vectors", {}) if isinstance(params, dict) else None
    if not isinstance(vectors, dict):
        raise NotQdrant(NOT_QDRANT)
    if list(vectors) == [""] and isinstance(vectors[""], dict):
        vectors = vectors[""]       # the unnamed vector, spelled out
    if not vectors:
        return ["no dense vector, expected one unnamed vector"]
    size = vectors.get("size")
    if not isinstance(size, int):   # {name: {size, ...}}, also for a vector named "size"
        names = ", ".join(map(repr, sorted(vectors)))
        return [f"named vectors ({names}), expected one unnamed vector"]
    found = []
    if size != EMBEDDING_DIM:
        found.append(f"vector size {size}, expected {EMBEDDING_DIM}")
    if vectors.get("distance") != DISTANCE:
        found.append(f"distance {vectors.get('distance')}, expected {DISTANCE}")
    if vectors.get("datatype") not in DATATYPES:
        found.append(f"datatype {vectors['datatype']}, expected float32 or float16")
    return found


def usable_url(url):
    try:
        parts = urllib.parse.urlsplit(url)
        port_ok = parts.port != 0   # .port raises when it isn't a number
    except ValueError:
        return False
    return (port_ok and parts.scheme in ("http", "https") and bool(parts.hostname)
            and not any(c.isspace() for c in url))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Create the Qdrant RAG collections.",
                                 epilog=__doc__[__doc__.index("Exit:"):],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="report only, change nothing")
    ap.add_argument("--url", default=os.environ.get("QDRANT_URL", "http://localhost:6333"))
    ap.add_argument("--wait", type=int, default=30, help="seconds to wait for Qdrant")
    args = ap.parse_args(argv)
    base = args.url.rstrip("/")
    if not usable_url(base):
        ap.error(f"not an http(s):// URL: {base!r} (--url or $QDRANT_URL)")

    print(f"Qdrant collections ({base}):")
    problem = wait_for_qdrant(base, args.wait)
    if isinstance(problem, NoAccess):
        print(f"ERROR: no access to Qdrant at {base}: {problem}", file=sys.stderr)
        print("If that is Qdrant, it wants an API key. This stack sets none, and neither this script nor\n"
              "ingest-documents.py can send one: look for QDRANT__SERVICE__API_KEY,\n"
              "...READ_ONLY_API_KEY or ...ALT_API_KEY in the container's settings, or api_key in its\n"
              "config file. If it is another server, check the URL (--url or $QDRANT_URL).",
              file=sys.stderr)
        return 3
    if problem:
        print(f"ERROR: Qdrant not reachable at {base} after {args.wait}s: {problem}", file=sys.stderr)
        if isinstance(problem, NotQdrant):
            print("Something answers there, but not as Qdrant does: check the URL (--url or $QDRANT_URL).",
                  file=sys.stderr)
        else:
            print("Start it with: docker compose -f docker/compose.storage.yml up -d qdrant",
                  file=sys.stderr)
        return 3

    try:
        return setup_collections(base, args.check)
    except NotQdrant as e:
        print(f"ERROR: an answer from {base} was not Qdrant's: {e}", file=sys.stderr)
        print("Another server may be answering there now: check the URL (--url or $QDRANT_URL) and what\n"
              "uses that port (`docker ps`). Collections that are not listed above may be missing. Run this\n"
              "again once Qdrant answers: it is safe to repeat.", file=sys.stderr)
        return 3
    except NoAnswer as e:
        print(f"ERROR: Qdrant at {base} stopped answering: {e}", file=sys.stderr)
        print("Collections that are not listed above may be missing. Look at `docker logs qdrant`, "
              "then run this again: it is safe to repeat.", file=sys.stderr)
        return 3


def setup_collections(base, check):
    rc = 0
    mismatch = missing = False
    for name, description in COLLECTIONS:
        refused = ""    # why the create was refused, if it was with a 409
        status, info = read_collection(f"{base}/collections/{name}")
        if status == 404 and not check:
            status, body = request("PUT", f"{base}/collections/{name}",
                                   {"vectors": {"size": EMBEDDING_DIM, "distance": DISTANCE}})
            if status == 200:
                if dig(body, "result") is not True:
                    raise NotQdrant(NOT_QDRANT)
                print(f"  created  {name} - {description}")
                continue
            if status != 409:
                print(f"  FAILED   {name}: PUT returned {status} {body}")
                rc = 1
                continue
            # already exists: another run created it just now, so judge it like any other
            refused = f" (after PUT returned 409 {body})"
            status, info = read_collection(f"{base}/collections/{name}")

        if status == 200:
            found = differences(info)
            if found:
                print(f"  MISMATCH {name}: {'; '.join(found)}")
                rc, mismatch = 1, True
            else:
                print(f"  ok       {name} ({dig(info, 'result').get('points_count')} points)")
        elif status == 404 and check:
            print(f"  MISSING  {name}")
            rc, missing = 1, True
        else:
            print(f"  FAILED   {name}: GET returned {status} {info}{refused}")
            rc = 1

    if rc == 0:
        print("Qdrant collections: OK")
    if missing:
        print("Qdrant collections: missing (run without --check to create)")
    if mismatch:
        print("Qdrant collections: running this again does not change a MISMATCH. The collection has to\n"
              "be recreated and its documents ingested again; this deletes what is in it. Steps:\n"
              'plan/deployment/phase09-storage-rag.md, "Recreating a collection"')
    return rc


if __name__ == "__main__":
    sys.exit(main())
