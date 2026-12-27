#!/usr/bin/env python3
"""
Create the Qdrant collections used for RAG (documents, code, research, security).

Idempotent: existing collections are left alone (their vector size is checked),
so deploy-phase09.sh runs it on every deploy. Uses only the standard library
and Qdrant's REST API, so it runs on the host without `pip install`.

Usage: python3 scripts/setup-qdrant.py [--check] [--url URL]
  --check   report missing collections and exit 1 if any; change nothing
  --url     Qdrant REST URL (default $QDRANT_URL or http://localhost:6333)

Exit: 0 ok, 1 missing (--check), a failed create or a vector-size mismatch,
      2 usage, 3 Qdrant unreachable, at the start or on the way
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

# (name, description)
COLLECTIONS = [
    ("documents", "General document knowledge base"),
    ("code", "Code repository, documentation, and snippets"),
    ("research", "Research papers, technical content, whitepapers"),
    ("security", "Security research, CVEs, threat intelligence"),
]


class NoAnswer(Exception):
    """No usable answer: refused, dropped, timed out, or a 200 that isn't a JSON object."""


def request(method, url, body=None, timeout=10):
    """(status, parsed JSON or None). Raises NoAnswer when Qdrant can't be reached."""
    try:
        status, answer = _request(method, url, body, timeout)
    except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
        raise NoAnswer(str(getattr(e, "reason", "") or e) or type(e).__name__) from e
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise NoAnswer("the answer is not JSON; is this Qdrant?") from e
    if status == 200 and not isinstance(answer, dict):
        raise NoAnswer("the answer is not a JSON object; is this Qdrant?")
    return status, answer


def _request(method, url, body, timeout):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def wait_for_qdrant(base, timeout):
    """None once Qdrant answers, or what was wrong with the last try."""
    deadline = time.time() + timeout
    while True:
        try:
            status, _ = request("GET", f"{base}/collections", timeout=5)
            if status == 200:
                return None
            problem = f"HTTP {status}"
        except NoAnswer as e:
            problem = str(e)
        if time.time() >= deadline:
            return problem
        time.sleep(2)


def vector_size(info):
    """Vector size from a GET /collections/{name} result (single unnamed vector)."""
    result = (info or {}).get("result") or {}
    vectors = ((result.get("config") or {}).get("params") or {}).get("vectors")
    if isinstance(vectors, dict) and "size" in vectors:
        return vectors["size"]
    return None  # named vectors or unknown layout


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
    if problem:
        print(f"ERROR: Qdrant not reachable at {base} after {args.wait}s: {problem}", file=sys.stderr)
        print("Start it with: docker compose -f docker/compose.storage.yml up -d qdrant", file=sys.stderr)
        return 3

    try:
        return setup_collections(base, args.check)
    except NoAnswer as e:
        print(f"ERROR: Qdrant at {base} stopped answering: {e}", file=sys.stderr)
        print("Collections that are not listed above may be missing. Look at `docker logs qdrant`, "
              "then run this again: it is safe to repeat.", file=sys.stderr)
        return 3


def setup_collections(base, check):
    rc = 0
    for name, description in COLLECTIONS:
        status, info = request("GET", f"{base}/collections/{name}")
        if status == 200:
            size = vector_size(info)
            if size not in (None, EMBEDDING_DIM):
                print(f"  MISMATCH {name}: vector size {size}, expected {EMBEDDING_DIM}")
                rc = 1
            else:
                points = ((info or {}).get("result") or {}).get("points_count")
                print(f"  ok       {name} ({points} points)")
        elif status != 404:
            print(f"  FAILED   {name}: GET returned {status} {info}")
            rc = 1
        elif check:
            print(f"  MISSING  {name}")
            rc = 1
        else:
            status, body = request("PUT", f"{base}/collections/{name}",
                                   {"vectors": {"size": EMBEDDING_DIM, "distance": DISTANCE}})
            if status == 200:
                print(f"  created  {name} - {description}")
            else:
                print(f"  FAILED   {name}: PUT returned {status} {body}")
                rc = 1

    if rc == 0:
        print("Qdrant collections: OK")
    elif check:
        print("Qdrant collections: missing or mismatched (run without --check to create)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
