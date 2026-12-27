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
_SECRET_NAME = r"[\w.-]{0,64}?(?:secret|passwd|password|passphrase|token|credential|api[_-]?key|access[_-]?key|private[_-]?key|encryption[_-]?key|_key|_pass|_pwd|_salt)[\w.-]{0,64}"
_REDACT = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     "[redacted private key]"),
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]{0,200}:)[^\s@/]{1,500}(?=@)", re.I), r"\1[redacted]"),
    (re.compile(r"\b((?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1[redacted]"),
    # A JSON web token. Tried only at the start of a stretch of [\w-] that has a long
    # enough second part behind it, then at the eyJ within; what precedes eyJ is kept.
    (re.compile(r"(?<![\w-])(?=[\w-]*+\.[\w-]{8,}+\.)([\w-]*?)\beyJ[\w-]{8,}+\.[\w-]{8,}+\.[\w-]*+"),
     r"\1[redacted]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|A[KS]IA[A-Z0-9]{16}"
                r"|sk-[\w-]{16,}|hf_[A-Za-z0-9]{20,}|xox[a-z]-[\w-]{10,}|AIza[\w-]{30,})"), "[redacted]"),
    # NAME=value, NAME: value, "name": "value", --name value
    (re.compile(rf"(?<![\w.-])({_SECRET_NAME}[\"']?\s{{0,3}}[:=]\s{{0,3}})(\"[^\"\n]+\"|'[^'\n]+'|[^\s\"',;&]+)", re.I),
     r"\1[redacted]"),
    (re.compile(rf"(\s--?{_SECRET_NAME}\s+)([^\s-]\S*)", re.I), r"\1[redacted]"),
]


def redact(text) -> str:
    text = "" if text is None else str(text)
    for rx, to in _REDACT:
        text = rx.sub(to, text)
    return text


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
