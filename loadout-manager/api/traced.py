"""A text while it is redacted, remembering where each character came from.

Redaction rules rewrite a text one after another, each reading what the one
before left. A caller that wants to hide more than they do, by positions in the
text as it came, can then do so on their result: characters are only ever taken
out of it, so it never shows more than the rules alone would."""

import re
from itertools import groupby
from typing import Callable, Iterable, List, Optional, Tuple, Union

ADDED = -1      # the position of a character that a rule put in
STARS = -2      # of one of a "***" put in: it merges with what is hidden beside it
# A replacement in its parts: a mask, the "/••••••" of a masked URL, and the
# rest, cut after "://" so that a host stands alone.
_PARTS = re.compile(r"(\*\*\*|/?••••••|(?<=://))")


class Traced:
    """``text``, the position in the original of each character (``at``) and
    ``hidden``, 1 at each position of the original that is not to be shown."""

    def __init__(self, text: str, at: List[int], hidden: bytearray):
        self.text, self.at, self.hidden = text, at, hidden

    @classmethod
    def of(cls, text: str, hidden: bytearray) -> "Traced":
        return cls(text, list(range(len(text))), hidden)

    @classmethod
    def joined(cls, pieces: Iterable["Traced"]) -> "Traced":
        """``pieces`` one after another, of their originals one after another."""
        text: list = []
        at: list = []
        hidden = bytearray()
        for piece in pieces:
            text.append(piece.text)
            at += [p + len(hidden) if p >= 0 else p for p in piece.at]
            hidden += piece.hidden
        return cls("".join(text), at, hidden)

    def __getitem__(self, part: slice) -> "Traced":
        """str slicing."""
        return Traced(self.text[part], self.at[part], self.hidden)

    def __add__(self, added: str) -> "Traced":
        return Traced(self.text + added, self.at + [ADDED] * len(added), self.hidden)

    def replace(self, old: str, new: str) -> "Traced":
        """str.replace."""
        edits = []
        found = self.text.find(old)
        while found >= 0:
            edits.append((found, found + len(old), new))
            found = self.text.find(old, found + len(old))
        return self.edit(edits)

    def sub(self, pattern: "re.Pattern", repl: Union[str, Callable]) -> "Traced":
        """pattern.sub(repl, ...)."""
        return self.edit((m.start(), m.end(), repl(m) if callable(repl) else m.expand(repl))
                         for m in pattern.finditer(self.text))

    def edit(self, edits: Iterable[Tuple[int, int, str]]) -> "Traced":
        """With each (start, end, new) of ``edits``, in order and apart, done."""
        out: list = []
        at: list = []
        done = 0
        for start, end, new in edits:
            if end - start == len(new) and self.text.startswith(new, start):
                continue
            out += (self.text[done:start], new)
            at += self.at[done:start]
            at += self._positions(start, end, new)
            done = end
        if not out:
            return self
        out.append(self.text[done:])
        at += self.at[done:]
        return Traced("".join(out), at, self.hidden)

    def _positions(self, start: int, end: int, new: str) -> List[int]:
        """Those of ``new``, which replaces text[start:end]: what it keeps of
        that keeps its position."""
        if new == "***":
            return [STARS] * 3
        old, was = self.text[start:end], self.at[start:end]
        parts = [p for p in _PARTS.split(new) if p]
        out: list = []
        cursor = 0
        for i, part in enumerate(parts):
            if part == "***":
                out += [STARS] * 3
            elif part.endswith("••••••"):
                out += [ADDED] * len(part)
            else:
                host = i + 1 < len(parts) and parts[i + 1] == "/••••••"
                found = _find(old, part, cursor, host, i == len(parts) - 1)
                if found < 0:       # not a piece of the old: hidden if any of that is
                    hidden = (p for p in was if p >= 0 and self.hidden[p])
                    out += [next(hidden, ADDED)] * len(part)
                else:
                    out += was[found:found + len(part)]
                    cursor = found + len(part)
        return out

    def blank(self, gone: List[bool]) -> "Traced":
        """With "***" for each run of the characters ``gone`` is true for,
        together with any "***" beside it."""
        return self.edit((start, end, "***")
                         for masked, start, end in _runs(self.at, gone) if masked)

    def shown(self, limit: Optional[int] = None) -> str:
        """The text, or its first ``limit`` characters, without what is hidden:
        "***" for each run of it, together with any "***" beside it."""
        text, at = self.text[:limit], self.at[:limit]
        gone = [p >= 0 and bool(self.hidden[p]) for p in at]
        if True not in gone:
            return text
        return "".join("***" if masked else text[start:end]
                       for masked, start, end in _runs(at, gone))


def _runs(at: List[int], gone: List[bool]) -> Iterable[Tuple[bool, int, int]]:
    """(to be masked, start, end) of the stretches of a text: to be masked are
    those of ``gone`` characters and of "***" that hold a gone one."""
    for masked, run in groupby(range(len(at)), lambda i: gone[i] or at[i] == STARS):
        run = list(run)
        yield masked and any(gone[i] for i in run), run[0], run[-1] + 1


def _find(old: str, part: str, cursor: int, host: bool, last: bool) -> int:
    """Where ``part`` of a replacement comes from in ``old``, from ``cursor``."""
    if cursor == 0 and old[:len(part)].lower() == part.lower():
        return 0                                    # urlsplit lowercases a scheme
    if host:            # after the last "@" of the authority, not in the userinfo
        ends = re.compile(r"[/?#]").search(old, cursor)
        cursor = max(cursor, old.rfind("@", cursor, ends.start() if ends else len(old)) + 1)
    if last and old.endswith(part) and len(old) - len(part) >= cursor:
        return len(old) - len(part)
    return old.find(part, cursor)
