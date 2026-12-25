"""Secrets of Alertmanager's receivers: how alert routing shows them, and how
they are taken out of text that quotes them (the loadout-manager log, and the
container logs the UI shows).

A receiver's secret is often part of its URL (a Slack, Discord or Teams webhook
path, an ntfy topic, "user:password@"), so it is not one of the values of
docker/.env that secrets.redact knows.
"""

import datetime
import logging
import re
from typing import Any, Callable, Optional, Tuple
from urllib.parse import unquote, urlsplit

import yaml

from . import secrets as secrets_api
from .filecache import FileCache
from .traced import Traced
from .url_mask import echo_forms, misread_userinfo, url_secrets

logger = logging.getLogger(__name__)

RECEIVER_SECRET_MASK = "••••••"
_SECRET_KEY = re.compile(r"token|secret|passw|credential|key", re.IGNORECASE)
_SECRET_LIST_KEYS = frozenset({"values"})      # http_headers.<name>.values
# maps with names of the user's choosing, so every value in them counts
_SECRET_MAP_KEYS = frozenset({"proxy_connect_header", "endpoint_params"})


# ── Reading and writing the config ───────────────────────────────────────────
# Alertmanager (Go) reads an unquoted number or date into a string field as it
# is written: the password 007 is "007", not 7. So the text is kept, to search
# logs for it and to save it again unchanged.
class _WrittenInt(int):
    written: str


class _WrittenFloat(float):
    written: str


# Dates are dates, not text: a key 2020-01-01 and a key "2020-01-01" are two.
class _WrittenDate(datetime.date):
    written: str


class _WrittenTime(datetime.datetime):
    written: str


class _ConfigLoader(yaml.SafeLoader):
    """safe_load, but a number or date also keeps its text."""


class _ConfigDumper(yaml.SafeDumper):
    """safe_dump, writing the numbers _ConfigLoader read as they were."""


def _keep_text(tag: str, cls: type, construct: Callable) -> None:
    def build(loader, node):
        value = cls(construct(loader, node))
        value.written = loader.construct_scalar(node)
        return value

    _ConfigLoader.add_constructor(tag, build)
    _ConfigDumper.add_representer(cls, lambda dumper, v: dumper.represent_scalar(tag, v.written))


_keep_text("tag:yaml.org,2002:int", _WrittenInt, yaml.SafeLoader.construct_yaml_int)
_keep_text("tag:yaml.org,2002:float", _WrittenFloat, yaml.SafeLoader.construct_yaml_float)


def _date(loader, node):
    made = yaml.SafeLoader.construct_yaml_timestamp(loader, node)
    if isinstance(made, datetime.datetime):
        value = _WrittenTime(*made.timetuple()[:6], made.microsecond, made.tzinfo)
    else:
        value = _WrittenDate(made.year, made.month, made.day)
    value.written = loader.construct_scalar(node)
    return value


_ConfigLoader.add_constructor("tag:yaml.org,2002:timestamp", _date)
for _cls in (_WrittenDate, _WrittenTime):
    _ConfigDumper.add_representer(
        _cls, lambda dumper, v: dumper.represent_scalar("tag:yaml.org,2002:timestamp", v.written))


def load_config(source: Any) -> Any:
    """The Alertmanager config from text or a file. Besides YAMLError this
    raises ValueError, KeyError and others, whose messages quote the value."""
    return yaml.load(source, Loader=_ConfigLoader)      # a SafeLoader


def dump_config(config: Any) -> str:
    return yaml.dump(config, Dumper=_ConfigDumper, default_flow_style=False,
                     allow_unicode=True, sort_keys=False)


# ── What is a secret ─────────────────────────────────────────────────────────
def secret_kind(key: Any) -> Optional[str]:
    """'url', 'secret', 'secret_map' (every value in it is one) or None for a
    key inside a receiver."""
    k = str(key).lower()
    return "secret_map" if k in _SECRET_MAP_KEYS else _named_kind(k)


def _named_kind(key: Any) -> Optional[str]:
    """'url' or 'secret' where the name of ``key`` alone says so."""
    k = str(key).lower()
    if k.endswith("_file") or k.endswith("_files") or k == "files":
        return None
    if "url" in k:
        return "url"
    if _SECRET_KEY.search(k) or k in _SECRET_LIST_KEYS:
        return "secret"
    return None


def mask_url(value: str) -> str:
    """scheme://host[:port]/•••••• when the URL carries userinfo, a path, a query
    or a fragment; unchanged otherwise. A masked URL masks to itself. Where the
    userinfo is misread, no host is named: what stands for it may be a piece of
    a password, and what follows the last "@" a token of the path."""
    if not value:
        return value
    try:
        parts = urlsplit(value)
    except ValueError:          # malformed ("http://[x"): show nothing of it
        return RECEIVER_SECRET_MASK
    if not parts.netloc:
        return RECEIVER_SECRET_MASK
    if misread_userinfo(value):
        return f"{parts.scheme}://***/{RECEIVER_SECRET_MASK}"
    hostport = parts.netloc.rsplit("@", 1)[-1]
    if "@" in parts.netloc or parts.path not in ("", "/") or parts.query or parts.fragment:
        return f"{parts.scheme}://{hostport}/{RECEIVER_SECRET_MASK}"
    return value


def child_kind(kind: Optional[str], key: Any) -> Optional[str]:
    """The kind of ``key``'s value inside a mapping of ``kind``."""
    return "secret" if kind == "secret_map" else secret_kind(key)


def mask_value(kind: Optional[str], value: Any) -> Any:
    """``value`` of ``kind`` as alert routing shows it. A number is a secret like
    any text; null, a boolean and "" hold none."""
    if kind is None or isinstance(value, dict):
        return mask_secrets(value, kind)
    if isinstance(value, list):
        return [mask_value(kind, v) for v in value]
    if value is None or isinstance(value, bool) or value == "":
        return value
    if kind == "url" and isinstance(value, str):
        return mask_url(value)
    return RECEIVER_SECRET_MASK


def mask_secrets(node: Any, kind: Optional[str] = None) -> Any:
    """A copy of ``node`` with every credential masked (see above)."""
    if isinstance(node, dict):
        return {k: mask_value(child_kind(kind, k), v) for k, v in node.items()}
    if isinstance(node, list):
        return [mask_secrets(v, kind) for v in node]
    return node


def _written(value: Any) -> str:
    """A scalar as the config writes it."""
    if isinstance(value, bytes):            # !!binary
        return value.decode(errors="replace")
    return getattr(value, "written", None) or str(value)


def receiver_values(node: Any, kind: Optional[str] = None, path: tuple = ()):
    """(path, kind, text) of every URL and secret in ``node``."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from receiver_values(v, child_kind(kind, k), path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from receiver_values(v, kind, path + (i,))
    elif kind is not None and node is not None and not isinstance(node, bool):
        yield path, kind, _written(node)


# ── Taking them out of text ──────────────────────────────────────────────────
# Two things are done with a line, and what either hides is hidden:
#
# 1. It is rewritten step by step (_rewriter): each secret and URL in turn, then
#    the parts of URLs and quoted YAML values; then the rules of secrets.redact
#    read the result. What is shown is what comes out of this.
# 2. Everything is also looked for in the line as it came (_finder), so that one
#    match cannot spoil another; what that finds is masked in the result of 1.
#
# So 2 can only hide more. 1 is the least that is hidden: making it blank less,
# or go by fewer values, shows text that was not shown before.
_ERROR_CHARS = 300          # of Alertmanager's text, in the loadout-manager log
_SCAN_CHARS = 100_000       # of it, searched
_URL_IN_TEXT = re.compile(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>`\\]+""")
_URL_END = re.compile(r"""[\s"'<>`\\]""")
_GO_VALUE = re.compile(r"(!!\w+ )`[^`]*`")          # Go: the start of the value
# the same from every "!!", also inside another's quotes: which backticks pair up
# depends on what the line holds before them
_YAML_QUOTED = re.compile(r"(?=(!!\w+ )(`[^`]*`))")
_TOKEN_CHARS = 16           # a last path segment this long may be a token
_MAX_PLACES = 100_000       # of URL parts in a line, each judged for itself
# parameters of a fragment whose value is searched for on its own
_SECRET_PARAM = re.compile(r"token|secret|pass|pwd|credential|key|auth|sig", re.IGNORECASE)
# a header value, whose credential may be quoted without its scheme
_CREDENTIAL = re.compile(r"(?:basic|bearer|token|apikey)\s+(\S{8,})", re.IGNORECASE)


def _urls_in(text: str):
    """_URL_IN_TEXT.finditer, tried only where a "://" is: on its own it takes
    time with the square of a long word."""
    done = 0
    at = text.find("://")
    while at >= 0:
        start = at
        while start > done and text[start - 1].isascii() and (text[start - 1].isalnum()
                                                             or text[start - 1] in "+.-"):
            start -= 1
        while start < at and not (text[start].isascii() and text[start].isalpha()):
            start += 1
        m = _URL_IN_TEXT.match(text, start) if start < at else None
        if m:
            yield m
            done = m.end()
        at = text.find("://", max(at + 3, done))


def _url_parts(url: str) -> list:
    """What of ``url`` is searched for on its own, as words: userinfo, query,
    fragment, the whole path, and of its segments only those that look like a
    token. A segment of 6 or more characters with a digit does, and so does a
    last segment that has a digit or is 16 characters or longer. A short plain
    word does not: the default receiver ends in "/webhook", and blanking that
    word everywhere would make Alertmanager's messages unreadable. A path of
    one segment is the whole path, so it is searched for whatever it looks like
    (an ntfy topic)."""
    found = url_secrets(url)
    try:
        path = urlsplit(url).path
    except ValueError:
        path = ""
    segments = [s for s in path.split("/") if s]
    if segments:
        last = segments[-1]
        found.append(path.strip("/"))
        if len(last) >= _TOKEN_CHARS or any(c.isdigit() for c in last):
            found.append(last)
        found += [s for s in segments if len(s) >= 6 and any(c.isdigit() for c in s)]
    return found


# ── 1: rewriting ─────────────────────────────────────────────────────────────
def _text_values(node: Any, kind: Optional[str] = None):
    """(kind, value) of what the rewriting goes by: text only (no number, no
    date), under a key whose name says it is a URL or a secret."""
    if type(node) is str:
        if kind is not None:
            yield kind, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _text_values(v, _named_kind(k))
    elif isinstance(node, list):
        for v in node:
            yield from _text_values(v, kind)


def _rewritten_forms(config: Any) -> Tuple[dict, set]:
    """Every form of each secret and URL in ``config`` with what stands for it,
    and the forms of the parts of its URLs."""
    whole: dict = {}
    parts: set = set()
    for kind, value in _text_values(config):
        if RECEIVER_SECRET_MASK[0] in value:
            continue
        if kind != "url":
            for text in (value, *value.splitlines()):
                whole.update((form, "***") for form in echo_forms(text.strip()))
            continue
        shown = mask_url(value)
        if shown != value:
            whole.update((form, shown) for form in echo_forms(value))
        for part in _url_parts(value):
            if part:
                parts.update(echo_forms(part))
    return whole, parts


def _rewriter(configs: tuple) -> Callable[[Traced], Traced]:
    whole: dict = {}
    parts: set = set()
    for config in configs:
        found_whole, found_parts = _rewritten_forms(config)
        whole.update(found_whole)
        parts |= found_parts
    wholes = [(f, whole[f]) for f in sorted(whole, key=len, reverse=True) if len(f) >= 4]
    patterns = []
    for form in sorted(parts, key=len, reverse=True):
        if len(form) >= 4:
            # not inside a longer word: the path ".../webhook" is not the
            # field "webhook_configs"
            left = r"(?<![\w-])" if re.match(r"\w", form) else ""
            patterns.append((form, re.compile(left + re.escape(form) + r"(?![\w-])")))

    def apply(line: Traced) -> Traced:
        for form, shown in wholes:              # a whole before its parts
            line = line.replace(form, shown)
        if "://" in line.text:
            line = line.edit((m.start(), m.end(), mask_url(m.group())) for m in _urls_in(line.text))
        for form, pattern in patterns:
            if form in line.text:
                line = line.sub(pattern, "***")
        return line.sub(_GO_VALUE, r"\1`***`") if "!!" in line.text else line

    return apply


# ── 2: searching the line as it came ─────────────────────────────────────────
def _fragment_secrets(url: str) -> list:
    """The values of parameters named like a secret in the fragment of ``url``
    ("#token=..."); url_secrets gives the fragment whole."""
    try:
        fragment = urlsplit(url).fragment
    except ValueError:
        return []
    items = (item.partition("=") for item in fragment.split("&"))
    return [value for name, _, value in items if _SECRET_PARAM.search(unquote(name))]


def _secrets_in(config: Any) -> Tuple[set, set, set]:
    """What to search for of ``config``: every form of each secret, numbers and
    every value of a map of _SECRET_MAP_KEYS included, every form of each URL
    that alert routing would mask, and the forms of the parts of its URLs. A URL
    in such a map is taken apart too."""
    secrets: set = set()
    urls: set = set()
    parts: set = set()
    for path, kind, value in receiver_values(config):
        if RECEIVER_SECRET_MASK[0] in value:
            continue
        keys = [str(s).lower() for s in path if isinstance(s, str)]
        mapped = not _SECRET_MAP_KEYS.isdisjoint(keys)
        if kind != "url":
            texts = [value, *value.splitlines()]
            credential = _CREDENTIAL.fullmatch(value.strip())
            if credential:
                texts.append(credential[1])
            for text in texts:
                secrets |= echo_forms(text.strip())
            # a URL in a map (redirect_url) may be quoted in part
            if not (mapped and ("://" in value or secret_kind(keys[-1]) == "url")):
                continue
        elif mask_url(value) != value:
            urls |= echo_forms(value)
        for part in _url_parts(value) + _fragment_secrets(value):
            if part:
                parts.update(echo_forms(part))
    return secrets, urls, parts


def _occurrences(text: str, form: str):
    """Where ``form`` starts in ``text``, overlapping ones included."""
    at = text.find(form)
    while at >= 0:
        yield at
        at = text.find(form, at + 1)


def _covered(text: str, form: str):
    """The ranges of ``text`` that ``form`` covers, occurrences that overlap or
    touch as one. Not each is looked at: from one, the next is the last that
    starts in it or right after."""
    at = text.find(form)
    while at >= 0:
        start = last = at
        while last >= 0:
            at, last = last, text.rfind(form, last + 1, last + 2 * len(form))
        yield start, at + len(form)
        at = text.find(form, at + len(form) + 1)


def _url_hides(url: str, at: int) -> tuple:
    """The ranges to hide so that the ``url`` found at ``at`` shows no more than
    alert routing would."""
    shown = mask_url(url)
    if shown == url:
        return ()
    if "://" not in shown:                      # nothing of it is shown
        return ((at, at + len(url)),)
    start = url.find("://") + 3                 # the scheme stays
    netloc = "" if misread_userinfo(url) else urlsplit(url).netloc
    host = netloc.rpartition("@")[2]
    if not host or not url.startswith(netloc, start):
        return ((at + start, at + len(url)),)
    end = at + start + len(netloc)
    return ((at + start, end - len(host)), (end, at + len(url)))


def _hidden(ranges: list, length: int) -> bytearray:
    """1 at each position in ``ranges``."""
    hidden = bytearray(length)
    done = 0
    for start, end in sorted(ranges):
        start = max(start, done)
        if end > start:
            hidden[start:end] = b"\x01" * (end - start)
            done = end
    return hidden


def _is_word(char: str) -> bool:
    return char.isalnum() or char in "_-"


def _words(text: str, parts: list, hidden: bytearray) -> list:
    """Where the ``parts`` stand as words of their own in ``text``: what is
    beside one is no word character, or is hidden, by another of them for
    instance. Linear: a candidate waits for the positions it needs. Past
    _MAX_PLACES (only a line made to be slow gets there) every place counts,
    word of its own or not."""
    waiting: dict = {}              # position -> the candidates that need it hidden
    ready = []
    places = 0
    for form, bounded_left in parts:
        for at in _occurrences(text, form):
            places += 1
            if places > _MAX_PLACES:
                return [r for form, _ in parts for r in _covered(text, form)]
            end = at + len(form)
            needs = []
            if bounded_left and at and not hidden[at - 1] and _is_word(text[at - 1]):
                needs.append(at - 1)
            if end < len(text) and not hidden[end] and _is_word(text[end]):
                needs.append(end)
            if not needs:
                ready.append((at, end))
                continue
            candidate = [len(needs), at, end]
            for position in needs:
                waiting.setdefault(position, []).append(candidate)
    # the next position that is not hidden yet, from each (union-find)
    after = [i + h for i, h in enumerate(hidden)] + [len(text)]

    def free(i: int) -> int:
        while after[i] != i:
            after[i] = after[after[i]]
            i = after[i]
        return i

    found = []
    while ready:
        at, end = ready.pop()
        found.append((at, end))
        i = free(at)
        while i < end:
            after[i] = i + 1
            for candidate in waiting.pop(i, ()):
                candidate[0] -= 1
                if not candidate[0]:
                    ready.append((candidate[1], candidate[2]))
            i = free(i + 1)
    return found


def _finder(configs: tuple) -> Callable[[str], bytearray]:
    secrets: set = set()
    urls: set = set()
    parts: set = set()
    for config in configs:
        found = _secrets_in(config)
        secrets |= found[0]
        urls |= found[1]
        parts |= found[2]
    secrets = [f for f in secrets if len(f) >= 4]
    urls = [(f, bool(_URL_IN_TEXT.fullmatch(f))) for f in urls if len(f) >= 4]
    # not inside a longer word, as in _rewriter. On the left, only where the part
    # starts with a word.
    parts = [(f, bool(re.match(r"\w", f))) for f in parts if len(f) >= 4]

    def find(text: str) -> bytearray:
        ranges: list = []
        for form in secrets:
            ranges += _covered(text, form)
        for form, literal in urls:
            end = -1
            for at in _occurrences(text, form):
                if literal:
                    ranges += _url_hides(form, at)
                    continue
                if end < at + len(form):    # escaped, or cut by a quote or space:
                    ends = _URL_END.search(text, at + len(form))    # to where a URL ends
                    end = ends.start() if ends else len(text)
                ranges.append((at, end))
        if "://" in text:
            for m in _urls_in(text):
                ranges += _url_hides(m.group(), m.start())
        if "!!" in text:                    # what is between the backticks
            ranges += ((m.start(2) + 1, m.end(2) - 1) for m in _YAML_QUOTED.finditer(text))
        ranges += _words(text, parts, _hidden(ranges, len(text)))
        return _hidden(ranges, len(text))

    return find


def scrubber(*configs: Any) -> Callable[[str], str]:
    """A function that takes the secrets of ``configs`` out of a text and masks
    every URL in it as GET shows a receiver's. The secrets are collected once,
    for many lines in a row.

    Its ``trace(text, redact, end, also)`` gives the Traced of ``text + end`` that
    has also been through ``redact`` (secrets.redactor()): for a caller that
    wants both. ``also``, if given, is 1 at more of ``text`` to hide."""
    rewrite = _rewriter(configs)
    find = _finder(configs)

    def trace(text: str, redact: Optional[Callable] = None, end: str = "",
              also: Optional[bytearray] = None) -> Traced:
        hidden = find(text)
        if also:
            hidden = bytearray(a | b for a, b in zip(hidden, also))
        if redact:
            # the rules also read the line as it came: what they blank there stays
            # hidden where the rewriting blanks the name they go by
            kept = set(redact(Traced.of(text, bytearray(len(text))) + end).at)
            for i in range(len(text)):
                if i not in kept:
                    hidden[i] = 1
        line = rewrite(Traced.of(text, hidden)) + end
        return redact(line) if redact else line

    def apply(text: str) -> str:
        return trace(text).shown()

    apply.trace = trace
    return apply


def scrub_error(text: str, *configs: Any) -> str:
    """Text from Alertmanager as the log may hold it: without the secrets of
    ``configs``, with every URL masked, and without what secrets.redact knows.
    Cut last, so no secret is left in half."""
    try:
        line = scrubber(*configs).trace(text[:_SCAN_CHARS], secrets_api.redactor())
        return line.shown(_ERROR_CHARS)[:_ERROR_CHARS]
    except Exception as e:              # show nothing rather than unscrubbed text
        return f"(not shown: scrubbing it failed with {type(e).__name__})"


# ── Container logs shown by the API ──────────────────────────────────────────
# Alertmanager's own log quotes receiver URLs. Prometheus quotes the URLs it
# sends to (remote_write, if someone adds it); it holds no receiver.
_config_scrubber = FileCache()      # a log stream asks once per line


def _load_scrubber(config_path: str) -> Callable[..., Traced]:
    """The trace of the scrubber for the config at ``config_path``. A file that
    cannot be read or parsed leaves only URLs masked. Whatever else fails, there
    or in building the scrubber, shows nothing of the log: its secrets are then
    not known."""
    try:
        try:
            with open(config_path, "r") as f:
                config = load_config(f)
        except (OSError, ValueError, yaml.YAMLError) as e:
            # no message: a parse error quotes the line or value it failed on
            logger.warning("Alertmanager config not readable (%s): only URLs are masked in "
                           "its log", type(e).__name__)
            config = None
        # outside: a ValueError from here (a lone surrogate) is no parse error
        return scrubber(config).trace
    except Exception as e:
        logger.warning("Alertmanager config not usable (%s): its log is not shown",
                       type(e).__name__)
        note = f"(not shown: scrubbing it failed with {type(e).__name__})"
        return lambda text, redact=None, end="", also=None: Traced.of("", bytearray()) + note + end


def _rules_only(text: str, redact: Optional[Callable] = None, end: str = "",
                also: Optional[bytearray] = None) -> Traced:
    """scrubber(...).trace for a container whose log holds no receiver."""
    line = Traced.of(text, also or bytearray(len(text))) + end
    return redact(line) if redact else line


_SHORTEST = 4       # no search and no rule finds anything in fewer characters


def _lines_of(frames: tuple):
    """The lines of ``frames``, each as the parts of it that the frames hold:
    (stamp, text, line end)."""
    line: list = []
    for frame in frames:
        for part in frame.splitlines(keepends=True):
            stamp = secrets_api.LOG_STAMP.match(part)
            head = stamp.end() if stamp else 0
            body = part[head:].rstrip("\r\n")
            line.append((part[:head], body, part[head + len(body):]))
            if part.splitlines()[0] != part:            # it has its line end
                yield line
                line = []
    if line:
        yield line


def _read_whole(trace: Callable, parts: list, redact: Callable) -> list:
    """For each part of a line that frames cut up: 1 at what of its text is
    hidden when the line is read whole. It is read twice: as the frames follow
    one another (GET /logs redacts that), and without the stamp each has, as the
    container wrote it, where a secret cut in two is one again."""
    together = ""
    texts = []                              # where each part's text is in it
    for stamp, body, _ in parts:
        start = len(together) + len(stamp)
        texts.append(range(start, start + len(body)))
        together += stamp + body
    hidden = bytearray(len(together))
    for at in (range(len(together)), [i for positions in texts for i in positions]):
        line = "".join(together[i] for i in at)
        stamp = secrets_api.LOG_STAMP.match(line)       # the line's own
        skip = stamp.end() if stamp else 0
        whole = trace(line[skip:], redact, parts[-1][2])
        shown = {p for p in whole.at if p >= 0 and not whole.hidden[p]}
        for p in range(len(line) - skip):
            if p not in shown:
                hidden[at[skip + p]] = 1
    return [hidden[positions.start:positions.stop] for positions in texts]


def log_redactor(container: Optional[str], config_path: str) -> Callable[..., str]:
    """secrets.redact_log for the log of ``container``, which for Alertmanager
    and Prometheus also loses URL paths, userinfo and queries, and for
    Alertmanager the secrets of the config at ``config_path`` as it is now. Call
    it once per request, or per chunk of a stream: a changed config is then
    picked up. Secrets of a receiver since removed are only caught inside a URL.

    The function takes the text, or for a stream the frames Docker sent it in,
    which need not end where lines do. Each frame's part of a line is redacted as
    if the line ended there, since a rule for the end of a line may apply to it,
    and a line in several parts is also read whole: what either hides is hidden.

    Blocking (reads the config)."""
    if container == "alertmanager":
        trace = _config_scrubber.get([config_path], lambda: _load_scrubber(config_path))
    elif container == "prometheus":
        trace = scrubber().trace
    else:
        trace = None                    # only the rules of secrets.redact

    def apply(*frames: str) -> str:
        if trace is None and len(frames) == 1:
            return secrets_api.redact_log(frames[0])
        read = trace or _rules_only
        redact = secrets_api.cached_redactor()
        lines = []
        for parts in _lines_of(frames):
            try:
                also = _read_whole(read, parts, redact) if len(parts) > 1 else [None]
                pieces = []
                for (stamp, body, end), hidden in zip(parts, also):
                    pieces.append(Traced.of("", bytearray()) + stamp)
                    if hidden is not None and len(body) < _SHORTEST:    # a tty sends bytes
                        pieces.append(Traced.of(body, hidden) + end)
                    else:
                        pieces.append(read(body, redact, end, hidden))
                lines.append(Traced.joined(pieces).shown())     # one "***" for a run
            except Exception as e:      # show nothing rather than unscrubbed text
                note = f"(not shown: scrubbing it failed with {type(e).__name__})"
                lines.append(parts[0][0] + note + parts[-1][2])
        return "".join(lines)

    return apply
