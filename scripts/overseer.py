#!/usr/bin/env python3
"""Command-line client for the OpenHands overseer (standard library only).

    set OVERSEER_TOKEN=<token from docker/.env>        (PowerShell: $env:OVERSEER_TOKEN = "...")
    python scripts/overseer.py submit "Add a --verbose flag to cli.py, with tests"
    python scripts/overseer.py list
    python scripts/overseer.py show <id> [--follow]
    python scripts/overseer.py say <id> "Use pytest, not unittest"
    python scripts/overseer.py stop <id>

Reviewing runs yourself (SUPERVISOR=external, the default):
    python scripts/overseer.py next <id>              # waits until a review is due, prints the digest
    python scripts/overseer.py decide <id> steer "Run the tests before finishing" --reason "skipped verification" --cursor <cursor>
    python scripts/overseer.py decide <id> done --reason "tests pass" --cursor <cursor> [--notes "..."]
`next` prints the cursor: it says which activity you reviewed, so that anything the agent did
since stays up for review. `stop` needs none.

OVERSEER_URL defaults to https://overseer.ai.local, the Caddy site in front of the
overseer (its port 3004 is bound to loopback on the workstation, #291). The client needs
the hosts entry for overseer.ai.local and must trust Caddy's internal CA, like a browser
on https://*.ai.local: either install root.crt in the system trust store, or point
OVERSEER_CA_FILE at a copy of it (on the workstation:
/data/caddy/certs/caddy/pki/authorities/local/root.crt). On the workstation itself,
OVERSEER_URL=http://localhost:3004 skips Caddy. The bearer token is sent either way.
"""

import argparse
import http.client
import json
import os
import socket
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DEFAULT_URL = "https://overseer.ai.local"
CA_HINT = ("the certificate is from Caddy's internal CA: trust its root.crt "
           "(/data/caddy/certs/caddy/pki/authorities/local/root.crt on the workstation) "
           "or set OVERSEER_CA_FILE to a copy of it")
POLL = 10       # seconds between the polls of --follow
GIVE_UP = 300   # seconds --follow goes on without an answer
MAYBE_APPLIED = "; the request may have been applied, check before repeating it"


class Unavailable(SystemExit):
    """No usable answer, but a later request may get one. Uncaught, it ends the client
    with its message and exit code 1; only --follow, which just reads, tries again."""


def base_url() -> str:
    return (os.environ.get("OVERSEER_URL", "").strip() or DEFAULT_URL).rstrip("/")


def ssl_context() -> ssl.SSLContext:
    """Verified TLS, always. OVERSEER_CA_FILE: a PEM file of extra CAs to trust (Caddy's
    internal root), on top of the system store, which is what a browser uses too."""
    ctx = ssl.create_default_context()
    cafile = os.environ.get("OVERSEER_CA_FILE")
    if cafile:
        ctx.load_verify_locations(cafile=cafile)
    return ctx


def check_url(url: str) -> None:
    """A URL that nothing can be sent to ends the client here, not as a lost connection."""
    try:
        u = urllib.parse.urlsplit(url)
        ok = (u.scheme in ("http", "https") and u.hostname and "@" not in u.netloc
              and u.port != 0  # reading .port raises ValueError for a bad one
              and all(c.isprintable() and not c.isspace() for c in url))
    except ValueError:
        ok = False
    if not ok:
        shown = "" if "@" in url else f", not {url!r}"  # no password on the screen
        sys.exit(one_line(f"OVERSEER_URL must be http:// or https:// with a host (and a valid port){shown}"))


def task_path(tid: str, rest: str = "") -> str:
    return f"/tasks/{urllib.parse.quote(tid, safe='')}{rest}"


def call(method: str, path: str, body: dict | None = None, timeout: float = 30):
    token = (os.environ.get("OVERSEER_TOKEN") or "").strip()  # a .env with CRLF ends leaves a \r
    if not token:
        sys.exit("Set OVERSEER_TOKEN to the OVERSEER_API_TOKEN value in docker/.env")
    if not (token.isascii() and token.isprintable()):
        sys.exit("OVERSEER_TOKEN has characters that cannot be sent; copy it again from docker/.env")
    url = base_url()
    check_url(url)
    req = urllib.request.Request(
        url + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        ctx = ssl_context() if url.startswith("https:") else None
    except (OSError, ssl.SSLError) as e:
        sys.exit(f"cannot load OVERSEER_CA_FILE: {e}")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode(errors="replace")
        except (OSError, http.client.HTTPException):
            detail = ""
        msg = one_line(f"{method} {path}: HTTP {e.code} {detail}")
        # 5xx: the overseer or Caddy in front of it has a bad moment. 401, 404 and the rest stay.
        if method == "POST" and e.code >= 500:  # Caddy: 502/504 when the connection behind it drops
            msg += MAYBE_APPLIED
        raise (Unavailable if e.code >= 500 or e.code in (408, 429) else SystemExit)(msg)
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            sys.exit(f"cannot reach {url}: {e.reason}; {CA_HINT}")
        msg = one_line(f"cannot reach {url}: {e.reason}")
        # Refused or an unknown name: nothing left here. A timeout or a reset may have.
        cut_off = (TimeoutError, socket.timeout, ConnectionResetError, ConnectionAbortedError,
                   BrokenPipeError, ssl.SSLEOFError)
        if method == "POST" and isinstance(e.reason, cut_off):
            msg += MAYBE_APPLIED
        raise Unavailable(msg)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        lost_answer(method, path, url, f"the answer is not JSON ({e})")
    except (http.client.InvalidURL, ValueError) as e:  # refused before it was sent
        sys.exit(one_line(f"{method} {path}: cannot send the request to {url} ({type(e).__name__})"))
    except (OSError, http.client.HTTPException) as e:  # cut off, timed out
        lost_answer(method, path, url, f"{type(e).__name__}: {e}")
    except KeyboardInterrupt:
        if method != "POST":
            raise
        print(f"Interrupted: {method} {path}{MAYBE_APPLIED}", file=sys.stderr)
        sys.exit(130)


def lost_answer(method: str, path: str, url: str, what: str):
    msg = one_line(f"{method} {path}: no usable answer from {url}: {what}")
    # Never sent again from here: it may have arrived.
    raise Unavailable(msg + (MAYBE_APPLIED if method == "POST" else ""))


def clean(text) -> str:
    """Text safe to print: agent output is part of what the API returns, so control
    and format characters (terminal escape sequences among them) are left out, except
    newline and tab."""
    return "".join(c for c in str(text) if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def one_line(text) -> str:
    return " ".join(clean(text).split())[:500]


def emit(text: str = "") -> None:
    print(clean(text))


def ts(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M:%S")


def day(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")


def print_decision(d: dict) -> None:
    line = f"  {ts(d['ts'])} [{d['source']}] {d['action']}"
    if d.get("reason"):
        line += f" — {d['reason']}"
    emit(line)
    if d.get("message") and d["action"] in ("steer", "escalated"):
        emit("      → " + d["message"].replace("\n", "\n        "))
    for flag in d.get("risk_flags") or []:
        emit(f"      ! {flag}")


def show(tid: str, follow: bool) -> None:
    seen = 0
    header = False
    lost = None  # when the first of the polls that are failing now failed
    while True:
        try:
            t = call("GET", task_path(tid))
        except Unavailable as e:
            if not follow:
                raise
            if lost is None:
                lost = time.monotonic()
                print(f"Connection lost ({e.code}); retrying.", file=sys.stderr)
            elif time.monotonic() - lost >= GIVE_UP:
                sys.exit(f"Gave up: no answer for {GIVE_UP // 60} minutes. Last error: {e.code}")
            time.sleep(POLL)
            continue
        if lost is not None:
            lost = None
            print("Connection restored.", file=sys.stderr)
        if not header:
            header = True
            emit(f"Task {t['id']} [{t['status']}]  conversations: {', '.join(t['conversations']) or '-'}")
            emit(f"  {t['task'][:300]}")
        for d in t["decisions"][seen:]:
            print_decision(d)
        seen = len(t["decisions"])
        if not follow or t["status"] in ("done", "stopped", "failed"):
            break
        time.sleep(POLL)
    if t["status"] in ("done", "stopped", "failed"):
        emit(f"\nOutcome: {t['status']} — {t.get('outcome') or ''}")
        if t.get("notes"):
            emit("\nSupervisor notes:\n" + t["notes"])
        if t.get("report"):
            emit("\n" + t["report"])


def next_review(tid: str, wait: int, as_json: bool) -> None:
    d = call("GET", task_path(tid, f"/digest?wait={wait}"), timeout=wait + 30)
    if as_json:
        print(json.dumps(d, indent=2))
        return
    if d["status"] != "running":
        emit(f"Task {tid} is {d['status']}: {d.get('outcome') or ''}")
        return
    due = "REVIEW DUE: " + "; ".join(d["due_reasons"]) if d["review_due"] else "no review due yet"
    emit(f"Task {tid} [{d['agent_state'] or '?'}] {d['elapsed_minutes']} min, "
         f"steers {d['steers_used']} used / {d['steers_left']} left — {due}")
    emit("\nTask:\n" + d["task"])
    if d["notes"]:
        emit("\nNotes:\n" + d["notes"])
    if d["risky"]:
        emit("\nFlagged commands:\n" + "\n".join(f"  ! {r}" for r in d["risky"]))
    emit("\nChanged files:\n" + ("\n".join(f"  {c}" for c in d["changed_files"]) or "  (none)"))
    emit("\nNew activity:\n" + d["log"])
    if d.get("log_stops_short"):  # an older overseer does not say
        emit("\nThis is not all of it. `decide ... continue` (or steer) shows the rest; `done` is not accepted yet.")
    emit(f"\nDecide with: --cursor {d['cursor']}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("task")
    s.add_argument("--repo", help="owner/name; needs a GitHub token saved in OpenHands")
    s.add_argument("--branch")
    s.add_argument("--follow", action="store_true")
    sub.add_parser("list")
    s = sub.add_parser("show")
    s.add_argument("id")
    s.add_argument("--follow", action="store_true")
    s = sub.add_parser("say")
    s.add_argument("id")
    s.add_argument("text")
    s = sub.add_parser("stop")
    s.add_argument("id")
    s = sub.add_parser("next", help="wait until a review is due, then print the digest")
    s.add_argument("id")
    s.add_argument("--wait", type=int, default=300, help="seconds to wait (max 300)")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("decide", help="continue | steer | stop | done")
    s.add_argument("id")
    s.add_argument("action", choices=["continue", "steer", "stop", "done"])
    s.add_argument("message", nargs="?", default="", help="message to the agent (steer)")
    s.add_argument("--reason", required=True)
    s.add_argument("--notes", default="", help="replace the running notes")
    s.add_argument("--cursor", help="from the digest you reviewed; required unless you stop the run")
    a = p.parse_args()
    if a.cmd == "decide" and a.action != "stop" and not a.cursor:
        p.error("decide needs the --cursor that `next` printed (except for stop)")

    try:
        run(a)
    except UnicodeError:  # this console cannot print it: not the server's fault
        raise
    except (LookupError, TypeError, AttributeError, ValueError, OverflowError) as e:
        sys.exit(one_line(f"Unexpected answer from {base_url()}, this does not look like the overseer "
                          f"({type(e).__name__}: {e})"))


def run(a: argparse.Namespace) -> None:
    if a.cmd == "submit":
        tid = call("POST", "/tasks", {"task": a.task, "repository": a.repo, "branch": a.branch})["id"]
        print(f"Submitted task {tid}")
        if a.follow:
            show(tid, True)
    elif a.cmd == "list":
        tasks = call("GET", "/tasks")
        if not isinstance(tasks, list):
            raise TypeError("no list of tasks")
        for t in tasks:
            esc = " (escalated)" if t["escalated"] else ""
            emit(f"{t['id']}  {t['status']:<8}{esc}  reviews={t['reviews']} steers={t['steers']}  "
                 f"{day(t['created'])}  {t['task'][:70]}")
    elif a.cmd == "show":
        show(a.id, a.follow)
    elif a.cmd == "say":
        if call("POST", task_path(a.id, "/message"), {"text": a.text})["sent"]:
            print("Sent.")
    elif a.cmd == "stop":
        print("Stopping." if call("POST", task_path(a.id, "/stop"))["stopping"] else "Not running.")
    elif a.cmd == "next":
        next_review(a.id, min(max(a.wait, 0), 300), a.json)
    elif a.cmd == "decide":
        r = call("POST", task_path(a.id, "/decision"),
                 {"action": a.action, "reason": a.reason, "message": a.message, "notes": a.notes,
                  "cursor": a.cursor})
        print(f"Applied {r['applied']}." + (" The run has ended." if r["ended"] else ""))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
