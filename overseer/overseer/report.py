"""The report a task ends with: what the overseer knows by itself, and what the workspace
shows as changed.

The changes are read before the conversation is stopped. OpenHands 0.59 stops the sandbox
with it, and a git call made afterwards fails or starts that sandbox again. It runs one
action at a time, so while the agent's command runs the git call waits behind it: for an
agent that is stopped while busy, the list read for an earlier review is all there is."""

import asyncio
import difflib
from dataclasses import dataclass, field

from .digest import mask_private_keys, one_line, redact

REPORT_CHARS = 40000         # diffs beyond this are left out
REPORT_FILES = 500           # files listed by name
LIST_CHARS = 20_000          # ... and no more of them than fill this
NAME_CHARS = 200             # a longer file name is shortened
REASON_CHARS = 2000          # so is a longer reason, of the end or of the last review
NOTES_CHARS = 10_000         # ... and longer notes
REPORT_STEERS = 8            # reasons of the last steers
DIFF_SOURCE_CHARS = 400_000  # both sides of a file together: larger ones are not compared
DIFF_THREAD_CHARS = 20_000   # larger ones are compared off the event loop
DIFF_ERRORS = 3              # diffs that failed in a row: no more are asked for
UNREAD = "(could not be read)"
OLDER_LIST = "Older list, from the last review; it may be out of date:"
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
    stale: str = ""      # why it could not be read again: what is here is older


def shorten(text: str, limit: int) -> str:
    """`text`, or its start and end with how much is left out said in between."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return f"{text[:head]}[... {len(text) - limit} characters left out ...]{text[head - limit:]}"


def file_line(change: dict) -> str:
    # One line each, whatever characters a file name holds; masked before that too
    return redact(one_line(f"{change.get('status', '?')} {redact(change.get('path', ''))}"))


def file_list(files: list[dict]) -> list[str]:
    """The report's lines of changed files: bounded, however many and long the names are."""
    lines, used = [], 0
    for change in files[:REPORT_FILES]:
        line = f"- {shorten(file_line(change), NAME_CHARS)}"
        used += len(line) + 1
        if used > LIST_CHARS:
            break
        lines.append(line)
    if len(files) > len(lines):
        lines.append(f"and {len(files) - len(lines)} more")
    return lines


def _block(shown: str, text: str) -> str:
    return f"\n## {shown}\n```diff\n{text}\n```"


def _blank(line: str, sign: int) -> str:
    """`line` as [redacted] behind its first `sign` characters and its indentation."""
    body = line.splitlines()[0]
    rest = body[sign:].lstrip(" \t")
    return f"{body[:len(body) - len(rest)]}[redacted]{line[len(body):]}" if rest else line


def _most_hidden(text: str, one: str, other: str, sign: int = 0) -> str:
    """What is printed for `text`, given two masked forms of it. If both change it, and not
    alike, each of its lines is blanked."""
    if other in (text, one):
        return one
    if one == text:
        return other
    return "".join(_blank(line, sign) for line in text.splitlines(keepends=True))


def _hidden_by_file(*sides: str) -> dict[str, str]:
    """What masking each side whole changes: the text of a line, without the space around
    it, to what is printed in its place wherever it stands."""
    hidden: dict[str, str] = {}
    for side in sides:
        # Behind a line of its own, so that the first line is masked like any other
        for line, masked in zip(side.split("\n"), redact("\n" + side)[1:].split("\n"), strict=True):
            if masked == line:
                continue
            parts, shown = line.splitlines(), masked.splitlines()
            if len(parts) != len(shown):  # which is which is not known: all of them go
                shown = ["[redacted]"] * len(parts)
            for part, to in zip(parts, shown):
                text, to = part.strip(), to.strip()
                if text and to != text:
                    hidden[text] = _most_hidden(text, hidden.get(text, text), to)
    return hidden


def _diff_text(diff: dict, shown: str) -> str:
    original, modified = diff.get("original") or "", diff.get("modified") or ""
    if len(original) + len(modified) > DIFF_SOURCE_CHARS:
        return "(too large to compare here)"
    original, modified = mask_private_keys(original, modified)
    lines = list(difflib.unified_diff(
        original.splitlines(keepends=True), modified.splitlines(keepends=True),
        fromfile=f"a/{shown}", tofile=f"b/{shown}"))
    hidden = _hidden_by_file(original, modified)

    def as_in_its_file(line: str) -> str:
        text = line[1:].strip()
        return line[:1] + line[1:].replace(text, hidden[text], 1) if text in hidden else line

    # The diff as it is, masked as a text, and with what each whole file has masked. All three
    # have the same number of "\n"; if not, strict= raises and the diff is left out.
    forms = "".join(lines), redact("".join(lines)), "".join(map(as_in_its_file, lines))
    return "\n".join(_most_hidden(*line, sign=1) for line in zip(*(f.split("\n") for f in forms), strict=True))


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
            shown = shorten(redact(one_line(redact(path))), NAME_CHARS)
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
        used += len(_block(shown, text))
        if used > REPORT_CHARS:
            got.full = True
            return


def _storable(text: str) -> str:
    """A lone surrogate, which JSON allows, is not UTF-8: it cannot be stored or sent."""
    return text.encode("utf-8", "replace").decode()


def short_report(tid: str, status: str, reason: str, why: str) -> str:
    return _storable(f"# Task {tid}: {status}\n\n{shorten(redact(reason), REASON_CHARS)}\n\n{why}")


def compose(tid: str, status: str, reason: str, task: dict, records: list[dict], max_steers: int,
            flagged: list[str] | None, flags_note: str, changes: Changes | None, unread: str,
            older: list[str] | None) -> str:
    """`task` is its row as the run ends, `records` are its decisions. `flagged` is None if the
    events were not read; `unread` says why there are no `changes`, and `older` is then the
    list an earlier review was given (file_list), if one was."""
    ours = [r for r in records if r["source"] in ("supervisor", "operator")]
    reviews = [r for r in ours if r["action"] in _ANSWERS or (r["action"] == "discarded" and r["notes"])]
    last = reviews[-1] if reviews else None
    # The notes of the last answer: for `done` and `stop` they are not on the task yet.
    notes = shorten(redact((last and last["notes"]) or task["notes"]), NOTES_CHARS)
    # Redacted piece by piece: a cut-off private key in one must not blank the next. And
    # before it is shortened: a secret cut in two would not be recognised.
    parts = [f"# Task {tid}: {status}", "", shorten(redact(reason), REASON_CHARS), "",
             "## Supervisor notes", notes or "(none)", "", "## Last review",
             f"{last['source']}, {last['action']}: {shorten(one_line(redact(last['reason'])), REASON_CHARS)}"
             if last else "(none)",
             "", "## Steers", f"{task['steers']} of {max_steers} sent"]
    # What was decided; one that hit the limit or did not get through is not among those sent.
    steers = [r for r in ours if r["action"] == "steer"]
    parts += [f"- decided: {shorten(one_line(redact(r['reason'])), 300)}" for r in steers[-REPORT_STEERS:]]
    parts += ["", "## Flagged commands"]
    if flagged is None:
        parts.append("(could not be read: the run ended before its events were read)")
    else:
        parts += [f"- {f}" for f in flagged] or ["(none seen)"]
        if flags_note:
            parts.append(flags_note)

    files = changes.files if changes else None
    parts += ["", "## Changed files"]
    if files is None:  # never shown as "(none)"; what is older is said to be so
        parts.append(f"(could not be read: {(changes and changes.why) or unread})")
        if older is not None:
            parts.append(OLDER_LIST)
            parts += older or ["(it was empty then)"]
    else:
        if changes.stale:
            parts += [f"(could not be read: {changes.stale})", "Older, read at an earlier try to stop it; "
                      "the list and the diffs below may be out of date:"]
        parts += file_list(files) or ["(it was empty then)" if changes.stale else "(none)"]

    used = 0  # the diffs have their own room, whatever the rest of the report takes
    for shown, text in changes.diffs if changes else []:
        block = _block(shown, text)
        if used + len(block) > REPORT_CHARS:
            parts.append(f"\n(diffs truncated at {REPORT_CHARS} characters)")
            break
        parts.append(block)
        used += len(block)
    else:
        if files is not None and not changes.full and len(changes.diffs) < len(files):
            parts.append(f"\n({len(files) - len(changes.diffs)} of {len(files)} diffs could not be read)")
    return _storable("\n".join(parts))
