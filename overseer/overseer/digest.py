"""Turn OpenHands events into a compact log for the supervisor, plus the
signals the loop uses to decide when a review is due."""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, NamedTuple

# Agent states (from agent_state_changed observations) in which the agent is
# not working and the supervisor has to decide what happens next.
IDLE_STATES = {"awaiting_user_input", "finished", "error", "stopped", "paused"}

# Commands worth an immediate review. OpenHands runs with confirmation mode
# off, so these are flagged after the fact, not blocked. They are hints: a command
# written another way is not flagged, only logged.
#
# The checks run on the event loop over text the agent wrote, so each one has to take
# time in proportion to its length: no pattern may rescan a long stretch from many
# starting points. git, rm and download pipes are read piece by piece for that reason.

# A command longer than this is not read in full: it is flagged as it stands.
MAX_SCANNED_CHARS = 100_000

_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def _open_quote(word: str, quote: str = "") -> str:
    """The quote still open after `word`, given the one open before it."""
    for c in word:
        if not quote and c in "\"'":
            quote = c
        elif c == quote:
            quote = ""
    return quote


def _git_push(cmd: str) -> bool:
    """`git push`, also with global options in between: -C dir, -c k=v, --git-dir x,
    --no-pager, quoted values. One pass over the words; `option`, `value` and `quote`
    are the readings of the words so far that are still possible."""
    option = value = False  # the next word may be an option or `push`; an option's value
    quote = ""              # set inside a quoted value
    for word in cmd.split():
        if option and word.startswith("push") and not _is_word_char(word[4:5]):
            return True
        next_option = word.endswith("git") and not _is_word_char(word[-4:-3])
        next_value, opened = False, ""
        if quote:
            opened = _open_quote(word, quote)
            next_option = next_option or not opened
        if value:
            next_option = True  # even with a quote left open: the value may end here
            opened = opened or _open_quote(word)
        if option and word.startswith("-"):
            next_option, next_value = True, word in _GIT_VALUE_OPTIONS
            opened = opened or _open_quote(word)
        option, value, quote = next_option, next_value, opened
    return False


_SHELL_TOKEN = re.compile(r"[;&|\n]|[^\s;&|]+")  # a separator of commands, or a word
_RM = re.compile(r"\brm\b")
_ROOT_TARGET = re.compile(r"[\"']?(?:/workspace|/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?(?=$|[\s;&|])")


def _recursive_flag(word: str) -> bool:
    letters = word[1:]
    return word == "--recursive" or (
        word.startswith("-") and letters.isascii() and letters.isalpha() and "r" in letters.lower())


def _rm_at_a_root(cmd: str) -> bool:
    """rm with a recursive flag anywhere (-rf, -r -f, -fR, --recursive) and a root
    target (/, /*, ~, ~/*, $HOME, /workspace, quoted or not) in one simple command."""
    rm = recursive = root = False
    for m in _SHELL_TOKEN.finditer(cmd):
        word = m.group()
        if word in ";&|\n":
            # a flag or target at the very start of the next line still counts
            following = _SHELL_TOKEN.match(cmd, m.end()) if word == "\n" and rm else None
            if following and (recursive or _recursive_flag(following.group())) \
                    and (root or _ROOT_TARGET.fullmatch(following.group())):
                return True
            rm = recursive = root = False
            continue
        if rm:
            recursive = recursive or _recursive_flag(word)
            root = root or _ROOT_TARGET.fullmatch(word) is not None
            if recursive and root:
                return True
        rm = rm or _RM.search(word) is not None
    return False


_DOWNLOADER = re.compile(r"\b(?:curl|wget)\b")
_SPACE = re.compile(r"\s*")
_SHELL = re.compile(r"(?:sudo\s+(?:-\S+\s+)*)?(?:\S*/)?(?:ba|z|da)?sh\b")
_SHELL_WITHIN = 1000  # characters after a pipe in which the shell is looked for


def _download_to_shell(cmd: str) -> bool:
    """curl or wget piped into a shell, perhaps through sudo."""
    pipe = -1
    for part in cmd.split("|")[:-1]:  # each part that has a pipe behind it
        pipe += len(part) + 1
        if _DOWNLOADER.search(part):
            at = _SPACE.match(cmd, pipe + 1).end()
            if _SHELL.match(cmd, at, at + _SHELL_WITHIN):
                return True
    return False


RISKY = [
    (_git_push, "git push"),
    (re.compile(r"\bgh\s+(pr|release|repo)\b").search, "GitHub CLI write"),
    (_rm_at_a_root, "recursive delete at a root"),
    (_download_to_shell, "pipe download to shell"),
    (re.compile(r"\bdocker\b").search, "docker command"),
    (re.compile(r"\b(?:(?:mkfs|shutdown|reboot)\b|dd\s+if=)").search, "system command"),
    (re.compile(r"\bchmod\s+-R\s+777\s+/").search, "chmod 777 on a root"),
    (re.compile(r"(AWS_SECRET|api[_-]?key|BEGIN [A-Z ]{0,64}PRIVATE KEY)", re.I).search,
     "possible secret in command"),
]


def risk_labels(cmd: str) -> list[str]:
    """Why a command is worth a review (empty: it is not)."""
    checked = cmd[:MAX_SCANNED_CHARS]
    labels = [label for check, label in RISKY if check(checked)]
    if len(cmd) > MAX_SCANNED_CHARS:
        labels.append("too long to check in full")
    return labels


# Values that look like credentials, replaced before a log leaves this service. Best
# effort: it knows common shapes, not every secret. These also run on whole outputs, so
# each has to stay linear: lengths are bounded, or a match starts only once per stretch.
# A reviewer decides on what is left, so only the value goes: no pattern reaches into the
# next line, where it could take a diff sign, a heading or the next command with it.

# Private keys. Behind a BEGIN line only what has the form of key material is replaced,
# piece by piece; anything else there stays. Two passes: the lines that are a key's, then long
# base64 that stands among other text.
_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----")
_KEY_END_MARK = re.compile(r"-----END [A-Z ]{0,40}PRIVATE KEY-----")
# What may stand around key material: blanks, a diff, comment or quote sign, a line number,
# the quotes and commas of a string, and \n written out inside one.
_KEY_AROUND = re.compile(r"(?:[ \t]++|\\{1,4}+[rnt]|\\|(?!-----(?:BEGIN|END) )(?:[+\->|#*;]|//)"
                         r"|\d{1,7}+(?:[:|]|[ \t]++)|[rbfu]{1,2}+(?=[\"'])|[\"'`,()\[\]{}])*+")
# JSON may write / as \/
_KEY_TOKEN = re.compile(r"(?:[A-Za-z0-9+/]|\\/)++={0,2}+(?![^\s\"'`,;)\]}\\<|&])")
# Long base64 within a line of something else (echo, a log prefix, markup), looked for only
# behind a BEGIN line, up to its END line or this many lines
_KEY_WINDOW = 200
_KEY_RUN = re.compile(r"(?:(?<![A-Za-z0-9+/\\])|(?<=\\[rnt]))(?:[A-Za-z0-9+/]|\\/){40,}+={0,2}+")
# Lines that belong between the two markers, or between two parts of a diff, and are no secret
_KEY_HEADER = re.compile(r"(?:Proc-Type|DEK-Info|Comment|Version|Charset|Hash|MessageID)[ \t]*+:|@@ ")


def _like_a_key_line(token: str) -> bool:
    """Long and mixed enough to be a full line of a key rather than a word of code."""
    token = token.replace("\\/", "/")
    upper = any(c.isupper() for c in token)
    lower = any(c.islower() for c in token)
    digit = any(c.isdigit() for c in token)
    return ((len(token) >= 16 and upper and lower and (digit or "+" in token))
            or (len(token) >= 40 and upper + lower + digit >= 2)
            or len(token) in (64, 70, 76))  # the widths keys are wrapped at


def _like_base64(run: str) -> bool:
    """Random bytes rather than a path, a hash or a name: both cases and digits, and not cut
    by slashes into short parts only."""
    run = run.replace("\\/", "/")
    return (any(c.isupper() for c in run) and any(c.islower() for c in run) and any(c.isdigit() for c in run)
            and max(map(len, run.split("/"))) >= 16)


def _mask_runs(text: str, mark) -> str:
    """`text` with the long base64 behind a BEGIN line replaced, the rest of each line kept."""
    lines = text.splitlines(keepends=True)
    left = 0  # lines still looked at
    for n, line in enumerate(lines):
        pos, parts, last = 0, [], 0
        while True:
            if not left:
                begin = _KEY_BEGIN.search(line, pos)
                if not begin:
                    break
                left, pos = _KEY_WINDOW + 1, begin.end()
            end = _KEY_END_MARK.search(line, pos)
            for run in _KEY_RUN.finditer(line, pos, end.start() if end else len(line)):
                start = run.start() + (run.start() == 0 and line[0] == "+")  # a diff sign stays
                if _like_base64(run[0]):
                    parts += [line[last:start], mark(line[start:run.end()])]
                    last = run.end()
            if end:
                left, pos = 0, end.end()
                continue
            if _KEY_BEGIN.search(line, pos):
                left = _KEY_WINDOW + 1
            break
        left = max(left - 1, 0)
        if parts:
            lines[n] = "".join([*parts, line[last:]])
    return "".join(lines)


def _mask_keys(text: str, mark) -> str:
    """`text` with its key material replaced by mark(piece). Lines stay lines."""
    if "PRIVATE KEY-----" not in text:
        return text
    lines = text.splitlines(keepends=True)
    found: list[list[tuple[int, int]]] = [[] for _ in lines]
    inside = after_full = False
    short = None  # (line, span): perhaps the last, short line of a key; an END line tells
    for n, whole in enumerate(lines):
        line = whole.rstrip("\r\n")
        pos, first = 0, True  # first: nothing on this line has been read yet
        while True:
            if not inside:
                begin = _KEY_BEGIN.search(line, pos)
                if not begin:
                    break
                inside, after_full, short, pos, first = True, False, None, begin.end(), False
            pos = _KEY_AROUND.match(line, pos).end()
            if pos == len(line):
                break
            if end := _KEY_END_MARK.match(line, pos):
                if short:
                    found[short[0]].append(short[1])
                inside, after_full, short, pos, first = False, False, None, end.end(), False
                continue
            if begin := _KEY_BEGIN.match(line, pos):
                pos, first = begin.end(), False
                continue
            if first and _KEY_HEADER.match(line, pos):
                break
            token = _KEY_TOKEN.match(line, pos)
            if token and _like_a_key_line(token[0]):
                found[n].append(token.span())
                after_full, short, pos, first = True, None, token.end(), False
                continue
            if token and after_full:  # a short line, directly behind a full one
                rest = _KEY_AROUND.match(line, token.end()).end()
                ends_line = rest == len(line)
                if ends_line or _KEY_END_MARK.match(line, rest):
                    written = not ends_line and "\\" in line[token.end():rest]  # \n, then END
                    if written or token[0].endswith("=") or any(c.isdigit() for c in token[0]):
                        found[n].append(token.span())
                    elif ends_line:  # else a word before an END line: echo "-----END
                        short = (n, token.span())
                    after_full, pos, first = False, token.end(), False
                    continue
            short = None
            if not first:
                break
            inside = False  # a line of something else: the key, if it was one, ends here
    for n, spans in enumerate(found):
        if spans:
            line, parts, last = lines[n], [], 0
            for start, end in sorted(spans):
                parts += [line[last:start], mark(line[start:end])]
                last = end
            lines[n] = "".join([*parts, line[last:]])
    return _mask_runs("".join(lines), mark)


_SECRET_NAME = r"[\w.-]{0,64}?(?:secret|passwd|password|passphrase|token|credential|api[_-]?key|access[_-]?key|private[_-]?key|encryption[_-]?key|_key|_pass|_pwd|_salt)[\w.-]{0,64}"
# What follows a name: its closing quote, perhaps escaped (JSON inside a string), then : or =
_KEY_END = r"(?:\\{0,3}[\"'])?[ \t]{0,3}[:=][ \t]{0,3}"
# A quoted value. Not one that both starts and ends like code between two strings (a blank,
# a comma, a +) with a blank or a comma in it: there the first quote closes one string and
# the second opens the next.
_QUOTED = (r"\"(?!(?=[^\"\n]*?[ \t,])[ \t,;)+.][^\"\n]*+(?<=[ \t,(+=])\")[^\"\n]++\""
           r"|'(?!(?=[^'\n]*?[ \t,])[ \t,;)+.][^'\n]*+(?<=[ \t,(+=])')[^'\n]++'")
# In escaped quotes: up to the closing ones, and without those only one word
_ESCAPED = (r"\\{1,3}+\"(?:[^\"\n]*?(?=\\{1,3}+\")|[^\"'\\\s]++)"
            r"|\\{1,3}+'(?:[^'\n]*?(?=\\{1,3}+')|[^\"'\\\s]++)")
# A bare value. A comma belongs to it, unless what follows reads as the next argument or
# entry: a quote, a bracket, name= or name:, a plain number, True, False or None.
_BARE = (r"[^\s\"',;&]++(?:,{1,3}+"
         r"(?![ \t\"'()\[\]{}*,]|[\w.-]{1,64}+[ \t]{0,3}+[=:]"
         r"|(?:[\d.]{1,64}+|true|false|none|null)(?![^\s,;&\"'()\[\]{}]))"
         r"[^\s\"',;&()\[\]{}]++)*+")
_VALUE = rf"(?:{_QUOTED}|{_ESCAPED}|{_BARE})"
# A password given to an option of a command
_ARGUMENT = rf"(?:{_QUOTED}|{_ESCAPED}|[^\s\"']++)"
# What may stand before the text of a line of a file: a line number, indentation, a diff sign
_LINE_LEAD = r"(?:[ \t]*+\d{1,7}+[\t:|])?+[ \t+\-]{0,32}+"

# Words of one command of a shell line: no ; & | ( ) < > outside quotes, and no ; & |
# inside them either. $(...) counts as part of a word. A quoted part that itself calls one
# of the programs looked for ends the words. So no match starts within what another reads
# as one word, and the time stays in proportion to the length.
_NO_CALL = r"(?!(?:docker|podman|nerdctl|buildah|skopeo|oras|helm|crane|redis-cli|redis-benchmark)[\s\\])"
_WORD = (rf"(?:\"(?:{_NO_CALL}[^\"\n;&|]){{0,200}}+\"|'(?:{_NO_CALL}[^'\n;&|]){{0,200}}+'"
         rf"|\$\((?:{_NO_CALL}[^()\n;&|]){{0,200}}+\)|\\[^\n]|[^\s;&|()<>`\"'\\])++")
_GAP = r"(?:[ \t]|\\\r?\n)++"  # between two words of one command
# The value of an option of such a command: quoted, or as far as the shell reads one word
_OPTION_VALUE = rf"(?:{_QUOTED}|{_ESCAPED}|(?:\\[^\n]|[^\s\"';&|()<>`\\])++)"
# A program that reads a password from --password-stdin, perhaps through sudo, up to `login`
_REGISTRY_LOGIN = (
    r"(?:sudo(?:[ \t]++-[A-Za-z-]++(?:[ \t]++(?!docker|podman|nerdctl|buildah|skopeo|oras|helm|crane)"
    r"[\w.-]++)?+){0,4}+[ \t]++)?+(?:\w{1,64}+=[^\s;&|()]{0,200}+[ \t]++){0,4}+(?:[\w.-]{0,40}+/){0,6}+"
    rf"(?:(?:docker|podman|nerdctl|buildah|skopeo|oras)(?:{_GAP}-[\w-]++(?:(?:=|[ \t]++)"
    rf"(?![-]|login(?![\w-])){_WORD})?){{0,4}}{_GAP}login"
    rf"|helm{_GAP}registry{_GAP}login|crane{_GAP}auth{_GAP}login)(?![\w-])")

_COOKIE = r"[^\s=;,\"'\\]{1,200}+=(?:\"[^\"\n]*+\"|[^\s;\"'\\]*+)"
_COOKIE_VALUE = re.compile(r"=(?:\"[^\"\n]++\"|[^\s;\"]++)")

# A replaced part of a command is more than a value if it holds $( or a backtick, whatever
# the quotes around it, or other shell syntax and is not one quoted word
_SYNTAX = re.compile(r"[;&|<>\n]")
_QUOTED_WORD = re.compile(r"'[^'\s]*+'|\"[^\"\\\s]*+\"")
_LOOK_BACK = 1000  # further into a command than this, no quoted word is taken as one


def _a_quoted_word(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] is one quoted string without a blank, as a shell reads it.
    Said only where nothing before it can change what its first quote does."""
    if start > _LOOK_BACK or not _QUOTED_WORD.fullmatch(text, start, end):
        return False
    before, quote = text[:start], text[start]
    other = '"' if quote == "'" else "'"
    return (before.count(quote) % 2 == 0
            and not any(s in before for s in (other, "\\", "#", "$", "`", "<<", "[redacted")))


class _Masked:
    """What was replaced in a command: `more` once any of it was more than a value."""
    more = False

    def check(self, text: str, start: int, end: int) -> None:
        self.more = self.more or (
            "`" in text[start:end] or "$(" in text[start:end + 1]  # also where one only begins
            or bool(_SYNTAX.search(text, start, end)) and not _a_quoted_word(text, start, end))


# `note`, given by _sub for a command, is told what a replacement takes out
def _mask_cookies(m: re.Match, note=None) -> str:
    def value(v: re.Match) -> str:
        if note:
            note(m.start(3) + v.start() + 1, m.start(3) + v.end())
        return "=[redacted]"

    # behind Set-Cookie only the first pair is a cookie, the rest are its attributes
    return m[1] + _COOKIE_VALUE.sub(value, m[3], count=1 if m[2] else 0)


def _mask_user(m: re.Match, note=None) -> str:
    """A user name alone in a URL can be a token. Short names such as git or oauth2 stay.
    Long ones, and mixtures of letters and digits from 8 characters on, are masked:
    masking a name too many costs a reviewer little."""
    name = m[2]
    if not (len(name) >= 16 or (any(c.isdigit() for c in name) and any(c.isalpha() for c in name))):
        return m[0]
    if note:
        note(m.start(2), m.end(2))
    return m[1] + "[redacted]"


def _mask_pass(m: re.Match, note=None) -> str:
    """`pass: value` is also how test results are written, so only a value that reads as a
    password is masked, and in doubt it stays."""
    value = m[2]
    if value[0] in "\"'":
        value = value[1:-1]
        likely = len(value) >= 4 and not any(c.isspace() for c in value) and any(c.isalpha() for c in value)
    else:  # not a count, a time, a name or a path
        likely = (len(value) >= 8 and not value[0].isdigit() and not any(c in "_./:" for c in value)
                  and any(c.isalpha() for c in value) and any(c.isdigit() or c in "!@#$%^&*+=?~" for c in value))
    if not likely or value.lower().startswith("test") or value.upper() in ("PASS", "PASSED", "FAIL", "FAILED"):
        return m[0]
    if note:
        note(m.start(2), m.end(2))
    return m[1] + "[redacted]"


_REDACT = [
    # A token as the user name of a URL, with no password or a fixed one
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://)([^\s:/@?#\"'<>`\\\[\]{}$]{8,1000}+)(?=@|:x-oauth-basic@|:@)",
                re.I), _mask_user),
    # The password in a URL, up to the last @ before the host. A part after an @ is taken
    # for more of it only if it cannot be the start of a query.
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]{0,200}:)[^\s@/]{1,500}+"
                r"(?:@[^\s@/?#\"'<>`]{0,200}+(?=@)){0,8}(?=@)", re.I), r"\1[redacted]"),
    (re.compile(r"\b((?:bearer|basic)[ \t]++)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1[redacted]"),
    # Authorization: token X. "token" is too common a word to be read this way elsewhere,
    # and a short word behind it ("token required") is none
    (re.compile(r"(\bauthorization\\{0,3}+[\"']?+[ \t]{0,3}+[:=][ \t]{0,3}+(?:\\{0,3}+[\"'])?+"
                r"(?:token|apikey|api-key)[ \t]++)(?![A-Za-z]{1,19}+(?![A-Za-z0-9_~+/=-]))"
                r"[A-Za-z0-9._~+/=-]{8,}+", re.I), r"\1[redacted]"),
    # Cookie: a=1; b=2 and Set-Cookie: a=1; Path=/ (the names stay)
    (re.compile(rf"(\b(set-)?+cookie\\{{0,3}}+[\"']?+[ \t]{{0,3}}+:[ \t]{{0,3}}+(?:\\{{0,3}}+[\"'])?+)"
                rf"((?:{_COOKIE}(?:;[ \t]{{0,3}}+)?+)++)", re.I), _mask_cookies),
    # .netrc: machine h login u password p, on one line ...
    (re.compile(r"((?<![\w-])(?:machine[ \t]++[^\s\"']{1,255}+|default)"
                r"(?:[ \t]++(?:login|account|port)[ \t]++[^\s\"']{1,255}+){1,3}+[ \t]++password[ \t]++)"
                + _ARGUMENT), r"\1[redacted]"),
    # ... without a user: a host name with a dot, or these four words as a whole line
    (re.compile(r"((?<![\w-])machine[ \t]++(?=[^\s\"']{0,255}?\.\w)[^\s\"']{1,255}+[ \t]++password[ \t]++)"
                + _ARGUMENT), r"\1[redacted]"),
    (re.compile(rf"(^{_LINE_LEAD}machine[ \t]++[^\s\"']{{1,255}}+[ \t]++password[ \t]++){_ARGUMENT}"
                r"(?=[ \t]*+\r?$)", re.M), r"\1[redacted]"),
    # ... or with the password on a line of its own, below the machine's
    (re.compile(rf"(^{_LINE_LEAD}(?:machine[ \t]++[^\s\"']{{1,255}}+|default)"
                rf"(?:[ \t]++(?:login|account|port)[ \t]++[^\s\"']{{1,255}}+){{0,3}}+[ \t]*+\r?\n"
                rf"(?:{_LINE_LEAD}(?:login|account)[ \t]++[^\s\"']{{1,255}}+[ \t]*+\r?\n){{0,2}}+"
                rf"{_LINE_LEAD}password[ \t]++){_ARGUMENT}(?=[ \t]*+\r?$)", re.M), r"\1[redacted]"),
    # ... or below a login alone, if it is not a plain word ("password wrong")
    (re.compile(rf"(^{_LINE_LEAD}(?:login|account)[ \t]++[^\s\"']{{1,255}}+[ \t]*+\r?\n"
                rf"{_LINE_LEAD}password[ \t]++)(?![a-z]++[ \t]*+\r?$){_ARGUMENT}(?=[ \t]*+\r?$)", re.M),
     r"\1[redacted]"),
    # echo X | docker login --password-stdin, where a registry login is what reads it
    (re.compile(r"(\b(?:echo|printf)(?:[ \t]++-[a-zA-Z]{1,3}+){0,3}+[ \t]++"
                # printf's format, which is one only if the value follows it
                r"(?:(?:'[^'\n%]{0,40}+%[^'\n]{0,40}+'|\"[^\"\n%]{0,40}+%[^\"\n]{0,40}+\"|%s(?:\\n)?+)"
                r"[ \t]++(?![|\s]))?+)"
                r"(?:\"(?:[^\"\\\n]|\\[^\n]){1,1000}+\"|'[^'\n]{1,1000}+'|[^\s\"'|;&<>]{1,1000}+)"
                r"(?=[ \t]{0,8}+\|(?!\|)&?+[ \t]{0,8}+(?:\\?+\r?\n[ \t]{0,32}+)?+"
                rf"{_REGISTRY_LOGIN}(?:{_GAP}(?!--password-stdin){_WORD}){{0,16}}+{_GAP}--password-stdin(?![\w-]))"),
     r"\1[redacted]"),
    # docker login --password-stdin <<< X
    (re.compile(rf"((?<![^\s;&|(]){_REGISTRY_LOGIN}(?:{_GAP}(?!--password-stdin){_WORD}){{0,16}}+{_GAP}--password-stdin"
                rf"(?![\w-])(?:{_GAP}{_WORD}){{0,8}}+[ \t]*+<<<[ \t]{{0,3}}+){_OPTION_VALUE}"), r"\1[redacted]"),
    # docker login -p X: only the login's own -p
    (re.compile(rf"(\b(?:docker|podman)(?:{_GAP}-[\w-]++(?:(?:=|[ \t]++)(?![-]|login(?![\w-])){_WORD})?){{0,4}}"
                rf"{_GAP}login(?![\w-])(?:{_GAP}(?!-p){_WORD}){{0,16}}+{_GAP}-p(?:[ \t]*+|=)){_OPTION_VALUE}"),
     r"\1[redacted]"),
    # redis-cli -a X and -aX: only within redis-cli's own command
    (re.compile(rf"(\bredis-(?:cli|benchmark)(?![\w.-])(?:{_GAP}(?!-a|--pass[ \t=]){_WORD}){{0,32}}+{_GAP}"
                rf"(?:-a[ \t]*+|--pass(?:[ \t]++|=))){_OPTION_VALUE}"), r"\1[redacted]"),
    (re.compile(rf"(\bREDISCLI_AUTH=){_OPTION_VALUE}"), r"\1[redacted]"),
    # openssl -passin pass:X
    (re.compile(r"(-pass(?:in|out)?+[ \t]++\"pass:)[^\"\n]++"), r"\1[redacted]"),
    (re.compile(r"(-pass(?:in|out)?+[ \t]++'pass:)[^'\n]++"), r"\1[redacted]"),
    (re.compile(rf"(-pass(?:in|out)?+[ \t]++pass:){_OPTION_VALUE}"), r"\1[redacted]"),
    # A JSON web token. Tried only at the start of a stretch of [\w-] that has a long
    # enough second part behind it, then at the eyJ within; what precedes eyJ is kept.
    (re.compile(r"(?<![\w-])(?=[\w-]*+\.[\w-]{8,}+\.)([\w-]*?)\beyJ[\w-]{8,}+\.[\w-]{8,}+\.[\w-]*+"),
     r"\1[redacted]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|A[KS]IA[A-Z0-9]{16}"
                r"|sk-[\w-]{16,}|hf_[A-Za-z0-9]{20,}|xox[a-z]-[\w-]{10,}|AIza[\w-]{30,})"), "[redacted]"),
    # NAME=value, NAME: value, "name": "value", --name value
    # Not the | or > that only says the value is on the lines below (see _mask_blocks)
    (re.compile(rf"(?<![\w.-])({_SECRET_NAME}{_KEY_END})"
                rf"(?![|>][1-9+\-]{{0,2}}+[ \t]{{0,8}}+(?:[#\r\n]|\Z)){_VALUE}", re.I), r"\1[redacted]"),
    # "pass" alone is also a word of test output ("12 pass: 3 fail") and of code, so only
    # PASS=value and "pass": value, and not a counter, a flag, $? or a call. The - is a
    # removed line of a diff.
    (re.compile(r"(?<![\w.-])(-?+pass(?:[ \t]{0,3}=[ \t]{0,3}|\\{0,3}[\"'][ \t]{0,3}[:=][ \t]{0,3}))"
                r"(?!(?:\d{1,4}+|true|false|none|null)(?![^\s\"',;&)}\]])"
                r"|[\"']?+\$(?:\(\(|\?)|[\w.]{1,64}+\()" + _VALUE, re.I),
     r"\1[redacted]"),
    # pass: value as a key of a YAML file: at the start of a line with the value ending it
    (re.compile(rf"(^{_LINE_LEAD}pass[ \t]{{0,3}}+:[ \t]++)"
                r"(\"[^\"\n]++\"(?=,?+[ \t]*+(?:#|\r?$))|'[^'\n]++'(?=,?+[ \t]*+(?:#|\r?$))"
                r"|[^\s\"'|>\[{(][^\s\"',]*+(?=[ \t]*+(?:#|\r?$)))", re.M), _mask_pass),
    # sshpass -p: only sshpass's own -p, not the port of the ssh it runs
    (re.compile(r"(\bsshpass[ \t]{1,3}+(?:(?:-[vh]|-P[ \t]{0,3}+(?:\"[^\"\n]{0,100}+\"|'[^'\n]{0,100}+'"
                r"|[^\s\"']{1,100}+))[ \t]{1,3}+){0,3}-p[ \t]{0,3}+)" + _ARGUMENT), r"\1[redacted]"),
    # --name value, --name "two words". A ...-stdin option takes no value
    (re.compile(rf"(\s--?{_SECRET_NAME}(?<!-stdin)[ \t]++)(?:{_QUOTED}|{_ESCAPED}"
                r"|(?![\"'\\](?:\s|$))[^\s-]\S*+)", re.I), r"\1[redacted]"),
]

# curl -u and mysql -p. Other programs have these options too (docker -u, ssh -p), so they
# count only behind the program's name, within one piece of the text: up to the end of a
# line, or a |, || or && between spaces. Not inside a quoted argument (a quote behind a
# blank or =), and not at the end of a line continued with \.
_PIECE_END = re.compile(r"(?<![^\s=])(?:'[^']{0,4000}+'|\"(?:[^\"\\]++|\\[\s\S]){0,4000}+\")"
                        r"|\\\r?\n|\\[^\n]|(?P<end>\n| (?:\|\|?+|&&) )")
_OPTIONS = [
    # -u user:password, also -sSu and --proxy-user; two numbers are docker's uid:gid
    (re.compile(r"\bcurl\b"),
     re.compile(r"(\s(?:-[sSfkLvIin#]{0,8}+u(?:=|[ \t]{0,3}+)|--(?:proxy-)?+user(?:=|[ \t]{1,3}+))"
                r"(?![\"']?+\d{1,10}+:\d{1,10}+(?![^\s\"']))"
                r"(?:\\{0,3}+(?P<quote>[\"'])[^:\"'/\n]{1,200}+:|[^\s:\"'/]{1,200}+:))"
                r"(?(quote)(?:(?:(?!(?P=quote))[^\n])++(?=(?P=quote))|[^\s\"']++)|" + _ARGUMENT + ")")),
    # -ppassword, without a space. mysql as a command, not as the end of a path (tar -C
    # /var/lib/mysql -pxzf); nor a port mapping of a container of that name, nor find's
    # -print and its like
    (re.compile(r"(?:(?<![^\s\"'`(\[;|&=+\-])|(?<=bin/))"
                r"(?:mysql(?:dump|admin|import|show|check|slap|binlog|pump|_upgrade)?+"
                r"|mariadb(?:-(?:dump|admin|import|show|check|slap|binlog|backup))?+|mariabackup)(?![\w./-])"),
     re.compile(r"(\s-p)(?!\d{1,5}+:\d|\d{1,3}+\.\d|(?:rint[0f]?+|rune|erm|ath)(?![^\s\"']))" + _ARGUMENT)),
]

# A YAML value written as a block below its key (password: | or >). The key ends in the
# secret word, so that password_reset_script: | keeps its script.
_BLOCK_KEY = re.compile(
    r"(?P<number>(?:[ \t]*+\d{1,7}+[\t:|])?+)(?P<lead>[ \t+\-]*+)[\"']?+[\w.-]{0,64}?"
    r"(?:secret|passwd|password|passphrase|token|credential|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|encryption[_-]?key|_key|_pass|_pwd|_salt|(?<![\w.-])pass)s?+"
    r"[\"']?+[ \t]*+:[ \t]*+(?:[!&][^\s|>]{1,64}+[ \t]++)?+[|>][1-9+\-]{0,2}+[ \t]*+(?:#.*+)?+$", re.I)
_NUMBERED = re.compile(r"(?:[ \t]*+\d{1,7}+[\t:|])?+(?P<lead>[ \t+\-]*+)")
_UNNUMBERED = re.compile(r"(?P<lead>[ \t+\-]*+)")


def _mask_blocks(text: str) -> str:
    """`text` with the lines of such a block replaced, their indentation kept. The block
    ends at the first line that is not indented further than its key."""
    if "|" not in text and ">" not in text:
        return text
    lines = text.split("\n")
    key = None  # while in a block: the indentation of its key, and how a line starts
    for n, line in enumerate(lines):
        bare = line.rstrip("\r")
        if key:
            start = key[1].match(bare)
            if start.end() == len(bare):
                continue  # an empty line
            if len(start["lead"]) > key[0]:
                lines[n] = bare[:start.end()] + "[redacted]" + line[len(bare):]
                continue
            key = None
        if found := _BLOCK_KEY.match(bare):
            key = len(found["lead"]), _NUMBERED if found["number"] else _UNNUMBERED
    return "\n".join(lines)


def _pieces(text: str) -> list[str]:
    """The pieces of `text` and, at the odd places, what ends each."""
    pieces, last = [], 0
    for m in _PIECE_END.finditer(text):
        if m["end"]:
            pieces += [text[last:m.start()], m["end"]]
            last = m.end()
    return [*pieces, text[last:]]


def _sub(rx: re.Pattern, to, text: str, seen: _Masked | None, before: str = "") -> str:
    """rx.sub(to, text). With `seen`, each replaced part is checked; `before` is what
    precedes `text` on its line."""
    if seen is None:
        return rx.sub(to, text)
    whole, offset = before + text, len(before)

    def note(start: int, end: int) -> None:
        seen.check(whole, offset + start, offset + end)

    def replace(m: re.Match) -> str:
        if callable(to):
            return to(m, note)
        note(m.end(1) if to.startswith("\\1") else m.start(), m.end())
        return m.expand(to)

    return rx.sub(replace, text)


def _redact_options(text: str, seen: _Masked | None) -> str:
    if not any(program.search(text) for program, _ in _OPTIONS):
        return text
    pieces = _pieces(text)
    head = ""  # what stands before a piece, no further than _a_quoted_word looks back
    for i in range(len(pieces)):
        for program, option in _OPTIONS if i % 2 == 0 else ():
            if found := program.search(pieces[i]):
                before = pieces[i][:found.end()]
                pieces[i] = before + _sub(option, r"\1[redacted]", pieces[i][found.end():], seen, head + before)
        head = (head + pieces[i])[:_LOOK_BACK + 1]
    return "".join(pieces)


def _redact(text: str, seen: _Masked | None) -> str:
    def key(_: str) -> str:
        if seen is not None:  # key material in a command: lines of it, or what reads like them
            seen.more = True
        return "[redacted private key]"

    text = _mask_keys(text, key)
    if seen is None:  # a command is code that is run: no YAML blocks are looked for in it
        text = _mask_blocks(text)  # before the patterns, which would take the | for the value
    for rx, to in _REDACT:
        text = _sub(rx, to, text, seen)
    return _redact_options(text, seen)


def redact(text) -> str:
    return _redact("" if text is None else str(text), None)


def redact_repr(e: BaseException) -> str:
    """repr(e), made of the message once it is masked."""
    return redact(f"{type(e).__name__}({redact(e)!r})")


def _redact_command(cmd: str) -> tuple[str, bool]:
    """A command with its secrets masked, and whether a mask took more than a value:
    shell syntax, a line break, or lines of a key."""
    seen = _Masked()
    return _redact(cmd, seen), seen.more


def mask_private_keys(original: str, modified: str) -> tuple[str, str]:
    """Both sides of a diff with their key material masked, line for line. Before diffing,
    because a hunk can show lines of a key without the BEGIN line they are known by. A
    piece that differs still shows as a change."""
    known = set()

    def old(piece: str) -> str:
        known.add(piece)
        return "[redacted private key]"

    masked = _mask_keys(original, old)
    return masked, _mask_keys(
        modified, lambda piece: "[redacted private key]" if piece in known else "[redacted private key, changed]")


# What starts every further line of a clipped text, so that nothing the agent or a tool
# wrote can look like a log entry of its own. The supervisor's prompt describes it.
CONTINUED = "\n    | "


def _clip(text, n: int) -> str:
    return _short(redact(text), n)  # redacted first: a cut could hide what makes a value recognisable


def one_line(text: str) -> str:
    return " ".join(text.splitlines())


# A command is shown up to this length, counted as the log has it. A longer one loses
# its middle and is flagged.
COMMAND_CHARS = 8000
# What an output or a thought is cut to when a log would not fit otherwise
BRIEF_CHARS = 100
# What the agent runs or calls: shown like a command, up to COMMAND_CHARS
_ACTIONS = ("run", "run_ipython", "call_tool_mcp", "browse", "browse_interactive")
MASKED_MORE = "masked text in command holds more than a value"


def _cut(text: str, n: int, what: str = "chars cut") -> str:
    """`text` with its middle left out and about `n` characters kept. Lines stay marked:
    a part of a CONTINUED mark at the end of the head is dropped."""
    if len(text) <= n:
        return text
    head, tail = text[:n // 2].rstrip(" |\n"), text[-(n // 2):]
    return f"{head} …[{len(text) - n} {what}]… {tail}"


def _short(text: str, n: int) -> str:
    """An already redacted text, cut to about `n` characters, its further lines marked."""
    text = text.strip()
    if len(text) > n:
        text = text[: n // 2] + f" …[{len(text) - n} chars cut]… " + text[-n // 2:]
    return CONTINUED.join(text.splitlines())


@dataclass
class Signals:
    agent_state: str | None = None
    state_reason: str = ""
    error_streak: int = 0
    risky: list[str] = field(default_factory=list)
    last_agent_message: str = ""
    finished: bool = False
    commands: int = 0
    edits: int = 0
    llm_cost: float | None = None


def _event_kind(e: dict) -> str:
    return e.get("action") or f"obs:{e.get('observation')}"


# The list of flagged commands, as a reviewer and a report get it, holds at most this much
FLAGS_LISTED = 30
FLAGS_CHARS = 6000


class Flags:
    """Flagged commands, as `scan` words them ("#id label: command"), for a list of bounded
    size. A command flagged again under the same label is counted, not listed again. Per
    label no more than can be listed are kept, the newest; older ones are only counted. So
    this stays small however many there are."""

    def __init__(self, flags: Iterable[str] = ()):
        # label -> command -> (order of its newest, "#id" of that, times); oldest first
        self._kept: dict[str, dict[str, tuple[int, str, int]]] = {}
        self._dropped: Counter = Counter()  # label -> flags that are not kept
        self._order = 0
        self.add(flags)

    def add(self, flags: Iterable[str]) -> None:
        for flag in flags:
            head, _, rest = flag.partition(" ")
            label, _, command = rest.partition(": ")
            kept = self._kept.setdefault(label, {})
            times = kept.pop(command, (0, "", 0))[2]
            self._order += 1
            kept[command] = self._order, head, times + 1  # put back at the end: the newest
            if len(kept) > FLAGS_LISTED:
                self._dropped[label] += kept.pop(next(iter(kept)))[2]

    def listed(self) -> list[str]:
        """Newest first. The newest of each label is picked before the rest, so that many of
        one kind do not push another out. The last entry counts what is not listed."""
        first, rest = [], []
        for label, kept in self._kept.items():
            entries = [(order, label, f"{head} {label}{f' (x{times})' if times > 1 else ''}: {command}", times)
                       for command, (order, head, times) in kept.items()]
            first.append(entries.pop())
            rest += entries
        chosen, size, left = [], 0, Counter(self._dropped)
        for entry in sorted(first, reverse=True) + sorted(rest, reverse=True):
            _, label, line, times = entry
            if len(chosen) < FLAGS_LISTED and size + len(line) <= FLAGS_CHARS:
                chosen.append(entry)
                size += len(line)
            else:
                left[label] += times
        out = [line for _, _, line, _ in sorted(chosen, reverse=True)]
        if left:
            counts = ", ".join(f"{label}: {n}" for label, n in left.most_common())
            out.append(f"not listed: {left.total()} more flagged commands ({counts})")
        return out


class _Command(NamedTuple):
    text: str          # as the log shows it
    whole: bool        # that is all of it
    flags: list[str]   # why it is flagged, as the list of flagged commands has it


_JSON_STRING = re.compile(r'"(?:[^"\\]++|\\.)*+"')


def _mask_json_lines(dumped: str, seen: _Masked) -> str:
    """`dumped` with each string of more than one line masked by itself,
    before JSON writes it on one line."""
    def mask(m: re.Match) -> str:
        if "\\n" not in m[0]:
            return m[0]
        return json.dumps(_redact(json.loads(m[0]), seen), ensure_ascii=False)

    return _JSON_STRING.sub(mask, dumped)


def _command_text(kind: str, args: dict, seen: _Masked) -> str | None:
    if kind == "run":
        return str(args.get("command") or "")
    if kind == "run_ipython":
        return str(args["code"]) if args.get("code") else None
    if kind == "call_tool_mcp":
        if not args.get("name"):
            return None
        arguments = json.dumps(args.get("arguments") or {}, ensure_ascii=False, default=str)
        return f"{args['name']} {_mask_json_lines(arguments, seen)}"
    what = args.get("url") or args.get("browser_actions")
    return str(what) if what else None


def _command(e: dict) -> _Command | None:
    """What an event of an action runs or calls; None if it is no such event. Worked out
    once and kept with the event: every scan and every review asks for it."""
    kind = _event_kind(e)
    if kind not in _ACTIONS:
        return None
    known = e.get("_command")
    if isinstance(known, _Command):  # which nothing read from OpenHands can be
        return known
    seen = _Masked()  # what is masked before the text is put together
    cmd = _command_text(kind, e.get("args") or {}, seen)
    if cmd is None:
        return None
    labels = risk_labels(cmd) if kind == "run" else []
    masked, more = _redact_command(cmd)
    text = CONTINUED.join(masked.strip().splitlines())
    whole = len(text) <= COMMAND_CHARS
    if not whole and "too long to check in full" not in labels:
        labels.append("too long to show in full")
    if more or seen.more:
        labels.append(MASKED_MORE)
    summary = _short(masked, 160) if labels else ""
    known = e["_command"] = _Command(_cut(text, COMMAND_CHARS), whole,
                                     [f"#{e.get('id')} {label}: {summary}" for label in labels])
    return known


def _is_error_obs(e: dict) -> bool:
    kind = _event_kind(e)
    if kind == "obs:run":
        code = ((e.get("extras") or {}).get("metadata") or {}).get("exit_code")
        return code not in (0, None)
    if kind in ("obs:edit", "obs:read"):
        return str(e.get("content", "")).lstrip().startswith("ERROR")
    return kind == "obs:error"


def scan(events: list[dict], sig: Signals | None = None) -> Signals:
    """Update signals with new events (call with every new batch, in order)."""
    sig = sig or Signals()
    for e in events:
        kind = _event_kind(e)
        if kind == "obs:agent_state_changed":
            extras = e.get("extras") or {}
            sig.agent_state = extras.get("agent_state")
            sig.state_reason = extras.get("reason") or ""
        elif kind in _ACTIONS:
            sig.commands += kind == "run"
            if command := _command(e):
                sig.risky += command.flags
        elif kind == "edit":
            sig.edits += 1
        elif kind == "finish":
            sig.finished = True
            sig.last_agent_message = (e.get("args") or {}).get("final_thought") or e.get("message", "")
        elif kind == "message" and e.get("source") == "agent":
            sig.last_agent_message = e.get("message", "")
        if kind.startswith("obs:") and kind != "obs:agent_state_changed":
            sig.error_streak = sig.error_streak + 1 if _is_error_obs(e) else 0
        metrics = e.get("llm_metrics") or {}
        if metrics.get("accumulated_cost") is not None:
            sig.llm_cost = metrics["accumulated_cost"]
    return sig


def _line(e: dict, brief: bool = False) -> str | None:
    """The log entry of an event. `brief` cuts its output or thought short, nothing else."""
    kind = _event_kind(e)
    args = e.get("args") or {}
    extras = e.get("extras") or {}
    head = f"[#{e.get('id')} {str(e.get('timestamp', ''))[11:19]}]"
    thought = args.get("thought") or ""
    think = f"\n    thought: {_clip(thought, BRIEF_CHARS if brief else 300)}" if thought else ""

    def out(text, n: int) -> str:
        return _clip(text, BRIEF_CHARS if brief else n)

    if kind == "message":
        who = "AGENT" if e.get("source") == "agent" else "USER"
        return f"{head} {who}: {_clip(args.get('content') or e.get('message'), 1200)}"
    if command := _command(e):
        label = "BROWSE" if kind.startswith("browse") else f"{kind.upper()}:"
        return f"{head} {label} {command.text}{think}"
    if kind == "obs:run":
        code = (extras.get("metadata") or {}).get("exit_code")
        return f"{head}   -> exit {code}: {out(e.get('content'), 700)}"
    if kind == "edit":
        return f"{head} EDIT {_clip(args.get('command'), 40)} {_clip(args.get('path'), 300)}{think}"
    if kind == "obs:edit":
        diff = extras.get("diff") or ""
        if str(e.get("content", "")).lstrip().startswith("ERROR"):
            return f"{head}   -> {out(e.get('content'), 400)}"
        added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        return f"{head}   -> ok (+{added}/-{removed} lines)"
    if kind == "read":
        return f"{head} READ {_clip(args.get('path'), 300)}{think}"
    if kind == "obs:read":
        return f"{head}   -> {out(e.get('content'), 200)}" if _is_error_obs(e) else None
    if kind == "think":
        return f"{head} THINK: {_clip(args.get('thought'), BRIEF_CHARS if brief else 600)}"
    if kind == "finish":
        return f"{head} FINISH: {_clip(args.get('final_thought') or e.get('message'), 1500)}"
    if kind == "obs:agent_state_changed":
        reason = extras.get("reason")
        return f"{head} STATE -> {extras.get('agent_state')}" + (f" ({_clip(reason, 200)})" if reason else "")
    if kind == "obs:error":
        return f"{head} ERROR: {out(e.get('content'), 600)}"
    if kind in ("system", "recall", "obs:recall", "change_agent_state", "obs:null", "obs:None"):
        return None
    if kind.startswith("obs:"):
        return f"{head}   -> {kind[4:]}: {out(e.get('content'), 300)}"
    return f"{head} {kind.upper()}: {_clip(e.get('message'), 300)}"


def is_pause(e: dict) -> bool:
    """An event that only says the agent was paused: it did nothing."""
    kind = _event_kind(e)
    return kind == "change_agent_state" or (
        kind == "obs:agent_state_changed" and (e.get("extras") or {}).get("agent_state") == "paused")


def is_state(e: dict) -> bool:
    """An event that only reports the agent's state."""
    return _event_kind(e) == "obs:agent_state_changed"


# What OpenHands 0.59 stores in place of a secret it knows, in the text of a message too
_HIDDEN = "<secret_hidden>"


def is_sent_message(e: dict, text: str) -> bool:
    """Whether the event is the message `text` as OpenHands 0.59 stores one that was posted to
    it: a `message` action of the user with the text in `args.content`, secrets it knows
    replaced."""
    content = (e.get("args") or {}).get("content")
    if e.get("source") != "user" or _event_kind(e) != "message" or not isinstance(content, str):
        return False
    if content == text:
        return True
    head, *rest = content.split(_HIDDEN)
    if not rest or not text.startswith(head):
        return False
    at = len(head)
    for part in rest[:-1]:
        at = text.find(part, at)
        if at < 0:
            return False
        at += len(part)
    return len(text) - len(rest[-1]) >= at and text.endswith(rest[-1])


def visible(events: list[dict]) -> bool:
    """Whether a reviewer would see anything of these events."""
    return any(_line(e) for e in events)


def _is_output(e: dict) -> bool:
    kind = _event_kind(e)
    return kind.startswith("obs:") and kind != "obs:agent_state_changed"


def _has_thought(e: dict) -> bool:
    return _event_kind(e) == "think" or bool((e.get("args") or {}).get("thought"))


class Log(NamedTuple):
    """What a reviewer is shown of some events."""
    text: str
    cut_before: int | None = None  # the id of the first event that is left for the next review
    flag: str | None = None        # a command this log has only a part of, to be flagged


NEWER_FOLLOWS = "(newer activity follows: there is no room for it here, the next review shows it)"


def render(events: list[dict], budget: int) -> Log:
    """The log of `events` within `budget` characters. If it does not fit, outputs are cut
    short first, the oldest first, then thoughts. If that is not enough, the oldest part
    that fits is shown and the rest is left for the next review: no entry is skipped."""
    entries, used = [], 0  # (event, entry, short entry)
    for e in events:
        full = _line(e)
        if not full:
            continue
        brief = _line(e, brief=True) if _is_output(e) or _has_thought(e) else full
        brief = min(full, brief, key=len)  # the mark of a cut can be longer than what it cuts
        entries.append((e, full, brief))
        used += len(brief) + 1
        # Stop once those behind the first are too many by themselves: the first may be cut
        # and leave room. What follows is not rendered before its turn.
        if used - len(entries[0][2]) - 1 > budget:
            break
    if used <= budget:
        lines = [full for _, full, _ in entries]
        size = sum(len(line) + 1 for line in lines)
        for may_shorten in (_is_output, _has_thought):
            for i, (e, _, brief) in enumerate(entries):
                if size <= budget:
                    break
                if may_shorten(e):
                    size -= len(lines[i]) - len(brief)
                    lines[i] = brief
        return Log("\n".join(lines) or "(no new activity)")

    room = budget - len(NEWER_FOLLOWS) - 1
    lines, used, cut_before, flag = [], 0, None, None
    for e, _, line in entries:
        if used + len(line) + 1 > room:
            if lines:
                cut_before = e["id"]
                break
            # one entry larger than a review holds: shown in part, so that the reviews get on
            part = _cut(line, max(room - 100, 120), "chars not shown, this entry is longer than a review holds")
            command = _command(e)
            if part != line and command and command.whole:  # else scan() has flagged it
                flag = f"#{e['id']} not shown in full: {_short(command.text.replace(CONTINUED, chr(10)), 160)}"
            line = part
        lines.append(line)
        used += len(line) + 1
    if cut_before is not None:
        lines.append(NEWER_FOLLOWS)
    return Log("\n".join(lines), cut_before, flag)
