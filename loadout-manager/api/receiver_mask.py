"""Secrets of Alertmanager's receivers: how alert routing shows them, and how
they are taken out of text that quotes them (the loadout-manager log, and the
container logs the UI shows).

A receiver's secret is often part of its URL (a Slack, Discord or Teams webhook
path, an ntfy topic, "user:password@"), so it is not one of the values of
docker/.env that secrets.redact knows.
"""

import logging
import re
from typing import Any, Callable, Dict, Optional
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
_YAML_QUOTED = re.compile(r"(!!\w+ )`[^`]*`")       # Go: the start of the value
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
    """The user name, query values and fragment of ``url`` that do not look
    secret, and so are not searched for on their own: blanking "high", "true" or
    "alert" everywhere would make the log unreadable. A password, and the value
    of a parameter named like a secret, are searched for all the same."""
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
            plain.add(item)
        else:
            (secret if _SECRET_PARAM.search(unquote(name)) else plain).add(value)
    return {w for w in plain - secret if not _looks_secret(w)}


def _secrets_in(config: Any):
    """What to take out of text about ``config``: every form of each secret and
    URL in it, with what stands for it, and the forms of the parts of its URLs.

    The parts are searched for on their own, as words: userinfo, query,
    fragment, the whole path, and of its segments only those that look like a
    token. A segment of 6 or more characters with a digit does, and so does a
    last segment that has a digit or is 16 characters or longer. A short plain
    word does not: the default receiver ends in "/webhook", and blanking that
    word everywhere would make Alertmanager's messages unreadable. A path of
    one segment is the whole path, so it is searched for whatever it looks like
    (an ntfy topic).

    The same test, a digit or 16 characters, applies to a user name, a query
    value and a fragment (_plain_words) and to the integration keys of
    _KEY_FIELDS ("routing_key: critical" is not blanked). Every other secret
    field is blanked whatever it looks like.

    Under a map of _SECRET_MAP_KEYS neither exception holds: each value is
    blanked, and so is everything in one that is a URL."""
    whole: Dict[str, str] = {}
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
                whole.update((form, "***") for form in echo_forms(text.strip()))
            # a URL in a map (redirect_url) may be quoted in part
            if not (mapped and ("://" in value or secret_kind(keys[-1]) == "url")):
                continue
        else:
            shown = mask_url(value)
            if shown != value:
                whole.update((form, shown) for form in echo_forms(value))
        plain = set() if mapped else _plain_words(value)
        found = [s for s in url_secrets(value) if s not in plain]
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
    return whole, parts


def scrubber(*configs: Any) -> Callable[[str], str]:
    """A function that takes the secrets of ``configs`` out of a text and masks
    every URL in it as GET shows a receiver's. The secrets are collected once,
    for many lines in a row."""
    whole: Dict[str, str] = {}
    parts: set = set()
    for config in configs:
        found_whole, found_parts = _secrets_in(config)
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

    def apply(text: str) -> str:
        for form, shown in wholes:              # a whole before its parts
            text = text.replace(form, shown)
        if "://" in text:
            text = _URL_IN_TEXT.sub(lambda m: mask_url(m.group()), text)
        for form, pattern in patterns:
            if form in text:
                text = pattern.sub("***", text)
        return _YAML_QUOTED.sub(r"\1`***`", text) if "!!" in text else text

    return apply


def scrub_error(text: str, *configs: Any) -> str:
    """Text from Alertmanager as the log may hold it: without the secrets of
    ``configs``, with every URL masked, and without what secrets.redact knows.
    Cut last, so no secret is left in half."""
    try:
        return secrets_api.redact(scrubber(*configs)(text[:_SCAN_CHARS]))[:_ERROR_CHARS]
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
        lines = []
        for line in text.splitlines(keepends=True):
            stamp = secrets_api.LOG_STAMP.match(line)
            head = stamp.end() if stamp else 0
            body = line[head:].rstrip("\r\n")
            try:
                clean = scrub(body)
            except Exception as e:      # show nothing rather than unscrubbed text
                clean = f"(not shown: scrubbing it failed with {type(e).__name__})"
            lines.append(line[:head] + clean + line[head + len(body):])
        return secrets_api.redact_log("".join(lines))

    return apply
