"""Read and update docker/.env without disturbing anything else in it.

Which lines are assignments follows scripts/lib/env-file.sh, the reader of the
host scripts: a UTF-8 BOM at the start of the file is not part of the first
name, and a line inside a quoted value over several lines is not an assignment.
The values are compose's (read_env), except where the API has to agree with the
host scripts rather than compose (shell_value).
"""

import contextlib
import errno
import logging
import math
import os
import re
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "$": "$"}
_QUOTED = {'"': re.compile(r'"((?:\\.|[^"\\])*)"', re.S),
           "'": re.compile(r"'((?:\\.|[^'\\])*)'", re.S)}


# Go's unicode.IsSpace, which compose trims an unquoted value's end with; str.strip()
# also takes \x1c-\x1f, which compose keeps.
_GO_SPACE = ("\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
             "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000")
# what compose skips after the separator (and allows inside a name, the space excepted)
_GAP_CHARS = "\t\v\f\r \x85\xa0"


# _GO_SPACE as shell_value sees it: the bytes of each, read as latin-1
_BYTE_SPACES = tuple(c.encode().decode("latin-1") for c in _GO_SPACE)


def _byte_rstrip(value: str) -> str:
    """``value`` without the _BYTE_SPACES at its end. A regex for that is tried from
    every position, which takes quadratic time on a long run of spaces."""
    end = len(value)
    while size := next((len(s) for s in _BYTE_SPACES if value.endswith(s, 0, end)), 0):
        end -= size
    return value[:end]


def _value(raw: str) -> str:
    """The value compose takes from the text after ``=``: matching quotes
    removed, ``$$`` and (in double quotes) backslash escapes resolved, and a
    `` #`` comment dropped from an unquoted value. ``${VAR}`` is left as written."""
    raw = raw.lstrip(_GAP_CHARS)
    quote = raw[:1]
    if quote in _QUOTED:
        m = _QUOTED[quote].match(raw)
        if m is None:
            return raw  # unterminated; compose refuses such a file
        if quote == "'":
            return m.group(1).replace("\\'", "'")
        return re.sub(r"\\(.)|\$\$",
                      lambda e: "$" if e.group(1) is None else _ESCAPES.get(e.group(1), e.group(0)),
                      m.group(1))
    comment = raw.find(" #")     # a leading '#' is part of the value
    if comment >= 0:
        raw = raw[:comment]
    return raw.rstrip(_GO_SPACE).replace("$$", "$")


_BOM = "\ufeff"
_WS = r"[ \t\r\f]"        # after `export`: compose takes a \v there as part of the name
_GAP = f"[{_GAP_CHARS}]"
_LEAD = f"[{_GO_SPACE.replace(chr(10), '')}]"      # before a statement
# A name as compose takes it: letters and numbers of any script, `_.-[]`, and inside
# it any whitespace it skips but a space (checked with `docker compose config`, v5.8.1).
_NAME_CHAR = r"[\w.\[\]-]"
_NAME = rf"{_NAME_CHAR}+(?:[\t\v\f\r\x85\xa0]+{_NAME_CHAR}+)*"


def _assign_pattern(lead: str, name: str, gap: str) -> "re.Pattern[str]":
    """The start of an assignment, up to its value; group 1 is the name. `KEY: value`
    is one to compose too. `export` is followed by no \\v or non-ASCII space. The
    leading whitespace is never given back to the name (bytes: a name takes any)."""
    return re.compile(rf"{lead}*(?!{lead})(?:export[ \t\f\r]{gap}*)?({name}){gap}*[=:]{gap}*")


_ASSIGN = _assign_pattern(_LEAD, _NAME, _GAP)
# The same as env-file.sh has them (_ENV_GAP, _ENV_SPACE and the name of
# _env_file_line), for bytes read as latin-1 (shell_value).
_BYTE_GAP = r"(?:[ \t\n\v\f\r]|\xc2[\x85\xa0])"
_BYTE_SPACE = (rf"(?:{_BYTE_GAP}|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]"
               r"|\xe2\x81\x9f|\xe3\x80\x80)")
_BYTE_NAME_CHAR = r"(?:[A-Za-z0-9_.\[\]-]|[\x80-\xc1\xc3-\xff]|\xc2[\x80-\x84\x86-\x9f\xa1-\xff])"
_ASSIGN_BYTES = _assign_pattern(
    _BYTE_SPACE, rf"{_BYTE_NAME_CHAR}+(?:(?:[\t\v\f\r]|\xc2[\x85\xa0])+{_BYTE_NAME_CHAR}+)*",
    _BYTE_GAP)
# the rest of a quoted value: up to the first quote no backslash escapes
_CLOSING = {q: re.compile(rf"(?:\\.|[^{q}\\])*{q}", re.S) for q in "\"'"}
# what compose accepts after a closing quote: nothing, a comment or the next
# statement (NAME, NAME=..., NAME: ...). It rejects the file for anything else.
_AFTER_QUOTE = re.compile(
    rf"{_LEAD}*(?:#.*|(?:export{_WS}{_GAP}*)?{_NAME}{_GAP}*(?:[=:].*)?)?")
_EXPORT = re.compile(rf"^export{_WS}{_GAP}*")
# What compose accepts where a statement starts: nothing, a comment, or a name
# alone or followed by `=` or `:`. It rejects the file for anything else.
_STATEMENT = re.compile(
    rf"{_LEAD}*(?:#.*|(?:export{_WS}{_GAP}*)?{_NAME}{_GAP}*(?:[=:].*)?)?")
_BARE_EXPORT = re.compile(r"\s*export\s+")          # "key cannot be empty"
# What compose substitutes in a value: `$NAME` and `${...}`. `$$` is a literal
# `$`, and between double quotes so is `\$`.
_REFERENCE_QUOTED = re.compile(r"\\.|\$\$|(\$)(?=[A-Za-z_{])", re.S)
_REFERENCE_PLAIN = re.compile(r"\$\$|(\$)(?=[A-Za-z_{])")
# a `${` compose can read: a name, then `}` or an operator with a `}` further on
_BRACED = re.compile(r"\$\{[A-Za-z_]\w*(?:\}|:?[-?+](?=[^\n]*\}))", re.ASCII)


def _single_quotable(value: str) -> bool:
    """Whether ``'value'`` is read as ``value``: no `'` in it, and no odd number of
    backslashes at its end, which would escape the closing quote."""
    return "'" not in value and (len(value) - len(value.rstrip("\\"))) % 2 == 0


def literal(value: str) -> str:
    """What to write after ``KEY=`` so that compose takes ``value`` as it is: a
    ``$`` in it is no variable and `` #`` starts no comment. A value with neither is
    returned unchanged, and so is one already in single quotes: compose drops
    quotes and blanks around those, as it always has.

    Single quotes where they can be used, since env-file.sh reads that too. Else
    double quotes with escapes, which compose and read_env() resolve and the host
    scripts do not."""
    if "$" not in value and " #" not in value:
        return value
    value = value.strip(" \t")
    if len(value) > 1 and value[0] == value[-1] == "'" and _single_quotable(value[1:-1]):
        return value
    if _single_quotable(value):
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def read_back(value: str) -> str:
    """What read_env() gives for a key written as ``literal(value)``."""
    return _pair(f"KEY={literal(value)}")[1]


def control_character(value: str) -> Optional[str]:
    """The kind of control character ``value`` holds, in words, or None. A tab is
    not counted: compose and the host scripts keep it."""
    for char in value:
        if char != "\t" and unicodedata.category(char) == "Cc":
            if char in "\r\n":
                return "a line break"
            return {"\0": "a NUL character", "\x1b": "an escape character"}.get(
                char, f"a control character (U+{ord(char):04X})")
    return None


def escapes_control_character(value: str) -> bool:
    """Whether compose reads a control character in ``literal(value)`` that is not
    in ``value`` itself: a backslash escape between double quotes."""
    if control_character(read_back(value)):
        return True
    # the escapes compose resolves and read_env() keeps as written
    quoted = _QUOTED['"'].match(literal(value).lstrip(_GAP_CHARS))
    return bool(quoted) and bool(_UNREAD_ESCAPES.intersection(re.findall(r"\\(.)", quoted[1], re.S)))


def _key_pattern(key: str) -> "re.Pattern[str]":
    """env_file_key_pattern in env-file.sh: the start of a line that assigns
    ``key``, up to and including the ``=``; group 1 is what precedes the key."""
    return re.compile(rf"^({_LEAD}*(?:export{_WS}{_GAP}*)?){re.escape(key)}{_GAP}*=")


def _byte_key_pattern(key: str) -> "re.Pattern[str]":
    """_key_pattern for bytes read as latin-1 (shell_value)."""
    return re.compile(rf"^({_BYTE_SPACE}*(?:export[ \t\f\r]{_BYTE_GAP}*)?)"
                      rf"{re.escape(key)}{_BYTE_GAP}*=")


class _Entry(NamedTuple):
    first: int                  # index of the line it starts on
    last: int                   # and ends on: later only for a multi-line quoted value
    names: Tuple[str, ...]      # the names it assigns; the first one starts the line


class _Parsed(NamedTuple):
    entries: List[_Entry]
    # why compose rejects the file, if a quote is why: (name, line index its
    # value opens on) for one never closed; the same plus the index of the
    # closing line for text compose cannot read after it
    unterminated: Optional[Tuple[str, int]]
    junk: Optional[Tuple[str, int, int]]


def _entries(lines: List[str], pattern: "re.Pattern[str]" = _ASSIGN) -> _Parsed:
    """The lines grouped as compose reads them (_env_file_line in env-file.sh).
    A quote that is never closed hides nothing."""
    entries: List[_Entry] = []
    unterminated = junk = None
    i = 0
    while i < len(lines):
        names, end, rest = [], i, lines[i]
        while True:
            assign = pattern.match(rest)
            if not assign:
                break
            names.append(assign.group(1))
            rest = rest[assign.end():]
            quote = rest[:1]
            if unterminated or quote not in _CLOSING:
                break
            opened, rest = end, rest[1:]
            closing = _CLOSING[quote].match(rest)
            while not closing and end + 1 < len(lines):
                end += 1
                closing = _CLOSING[quote].match(lines[end])
                rest = lines[end]
            if not closing:
                unterminated, end = (names[-1], opened), i
                break
            rest = rest[closing.end():]     # compose reads on after a closing quote
            if not junk and not _AFTER_QUOTE.fullmatch(rest):
                junk = (names[-1], opened, end)
        entries.append(_Entry(i, end, tuple(names)))
        i = end + 1
    return _Parsed(entries, unterminated, junk)


def _references(statement: str) -> Iterator[Tuple[str, str, int]]:
    """(name, value, offset of the ``$``) of every variable compose substitutes in
    ``statement`` (the lines of one entry). Single quotes keep a value literal."""
    rest = statement
    while assign := _ASSIGN.match(rest):
        name, rest = assign.group(1), rest[assign.end():]
        quote = rest[:1]
        if quote in _CLOSING:
            closing = _CLOSING[quote].match(rest, 1)
            if not closing:
                return
            value, rest = rest[1:closing.end() - 1], rest[closing.end():]
            pattern = _REFERENCE_QUOTED if quote == '"' else None
        else:
            comment = rest.find(" #", 1)
            value, rest = rest[:comment] if comment > 0 else rest, ""
            pattern = _REFERENCE_PLAIN
        if pattern:
            for m in pattern.finditer(value):
                if m.group(1):
                    yield name, value, m.start()


def _check_readable(lines: List[str], entries: List[_Entry]) -> None:
    """EnvFileError for the first line, quotes apart (_entries), that makes compose
    reject the file. The message never quotes the line: it may be a pasted secret."""
    for entry in entries:
        line, at = lines[entry.first], entry.first + 1
        ending = "\n" if entry.first < len(lines) - 1 else ""
        if not _STATEMENT.fullmatch(line) or _BARE_EXPORT.fullmatch(line + ending):
            raise EnvFileError(
                f"docker/.env line {at}: compose cannot read this line (a space or another "
                f"character a name cannot have, or no name), so it rejects the file. Fix the "
                f"line or make it a comment; nothing was written.")
        for name, value, pos in _references("\n".join(lines[entry.first:entry.last + 1])):
            if value.startswith("${", pos) and not _BRACED.match(value, pos):
                raise EnvFileError(
                    f"docker/.env line {at}: the value of {name} has a `${{` that compose "
                    f"cannot read, so it rejects the file. Write `$$` for a literal `$`; "
                    f"nothing was written.")


def _assignment(path: Path, key: str) -> Optional[Tuple[int, str]]:
    """(line number, text) of the statement compose takes ``key`` from, else None."""
    if not path.exists():
        return None
    lines = read_text(path).removeprefix(_BOM).split("\n")
    for entry in reversed(_entries(lines).entries):
        if key in entry.names:
            return entry.first + 1, "\n".join(lines[entry.first:entry.last + 1])
    return None


def _assigned(statement: str) -> Iterator[Tuple[str, str]]:
    """(name, value as written, quotes included) of every assignment in
    ``statement`` (the lines of one entry), up to a quote that is never closed."""
    rest = statement
    while assign := _ASSIGN.match(rest):
        name, rest = assign.group(1), rest[assign.end():]
        quote = rest[:1]
        end = len(rest)     # an unquoted value takes the rest of its line
        if quote in _CLOSING:
            closing = _CLOSING[quote].match(rest, 1)
            if not closing:
                return
            end = closing.end()
        yield name, rest[:end]
        rest = rest[end:]


def compose_value(path: Path, key: str) -> Optional[str]:
    """The value compose takes for ``key``, else None. Unlike read_env() it follows
    `KEY: value`, a second assignment on a line and a value over several lines.
    ``${VAR}`` and the escapes of escape_line() are left as written: a caller that
    needs the exact value asks reference_line() and escape_line() too."""
    found = _assignment(path, key)
    if not found:
        return None
    values = [raw for name, raw in _assigned(found[1]) if name == key]
    return _value(values[-1]) if values else None


def reference_line(path: Path, key: str) -> Optional[int]:
    """The line of the assignment compose takes for ``key`` if that value refers to
    a variable, which read_env() returns as written; else None."""
    found = _assignment(path, key)
    if found and any(name == key for name, _, _ in _references(found[1])):
        return found[0]
    return None


# The escapes compose resolves between double quotes and _value() leaves as
# written: BEL, backspace, form feed, vertical tab and octal `\0...`.
_UNREAD_ESCAPES = frozenset("abfv0")


def escape_line(path: Path, key: str) -> Optional[int]:
    """The line of the assignment compose takes for ``key`` if that value is in
    double quotes and has an escape _value() does not resolve; else None."""
    found = _assignment(path, key)
    if not found:
        return None
    line, statement = found
    for name, raw in _assigned(statement):
        # in pairs, so the `a` of `\\a` is no escape
        if (name == key and raw.startswith('"')
                and _UNREAD_ESCAPES.intersection(re.findall(r"\\(.)", raw[1:-1], re.S))):
            return line
    return None


def read_text(path: Path) -> str:
    """The file as it is on disk, line endings and BOM included."""
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def read_env(path: Path) -> Dict[str, str]:
    """KEY=value pairs from a .env file, as compose reads them (the last line
    for a key wins); {} when it does not exist. Any other failure to read it
    raises: api/access.py fails closed on that, so "cannot tell" must never
    come out as "missing" (Path.exists() does that from Python 3.14 on).

    As in env-file.sh, only the first line of a value over several lines is
    returned (opening quote included), and a second assignment on a line
    (``A="x" B=y``) is not read, although compose takes it."""
    try:
        text = read_text(path)
    except FileNotFoundError:
        return {}
    env = {}
    lines = text.removeprefix(_BOM).split("\n")
    for entry in _entries(lines).entries:
        pair = _pair(lines[entry.first])
        if pair:
            env[pair[0]] = pair[1]
    return env


def shell_value(path: Path, key: str) -> str:
    """The value of ``key`` as the host scripts read it: what env_file_value in
    env-file.sh prints. Not compose's (read_env): a quoted value ends at the
    first quote of its kind, and no escape or ``$$`` is resolved. "" for a
    missing key or a path that is not a file; raises OSError for a file that
    cannot be read. Bytes that are not UTF-8 do not stop the read.

    The shell works on bytes, so this does too (latin-1: a character each) until
    the value is done. NULs go as they do there: bash's `read`, which follows the
    quoted values, drops them, sed matches the key on the line as it is, and
    `$(...)` drops them from the value."""
    if not path.is_file():
        return ""
    assigns = _byte_key_pattern(key)
    value = ""
    bom = _BOM.encode().decode("latin-1")
    lines = path.read_bytes().decode("latin-1").split("\n")
    scanned = [line.replace("\0", "") for line in lines]
    lines[0], scanned[0] = lines[0].removeprefix(bom), scanned[0].removeprefix(bom)
    for entry in _entries(scanned, _ASSIGN_BYTES).entries:
        m = assigns.match(lines[entry.first])
        if m:
            value = lines[entry.first][m.end():]
    value = value.replace("\0", "").removesuffix("\r")
    value = re.sub(rf"^{_BYTE_GAP}+", "", value)
    quote = value[:1]
    if quote in _QUOTED and quote in value[1:]:
        value = value[1:value.index(quote, 1)]
    else:
        value = _byte_rstrip(value.split(" #", 1)[0])
    return value.encode("latin-1").decode("utf-8", errors="replace")


def _pair(line: str) -> Optional[Tuple[str, str]]:
    """(key, value) of a line that reads as ``KEY=value``, else None."""
    line = line.strip(_GO_SPACE)
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, value = line.split("=", 1)
    return _EXPORT.sub("", key.strip(_GO_SPACE)), _value(value)


def every_assignment(path: Path) -> List[Tuple[str, str]]:
    """(key, value) of every line that reads as ``KEY=value``, superseded ones
    and those inside a quoted value included: more than compose takes, so for
    redaction only. A forgotten closing quote swallows the lines below it, and
    compose quotes them when it rejects the file. Each value comes in every form
    output may quote it in (_redaction_pairs)."""
    if not path.exists():
        return []
    text = read_text(path).removeprefix(_BOM)
    lines = dict.fromkeys(text.splitlines() + text.split("\n"))
    return list(dict.fromkeys(pair for line in lines for pair in _redaction_pairs(line)))


def _redaction_pairs(line: str) -> Iterator[Tuple[str, str]]:
    """(key, value) of a line in every form to redact: as compose resolves it, as
    written, and both without the Unicode spaces (and \\x1c-\\x1f) at their ends,
    which compose may keep and output may not."""
    pair = _pair(line)
    if not pair:
        return
    raw = line.strip(_GO_SPACE).split("=", 1)[1].strip(" \t\r")
    yield from _forms(pair[0], (pair[1], raw, _value(raw.strip())))


def _forms(key: str, values: Iterable[str]) -> Iterator[Tuple[str, str]]:
    """``values`` of ``key`` and each without the whitespace at its ends; none that
    is only whitespace."""
    for value in values:
        for form in (value, value.strip()):
            if form.strip():
                yield key, form


_OPENING = re.compile(r"""[ \t]*(?:export[ \t]+)?([A-Za-z_][\w.-]*)[ \t]*=[ \t]*(["'])""")


def multiline_values(path: Path) -> List[Tuple[str, str]]:
    """(key, value) of the quoted values that run over several lines, which
    compose allows and read_env() does not follow. For redaction (#454): a value
    compose resolves to other text than the file has (an escape, `$$`) is returned
    both ways, as its error messages quote the file."""
    if not path.exists():
        return []
    lines = read_text(path).removeprefix(_BOM).splitlines()
    found, i = [], 0
    while i < len(lines):
        opening = _OPENING.match(lines[i])
        i += 1
        if not opening:
            continue
        key, quote = opening.groups()
        body = [lines[i - 1][opening.end():]]
        if _CLOSING[quote].match(body[0]):
            continue
        for j in range(i, len(lines)):
            closing = _CLOSING[quote].match(lines[j])
            if not closing:
                body.append(lines[j])
                continue
            after = lines[j][closing.end():].strip()
            if not after or after.startswith("#"):      # else compose refuses the file
                body.append(closing.group())
                raw = "\n".join(body)[:-1]
                value = _value(f"{quote}{raw}{quote}")
                found.extend(dict.fromkeys(_forms(key, (value, raw))))
                i = j + 1
            break
    return found


# loadout-manager's own settings under a name another compose file interpolates.
# compose.loadout.yml set LANGFUSE_URL (now LOADOUT_LANGFUSE_URL) until #408,
# so containers created before then still carry it.
_OWN_ONLY = ("LANGFUSE_URL",)


# The answer while docker/.env cannot be read: fixed text, nothing from the file.
ENV_UNREADABLE = ("docker/.env cannot be read, so nothing was changed. Fix the file on the host "
                  "(permissions; it must be UTF-8 text), then try again.")


class EnvUnreadableError(OSError):
    """docker/.env holds bytes that are not UTF-8. In place of the
    UnicodeDecodeError, whose text quotes those bytes and their position: the
    message is ENV_UNREADABLE, so it may go into a log, a job or a response (a
    503, api/errors.py)."""

    def __init__(self):
        super().__init__(ENV_UNREADABLE)


def compose_environment(path: Path) -> Optional[Dict[str, str]]:
    """Process environment for a ``docker compose`` subprocess, or None to
    inherit it unchanged.

    A process variable outranks --env-file in compose, so whatever this
    container was created with would beat the docker/.env of today. Variables
    the file defines differently are removed (the docker CLI's own excepted),
    as are the container-only ones. EnvUnreadableError for bytes that are
    not UTF-8: compose would be run with values this cannot see."""
    try:
        in_file = read_env(path)
    except UnicodeError:
        raise EnvUnreadableError() from None
    except OSError:
        in_file = {}
    drop = {key for key, value in os.environ.items()
            if key in _OWN_ONLY
            or (key in in_file and in_file[key] != value and key not in ("PATH", "HOME")
                and not key.startswith(("DOCKER_", "COMPOSE_")))}
    if not drop:
        return None
    return {key: value for key, value in os.environ.items() if key not in drop}


class EnvFileError(ValueError):
    """docker/.env cannot be updated without damaging it or without effect. The
    message names keys and line numbers, never a value."""


class EnvValueError(EnvFileError):
    """The same, because of the new value rather than the file."""


class PendingCopy(NamedTuple):
    """One docker/.env.bak-write-* of an unfinished write. No contents."""
    name: str                   # as "docker/<file name>", or "docker/env-pending/<file name>"
    size: Optional[int]         # None: gone, or not to be had
    modified: Optional[str]     # local time, as env-file.sh prints it
    same_as_env: bool           # it holds what docker/.env holds now


# What the operator runs on the host, in the repository directory. It prints the
# commands that restore a copy or drop it (env_file_complete in env-file.sh, which
# also cautions when restoring could lose a later change): not repeated here, so
# that the two cannot differ.
PENDING_COMMAND = "bash -c 'source scripts/lib/env-file.sh; env_file_complete docker/.env'"

# The directory beside docker/.env for the loadout manager's copy of a write in
# progress: in the container docker/ is read-only, so compose.loadout.yml mounts
# this one read-write. env-file.sh looks there too (_env_file_pending_dir).
PENDING_DIR = "env-pending"


def _copies(path: Path) -> Iterator[Path]:
    """The ``path.bak-write-*`` files, those beside ``path`` first. OSError when a
    directory that is there cannot be listed: Path.glob would say it is empty."""
    for directory in (path.parent, path.parent / PENDING_DIR):
        try:
            names = os.listdir(directory)
        except (FileNotFoundError, NotADirectoryError):
            continue
        yield from sorted(directory / name for name in names
                          if name.startswith(f"{path.name}.bak-write-"))


def _same_content(copy: Path, path: Path) -> bool:
    """`cmp -s copy path`: false also when either cannot be read."""
    try:
        return path.is_file() and copy.read_bytes() == path.read_bytes()
    except OSError:
        return False


def _pending(path: Path) -> List[Tuple[Path, Optional[os.stat_result], bool]]:
    """(copy, its stat, whether it equals ``path``) of what pending_copies lists, in
    that order."""
    found = []
    for place, copy in enumerate(_copies(path)):
        if not copy.is_file():
            continue
        same = _same_content(copy, path)
        try:
            info = copy.stat()
        except OSError:
            if not copy.exists():
                continue        # the write finished while we looked
            info = None
        found.append((info.st_mtime_ns if info else 0, place, copy, info, same))
    if all(same for *_, same in found):
        return []               # none, or left over / restored by hand
    return [(copy, info, same)
            for _, _, copy, info, same in sorted(found, key=lambda f: f[:2])]


def pending_copies(path: Path) -> List[PendingCopy]:
    """env_file_pending in env-file.sh. A ``path.bak-write-*`` is there while
    docker/.env is written (env_file_write, set_env_values) and stays when the
    write failed or its process died: [] unless a copy differs from ``path``
    (which may then be cut short or gone), else every copy, oldest first, the
    equal ones too. Changes nothing. tests/test_env_pending.py holds the two to
    the same answers."""
    return [_listed(path, *found) for found in _pending(path)]


def pending_write_age(path: Path) -> Optional[float]:
    """None while no write of ``path`` is unfinished (pending_copies), else the
    seconds since its newest copy was written: a write that is still running made
    its copy a moment ago."""
    found = _pending(path)
    if not found:
        return None
    now = time.time()
    # abs: a time far ahead is no sign of a write running now either
    return min((abs(now - info.st_mtime) for _, info, _ in found if info), default=math.inf)


def _listed(path: Path, copy: Path, info: Optional[os.stat_result], same: bool) -> PendingCopy:
    name = copy.relative_to(path.parent).as_posix()
    return PendingCopy(
        # a name that is no UTF-8 must not make a response fail to encode
        name="docker/" + name.encode("utf-8", "replace").decode("utf-8"),
        size=info.st_size if info else None,
        modified=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info.st_mtime))
        if info else None,
        same_as_env=same)


def pending_message(copies: List[PendingCopy]) -> str:
    """What a refusal says. File names, sizes and times only, so it may go into
    a response; never a content."""
    listed = "; ".join(
        f"{c.name} ({'?' if c.size is None else c.size} bytes, written {c.modified or '?'}"
        f"{', same content as docker/.env now' if c.same_as_env else ''})" for c in copies)
    choose = (" There are several copies: do not restore one without comparing them."
              if len(copies) > 1 else "")
    return (f"A write of docker/.env did not finish, so it may be cut short or empty. Nothing "
            f"is written to it, applied or started until this is resolved on the host. "
            f"{'Copies' if len(copies) > 1 else 'Copy'} kept, oldest first: {listed}. "
            f"To fix, run in the repository directory on the host: {PENDING_COMMAND} "
            f"- it prints how to restore or remove the copy.{choose}")


class EnvPendingError(EnvFileError):
    """The same, because an earlier write did not finish. The message names files
    only, so it may go into a response."""

    def __init__(self, copies: List[PendingCopy]):
        super().__init__(pending_message(copies))
        self.copies = copies


class EnvLeftoverError(EnvPendingError):
    """The same, because of a copy a finished write left, which cannot be removed
    from here (_clear_finished_copies)."""

    def __init__(self, copies: List[PendingCopy]):
        EnvFileError.__init__(self, (
            f"{', '.join(c.name for c in copies)}: left by a write of docker/.env that had "
            f"finished, and loadout-manager cannot remove it. Nothing was written: once "
            f"docker/.env changed, it would read as an unfinished write and offer to put the "
            f"old content back. To remove it, run in the repository directory on the host: "
            f"{PENDING_COMMAND}"))
        self.copies = copies


ENV_UNCHECKED = ("docker/.env cannot be read, so nothing is changed or started; see the "
                 "loadout-manager log")


class EnvUncheckedError(OSError):
    """The directory of docker/.env cannot be looked into, so whether a write of
    it is unfinished cannot be told. The message is fixed text (a 503)."""

    def __init__(self):
        super().__init__(ENV_UNCHECKED)


def refuse_pending(path: Path) -> None:
    """EnvPendingError while a write of ``path`` is unfinished (pending_copies):
    what is written now would be lost when the copy is restored, and what is
    applied or started now would get a cut-short file. EnvUncheckedError when
    that cannot be told."""
    try:
        copies = pending_copies(path)
    except OSError as e:
        warn_occasionally(logger, "Cannot look for unfinished writes of %s (%s)",
                          path, type(e).__name__)
        raise EnvUncheckedError() from e
    if copies:
        raise EnvPendingError(copies)


def _updated(content: str, values: Dict[str, str]) -> str:
    """``content`` with ``values`` set, for set_env_values."""
    bom = _BOM if content.startswith(_BOM) else ""
    body = content[len(bom):]
    eol = "\r\n" if body[:body.find("\n") + 1].endswith("\r\n") else "\n"
    lines = body.split("\n")
    parsed = _entries(lines)
    if parsed.unterminated:
        name, at = parsed.unterminated
        raise EnvFileError(
            f"docker/.env line {at + 1}: the quoted value of {name} is never closed, so "
            f"compose rejects the file. Close the quote first; nothing was written.")
    if parsed.junk:
        name, opened, at = parsed.junk
        raise EnvFileError(
            f"docker/.env line {at + 1}: compose cannot read what follows the closing quote "
            f"of {name} (value opened on line {opened + 1}), so it rejects the file. Check "
            f"the quotes; nothing was written.")
    _check_readable(lines, parsed.entries)
    for key, value in values.items():
        new = f"{key}={value}"
        if "\n" in new or "\r" in new or _entries([new]) != ([_Entry(0, 0, (key,))], None, None):
            raise EnvValueError(
                f"{key}: the new value would not stay one setting in docker/.env (a line "
                f"break, an unclosed quote, text after a closing quote or a second assignment). Nothing "
                f"was written.")
        if any(value_.startswith("${", pos) and not _BRACED.match(value_, pos)
               for _, value_, pos in _references(new)):
            raise EnvValueError(
                f"{key}: the new value has a `${{` that compose cannot read, so it would reject "
                f"docker/.env. Write `$$` for a literal `$`. Nothing was written.")
        # indentation and `export ` are kept: compose reads those lines too
        assigns = _key_pattern(key)
        entries = _entries(lines).entries
        targets = [(entry, m) for entry in entries
                   if entry.names[:1] == (key,) and (m := assigns.match(lines[entry.first]))]
        if not any(key in entry.names for entry in entries):
            # likely a forgotten closing quote, not a key that is missing
            for entry in entries:
                for at in range(entry.first + 1, entry.last + 1):
                    if assigns.match(lines[at]):
                        raise EnvFileError(
                            f"docker/.env line {at + 1}: {key} appears only inside the "
                            f"quoted value that starts on line {entry.first + 1}, where "
                            f"compose does not read it. Check the quotes; nothing was written.")
        if not targets:
            # only `export`, unterminated: nothing to compose at the very end of the
            # file, but it rejects the file once a line break follows
            if _BARE_EXPORT.fullmatch(lines[-1] + "\n"):
                lines[-1] = ""
            body = "\n".join(lines)
            if body and not body.endswith("\n"):
                body += "\n" if body.endswith("\r") else eol
            lines = (body + new + eol).split("\n")
            continue
        for entry, _ in targets:
            if len(entry.names) > 1:
                raise EnvFileError(
                    f"docker/.env line {entry.first + 1}: another assignment follows {key} "
                    f"on the same line, which rewriting it would drop. Put each KEY=value "
                    f"on its own line; nothing was written.")
        last = [entry for entry in entries if key in entry.names][-1]
        if last != targets[-1][0]:
            raise EnvFileError(
                f"docker/.env line {last.first + 1}: {key} is also assigned there, after "
                f"another value or as `KEY: value`, and compose would still take that one. "
                f"Put it on its own line as KEY=value; nothing was written.")
        for entry, m in reversed(targets):      # last first: a block shrinks to one line
            cr = "\r" if lines[entry.last].endswith("\r") else ""
            lines[entry.first:entry.last + 1] = [m.group(1) + new + cr]
    return bom + "\n".join(lines)


def check_env_values(path: Path, keys: Iterable[str]) -> None:
    """For a caller that changes something else first and may have to put the
    old values back: raise EnvFileError if set_env_values would refuse to set
    ``keys``, or if the file assigns one in a way read_env() does not return
    in full. Does not write ``path``; removes finished copies, as
    set_env_values does."""
    refuse_pending(path)
    _clear_finished_copies(path)
    keys = list(keys)
    content = read_text(path) if path.exists() else ""
    _updated(content, {key: "x" for key in keys})
    entries = _entries(content.removeprefix(_BOM).split("\n")).entries
    env = read_env(path)
    for key in keys:
        assigning = [entry for entry in entries if key in entry.names]
        if assigning and (key not in env or assigning[-1].last > assigning[-1].first):
            raise EnvFileError(
                f"docker/.env line {assigning[-1].first + 1}: the current value of {key} "
                f"cannot be read back (it follows another value, is written as `KEY: value` "
                f"or runs over several lines). Put it on one line as KEY=value.")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _overwrite(path: Path, data: bytes) -> None:
    """``data`` as the content of the existing ``path``, through the same inode, so
    mode, owner and a single-file bind mount stay. Not emptied first."""
    fd = os.open(path, os.O_WRONLY | getattr(os, "O_BINARY", 0))
    try:
        _write_all(fd, data)
        os.ftruncate(fd, len(data))
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_directory(directory: Path) -> None:
    """Best effort: put a new or removed name in ``directory`` on disk."""
    with contextlib.suppress(OSError):      # Windows cannot open a directory
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _new_file(directory: Path, name: str, data: bytes) -> Path:
    """A mode 600 ``<name>.bak-new-*`` in ``directory`` that holds ``data``, on
    disk. Removed again when it cannot be written."""
    fd, new = tempfile.mkstemp(prefix=f"{name}.bak-new-", dir=directory)
    try:
        try:
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(new)
        raise
    return Path(new)


def _rename(new: Path, target: Path) -> None:
    try:
        os.replace(new, target)
    except BaseException:
        with contextlib.suppress(OSError):
            new.unlink()
        raise
    _sync_directory(target.parent)


# a directory that takes no new file, as opposed to a full or failing disk
_NO_NEW_FILE = (errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOTDIR)


def _new_copy(directory: Path, path: Path, data: bytes) -> Path:
    """_new_file for ``path``, with its owner, so that the operator can restore
    from it."""
    owner = path.stat()
    new = _new_file(directory, path.name, data)
    if hasattr(os, "chown"):
        with contextlib.suppress(OSError):      # not root: it is ours already
            os.chown(new, owner.st_uid, owner.st_gid)
    return new


def _keep_copy(path: Path, data: bytes) -> Optional[Path]:
    """A ``path.bak-write-*`` holding ``data``, the content about to be written to
    ``path``, as env_file_write in env-file.sh keeps one: in PENDING_DIR if that
    takes a file, else beside ``path``. It gets that name only once complete.
    None if neither directory takes a file; OSError for a full or failing disk."""
    for directory in (path.parent / PENDING_DIR, path.parent):
        try:
            new = _new_copy(directory, path, data)
        except OSError as e:
            if e.errno in _NO_NEW_FILE:
                continue
            raise
        copy = new.with_name(new.name.replace(".bak-new-", ".bak-write-"))
        _rename(new, copy)
        return copy
    logger.warning("Writing %s without keeping a copy of it: no directory takes one, so a write "
                   "cut off now would go unnoticed. compose.loadout.yml mounts docker/%s for it; "
                   "recreate loadout-manager if it was created before that.", path, PENDING_DIR)
    return None


def _discard(spare: Optional[Path]) -> None:
    """Remove the unused old content of set_env_values, best effort. Its name is
    not one of a pending copy, and env_file_complete removes one left."""
    if spare is not None:
        with contextlib.suppress(OSError):
            spare.unlink()


def _drop_copy(copy: Optional[Path]) -> None:
    """Remove a copy that is no longer needed, best effort. One left equals
    docker/.env, so it does not count as pending; the next write removes it, and
    is refused if it cannot (_clear_finished_copies)."""
    if copy is None:
        return
    with contextlib.suppress(OSError):
        copy.unlink()
        _sync_directory(copy.parent)


def _clear_finished_copies(path: Path) -> None:
    """Remove the copies that equal ``path``, left by a write stopped after it had
    finished: once ``path`` changes they would read as unfinished, and restoring
    one would undo the change. EnvLeftoverError when one cannot be removed (a
    host script's, in the read-only /compose), EnvUncheckedError when they cannot
    be looked for. Only for after refuse_pending, so
    that no copy differs."""
    kept = []
    try:
        copies = list(_copies(path))
    except OSError as e:
        raise EnvUncheckedError() from e
    for copy in copies:
        if not (copy.is_file() and _same_content(copy, path)):
            continue
        try:
            copy.unlink()
            _sync_directory(copy.parent)
        except FileNotFoundError:
            pass                    # its writer removed it meanwhile
        except OSError:
            kept.append(_listed(path, copy, copy.stat(), True))
    if kept:
        raise EnvLeftoverError(kept)


def set_env_values(path: Path, values: Dict[str, str]) -> None:
    """Replace or append ``values`` in one pass; every other line (comments,
    ordering, unrelated keys, line endings, a BOM) is kept byte-for-byte. A key
    written on several lines is replaced on each of them: compose takes the last
    one, so changing only the first would change nothing (#408). A value over
    several lines is replaced as a whole. Raises EnvFileError, having written
    nothing, where rewriting would damage the file or have no effect, while an
    earlier write is unfinished (EnvPendingError) and while a finished one left a
    copy that cannot be removed (EnvLeftoverError).

    An existing file is written in place, not via temp file + rename: in the
    container docker/.env is a single-file bind mount, and a rename would replace
    the inode and detach it from the host file. So a reader can catch a write
    half done; as in env_file_write (env-file.sh), a copy of the new content is
    kept until it is complete, which pending_copies and the host scripts report
    if the process dies. If the write fails and the old content cannot be put
    back, the copy gets the old content instead: the failure is reported, so
    nothing must offer to finish the write. A file that is not there yet is
    renamed into place.
    """
    refuse_pending(path)
    existed = path.exists()
    original = read_text(path) if existed else ""
    data = _updated(original, values).encode("utf-8")
    if not existed:
        target = Path(os.path.realpath(path))       # through a dangling link
        _rename(_new_file(target.parent, path.name, data), target)
        return
    _clear_finished_copies(path)
    before = original.encode("utf-8")
    copy = _keep_copy(path, data)
    spare = None            # the old content, ready to take the copy's place
    if copy is not None:
        try:
            spare = _new_copy(copy.parent, path, before)
        except OSError:
            _drop_copy(copy)
            raise
    try:
        _overwrite(path, data)
    except Exception:
        # A write that fails part-way (disk full) can leave the file damaged.
        # Put the original content back, best effort, before reporting failure.
        try:
            if path.read_bytes() != before:
                _overwrite(path, before)
        except Exception:
            # The copy stays, with the old content: the caller rolls back what
            # depends on the write (a rotation the database passwords), so
            # restoring it must not bring the new value. A rename needs no room.
            if spare is not None:
                with contextlib.suppress(OSError):
                    _rename(spare, copy)
        else:
            _drop_copy(copy)
        _discard(spare)
        raise
    _discard(spare)
    _drop_copy(copy)


def restore(path: Path, content: str) -> bool:
    """Put ``content`` (as read_text returns it) back into an existing file, in
    place, keeping a copy of it meanwhile (set_env_values). True when the file
    now holds it. Never raises."""
    try:
        data = content.encode("utf-8")
        if path.read_bytes() != data:
            copy = None
            with contextlib.suppress(OSError):      # disk full: restoring comes first
                copy = _keep_copy(path, data)
            _overwrite(path, data)
            _drop_copy(copy)
            _clear_finished_copies(path)    # one a failed write left, now equal
    except Exception:
        pass
    try:
        return read_text(path) == content
    except Exception:
        return False
