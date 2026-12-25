"""Secrets management API endpoints.

Only the platform-managed secrets in config.MANAGED_SECRETS are listed or
rotated; third-party credentials in docker/.env are left alone. Rotation follows
docs/runbooks/rotate-postgres-passwords.md: change the live credential first
(ALTER ROLE for database passwords), then docker/.env, then RECREATE the
consumers that are running (`docker compose restart` does not re-read .env).
Stopped ones are recreated without being started (_recreate_if_stopped).
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import signal
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import anyio
from fastapi import APIRouter, HTTPException

try:
    from config import BATCH_SERVICES, MANAGED_SECRETS
except ImportError:
    from ..config import BATCH_SERVICES, MANAGED_SECRETS
from . import compose_deps
from . import errors
from . import service_locks
from .envfile import (EnvFileError, EnvPendingError, check_env_values, compose_environment,
                      escape_line, every_assignment, multiline_values, read_env, read_text,
                      reference_line, refuse_pending, restore, set_env_values)
from .filecache import FileCache
from .traced import Traced

logger = logging.getLogger(__name__)
router = APIRouter()

# docker/.env, bind-mounted read-write at /compose/.env (docker/compose.loadout.yml).
ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))
COMPOSE_DIR = Path(os.getenv("COMPOSE_DIR", "/compose"))
if not COMPOSE_DIR.exists():
    COMPOSE_DIR = Path(__file__).parent.parent.parent / "docker"
# Real host path of docker/, so relative paths in compose files resolve on the host.
HOST_COMPOSE_DIR = os.getenv("HOST_COMPOSE_DIR", "")

COMMAND_TIMEOUT = 180  # seconds; `up --force-recreate` of one service
STOP_GRACE = 10  # seconds a command being stopped gets after SIGTERM, and after SIGKILL


# What a failed rotation returns (#356). The RotationError text names
# containers, roles and files; it goes to the log, and the client gets one of
# these fixed messages, chosen by what state the failure left behind.
ROTATION_FAILED = "Secret rotation failed; see the loadout-manager log for the reason"
ROTATION_ROLLED_BACK = ("Secret rotation failed and was rolled back, nothing was changed; "
                        "see the loadout-manager log for the reason")
ROTATION_DB_STOPPED = ("A database container that holds this secret is stopped; start it, "
                       "then rotate again (the loadout-manager log names it)")
ROTATION_ENV_UNSAFE = ("docker/.env cannot be rewritten safely, so nothing was changed; "
                       "the loadout-manager log names the line to fix")
ROTATION_ENV_REFERENCE = ("The current value in docker/.env refers to a variable ($NAME or ${...}), so it "
                          "could not be put back if the rotation failed; nothing was changed. The "
                          "loadout-manager log names the line: write the value itself there")
ROTATION_ENV_ESCAPE = ("The current value in docker/.env is in double quotes with a backslash escape "
                       "compose reads differently from this API, so it could not be put back if the "
                       "rotation failed; nothing was changed. The loadout-manager log names the "
                       "line: write the value in single quotes or without the escape there")
ROTATION_NOT_ROLLED_BACK = ("Secret rotation failed and could NOT be fully rolled back: a database "
                            "password or docker/.env may no longer match. Check the loadout-manager "
                            "log and docs/runbooks/rotate-postgres-passwords.md (Rollback) before "
                            "restarting anything")


class RotationError(Exception):
    """``str(e)`` is the detailed reason, for the log only. ``public`` is the
    fixed message for the response, ``status`` its HTTP status."""

    def __init__(self, msg: str, public: str = ROTATION_FAILED, status: int = 502):
        super().__init__(msg)
        self.public = public
        self.status = status


def _signal_group(proc, sig: int) -> None:
    """Signal a child started with start_new_session=True and all it started:
    `docker compose` is a plugin process under `docker`, and stopping the CLI
    alone can leave it running."""
    pid = getattr(proc, "pid", None)
    with contextlib.suppress(ProcessLookupError):
        if pid is None or not hasattr(os, "killpg"):    # Windows has no process groups
            proc.kill()
        else:
            os.killpg(pid, sig)


async def _exited(proc) -> None:
    output = getattr(proc, "stdout", None)
    if isinstance(output, asyncio.StreamReader):
        # to the end: every process that holds the pipe is gone then, and a full
        # pipe cannot keep one from exiting
        await output.read()
    await proc.wait()


async def _terminate(proc) -> None:
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        _signal_group(proc, sig)
        try:
            await asyncio.wait_for(_exited(proc), STOP_GRACE)
            return
        except asyncio.TimeoutError:
            pass
    logger.warning("A command did not exit after SIGKILL")


async def _wait_out(task: asyncio.Future) -> Optional[asyncio.CancelledError]:
    """Wait for ``task`` to end, however often the caller is cancelled meanwhile.
    Returns the cancellation that arrived, for the caller to raise."""
    cancelled = None
    # shielded from anyio's cancel scopes (a streamed response), which would
    # otherwise cancel every pass of the loop
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError as e:
                cancelled = e
    return cancelled


async def stop_process(proc) -> None:
    """Stop a child process started with start_process: SIGTERM, then SIGKILL,
    and return once it has exited. For a caller that goes on to give up a claim
    or lock on what the command changes, so a cancellation that arrives
    meanwhile is raised only after the child is gone."""
    stopping = asyncio.ensure_future(_terminate(proc))
    cancelled = await _wait_out(stopping)
    stopping.result()
    if cancelled is not None:
        raise cancelled


# ── Unfinished docker/.env writes ────────────────────────────────────────────
# While a write of docker/.env by the host scripts is unfinished the file may be
# cut short, and nothing is applied or started from it, as the scripts themselves
# do not (env_file_complete). The routes refuse before they change anything;
# start_process (and main._run_blocking) refuse the command itself, so a new path
# cannot miss it. Stopping is allowed: it applies nothing, and it is what an
# operator may need to do meanwhile. A compose `down` still reads the file, and a
# cut anywhere in it can make compose reject it, so it can fail by itself; a
# Docker SDK stop does not.
# tests/test_env_pending.py lists the places that launch a process.

# The `docker compose` subcommands that stay: the read-only ones, and the stops.
# Anything else is refused, a subcommand nobody has thought about yet included.
_COMPOSE_ALLOWED = frozenset({"config", "down", "events", "images", "kill", "logs", "ls", "port",
                              "ps", "stop", "top", "version"})
_COMPOSE_VALUE_FLAGS = frozenset({"--ansi", "--env-file", "--file", "--parallel", "--profile",
                                  "--progress", "--project-directory", "--project-name",
                                  "-f", "-p"})
# plain `docker` verbs that start a container
_DOCKER_STARTS = frozenset({"create", "restart", "run", "start", "unpause"})


def starts_containers(argv) -> bool:
    """Whether a command applies a stack or starts a container."""
    args = [str(a) for a in argv]
    if not args or args[0] != "docker":
        return False
    args = args[1:]
    if args[:1] == ["container"]:
        args = args[1:]
    if args[:1] != ["compose"]:
        return bool(args) and args[0] in _DOCKER_STARTS
    i = 1
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _COMPOSE_VALUE_FLAGS else 1
    return i >= len(args) or args[i] not in _COMPOSE_ALLOWED


def refuse_if_env_pending(argv=None) -> None:
    """EnvPendingError (a 409, api/errors.py) while a write of docker/.env is
    unfinished: with ``argv`` only for a command that starts_containers, without
    it for a caller about to do such a thing."""
    if argv is None or starts_containers(argv):
        refuse_pending(ENV_FILE)


async def start_process(*argv: str, **kwargs):
    """asyncio.create_subprocess_exec in a session of its own, for a command the
    caller stops with stop_process.

    The child runs before create_subprocess_exec returns (it still has its pipes
    to connect), and can have started the compose plugin by then. Cancelled
    there, asyncio kills the child alone and leaves the plugin running, and the
    caller has no process to stop. So the start is finished first, and a
    cancellation that arrived meanwhile is raised once all of it is stopped.

    Raises EnvPendingError, having started nothing, for a command that applies a
    stack or starts a container while docker/.env may be cut short."""
    refuse_if_env_pending(argv)
    starting = asyncio.ensure_future(
        asyncio.create_subprocess_exec(*argv, start_new_session=True, **kwargs))
    cancelled = await _wait_out(starting)
    if cancelled is None:
        return starting.result()
    if not starting.cancelled() and starting.exception() is None:
        await stop_process(starting.result())
    raise cancelled


async def _run(argv: List[str], stdin: Optional[str] = None,
               env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Run a command, return (exit code, combined output). Raises only when
    cancelled, after the command has been stopped (stop_process), and
    EnvPendingError for one start_process refuses.
    ``env`` replaces the process environment when given (None inherits, except
    for `docker compose`: see compose_env)."""
    if env is None and argv[:2] == ["docker", "compose"]:
        env = compose_env()
    try:
        proc = await start_process(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None), COMMAND_TIMEOUT)
    except asyncio.TimeoutError:
        # Also reaps it: else the killed CLI stays a zombie and its transport is
        # left for the event loop to clean up (#289).
        await stop_process(proc)
        # Killing the CLI does not stop what it asked the Docker daemon to do.
        return 124, (f"timed out after {COMMAND_TIMEOUT}s; the docker operation "
                     f"may still complete")
    except asyncio.CancelledError:
        # The caller releases its claims and locks as this goes up: not while the
        # command is still running and changing what they protect.
        await stop_process(proc)
        raise
    return proc.returncode, (out or b"").decode(errors="replace").strip()


# ── Command output in the log ────────────────────────────────────────────────
# Compose puts the error after its progress lines, so the end is what says why.
# Its output can also quote values from docker/.env (a parse error quotes the
# line, a `$` in a password shows up as a variable "not set"), and the log can
# be read in the UI: every log line with command output goes through here.
LOG_CHARS = 4000

_SECRET_WORDS = "PASSWORD|PASSWD|SECRET|TOKEN|KEY|SALT|WEBHOOK_URL"
_SECRET_NAME = re.compile(_SECRET_WORDS)
_NOT_SECRET_NAME = re.compile(r"(_FILE|_TOKENS)$")        # a path, a token count
_NOT_A_SECRET = {"true", "false", "none", "null"}         # blanking them hides the error

# This runs on the event loop over whole command outputs, so every pattern must
# be linear in the text (#454): a name is only tried where it starts, not again
# from each of its letters, and a URL only at its `://`.
_NAME = (r"(?<![\w-])"
         r"(?![\w-]*?[_-](?:FILE|TOKENS)(?![\w-]))"       # as _NOT_SECRET_NAME
         # not secrets, in lower case only: database keys, tokenizer markers
         r"(?!(?-i:(?:sort|primary|foreign|partition)_key|(?:eos|bos|pad|unk|sep|cls|mask)_token)"
         r"(?![\w-]))"
         # nor the `Duplicate key: "services"` of a YAML or JSON parser
         r"(?!(?<=duplicate )key:)(?!(?<=mapping )key:)"
         # an env variable has the word anywhere; else it ends the name (apiKey)
         rf"(?:(?-i:(?=[A-Z0-9_-]*?(?:{_SECRET_WORDS}))[A-Z0-9_-]+)|[\w-]*(?:{_SECRET_WORDS}))"
         r"(?![\w-])")
# NAME=value, and NAME: "value" (YAML, JSON)
_NAMED_VALUE = re.compile(
    rf"""(?P<head>{_NAME}(?:=|["']?[ \t]*:[ \t]*(?=["'])))"""
    r"""(?P<value>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|["']?[^\s"',}]+)""", re.IGNORECASE)
# NAME: value without quotes, only where that is the whole line (an echoed YAML
# line). In a sentence, what follows the colon is the error message:
# `...environment.POSTGRES_PASSWORD: required variable ... is missing`.
_YAML_VALUE = re.compile(
    rf"""^(?P<head>[ \t]*(?:-[ \t]+)?["']?{_NAME}["']?[ \t]*:[ \t]+)"""
    r"""(?P<value>[^\s"']\S*)(?=[ \t\r]*$)""", re.IGNORECASE | re.MULTILINE)
_URL = re.compile(r"""://[^\s"']*""")
_PORT_AND_PATH = re.compile(r"\d{1,5}/")
# what may hold userinfo: up to the path, query or fragment, or a character no
# URL has unencoded (`<a href=http://host>bob@...`, a `\n` written out)
_AUTHORITY = re.compile(r"""[^/?#<>\\`{}|]*""")
# `?sig=...`, `&X-Amz-Signature=...`: signed URLs. token, key, access_token and
# the like are names _NAMED_VALUE already knows.
_SIGNATURE_PARAM = re.compile(
    r"""([?&](?:x-(?:amz|goog)-)?sig(?:nature)?=)[^&#\s"']+""", re.IGNORECASE)
# `[::1]` as a host: what follows its first `:` is no password
_IPV6_HOST = re.compile(r"\[[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(?:%[\w.-]+)?\](?![\w-])")


def _secret_values() -> List[str]:
    """The secret-named values of docker/.env and of this process, which may
    still hold one the file no longer has. A value over several lines is also
    returned line by line: output quotes one line of it. Every line of the file
    counts, also one compose does not take for an assignment."""
    try:
        in_file = (list(read_env(ENV_FILE).items()) + every_assignment(ENV_FILE)
                   + multiline_values(ENV_FILE))
    except (OSError, UnicodeError):
        in_file = []
    values = []
    for key, value in in_file + list(os.environ.items()):
        if (len(value) >= 4 and value.lower() not in _NOT_A_SECRET
                and _SECRET_NAME.search(key) and not _NOT_SECRET_NAME.search(key)):
            values.append(value)
            if "\n" in value:
                values.extend(line.strip() for line in value.splitlines())
    return values


def _blank_value(m: re.Match) -> str:
    """The match with its value blanked, inside the quotes if it has them."""
    value = m["value"]
    quote = value[0] if value[0] in "\"'" else ""
    end = quote if len(value) > 1 and value.endswith(quote) else ""
    inner = value[len(quote):len(value) - len(end)]
    if not inner or inner.lower() in _NOT_A_SECRET:       # `""`, `skip_special_token=True`
        return m.group()
    return f"{m['head']}{quote}***{end}"


def _blank_url_credentials(m: re.Match) -> str:
    """`://user:password@` blanked, up to the LAST `@`: a password that was not
    percent-encoded may hold `/` or `@`. Only `://host:8080/...@...`, with no
    `@` before the `/`, is read as a port and a path. A user name without a
    password (`://token@`, `://token:@`) is blanked too, as it is often the key;
    not after ssh, where it is a login (`ssh://git@host`). A user name that holds
    an `@` itself (`://bob@corp.com:password@`) is blanked with the password: it
    cannot be told from a token and a host."""
    parts = m.group().split("://")
    for i in range(1, len(parts)):
        authority = _AUTHORITY.match(parts[i]).group()
        at = authority.rfind("@")
        # the end of the scheme: before the match for its first `://`
        scheme = parts[i - 1][-3:] if i > 1 else m.string[max(m.start() - 3, 0):m.start()]
        colon = authority.find(":", 0, at)
        # `token:@`, unless a later `@` says the password starts with one
        no_password = colon < 0 or (colon == at - 1 and "@" not in parts[i][at + 1:])
        user, sep, rest = parts[i].partition(":")
        end = rest.rfind("@")
        # where the host starts if `user` holds an `@`: after its last one
        host = user.rfind("@") + 1
        password = (bool(sep) and end > 0 and "/" not in user
                    and not _IPV6_HOST.match(parts[i], host))
        if host:
            # then the `:` starts a password only inside the authority (else it
            # is in a path, query or text), and only if no port follows it
            password = (password and len(user) < len(authority)
                        and not authority[len(user) + 1:].isdigit())
        if at > 0 and no_password and scheme.lower() != "ssh" and not (host and password):
            parts[i] = f"***{parts[i][at:]}"
            continue
        if password and ("@" in rest.partition("/")[0] or not _PORT_AND_PATH.match(rest)):
            parts[i] = f"***{rest[end:]}" if host else f"{user}:***{rest[end:]}"
    return "://".join(parts)


def _sub(pattern: "re.Pattern", repl, text):
    """pattern.sub(repl, text), for a str or a traced.Traced."""
    return pattern.sub(repl, text) if isinstance(text, str) else text.sub(pattern, repl)


def _spans(text: str, forms: List[str]) -> Tuple[List[Tuple[int, int]], List[str]]:
    """The (start, end) of everything any of ``forms`` covers in ``text``, and the
    forms to replace one after another: those in it, and those with a `*`, which
    can also match a "***" put in. Occurrences that overlap are one span; those
    that only touch stay apart, a "***" each. Linear in the text for each form:
    of the occurrences that overlap one, only the last is looked at."""
    found, to_replace = [], []
    for form in forms:
        at = text.find(form)
        if at >= 0 or "*" in form:
            to_replace.append(form)
        while at >= 0:
            start = last = at
            while last >= 0:
                end = last + len(form)
                last = text.rfind(form, last + 1, end + len(form) - 1)
            found.append((start, end))
            at = text.find(form, end)
    spans: List[Tuple[int, int]] = []
    for start, end in sorted(found):
        if spans and start < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
        else:
            spans.append((start, end))
    return spans, to_replace


def _blank_spans(text, spans: List[Tuple[int, int]]):
    """``text``, a str or a traced.Traced, with "***" for each of ``spans``."""
    if not isinstance(text, str):
        return text.edit((start, end, "***") for start, end in spans)
    kept, done = [], 0
    for start, end in spans:
        kept.append(text[done:start])
        done = end
    kept.append(text[done:])
    return "***".join(kept)


def _in_turn(text, forms: List[str]):
    """``text``, a str or a traced.Traced, with one form replaced after another."""
    for form in forms:
        text = text.replace(form, "***")
    return text


def blank_forms(text, forms: List[str], rules: Callable, longest: Optional[int] = None):
    """``rules(text)`` with all that any of ``forms`` covers in ``text`` blanked.
    Nothing is shown that ``rules`` would not show with the forms replaced one
    after another, in their order. No form is empty; ``text`` is a str or a
    traced.Traced, and ``rules`` takes either.

    Where forms overlap, that can take a second reading with tracked positions,
    which costs time and memory: a ``text`` longer than ``longest`` is then all
    "***"."""
    # Every form is looked for in the text as it came: replaced one after
    # another, one form breaks the match of another that overlaps it.
    string = text if isinstance(text, str) else text.text
    spans, forms = _spans(string, forms)
    covered, turns = _blank_spans(text, spans), _in_turn(text, forms)
    if isinstance(text, str):
        if covered == turns:
            return rules(covered)
    elif (covered.text, covered.at) == (turns.text, turns.at):
        return rules(covered)
    # Forms overlap. What rules() blanks depends on what is blanked before it,
    # so hide as well what it leaves hidden after one form at a time. That is
    # nothing more where it changes nothing then, unless a form with a `*` took
    # a "***" put in along.
    read = turns if isinstance(text, str) else turns.text
    if rules(read) == read and not any("*" in form for form in forms):
        return rules(covered)
    if longest is not None and len(string) > longest:
        return _blank_spans(text, [(0, len(string))])
    probe = Traced.of(string, bytearray(len(string)))
    out = rules(_blank_spans(probe, spans))
    shown = set(rules(_in_turn(probe, forms)).at)
    gone = [at >= 0 and at not in shown for at in out.at]
    result = out if isinstance(text, str) else rules(covered)      # the same text
    if True in gone:
        result = result.blank(gone)
    return result.text if isinstance(text, str) else result


def redactor() -> Callable[[str], str]:
    """redact() with the secret values read once, for many lines in a row."""
    forms, fragments = set(), set()
    for v in _secret_values():
        # as it is, as compose writes it back (`$$`, quoted, URL-encoded), and
        # without the quote of an unterminated value
        forms.update((v, v.replace("$", "$$"), json.dumps(v)[1:-1], quote(v, safe=""), v.strip("\"'")))
        fragments.update(re.findall(r"\$\{?([A-Za-z_]\w*)", v))
    ordered = sorted((f for f in forms if len(f) >= 4), key=len, reverse=True)
    unset = None
    if fragments:
        # an unquoted `$` in a value: compose takes what follows for a variable
        names = "|".join(map(re.escape, sorted(fragments, key=len, reverse=True)))
        unset = re.compile(rf'(The \\?")(?:{names})(\\?" variable)')

    # apply() and rules() are also given a traced.Traced (receiver_mask): change
    # ``text`` only with its replace(), sub() and edit()
    def rules(text):
        if unset:
            text = _sub(unset, r"\1***\2", text)
        text = _sub(_URL, _blank_url_credentials, text)
        text = _sub(_SIGNATURE_PARAM, r"\1***", text)
        return _sub(_YAML_VALUE, _blank_value, _sub(_NAMED_VALUE, _blank_value, text))

    def apply(text: str) -> str:
        return blank_forms(text, ordered, rules)

    return apply


def redact(text: str) -> str:
    """``text`` with secret values, `password=...` / `NAME_PASSWORD: ...`, URL
    credentials and URL signatures blanked."""
    return redactor()(text)


# ── Output in API responses (#480) ───────────────────────────────────────────
# Container logs and command output that a route returns go through here.
_redactor_cache = FileCache()       # a log stream asks once per line
# What `docker logs --timestamps` puts in front of a line. The container did not
# print it: the rules for the start of a line must look past it, and a value that
# happens to be digits must not damage it (the UI matches lines on it).
LOG_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d) ")


def cached_redactor() -> Callable[[str], str]:
    """redactor(), kept while docker/.env is unchanged."""
    return _redactor_cache.get([ENV_FILE], redactor)


def redact_log(text: str) -> str:
    """redact() line by line, keeping line endings and docker timestamps."""
    apply = cached_redactor()
    lines = []
    for line in text.splitlines(keepends=True):
        stamp = LOG_STAMP.match(line)
        head = stamp.end() if stamp else 0
        lines.append(line[:head] + apply(line[head:]))
    return "".join(lines)


def log_tail(output: Optional[str]) -> str:
    """The last LOG_CHARS of a command's output, redacted, for a log line."""
    text = redact((output or "").strip())       # before cutting: no half a secret
    if len(text) <= LOG_CHARS:
        return text
    tail = text[-LOG_CHARS:]
    cut = tail.find("\n")
    if 0 <= cut < LOG_CHARS // 2:
        tail = tail[cut + 1:]                   # start on a whole line
    return "[...] " + tail


_PASSWORD_LITERAL = re.compile(r"(PASSWORD\s+)'.*", re.IGNORECASE)
_PSQL_CONTEXT = re.compile(r"^(LINE \d+:|\s*\^\s*$)")


def _redact_psql(out: str, *values: str) -> str:
    """psql echoes the failing statement (`LINE 1: ... PASSWORD '<new>'`), so its
    output is not safe to log or return as is. Drop the echoed context lines,
    blank any PASSWORD literal (to the end of its line, in case psql cut the
    closing quote), and blank the given password values wherever they appear, as
    they are and with their quotes doubled, also where these overlap."""
    lines = [l for l in out.splitlines() if not _PSQL_CONTEXT.match(l)]
    text = _PASSWORD_LITERAL.sub(r"\1'***'", "\n".join(lines))
    forms = [form for v in values if v for form in (v.replace("'", "''"), v)]
    return blank_forms(text, forms, lambda t: t)


async def _set_role_password(container: str, user: str, db: str, role: str, value: str):
    """ALTER ROLE inside the database container. The statement goes in on stdin
    so the password never appears in argv (`ps`, docker events, logs). The
    output is redacted (see _redact_psql) because psql echoes the statement."""
    literal = value.replace("'", "''")
    sql = f"ALTER ROLE \"{role}\" WITH PASSWORD '{literal}';\n"
    rc, out = await _run(
        ["docker", "exec", "-i", container, "psql", "-U", user, "-d", db,
         "-v", "ON_ERROR_STOP=1", "-q"],
        stdin=sql)
    return rc, _redact_psql(out, value)


def compose_env(profile_env: Optional[Dict[str, str]] = None) -> Optional[Dict[str, str]]:
    """``env=`` for a `docker compose` subprocess: the active profile's
    environment if there is one, else one in which docker/.env is not outranked
    by what this container was created with (envfile.compose_environment)."""
    return profile_env if profile_env is not None else compose_environment(ENV_FILE)


def deps_flag(compose_file: str, service: str) -> List[str]:
    """``--no-deps`` for `up`, except for a service that only waits for one-shot init
    containers (Caddy, MinIO, Qdrant: #68), which must run first. compose_deps.py."""
    return compose_deps.deps_flag(COMPOSE_DIR, compose_file, service)


def _compose(compose_file: str, profile: Optional[str] = None) -> List[str]:
    """`docker compose` prefix for one compose file. ``profile`` is for services
    that sit behind a compose profile (config.SERVICE_PROFILES)."""
    cmd = ["docker", "compose", "--ansi", "never"]
    if HOST_COMPOSE_DIR:
        cmd += ["--project-directory", HOST_COMPOSE_DIR]
    cmd += ["--env-file", str(ENV_FILE)]
    if profile:
        cmd += ["--profile", profile]
    return cmd + ["-f", str(COMPOSE_DIR / compose_file)]


# the status of a running service that was deliberately not recreated
HELD_BACK = "held back"


async def _still_busy(compose_file: str, service: str, running: str,
                      not_recreated: Set[str]) -> Dict:
    """The held back result for a service that stayed busy. What to do about it
    says "Redis first" like any other held back one (_host_hint)."""
    from . import db_gate  # db_gate imports this module

    first = [c for c in db_gate.dependencies(COMPOSE_DIR, compose_file, service)
             if c in not_recreated or await db_gate.has_old_password(c)]
    logger.warning("%s not recreated, %s still in progress on it", service, running)
    return {"service": service, "status": HELD_BACK,
            "detail": f"not recreated, {running} was still in progress on it after "
                      f"{COMMAND_TIMEOUT}s. Its container may still have the old value; once "
                      f"that has finished, {await _host_hint(compose_file, service, first)}"}


async def recreate_consumers(consumers: List[Tuple[str, str, Optional[str]]]) -> List[Dict]:
    """Recreate ``consumers`` ((compose file, service, compose profile)) so they
    pick up a new value, one result each. What runs, or is restarting, is applied;
    what depends on a database or Redis that is not healthy, or that could not be
    recreated here, is held back: it keeps running with the old value and the
    result says so. db_gate.held_back decides, as for every other path that applies
    a service. What is stopped stays stopped (_recreate_if_stopped).

    The new value is already saved, so a service another action is running on is
    waited for, not refused (api/service_locks.py), and held back only if it stays
    busy. The claim covers the "is it running" check, the database wait and the
    `up`, so a stop or start cannot slip in between and be undone."""
    from . import db_gate  # db_gate imports this module

    unhealthy, not_recreated, results = set(), set(), []
    # Redis first, so that what reads its password finds the new one there:
    # rotating everything lists Authentik (its database password) before its Redis.
    for compose_file, service, profile in sorted(
            consumers, key=lambda c: c[:2] not in db_gate.WAIT_ONLY):
        container = db_gate.container_of(COMPOSE_DIR, compose_file, service)
        try:
            release = await service_locks.claim_when_free(
                "a recreate after a settings change", container, COMMAND_TIMEOUT, name=service)
        except HTTPException:
            running = service_locks.current(container)   # before anything is awaited
            result = await _still_busy(compose_file, service, running, not_recreated)
        else:
            try:
                result = await _recreate_if_running(compose_file, service, profile,
                                                    unhealthy, not_recreated)
            except EnvPendingError as e:
                logger.warning("%s not recreated: %s", service, e)
                hint = await _host_hint(compose_file, service, [])
                result = {"service": service, "status": HELD_BACK,
                          "detail": f"not recreated, because a write of docker/.env did not "
                                    f"finish. Its container still has the old value; resolve "
                                    f"that write first, then {hint}"}
            finally:
                release()
        if result["status"] in ("error", HELD_BACK):
            not_recreated.add(container)
        results.append(result)
    return results


def _ps_failed(service: str, rc: int, out: str) -> Dict:
    logger.error("compose ps %s failed (exit %s): %s", service, rc, log_tail(out))
    return {"service": service, "status": "error",
            "detail": f"docker compose ps failed (exit {rc}); see the loadout-manager log"}


async def _recreate_if_running(compose_file: str, service: str, profile: Optional[str] = None,
                               unhealthy: Optional[Set[str]] = None,
                               not_recreated: Optional[Set[str]] = None) -> Dict:
    """Recreate a running consumer so it picks up the new value, once what it
    depends on allows it (db_gate.held_back). One in a restart loop counts as
    running: the old value may be why it loops. A stopped one is left stopped
    (_recreate_if_stopped)."""
    from . import db_gate  # db_gate imports this module

    rc, out = await _run(_compose(compose_file, profile)
                         + ["ps", "-q", "--status", "running", "--status", "restarting", service])
    if rc != 0:
        return _ps_failed(service, rc, out)
    if not out:
        return await _recreate_if_stopped(compose_file, service, profile, not_recreated or set())
    held = await db_gate.held_back(COMPOSE_DIR, compose_file, service, logger.info,
                                   unhealthy, not_recreated or set())
    if held:
        logger.warning("%s not recreated, %s", service, held.why)
        hint = db_gate.how_to_recreate(COMPOSE_DIR, compose_file, service, held.first)
        return {"service": service, "status": HELD_BACK,
                "detail": f"not recreated, {held.why}. It still runs with the old value; once "
                          f"that is fixed, {hint}"}
    rc, out = await _run(_compose(compose_file, profile)
                         + ["up", "-d", *deps_flag(compose_file, service), "--force-recreate", service],
                         env=active_profile_env())
    if rc == 124:
        logger.error("recreate %s: %s", service, log_tail(out))
        return {"service": service, "status": "error",
                "detail": f"docker compose up timed out after {COMMAND_TIMEOUT}s; the recreate "
                          f"may still complete (check the service before retrying)"}
    if rc != 0:
        logger.error("recreate %s failed: %s", service, log_tail(out))
        return {"service": service, "status": "error",
                "detail": f"docker compose up failed (exit {rc}); see the loadout-manager log"}
    return {"service": service, "status": "recreated"}


async def _recreate_if_stopped(compose_file: str, service: str, profile: Optional[str],
                               not_recreated: Set[str]) -> Dict:
    """A stopped container keeps the environment it was created with, so starting
    it (Tools, `docker start` in the host scripts) would bring the old value back.
    It is recreated and not started; a service with no container gets none.

    No database is waited for, since nothing starts. It is held back while a Redis
    it depends on still has the old password, which the old container matches. A
    batch job's container is kept, as its log is what the last run left."""
    from . import db_gate  # db_gate imports this module

    rc, out = await _run(_compose(compose_file, profile)
                         + ["ps", "-q", "--status", "exited", "--status", "created", service])
    if rc != 0:
        return _ps_failed(service, rc, out)
    if not out:
        return {"service": service, "status": "not running"}
    if service in BATCH_SERVICES:
        logger.warning("%s is stopped and was not recreated, to keep its logs", service)
        return {"service": service, "status": "not running",
                "detail": "stopped, and not recreated so that its logs are kept. Its container "
                          "still has the old value: recreate it before it runs again"}
    first = [c for c in db_gate.dependencies(COMPOSE_DIR, compose_file, service)
             if c in not_recreated or await db_gate.has_old_password(c)]
    if first:
        logger.warning("%s (stopped) not recreated, %s still has the old password",
                       service, " and ".join(first))
        hint = await _host_hint(compose_file, service, first)
        return {"service": service, "status": HELD_BACK,
                "detail": f"not recreated, because {' and '.join(first)}, which it depends on, "
                          f"still has the old password. It is stopped, and starting it as it is "
                          f"brings the old value back. Once that is fixed, {hint}"}
    rc, out = await _run(_compose(compose_file, profile)
                         + ["up", "--no-start", "--no-deps", "--force-recreate", service],
                         env=active_profile_env())
    if rc != 0:
        logger.error("recreate of the stopped %s failed (exit %s): %s", service, rc, log_tail(out))
        why = (f"timed out after {COMMAND_TIMEOUT}s and may still complete" if rc == 124
               else f"failed (exit {rc}); see the loadout-manager log")
        return {"service": service, "status": "error",
                "detail": f"it is stopped, and docker compose up --no-start {why}. Check that it "
                          f"was recreated before starting it: the old container has the old value"}
    return {"service": service, "status": "recreated",
            "detail": "it was stopped: recreated, not started"}


# actions after which a service is up, whatever it is while they go on
_BRINGS_UP = ("a start", "a restart", "an automatic restart")


async def _state_for_hint(container: str) -> str:
    """What a command for ``container`` has to go by: 'running', 'stopped', 'absent'
    or, where that cannot be told, why not. An action of this API still going on
    counts: what it stops is stopped, and what it brings up may not be yet."""
    from . import db_gate  # db_gate imports this module

    action = service_locks.current(container)     # before anything is awaited
    rc, out = await _run(["docker", "container", "inspect", "-f", "{{.State.Running}}", container])
    if rc != 0 and db_gate._NO_CONTAINER.search(out):
        state = "absent"
    elif rc != 0:
        state = "could not be checked"
    else:
        state = "running" if out.strip() == "true" else "stopped"
    if action == "a stop" and state != "absent":
        return "stopped"
    if action in _BRINGS_UP and state != "running":
        return f"had {action} in progress"
    return state


async def _host_hint(compose_file: str, service: str, first: List[str]) -> str:
    """What the operator does about a ``service`` that was not recreated, in words
    that follow "once that is fixed, ": the Redis containers ``first``, then what
    is given their passwords. Unlike db_gate.how_to_recreate it goes by what each
    container is now, so that following it starts nothing that is stopped, takes
    nothing down and creates nothing: `up -d` for what runs, `up --no-start` for
    what is stopped, nothing for what has no container. Where that cannot be told,
    both commands are given to choose from."""
    from . import db_gate, stack  # both import this module

    redis = [s for f, s in sorted(db_gate.WAIT_ONLY)
             if f == compose_file and db_gate.container_of(COMPOSE_DIR, f, s) in first]
    given = [s for c in first for s in db_gate._password_consumers(COMPOSE_DIR, compose_file, c)]
    if service not in given:        # it only depends on one that has the password
        given.append(service)
    steps, named, open_choice = [], {}, False
    for s in [*redis, *given]:
        container = db_gate.container_of(COMPOSE_DIR, compose_file, s)
        state = await _state_for_hint(container)
        if state == "absent":
            continue
        up = stack.recreate_command(compose_file, s)
        no_start = (f"docker compose --env-file docker/.env -f docker/{compose_file} "
                    f"up --no-start --no-deps --force-recreate {s}")
        if state == "running":
            steps.append(up)
        elif state == "stopped":
            steps.append(no_start)
        else:
            open_choice = True
            steps.append(f"({container} {state}: run `{up}` for it if it is running, "
                         f"`{no_start}` if it is stopped, neither if it has no container)")
        named[s] = container if s in redis else s
    if not steps:
        return f"nothing needs to be run: {service} has no container"
    before = " and ".join(named[s] for s in redis if s in named)
    after = " and ".join(named[s] for s in given if s in named)
    what = f"{before} first and only then {after}" if before and after else before or after
    how = "on the host" + (", in this order" if len(steps) > 1 else "")
    # one command line only if every step is known: it must not skip over one
    joined = (", then " if open_choice else " && ").join(steps)
    return f"recreate {what} {how} (a stopped service stays stopped): {joined}"


async def _db_container_state(container: str) -> str:
    """'running', 'stopped', or 'absent' (never created on this host)."""
    rc, out = await _run(["docker", "container", "inspect", "-f", "{{.State.Running}}", container])
    if rc != 0:
        return "absent"
    return "running" if out.strip() == "true" else "stopped"


async def _rotate_value(key: str, env: Dict[str, str]) -> List[str]:
    """Change the live credential(s), then docker/.env. On failure everything
    already changed is put back, so docker/.env stays the source of truth.

    A database container that does not exist holds no copy of the password and
    is skipped (it is created from docker/.env when first deployed). A stopped
    one does hold a copy, so rotation refuses rather than leave it behind.
    Returns the skipped containers."""
    spec = MANAGED_SECRETS[key]
    # Before any role changes: a line the writer refuses may also be one the
    # reader does not take, which would leave no old password to roll back to.
    try:
        check_env_values(ENV_FILE, [key])
    except EnvPendingError:
        raise
    except EnvFileError as e:
        # 409 like a config or setup write refused for the same reason
        raise RotationError(str(e), public=ROTATION_ENV_UNSAFE, status=409)
    # read_env() returns `${OTHER}` as written, compose expands it: rolling a role
    # back to that text would give it a password no service has.
    if spec["db_roles"] and (line := reference_line(ENV_FILE, key)):
        raise RotationError(f"docker/.env line {line}: the value of {key} refers to a variable "
                            f"($NAME or ${{...}}). Write the value itself there (`$$` for a "
                            f"literal `$`), then rotate again",
                            public=ROTATION_ENV_REFERENCE, status=409)
    # read_env() keeps `\a` and the like as written, compose does not: same problem.
    if spec["db_roles"] and (line := escape_line(ENV_FILE, key)):
        raise RotationError(f"docker/.env line {line}: the double-quoted value of {key} has a "
                            f"backslash escape (\\a, \\b, \\f, \\v or \\0) that only compose "
                            f"resolves. Write the value without it (or in single quotes), then "
                            f"rotate again", public=ROTATION_ENV_ESCAPE, status=409)
    old = env.get(key) or None
    new = secrets.token_urlsafe(32)
    roles, skipped = [], []
    for role in spec["db_roles"]:
        container_state = await _db_container_state(role[0])
        if container_state == "absent":
            skipped.append(role[0])
        elif container_state == "stopped":
            raise RotationError(f"{role[0]} is stopped; start it so its {role[3]} role can "
                                f"be changed, then rotate again", public=ROTATION_DB_STOPPED)
        else:
            roles.append(role)
    changed = []
    for role in roles:
        rc, out = await _set_role_password(*role, new)
        if rc != 0:
            logger.error("ALTER ROLE %s in %s failed: %s", role[3], role[0], log_tail(out))
            msg = f"ALTER ROLE {role[3]} in {role[0]} failed (see the loadout-manager log)"
            public = ROTATION_ROLLED_BACK
            for done in changed:
                if old is None or (await _set_role_password(*done, old))[0] != 0:
                    msg += (f"; could NOT restore role {done[3]} in {done[0]}, its password "
                            f"no longer matches docker/.env (see "
                            f"docs/runbooks/rotate-postgres-passwords.md, Rollback)")
                    public = ROTATION_NOT_ROLLED_BACK
            raise RotationError(msg, public=public)
        changed.append(role)
    before = None
    try:
        before = read_text(ENV_FILE) if ENV_FILE.exists() else None
        set_env_values(ENV_FILE, {key: new})
        # the consumers get what compose reads, not what was meant to be written
        if read_env(ENV_FILE).get(key) != new:
            raise RuntimeError(f"{key} does not read back with the new value")
    except Exception as e:
        logger.error("writing %s failed: %s", ENV_FILE, e)
        # strerror is the OS reason ("Read-only file system"): actionable, no addresses
        msg = f"writing {ENV_FILE} failed: {getattr(e, 'strerror', None) or type(e).__name__}"
        intact = before is not None and restore(ENV_FILE, before)
        public = ROTATION_ROLLED_BACK
        if not intact:
            msg += (f"; {ENV_FILE} could not be verified and may be damaged, check "
                    f"{key} in it before restarting anything")
            public = ROTATION_NOT_ROLLED_BACK
        for done in changed:
            if old is None or (await _set_role_password(*done, old))[0] != 0:
                msg += (f"; could NOT restore role {done[3]} in {done[0]}, its password "
                        f"no longer matches docker/.env (see "
                        f"docs/runbooks/rotate-postgres-passwords.md, Rollback)")
                public = ROTATION_NOT_ROLLED_BACK
        raise RotationError(msg, public=public)
    return skipped


def _recreate_by_hand(keys: List[str], not_deployed: List[str]) -> List[Dict]:
    """Database containers whose superuser password is one of `keys`: compose hands
    it to them as POSTGRES_PASSWORD, so their definition changed with it. Rotation
    never recreates a database (#233), so "Update stack" reports them until the
    operator does (#379)."""
    from . import stack  # stack imports this module

    superusers = {container for k in keys
                  for container, admin, _db, role in MANAGED_SECRETS[k]["db_roles"] if admin == role}
    return [{"container": c, "command": stack.recreate_command(f, s)}
            for c, (f, s) in stack.REPORT_ONLY.items() if c in superusers and c not in not_deployed]


def _consumers(keys: List[str]) -> List[Tuple[str, str, None]]:
    """What to recreate after rotating ``keys``, for recreate_consumers (no
    managed secret's consumer is behind a compose profile)."""
    seen = []
    for k in keys:
        for pair in MANAGED_SECRETS[k]["recreate"]:
            if (*pair, None) not in seen:
                seen.append((*pair, None))
    return seen


# The loadout manager's entry-point module (profiles, state, the switch/rotation
# slot). main.py binds itself here when it is imported, so this package does not
# import it by name: the module may be `main` or `__main__`, and an `import main`
# from here could load a second copy with its own state.
_host = None


def bind_host(host) -> None:
    global _host
    _host = host


def _main():
    if _host is None:
        raise RuntimeError("the loadout manager has not bound itself to api.secrets "
                           "(main.py calls secrets.bind_host at import)")
    return _host


def active_profile_env() -> Optional[Dict[str, str]]:
    """The active loadout profile's compose environment (see
    main.active_profile_compose_env), so a recreate keeps its TP/PP settings.
    None when there is nothing to apply."""
    try:
        return _main().active_profile_compose_env()
    except Exception as e:
        logger.warning("Could not resolve the active profile's environment: %s", e)
        return None


def _claim_rotation():
    """Take the single switch/rotation slot, or refuse with 409.

    A profile switch and a rotation both recreate containers, so they must not
    overlap in either direction. The claim is atomic (no await between check and
    set) and main._claim_switch() refuses while it is held, so a switch arriving
    mid-rotation is rejected too. A second rotation is also refused rather than
    queued: a queued one could otherwise start in the middle of a switch.
    """
    m = _main()
    if m.state["switching"]:
        raise errors.busy("a profile switch is in progress; retry when it finishes")
    if not m._claim_rotation():
        raise errors.busy("a secret rotation is already in progress; retry when it finishes")


@contextlib.contextmanager
def outside_switch(label: str):
    """Hold off profile switches and stops while `label` (e.g. "a config
    update") recreates or starts containers, or refuse with 409 while one runs.
    A switch tears down every managed stack; a recreate that interleaves with
    it can bring a container back up behind the switch or be torn down half
    way. See main._claim_maintenance. The claim is atomic: enter it with no
    await between any check of the state and the `with`."""
    m = _main()
    if not m._claim_maintenance(label):
        raise errors.busy("a profile switch is in progress; retry when it finishes")
    try:
        yield
    finally:
        m._release_maintenance(label)


def _require_env_file():
    if not ENV_FILE.exists():
        # The path is the one inside this container (#364): log it, do not return it.
        logger.warning("Secrets: %s not found", ENV_FILE)
        raise HTTPException(status_code=503, detail="The stack's .env file was not found; "
                                                    "see the loadout-manager log")


@router.get("/secrets")
async def list_secrets() -> Dict:
    """Platform-managed secrets present in docker/.env (names only, never values)."""
    env = read_env(ENV_FILE)
    return {"secrets": [
        {
            "key": key,
            "last_rotated": None,  # not tracked
            "affects": [svc for _, svc in spec["recreate"]],
            "rotatable": spec["rotate"] is None,
            "note": spec["rotate"],
        }
        for key, spec in MANAGED_SECRETS.items() if key in env
    ]}


@router.post("/secrets/{key}/rotate")
async def rotate_secret(key: str) -> Dict:
    """Rotate one platform-managed secret and recreate its running consumers."""
    spec = MANAGED_SECRETS.get(key)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"{key} is not a platform-managed secret")
    if spec["rotate"] is not None:
        raise HTTPException(status_code=409, detail=f"{key} cannot be rotated: {spec['rotate']}")
    refuse_if_env_pending()
    _require_env_file()
    _claim_rotation()
    try:
        try:
            not_deployed = await _rotate_value(key, read_env(ENV_FILE))
        except RotationError as e:
            logger.exception("rotating %s failed: %s", key, e)
            raise HTTPException(status_code=e.status, detail=e.public)
        services = await recreate_consumers(_consumers([key]))
    finally:
        _main()._release_rotation()

    ok = all(s["status"] not in ("error", HELD_BACK) for s in services)
    return {
        "status": "rotated" if ok else "partial",
        "key": key,
        "affects": [s["service"] for s in services],
        "services": services,
        "not_deployed": not_deployed,
        "recreate_by_hand": _recreate_by_hand([key], not_deployed),
    }


@router.post("/secrets/rotate-all")
async def rotate_all_secrets() -> Dict:
    """Rotate every rotatable platform-managed secret present in docker/.env."""
    refuse_if_env_pending()
    _require_env_file()
    _claim_rotation()
    try:
        env = read_env(ENV_FILE)
        rotated, failed, skipped, not_deployed = [], [], [], []
        for key, spec in MANAGED_SECRETS.items():
            if key not in env:
                continue
            if spec["rotate"] is not None:
                skipped.append({"key": key, "reason": spec["rotate"]})
                continue
            try:
                for container in await _rotate_value(key, env):
                    if container not in not_deployed:
                        not_deployed.append(container)
                rotated.append(key)
            except EnvPendingError as e:       # a host write failed since the check above
                logger.error("rotating %s refused: %s", key, e)
                failed.append({"key": key, "detail": str(e)})
            except RotationError as e:
                logger.exception("rotating %s failed: %s", key, e)
                failed.append({"key": key, "detail": e.public})
        services = await recreate_consumers(_consumers(rotated))
    finally:
        _main()._release_rotation()

    ok = not failed and all(s["status"] not in ("error", HELD_BACK) for s in services)
    return {
        "status": "rotated" if ok else "partial",
        "total": len(rotated),
        "rotated": rotated,
        "failed": failed,
        "skipped": skipped,
        "affects": [s["service"] for s in services],
        "services": services,
        "not_deployed": not_deployed,
        "recreate_by_hand": _recreate_by_hand(rotated, not_deployed),
    }
