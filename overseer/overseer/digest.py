"""Turn OpenHands events into a compact log for the supervisor, plus the
signals the loop uses to decide when a review is due."""

import re
from dataclasses import dataclass, field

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
_REDACT = [
    # The password in a URL, up to the last @ before the host. A part after an @ is taken
    # for more of it only if it cannot be the start of a query.
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]{0,200}:)[^\s@/]{1,500}+"
                r"(?:@[^\s@/?#\"'<>`]{0,200}+(?=@)){0,8}(?=@)", re.I), r"\1[redacted]"),
    (re.compile(r"\b((?:bearer|basic)[ \t]++)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1[redacted]"),
    # A JSON web token. Tried only at the start of a stretch of [\w-] that has a long
    # enough second part behind it, then at the eyJ within; what precedes eyJ is kept.
    (re.compile(r"(?<![\w-])(?=[\w-]*+\.[\w-]{8,}+\.)([\w-]*?)\beyJ[\w-]{8,}+\.[\w-]{8,}+\.[\w-]*+"),
     r"\1[redacted]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|A[KS]IA[A-Z0-9]{16}"
                r"|sk-[\w-]{16,}|hf_[A-Za-z0-9]{20,}|xox[a-z]-[\w-]{10,}|AIza[\w-]{30,})"), "[redacted]"),
    # NAME=value, NAME: value, "name": "value", --name value
    (re.compile(rf"(?<![\w.-])({_SECRET_NAME}{_KEY_END}){_VALUE}", re.I), r"\1[redacted]"),
    # "pass" alone is also a word of test output ("12 pass: 3 fail") and of code, so only
    # PASS=value and "pass": value, and not a counter, a flag, $? or a call. The - is a
    # removed line of a diff.
    (re.compile(r"(?<![\w.-])(-?+pass(?:[ \t]{0,3}=[ \t]{0,3}|\\{0,3}[\"'][ \t]{0,3}[:=][ \t]{0,3}))"
                r"(?!(?:\d{1,4}+|true|false|none|null)(?![^\s\"',;&)}\]])"
                r"|[\"']?+\$(?:\(\(|\?)|[\w.]{1,64}+\()" + _VALUE, re.I),
     r"\1[redacted]"),
    # sshpass -p: only sshpass's own -p, not the port of the ssh it runs
    (re.compile(r"(\bsshpass[ \t]{1,3}+(?:(?:-[vh]|-P[ \t]{0,3}+(?:\"[^\"\n]{0,100}+\"|'[^'\n]{0,100}+'"
                r"|[^\s\"']{1,100}+))[ \t]{1,3}+){0,3}-p[ \t]{0,3}+)" + _ARGUMENT), r"\1[redacted]"),
    # --name value, --name "two words"
    (re.compile(rf"(\s--?{_SECRET_NAME}[ \t]++)(?:{_QUOTED}|{_ESCAPED}"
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


def _pieces(text: str) -> list[str]:
    """The pieces of `text` and, at the odd places, what ends each."""
    pieces, last = [], 0
    for m in _PIECE_END.finditer(text):
        if m["end"]:
            pieces += [text[last:m.start()], m["end"]]
            last = m.end()
    return [*pieces, text[last:]]


def _redact_options(text: str) -> str:
    if not any(program.search(text) for program, _ in _OPTIONS):
        return text
    pieces = _pieces(text)
    for i in range(0, len(pieces), 2):
        for program, option in _OPTIONS:
            if found := program.search(pieces[i]):
                pieces[i] = pieces[i][:found.end()] + option.sub(r"\1[redacted]", pieces[i][found.end():])
    return "".join(pieces)


def redact(text) -> str:
    text = "" if text is None else str(text)
    text = _mask_keys(text, lambda _: "[redacted private key]")
    for rx, to in _REDACT:
        text = rx.sub(to, text)
    return _redact_options(text)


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
    text = redact(text)  # first: a cut could hide what makes a value recognisable
    text = text.strip()
    if len(text) > n:
        text = text[: n // 2] + f" …[{len(text) - n} chars cut]… " + text[-n // 2:]
    return CONTINUED.join(text.splitlines())


def one_line(text: str) -> str:
    return " ".join(text.splitlines())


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
        elif kind == "run":
            sig.commands += 1
            cmd = str((e.get("args") or {}).get("command") or "")
            if labels := risk_labels(cmd):
                shown = _clip(cmd, 160)
                sig.risky += [f"#{e.get('id')} {label}: {shown}" for label in labels]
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


def _line(e: dict) -> str | None:
    kind = _event_kind(e)
    args = e.get("args") or {}
    extras = e.get("extras") or {}
    head = f"[#{e.get('id')} {str(e.get('timestamp', ''))[11:19]}]"
    thought = args.get("thought") or ""
    think = f"\n    thought: {_clip(thought, 300)}" if thought else ""

    if kind == "message":
        who = "AGENT" if e.get("source") == "agent" else "USER"
        return f"{head} {who}: {_clip(args.get('content') or e.get('message'), 1200)}"
    if kind == "run":
        return f"{head} RUN: {_clip(args.get('command'), 400)}{think}"
    if kind == "obs:run":
        code = (extras.get("metadata") or {}).get("exit_code")
        return f"{head}   -> exit {code}: {_clip(e.get('content'), 700)}"
    if kind == "edit":
        return f"{head} EDIT {_clip(args.get('command'), 40)} {_clip(args.get('path'), 300)}{think}"
    if kind == "obs:edit":
        diff = extras.get("diff") or ""
        if str(e.get("content", "")).lstrip().startswith("ERROR"):
            return f"{head}   -> {_clip(e.get('content'), 400)}"
        added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        return f"{head}   -> ok (+{added}/-{removed} lines)"
    if kind == "read":
        return f"{head} READ {_clip(args.get('path'), 300)}{think}"
    if kind == "obs:read":
        return f"{head}   -> {_clip(e.get('content'), 200)}" if _is_error_obs(e) else None
    if kind == "browse" or kind == "browse_interactive":
        return f"{head} BROWSE {_clip(args.get('url') or args.get('browser_actions'), 200)}{think}"
    if kind == "think":
        return f"{head} THINK: {_clip(args.get('thought'), 600)}"
    if kind == "finish":
        return f"{head} FINISH: {_clip(args.get('final_thought') or e.get('message'), 1500)}"
    if kind == "obs:agent_state_changed":
        reason = extras.get("reason")
        return f"{head} STATE -> {extras.get('agent_state')}" + (f" ({_clip(reason, 200)})" if reason else "")
    if kind == "obs:error":
        return f"{head} ERROR: {_clip(e.get('content'), 600)}"
    if kind in ("system", "recall", "obs:recall", "change_agent_state", "obs:null", "obs:None"):
        return None
    if kind.startswith("obs:"):
        return f"{head}   -> {kind[4:]}: {_clip(e.get('content'), 300)}"
    return f"{head} {kind.upper()}: {_clip(e.get('message'), 300)}"


def is_pause(e: dict) -> bool:
    """An event that only says the agent was paused: it did nothing."""
    kind = _event_kind(e)
    return kind == "change_agent_state" or (
        kind == "obs:agent_state_changed" and (e.get("extras") or {}).get("agent_state") == "paused")


def visible(events: list[dict]) -> bool:
    """Whether a reviewer would see anything of these events."""
    return any(_line(e) for e in events)


def render(events: list[dict], budget: int) -> str:
    """Newest events win when the budget is exceeded."""
    lines = [l for l in (_line(e) for e in events) if l]
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) + 1 > budget:
            break
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    dropped = len(lines) - len(kept)
    prefix = [f"({dropped} earlier log lines omitted)"] if dropped else []
    return "\n".join(prefix + kept) if (prefix or kept) else "(no new activity)"
