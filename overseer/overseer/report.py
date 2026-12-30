"""The report a task ends with: what the overseer knows by itself, and what the workspace
shows as changed.

The changes are read before the conversation is stopped. OpenHands 0.59 stops the sandbox
with it, and a git call made afterwards fails or starts that sandbox again."""

import asyncio
import difflib
from dataclasses import dataclass, field

from .digest import mask_private_keys, one_line, redact

REPORT_CHARS = 40000         # diffs beyond this are left out
REPORT_FILES = 500           # files listed by name
REPORT_STEERS = 8            # reasons of the last steers
DIFF_SOURCE_CHARS = 400_000  # both sides of a file together: larger ones are not compared
DIFF_THREAD_CHARS = 20_000   # larger ones are compared off the event loop
DIFF_ERRORS = 3              # diffs that failed in a row: no more are asked for
UNREAD = "(could not be read)"
# Records of a decision a reviewer gave. A `discarded` one counts if it has notes.
_ANSWERS = ("continue", "steer", "done", "stop", "escalate")


@dataclass
class Changes:
    """What has been read of a conversation's changes; filled piece by piece."""
    cid: str
    files: list[dict] | None = None  # None: the list was not read
    diffs: list[tuple[str, str]] = field(default_factory=list)  # (path as shown, diff)
    why: str = ""        # why there is no list
    full: bool = False   # the diffs fill a report: the rest was not asked for
    final: bool = False  # the conversation is stopped: it is not asked again


def file_line(change: dict) -> str:
    # one line each, whatever characters a file name holds
    return redact(one_line(f"{change.get('status', '?')} {change.get('path', '')}"))


def _diff_text(diff: dict, shown: str) -> str:
    original, modified = diff.get("original") or "", diff.get("modified") or ""
    if len(original) + len(modified) > DIFF_SOURCE_CHARS:
        return "(too large to compare here)"
    original, modified = mask_private_keys(original, modified)
    return redact("".join(difflib.unified_diff(
        original.splitlines(keepends=True), modified.splitlines(keepends=True),
        fromfile=f"a/{shown}", tofile=f"b/{shown}")))


async def read_changes(oh, got: Changes) -> None:
    """Read the list of changed files, then the diffs, into `got`. Raises nothing but a
    cancellation, so that what was read before a time limit stays."""
    try:
        files = await oh.git_changes(got.cid)
    except Exception as e:  # noqa: BLE001
        got.why = type(e).__name__
        return
    if files is None:
        got.why = "OpenHands answered with an error"
        return
    got.files = files
    used = failed = 0
    for change in files:
        try:
            path = change.get("path", "")  # as OpenHands knows it: for git_diff only
            shown = redact(one_line(path))
            diff = await oh.git_diff(got.cid, path)
            if len(diff.get("original") or "") + len(diff.get("modified") or "") > DIFF_THREAD_CHARS:
                text = await asyncio.to_thread(_diff_text, diff, shown)  # the time limit holds meanwhile
            else:
                text = _diff_text(diff, shown)
        except Exception:  # noqa: BLE001
            failed += 1
            if failed >= DIFF_ERRORS:
                return
            continue
        failed = 0
        got.diffs.append((shown, text))
        used += len(text)
        if used > REPORT_CHARS:
            got.full = True
            return


def _storable(text: str) -> str:
    """A lone surrogate, which JSON allows, is not UTF-8: it cannot be stored or sent."""
    return text.encode("utf-8", "replace").decode()


def short_report(tid: str, status: str, reason: str, why: str) -> str:
    return _storable(f"# Task {tid}: {status}\n\n{redact(reason)}\n\n{why}")


def compose(tid: str, status: str, reason: str, task: dict, records: list[dict], max_steers: int,
            flagged: list[str] | None, flags_note: str, changes: Changes | None, unread: str) -> str:
    """`task` is its row as the run ends, `records` are its decisions. `flagged` is None if the
    events were not read; `unread` says why there are no `changes`."""
    ours = [r for r in records if r["source"] in ("supervisor", "operator")]
    reviews = [r for r in ours if r["action"] in _ANSWERS or (r["action"] == "discarded" and r["notes"])]
    last = reviews[-1] if reviews else None
    # The notes of the last answer: for `done` and `stop` they are not on the task yet.
    notes = redact((last and last["notes"]) or task["notes"])
    # Redacted piece by piece: a cut-off private key in one must not blank the next.
    parts = [f"# Task {tid}: {status}", "", redact(reason), "", "## Supervisor notes", notes or "(none)", "",
             "## Last review",
             f"{last['source']}, {last['action']}: {one_line(redact(last['reason']))}" if last else "(none)",
             "", "## Steers", f"{task['steers']} of {max_steers} sent"]
    # What was decided; one that hit the limit or did not get through is not among those sent.
    steers = [r for r in ours if r["action"] == "steer"]
    parts += [f"- decided: {one_line(redact(r['reason']))[:300]}" for r in steers[-REPORT_STEERS:]]
    parts += ["", "## Flagged commands"]
    if flagged is None:
        parts.append("(could not be read: the run ended before its events were read)")
    else:
        parts += [f"- {f}" for f in flagged] or ["(none seen)"]
        if flags_note:
            parts.append(flags_note)

    files = changes.files if changes else None
    listing = ["", "## Changed files"]
    if files is None:
        listing.append(f"(could not be read: {(changes and changes.why) or unread})")
    else:
        listing += [f"- {file_line(c)}" for c in files[:REPORT_FILES]] or ["(none)"]
        if len(files) > REPORT_FILES:
            listing.append(f"and {len(files) - REPORT_FILES} more")
    parts += listing

    used = sum(len(p) for p in [reason, notes, *listing])
    for shown, text in changes.diffs if changes else []:
        if used + len(text) > REPORT_CHARS:
            parts.append(f"\n(diffs truncated at {REPORT_CHARS} characters)")
            break
        parts += ["", f"## {shown}", "```diff", text, "```"]
        used += len(text)
    else:
        if files is not None and not changes.full and len(changes.diffs) < len(files):
            parts.append(f"\n({len(files) - len(changes.diffs)} of {len(files)} diffs could not be read)")
    return _storable("\n".join(parts))
