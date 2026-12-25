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
RISKY = [
    # git's global options may come before the subcommand: git -C dir push,
    # git -c k=v push, git --git-dir=x push, git --no-pager push.
    (re.compile(r"\bgit(?:\s+(?:-[Cc]\s*(?:\x22[^\x22]*\x22|'[^']*'|\S+)|--(?:git-dir|work-tree|namespace|exec-path)\s+\S+"
                r"|--[\w-]+(?:=\S+)?|-\w+))*\s+push\b"), "git push"),
    (re.compile(r"\bgh\s+(pr|release|repo)\b"), "GitHub CLI write"),
    # rm with a recursive flag anywhere (-rf, -r -f, -fR, --recursive) and a
    # root target: /, /*, ~, ~/*, $HOME, /workspace, quoted or not.
    (re.compile(r"\brm\b(?=[^;&|\n]*\s(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)(?=\s))"
                r"[^;&|\n]*\s[\"']?(?:/workspace|/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?(?=$|[\s;&|])"),
     "recursive delete at a root"),
    (re.compile(r"\b(curl|wget)\b[^|]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:\S*/)?(ba|z|da)?sh\b"), "pipe download to shell"),
    (re.compile(r"\bdocker\b"), "docker command"),
    (re.compile(r"\b(mkfs|dd\s+if=|shutdown|reboot)\b"), "system command"),
    (re.compile(r"\bchmod\s+-R\s+777\s+/"), "chmod 777 on a root"),
    (re.compile(r"(AWS_SECRET|api[_-]?key|BEGIN [A-Z ]*PRIVATE KEY)", re.I), "possible secret in command"),
]


# Values that look like credentials, replaced before a log leaves this service. Best
# effort: it knows common shapes, not every secret. Lengths are bounded so that a long
# line cannot make a pattern backtrack for minutes.
_SECRET_NAME = r"[\w.-]{0,64}?(?:secret|passwd|password|passphrase|token|credential|api[_-]?key|access[_-]?key|private[_-]?key|encryption[_-]?key|_key|_pass|_pwd|_salt)[\w.-]{0,64}"
# What follows the name: an optional closing quote, escaped or not, then : or =
_KEY_END = r"(?:\\{0,3}[\"'])?\s{0,3}[:=]\s{0,3}"
# The value: quoted, in escaped quotes (JSON inside a shell string), or bare. A comma
# belongs to a bare value unless a space or a quote follows it.
_VALUE = (r"(?:\"[^\"\n]+\"|'[^'\n]+'|\\{1,3}\"[^\"\n]+|\\{1,3}'[^'\n]+"
          r"|(?:[^\s\"',;&]|,(?=[^\s\"',]))+)")
_REDACT = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     "[redacted private key]"),
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]{0,200}:)[^\s/]{1,500}(?=@)", re.I), r"\1[redacted]"),
    (re.compile(r"\b((?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1[redacted]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|A[KS]IA[A-Z0-9]{16}"
                r"|sk-[\w-]{16,}|hf_[A-Za-z0-9]{20,}|xox[a-z]-[\w-]{10,}|AIza[\w-]{30,}"
                r"|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*)"), "[redacted]"),
    # NAME=value, NAME: value, "name": "value", --name value
    (re.compile(rf"(?<![\w.-])({_SECRET_NAME}{_KEY_END}){_VALUE}", re.I), r"\1[redacted]"),
    # "pass" alone is also a word of test output ("3 pass: ..."): only PASS=value and "pass": value
    (re.compile(rf"(?<![\w.-])(pass(?:\s{{0,3}}=\s{{0,3}}|\\{{0,3}}[\"']\s{{0,3}}[:=]\s{{0,3}})){_VALUE}", re.I),
     r"\1[redacted]"),
    # curl -u user:password (not docker's -u uid:gid), mysql -ppassword, sshpass -p password
    (re.compile(r"(\s(?:-u|--(?:proxy-)?user)[\s=]{0,3}[\"']?[^\s:\"'/]{1,200}:)(?!\d{1,10}(?:[\s\"']|$))[^\s\"']+"),
     r"\1[redacted]"),
    (re.compile(r"(\b(?:mysql|mariadb)[\w-]{0,20}\s(?:[^\n|;&]{0,300}?\s)?-p)(?:\"[^\"\n]+\"|'[^'\n]+'|[^\s\"']+)"),
     r"\1[redacted]"),
    (re.compile(r"(\bsshpass\s{1,3}-p\s{0,3})(?:\"[^\"\n]+\"|'[^'\n]+'|[^\s\"']+)"), r"\1[redacted]"),
    (re.compile(rf"(\s--?{_SECRET_NAME}\s+)([^\s-]\S*)", re.I), r"\1[redacted]"),
]


def redact(text) -> str:
    text = "" if text is None else str(text)
    for rx, to in _REDACT:
        text = rx.sub(to, text)
    return text


def _clip(text, n: int) -> str:
    text = redact(text)  # first: a cut could hide what makes a value recognisable
    text = text.strip()
    return text if len(text) <= n else text[: n // 2] + f" …[{len(text) - n} chars cut]… " + text[-n // 2:]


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
            cmd = (e.get("args") or {}).get("command", "")
            for rx, label in RISKY:
                if rx.search(cmd):
                    sig.risky.append(f"#{e.get('id')} {label}: {_clip(cmd, 160)}")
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
        return f"{head} EDIT {args.get('command', '')} {redact(args.get('path'))}{think}"
    if kind == "obs:edit":
        diff = extras.get("diff") or ""
        if str(e.get("content", "")).lstrip().startswith("ERROR"):
            return f"{head}   -> {_clip(e.get('content'), 400)}"
        added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        return f"{head}   -> ok (+{added}/-{removed} lines)"
    if kind == "read":
        return f"{head} READ {redact(args.get('path'))}{think}"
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
