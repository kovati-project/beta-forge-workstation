"""Secrets of Alertmanager's receivers: how alert routing shows them, and how
they are taken out of text that quotes them (the loadout-manager log, and the
container logs the UI shows).

A receiver's secret is often part of its URL (a Slack, Discord or Teams webhook
path, an ntfy topic, "user:password@"), so it is not one of the values of
docker/.env that secrets.redact knows.
"""

import logging
import re
from typing import Any, Callable, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import yaml

from . import secrets as secrets_api
from .filecache import FileCache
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


class _ConfigLoader(yaml.SafeLoader):
    """safe_load, but a number keeps its text and a date stays text."""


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
_ConfigLoader.add_constructor("tag:yaml.org,2002:timestamp", yaml.SafeLoader.construct_yaml_str)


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
    if k in _SECRET_MAP_KEYS:
        return "secret_map"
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
_ERROR_CHARS = 300          # of Alertmanager's text, in the loadout-manager log
_SCAN_CHARS = 100_000       # of it, searched
_URL_IN_TEXT = re.compile(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>`\\]+""")
_URL_END = re.compile(r"""[\s"'<>`\\]""")     # what ends one
# Go: the start of the value. Found from every "!!", also inside another's
# quotes: which backticks pair up depends on what the line holds before them.
_YAML_QUOTED = re.compile(r"(?=(!!\w+ )(`[^`]*`))")
_TOKEN_CHARS = 16           # a word this long may be a token
# Alertmanager's integration keys: long machine-made text, or a placeholder
_KEY_FIELDS = frozenset({"routing_key", "service_key", "api_key", "user_key"})
# query parameters whose value is searched for whatever it looks like
_SECRET_PARAM = re.compile(r"token|secret|pass|pwd|credential|key|auth|sig", re.IGNORECASE)
# a header value, whose credential may be quoted without its scheme
_CREDENTIAL = re.compile(r"(?:basic|bearer|token|apikey)\s+(\S{8,})", re.IGNORECASE)


def _looks_secret(word: str) -> bool:
    return len(word) >= _TOKEN_CHARS or any(c.isdigit() for c in word)


def _is_integration_key(path: tuple) -> bool:
    """Is ``path`` one of _KEY_FIELDS as a field of an integration? Not where
    the user chose the name: a header, an OAuth2 parameter, a PagerDuty detail."""
    return (len(path) >= 3 and path[-1] in _KEY_FIELDS and isinstance(path[-2], int)
            and str(path[-3]).endswith("_configs"))


def _plain_words(url: str) -> set:
    """The user name, query values and fragment of ``url`` that are short words
    of letters only, and so are not searched for on their own: blanking "high",
    "true" or "alert" everywhere would make the log unreadable. A password, the
    value of a parameter named like a secret and a bare "?value" (which may be a
    token) are searched for all the same."""
    if misread_userinfo(url):       # what looks like a query is part of a password
        return set()
    try:
        parts = urlsplit(url)
    except ValueError:
        return set()
    user, _, password = parts.netloc.rpartition("@")[0].partition(":")
    plain, secret = {user, parts.fragment}, {password}
    for item in parts.query.split("&"):
        name, equals, value = item.partition("=")
        if not equals:
            secret.add(item)
        else:
            (secret if _SECRET_PARAM.search(unquote(name)) else plain).add(value)
    return {w for w in plain - secret if w.isalpha() and len(w) < _TOKEN_CHARS}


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
    """What to take out of text about ``config``: every form of each secret,
    every form of each URL that alert routing would mask, and the forms of the
    parts of its URLs.

    The parts are searched for on their own, as words: userinfo, query,
    fragment, the whole path, and of its segments only those that look like a
    token. A segment of 6 or more characters with a digit does, and so does a
    last segment that has a digit or is 16 characters or longer. A short plain
    word does not: the default receiver ends in "/webhook", and blanking that
    word everywhere would make Alertmanager's messages unreadable. A path of
    one segment is the whole path, so it is searched for whatever it looks like
    (an ntfy topic).

    A user name, a query value or a fragment is left only if it is a short word
    of letters (_plain_words). An integration key of _KEY_FIELDS is left if it
    has no digit and is shorter than 16 ("routing_key: critical"). Every other
    secret field is blanked whatever it looks like.

    Under a map of _SECRET_MAP_KEYS neither exception holds: each value is
    blanked, and so is everything in one that is a URL."""
    secrets: set = set()
    urls: set = set()
    parts: set = set()
    for path, kind, value in receiver_values(config):
        if RECEIVER_SECRET_MASK[0] in value:
            continue
        keys = [str(s).lower() for s in path if isinstance(s, str)]
        mapped = not _SECRET_MAP_KEYS.isdisjoint(keys)
        if kind != "url":
            if _is_integration_key(path) and not _looks_secret(value.strip()):
                continue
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
        plain = set() if mapped else _plain_words(value)
        found = [s for s in url_secrets(value) if s not in plain]
        found += _fragment_secrets(value)
        try:
            path = urlsplit(value).path
        except ValueError:
            path = ""
        segments = [s for s in path.split("/") if s]
        if segments:
            last = segments[-1]
            found.append(path.strip("/"))
            if _looks_secret(last):
                found.append(last)
            found += [s for s in segments if len(s) >= 6 and any(c.isdigit() for c in s)]
        for part in found:
            if part:
                parts.update(echo_forms(part))
    return secrets, urls, parts


# Everything is looked for in the text as it came, and the union is blanked:
# what one match finds cannot be lost because another rewrote the text first.
# A span is (start, end, stand-in, kept): ``kept`` is where the host is that the
# stand-in of a URL names again, else None.
Span = Tuple[int, int, str, Optional[Tuple[int, int]]]


def _hides(span: Span) -> tuple:
    start, end, _, kept = span
    return ((start, kept[0]), (kept[1], end)) if kept else ((start, end),)


def _occurrences(text: str, form: str):
    """Where ``form`` starts in ``text``, overlapping ones included."""
    at = text.find(form)
    while at >= 0:
        yield at
        at = text.find(form, at + 1)


def _url_span(url: str, at: int) -> Optional[Span]:
    """The span that shows the ``url`` found at ``at`` as alert routing would."""
    shown = mask_url(url)
    if shown == url:
        return None
    if "://" not in shown:                      # nothing of it is shown
        return at, at + len(url), shown, None
    start = url.find("://") + 3                 # the scheme stays as written
    netloc = "" if misread_userinfo(url) else urlsplit(url).netloc
    host = netloc.rpartition("@")[2]
    kept = None
    if host:
        if not url.startswith(netloc, start):
            return at + start, at + len(url), "***", None
        end = at + start + len(netloc)
        kept = (end - len(host), end)
    return at + start, at + len(url), shown.split("://", 1)[1], kept


def _pieces(text: str, spans, offset: int = 0) -> list:
    """``text`` as it is shown with ``spans`` blanked: stand-ins, and the
    (start, end) of what is copied from it. Spans that overlap or touch are one."""
    spans = sorted(spans, key=lambda s: s[:2])
    out: list = []
    done = i = 0
    while i < len(spans):
        start, end = spans[i][:2]
        j = i + 1
        while j < len(spans) and spans[j][0] <= end:
            end = max(end, spans[j][1])
            j += 1
        out.append((offset + done, offset + start))
        out += _stand_in(text, spans[i:j], start, end, offset)
        done, i = end, j
    out.append((offset + done, offset + len(text)))
    return out


def _stand_in(text: str, cluster: list, start: int, end: int, offset: int) -> list:
    for s, e, shown, kept in cluster:
        if (s, e) != (start, end) or shown == "***":
            continue
        if not kept:
            return [shown]
        a, b = kept     # the host it names, less what other spans hide of it
        hits = [(max(x, a) - a, min(y, b) - a, "***", None)
                for other in cluster for x, y in _hides(other) if x < b and y > a]
        return [*_pieces(text[a:b], hits, offset + a), shown[b - a:]]
    return ["***"]


def _join(text: str, pieces: list) -> str:
    return "".join(p if isinstance(p, str) else text[p[0]:p[1]] for p in pieces)


def _is_word(char: str) -> bool:
    return char.isalnum() or char in "_-"


def _neutral(text: str, hidden: set) -> str:
    """``text`` without what would end a URL inside what is hidden anyway, so
    that a URL holding a secret with a space or a quote is still read to its end."""
    ends = {m.start() for m in _URL_END.finditer(text)} & hidden
    if not ends:
        return text
    return "".join("x" if i in ends else c for i, c in enumerate(text))


def scrubber(*configs: Any) -> Callable[..., str]:
    """A function that takes the secrets of ``configs`` out of a text and masks
    every URL in it as GET shows a receiver's. The secrets are collected once,
    for many lines in a row. ``also(text)`` gives (start, end) of more to blank,
    looked for in the same text."""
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
    # not inside a longer word: the path ".../webhook" is not the field
    # "webhook_configs". On the left, only where the part starts with a word.
    parts = [(f, bool(re.match(r"\w", f))) for f in sorted(parts) if len(f) >= 4]

    def find(text: str, also: Optional[Callable] = None) -> List[Span]:
        spans = {(s, e, "***", None) for s, e in also(text)} if also else set()
        for form in secrets:
            spans.update((at, at + len(form), "***", None) for at in _occurrences(text, form))
        for form, literal in urls:
            for at in _occurrences(text, form):
                if literal:
                    spans.add(_url_span(form, at))
                else:       # escaped, or cut by a quote or space: to where a URL ends
                    end = _URL_END.search(text, at + len(form))
                    spans.add((at, end.start() if end else len(text), "***", None))
        if "!!" in text:
            spans.update((m.end(1), m.end(2), "`***`", None) for m in _YAML_QUOTED.finditer(text))
        spans.discard(None)
        count = -1
        while count != len(spans):      # one match can give another its word boundary
            count = len(spans)
            hidden = {i for span in spans for a, b in _hides(span) for i in range(a, b)}
            for seen in {text, _neutral(text, hidden)}:
                if "://" in seen:
                    spans.update(_url_span(m.group(), m.start())
                                 for m in _URL_IN_TEXT.finditer(seen))
            spans.discard(None)
            for form, bounded_left in parts:
                for at in _occurrences(text, form):
                    end = at + len(form)
                    if ((not bounded_left or at == 0 or at - 1 in hidden or not _is_word(text[at - 1]))
                            and (end == len(text) or end in hidden or not _is_word(text[end]))):
                        spans.add((at, end, "***", None))
                        hidden.update(range(at, end))
        return list(spans)

    def apply(text: str, also: Optional[Callable] = None) -> str:
        return _join(text, _pieces(text, find(text, also)))

    def visible(text: str, also: Optional[Callable] = None) -> set:
        """The positions of ``text`` that apply() copies (for the tests)."""
        return {i for p in _pieces(text, find(text, also)) if not isinstance(p, str)
                for i in range(*p)}

    apply.visible = visible
    return apply


def scrub_error(text: str, *configs: Any) -> str:
    """Text from Alertmanager as the log may hold it: without the secrets of
    ``configs``, with every URL masked, and without what secrets.redact knows.
    Cut last, so no secret is left in half."""
    try:
        known = secrets_api.redactor()
        return known(scrubber(*configs)(text[:_SCAN_CHARS], known.spans))[:_ERROR_CHARS]
    except Exception as e:              # show nothing rather than unscrubbed text
        return f"(not shown: scrubbing it failed with {type(e).__name__})"


# ── Container logs shown by the API ──────────────────────────────────────────
# Alertmanager's own log quotes receiver URLs. Prometheus quotes the URLs it
# sends to (remote_write, if someone adds it); it holds no receiver.
_config_scrubber = FileCache()      # a log stream asks once per line


def _load_scrubber(config_path: str) -> Callable[[str], str]:
    try:
        with open(config_path, "r") as f:
            return scrubber(load_config(f))
    except Exception as e:      # see load_config for what it raises
        # no message: a parse error quotes the line or value it failed on
        logger.warning("Alertmanager config not readable (%s): only URLs are masked in its log",
                       type(e).__name__)
        return scrubber(None)


def log_redactor(container: Optional[str], config_path: str) -> Callable[[str], str]:
    """secrets.redact_log for the log of ``container``, which for Alertmanager
    and Prometheus also loses URL paths, userinfo and queries, and for
    Alertmanager the secrets of the config at ``config_path`` as it is now. Call
    it once per request, or per chunk of a stream: a changed config is then
    picked up. Secrets of a receiver since removed are only caught inside a URL.

    Blocking (reads the config)."""
    if container == "alertmanager":
        scrub = _config_scrubber.get([config_path], lambda: _load_scrubber(config_path))
    elif container == "prometheus":
        scrub = scrubber()
    else:
        return secrets_api.redact_log

    def apply(text: str) -> str:
        # redact_log runs on the result and goes by names ("password=..."), which
        # the scrub may blank: what it finds in the line as it was is blanked too
        known = secrets_api.cached_redactor().spans
        lines = []
        for line in text.splitlines(keepends=True):
            stamp = secrets_api.LOG_STAMP.match(line)
            head = stamp.end() if stamp else 0
            body = line[head:].rstrip("\r\n")
            try:
                clean = scrub(body, known)
            except Exception as e:      # show nothing rather than unscrubbed text
                clean = f"(not shown: scrubbing it failed with {type(e).__name__})"
            lines.append(line[:head] + clean + line[head + len(body):])
        return secrets_api.redact_log("".join(lines))

    return apply
