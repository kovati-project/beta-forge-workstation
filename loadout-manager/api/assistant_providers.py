"""Hosted-model adapters for the loadout assistant: Anthropic (Messages API) and
Amazon Bedrock (Converse API).

The assistant's tool loop (api/assistant.py) keeps one canonical conversation in
the OpenAI chat shape:

    {"role": "system" | "user" | "assistant" | "tool", "content": str,
     "tool_calls": [{"id", "type": "function", "function": {"name", "arguments": <JSON str>}}],
     "tool_call_id": str}                       # on role "tool"

and one canonical tool list ({"type": "function", "function": {name, description,
parameters}}). An adapter here does exactly two things for its provider: translate
that conversation and tool list into the provider's request, and translate the
reply back into one canonical assistant message. The loop, the proposal/confirm
flow and self-protection never see a provider-specific shape. In that reply a
call's "id" is what the provider sent, None if it sent none; the tool loop names
such a call.

Nothing here follows redirects or logs a request body. Errors are
AssistantUnavailable (the caller maps it to HTTP 502); whatever an upstream said
goes through scrub() before it is put into one.

Bedrock endpoint: always https://bedrock-runtime.<region>.amazonaws.com, built
from a region that matched REGION_RE. There is no way to give it a URL.
Authentication is either a Bedrock API key (bearer token) or the standard AWS
credential chain through boto3, signed with SigV4. boto3 is imported only when a
Bedrock config using the credential chain is actually used.
"""

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from . import limits
from .json_depth import MAX_DEPTH, too_deep, well_formed
from .secrets import blank_forms, in_turn, known_secrets
from .url_mask import (echo_forms, parseable, request_logged_as, requestable,
                       shown_request, url_secrets)

logger = logging.getLogger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"
MAX_TOKENS = 1500

# us-east-1, eu-central-1, ap-southeast-2, us-gov-west-1, cn-north-1, il-central-1 ...
REGION_RE = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-[0-9]{1,2}$")
# Foundation model IDs, inference-profile IDs and inference-profile/model ARNs.
BEDROCK_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._/-]{0,2047}$")


class AssistantUnavailable(RuntimeError):
    """The model server could not be reached or returned an unusable reply."""


# ── Upstream text in error messages ──────────────────────────────────────────
# An upstream can echo what it was sent: the request path with its query (a
# 404's "Cannot POST /v1?..."), or a header holding the key.

ERROR_CHARS = 300           # of an upstream's text, shown in an error
_SCAN_CHARS = 100_000       # of it, searched by the slower patterns; values in twice that
# A saved URL can be refused for an "@" in its path, or for an unencoded "/", "?"
# or "#" in a password; a new one holds no user name or password at all.
INVALID_URL = ("The saved URL is not valid. Re-enter it without a user name or password, "
               "and write any '@' in its path as %40.")
_CREDENTIAL_HEADERS = ("authorization", "x-api-key", "x-amz-security-token")


def scrub(text: str, cfg: Dict, *also: Optional[str]) -> str:
    """Text from, or about, the upstream as a client may see it: without cfg's
    API key, the secret parts of its base_url, the values in ``also``, and what
    secrets.redact knows. Cut to ERROR_CHARS last, so no secret is left in half.
    Of the values given here, those under 4 characters are not searched for on
    their own.

    All the values, those of docker/.env and the environment with them, are
    looked for in the text as it came, so that none breaks the match of another
    (secrets.blank_forms). redact()'s patterns (NAME=value, URLs) read it
    afterwards, and can miss what goes by a name that was blanked as a value.

    A very long text is searched only at its start, and can come out as just
    "***": where values overlap in one over _SCAN_CHARS long, or make up most
    of it."""
    values = [cfg.get("api_key"), *also, *url_secrets(cfg.get("base_url") or "")]
    forms = {f for v in values if v for f in echo_forms(v) if len(f) >= 4}
    ordered = sorted(forms, key=len, reverse=True)          # a whole before its parts
    env_forms, patterns = known_secrets()

    # the cuts are inside, so that blank_forms hides what they would have cut off
    def rules(t):
        return blank_forms(t[:_SCAN_CHARS], env_forms, patterns)[:ERROR_CHARS]

    string = text if isinstance(text, str) else text.text     # a Traced in the tests
    if len(string) > 2 * _SCAN_CHARS:
        text = text[:2 * _SCAN_CHARS]
        # A value cut in two at the end must lie past what rules() reads, also
        # with one form replaced after another.
        longest = max(map(len, [*ordered, *env_forms]), default=0)
        if len(in_turn(string[:2 * _SCAN_CHARS], ordered)) < _SCAN_CHARS + longest:
            return "***"
    shown = blank_forms(text, ordered, rules, longest=_SCAN_CHARS, more=env_forms)
    return well_formed(shown[:ERROR_CHARS])     # a "***" put in can make it longer


# A tool call cut off by the token limit has arguments that are not what the
# model meant; running it, or telling the model its arguments were invalid, would
# only mislead. No call of the cut reply is run; those of earlier steps of the
# same turn have been, and the tool loop adds their writes to the text.
def truncated() -> AssistantUnavailable:
    return AssistantUnavailable(
        "The model's reply hit the max_tokens limit in the middle of a tool call, so it "
        "was not run. Ask again, or ask for a smaller change.")


# ── Endpoints ────────────────────────────────────────────────────────────────

def _host_of(shown: str) -> str:
    """The host an error names. A mask of a misread URL need not be parseable."""
    return (parseable(shown) and urlsplit(shown).hostname) or "the model server"


def require_url(url: str) -> None:
    """Refuse a saved URL no request can be made to, without repeating it."""
    if not requestable(url):
        raise AssistantUnavailable(INVALID_URL)


def validate_region(region: Any) -> str:
    if (not isinstance(region, str) or len(region) > limits.MAX_REGION
            or not REGION_RE.fullmatch(region.strip())):
        raise ValueError("region must be an AWS region name such as us-east-1 or eu-central-1")
    return region.strip()


def validate_bedrock_model(model: Any) -> str:
    if not isinstance(model, str) or not BEDROCK_MODEL_RE.fullmatch(model.strip()):
        raise ValueError("model must be a Bedrock model ID, inference profile ID or ARN "
                         "(letters, digits and : . _ / - only)")
    return model.strip()


def bedrock_host(region: str) -> str:
    region = validate_region(region)
    suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    return f"bedrock-runtime.{region}.{suffix}"


def bedrock_url(region: str, model: str) -> str:
    """The Converse URL. The model ID is one path segment (':' and '/' escaped)."""
    return (f"https://{bedrock_host(region)}/model/"
            f"{quote(validate_bedrock_model(model), safe='')}/converse")


def join_url(base_url: str, path: str) -> str:
    """``base_url`` with ``path`` added to its path. A query saved in base_url
    stays a query; a fragment, which is never sent, is dropped."""
    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, f"{parts.path.rstrip('/')}/{path}",
                       parts.query, ""))


def anthropic_url(base_url: str, path: str) -> str:
    parts = urlsplit(base_url)
    prefix = parts.path.rstrip("/")
    if prefix.endswith("/v1"):
        prefix = prefix[:-3]
    return join_url(urlunsplit(parts._replace(path=prefix)), f"v1/{path}")


# ── Shared bits ──────────────────────────────────────────────────────────────

def _parse_args(raw: Any) -> Dict:
    try:
        args = json.loads(raw or "{}") if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return {}
    return args if isinstance(args, dict) and not too_deep(args) else {}


def _is_error_result(content: Any) -> bool:
    try:
        body = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return False
    return isinstance(body, dict) and "error" in body


def _split_system(messages: List[Dict]) -> Tuple[str, List[Dict]]:
    system = "\n\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
    return system, [m for m in messages if m.get("role") != "system"]


# What Anthropic and Bedrock call a reply that a token limit ended.
_CUT_OFF = ("max_tokens", "model_context_window_exceeded")


def _canonical(texts: List[Any], calls: List[Dict], cut_off: bool = False) -> Dict:
    """``texts`` are the reply's text parts as they came. One that is not a string
    is left out of a turn that also calls tools; on its own it was part of the
    answer, so that is an error (as for an OpenAI-compatible server's content).
    ``cut_off``: the token limit ended the reply (assistant._complete)."""
    if calls and cut_off:
        raise truncated()
    text = [t for t in texts if isinstance(t, str)]
    if len(text) < len(texts) and not calls:
        raise AssistantUnavailable("the model's reply has content that is not text")
    msg: Dict[str, Any] = {"role": "assistant", "content": "\n".join(text)}
    if calls:
        msg["tool_calls"] = calls
    if cut_off:
        msg["cut_off"] = True
    return msg


# json.dumps cannot write input that is too deep. This stands in for it: just
# over the limit, so the tool loop refuses it and tells the model why.
_TOO_DEEP_ARGS = "[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1)


def _call(call_id: Any, name: Any, args: Any) -> Dict:
    arguments = (_TOO_DEEP_ARGS if too_deep(args)
                 else json.dumps(args if isinstance(args, dict) else {}))
    # A missing id or name is left to the tool loop, which knows the step: an
    # id made here would be made again by the next reply.
    return {"id": call_id, "type": "function",
            "function": {"name": name or "", "arguments": arguments}}


async def in_time(request: Awaitable[httpx.Response], seconds: float, name: str) -> httpx.Response:
    """The response to ``request``, whose whole answer has ``seconds``: httpx's own timeout
    starts again with every piece that arrives. Call it inside ``async with`` of the
    client, which then closes the connection."""
    try:
        return await asyncio.wait_for(request, seconds)
    except asyncio.TimeoutError:
        raise AssistantUnavailable(f"{name} did not finish its answer within {seconds:g} s")


async def _post(url: str, headers: Dict[str, str], payload: bytes, timeout: float,
                cfg: Dict) -> Dict:
    """POST and return the JSON body of a 200; anything else is AssistantUnavailable.
    Redirects are not followed."""
    shown = shown_request(cfg.get("base_url") or "", url)       # bedrock has no base_url
    host = _host_of(shown)
    try:
        with request_logged_as(shown):
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await in_time(c.post(url, headers=headers, content=payload), timeout, host)
    except httpx.HTTPError as e:
        raise AssistantUnavailable(f"{host} unreachable: {type(e).__name__}: "
                                   f"{scrub(str(e), cfg)}")
    if r.status_code != 200:
        raise AssistantUnavailable(_error_text(r, host, cfg, headers))
    try:
        body = r.json()
    except (ValueError, RecursionError):        # or too deep for the parser
        raise AssistantUnavailable(f"{host} returned a reply that is not JSON")
    if not isinstance(body, dict):
        raise AssistantUnavailable(f"{host} returned an unexpected body")
    return body


def _error_text(r: httpx.Response, host: str, cfg: Dict, headers: Dict[str, str]) -> str:
    detail = ""
    try:
        body = r.json()
        if isinstance(body, dict):
            err = body.get("error")
            detail = (err.get("message") if isinstance(err, dict) else err) or body.get("message") or ""
    except (ValueError, RecursionError):
        pass
    if too_deep(detail):
        detail = ""                             # str() would recurse into it
    # what was sent to authenticate, also where cfg has no key (AWS SigV4)
    sent = [v for k, v in headers.items() if k.lower() in _CREDENTIAL_HEADERS]
    detail = scrub(str(detail or r.text), cfg, *sent)
    hint = ""
    if r.status_code in (401, 403):
        hint = " (the key or credentials were refused)"
    return f"{host} returned HTTP {r.status_code}{hint}: {detail}"


# ── Anthropic: Messages API ──────────────────────────────────────────────────

def anthropic_headers(cfg: Dict) -> Dict[str, str]:
    # The key is the whole value here, and a value cannot start with a space or a
    # tab. A stored key can; after "Bearer " it is sent as it is.
    return {"content-type": "application/json", "anthropic-version": ANTHROPIC_VERSION,
            "x-api-key": (cfg.get("api_key") or "").lstrip(" \t")}


def to_anthropic(messages: List[Dict], tools: List[Dict]) -> Dict:
    """{system, messages, tools} for POST /v1/messages (model and limits added by the caller)."""
    system, rest = _split_system(messages)
    out: List[Dict] = []
    for m in rest:
        role = m.get("role")
        if role == "tool":
            block: Dict[str, Any] = {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                                     "content": m.get("content") or ""}
            if _is_error_result(m.get("content")):
                block["is_error"] = True
            prev = out[-1] if out else None
            if prev and prev["role"] == "user" and isinstance(prev["content"], list) \
                    and all(b.get("type") == "tool_result" for b in prev["content"]):
                prev["content"].append(block)       # all results of one turn go in one message
            else:
                out.append({"role": "user", "content": [block]})
        elif role == "assistant":
            blocks: List[Dict] = []
            if (m.get("content") or "").strip():
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                blocks.append({"type": "tool_use", "id": tc.get("id", ""), "name": fn.get("name", ""),
                               "input": _parse_args(fn.get("arguments"))})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "user":
            out.append({"role": "user", "content": m.get("content") or ""})
    body: Dict[str, Any] = {"messages": out}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = [{"name": t["function"]["name"],
                          "description": t["function"].get("description", ""),
                          "input_schema": t["function"].get("parameters")
                          or {"type": "object", "properties": {}}} for t in tools]
    return body


def from_anthropic(body: Dict) -> Dict:
    content = body.get("content")
    if not isinstance(content, list):
        raise AssistantUnavailable("messages returned an unexpected body")
    text, calls = [], []
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and b.get("text"):
            text.append(b["text"])
        elif b.get("type") == "tool_use":
            calls.append(_call(b.get("id"), b.get("name"), b.get("input")))
    return _canonical(text, calls, body.get("stop_reason") in _CUT_OFF)


async def anthropic_complete(cfg: Dict, messages: List[Dict], tools: List[Dict]) -> Dict:
    require_url(cfg["base_url"])
    payload = {"model": cfg["model"], "max_tokens": MAX_TOKENS, **to_anthropic(messages, tools)}
    body = await _post(anthropic_url(cfg["base_url"], "messages"), anthropic_headers(cfg),
                       json.dumps(payload).encode(), cfg.get("timeout_s", 120), cfg)
    return from_anthropic(body)


async def anthropic_list_models(cfg: Dict, timeout: float = 5.0) -> List[str]:
    require_url(cfg["base_url"])
    url = anthropic_url(cfg["base_url"], "models")
    join = "&limit=100" if urlsplit(url).query else "?limit=100"    # params= drops a query
    url, shown = url + join, shown_request(cfg["base_url"], url) + join  # limit is no secret
    host = _host_of(shown)
    headers = anthropic_headers(cfg)
    try:
        with request_logged_as(shown):
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await in_time(c.get(url, headers=headers), timeout, host)
    except httpx.HTTPError as e:
        raise AssistantUnavailable(f"{host} unreachable: {type(e).__name__}: "
                                   f"{scrub(str(e), cfg)}")
    if r.status_code != 200:
        raise AssistantUnavailable(_error_text(r, host, cfg, headers))
    try:
        return [well_formed(m["id"]) for m in r.json().get("data", [])
                if isinstance(m.get("id"), str) and m["id"]]
    except Exception:
        raise AssistantUnavailable(f"{host} returned an unexpected body")


# ── Bedrock: Converse API ────────────────────────────────────────────────────

def to_converse(messages: List[Dict], tools: List[Dict]) -> Dict:
    system, rest = _split_system(messages)
    out: List[Dict] = []
    for m in rest:
        role = m.get("role")
        if role == "tool":
            block = {"toolResult": {"toolUseId": m.get("tool_call_id", ""),
                                    "content": [{"text": m.get("content") or "(empty)"}]}}
            if _is_error_result(m.get("content")):
                block["toolResult"]["status"] = "error"
            prev = out[-1] if out else None
            if prev and prev["role"] == "user" and all("toolResult" in b for b in prev["content"]):
                prev["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif role == "assistant":
            blocks: List[Dict] = []
            if (m.get("content") or "").strip():
                blocks.append({"text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                blocks.append({"toolUse": {"toolUseId": tc.get("id", ""), "name": fn.get("name", ""),
                                           "input": _parse_args(fn.get("arguments"))}})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "user":
            out.append({"role": "user", "content": [{"text": m.get("content") or ""}]})
    body: Dict[str, Any] = {"messages": out, "inferenceConfig": {"maxTokens": MAX_TOKENS}}
    if system:
        body["system"] = [{"text": system}]
    if tools:
        body["toolConfig"] = {"tools": [
            {"toolSpec": {"name": t["function"]["name"],
                          "description": t["function"].get("description", ""),
                          "inputSchema": {"json": t["function"].get("parameters")
                                          or {"type": "object", "properties": {}}}}}
            for t in tools]}
    return body


def from_converse(body: Dict) -> Dict:
    output = body.get("output")
    message = output.get("message") if isinstance(output, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        raise AssistantUnavailable("converse returned an unexpected body")
    text, calls = [], []
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("text"):
            text.append(b["text"])
        elif isinstance(b.get("toolUse"), dict):
            tu = b["toolUse"]
            calls.append(_call(tu.get("toolUseId"), tu.get("name"), tu.get("input")))
    return _canonical(text, calls, body.get("stopReason") in _CUT_OFF)


def _sigv4_headers(url: str, region: str, payload: bytes) -> Dict[str, str]:
    """Headers (incl. Authorization) for a SigV4-signed Converse POST, from the
    standard AWS credential chain. Blocking: the chain can call the instance
    metadata service, so callers use a thread."""
    try:
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
    except ImportError:
        raise AssistantUnavailable(
            "boto3 is not installed in the loadout-manager image, so the AWS credential "
            "chain is unavailable. Install boto3, or use a Bedrock API key instead.")
    try:
        creds = boto3.Session().get_credentials()
        frozen = creds.get_frozen_credentials() if creds is not None else None
    except Exception as e:
        # botocore's text can quote what a credential helper printed, an account
        # or a path: the answer is fixed text, the reason goes to the log.
        logger.warning("AWS credentials could not be loaded: %s: %s",
                       type(e).__name__, scrub(str(e), {}))
        raise AssistantUnavailable(
            f"AWS credentials could not be loaded ({type(e).__name__}): the login may have "
            "expired, or the AWS configuration is wrong. Sign in again or fix it, or use a "
            "Bedrock API key; the reason is in the loadout-manager log.")
    if frozen is None:
        raise AssistantUnavailable(
            "No AWS credentials found (environment variables, ~/.aws, or an instance role). "
            "Provide them to the loadout-manager container, or use a Bedrock API key.")
    req = AWSRequest(method="POST", url=url, data=payload,
                     headers={"Content-Type": "application/json"})
    SigV4Auth(frozen, "bedrock", region).add_auth(req)
    return {k: str(v) for k, v in req.headers.items()}


async def bedrock_headers(cfg: Dict, url: str, payload: bytes) -> Dict[str, str]:
    if cfg.get("auth") == "api_key":
        if not cfg.get("api_key"):
            raise AssistantUnavailable(
                "The stored API key cannot be used; enter it again." if cfg.get("api_key_unusable")
                else "No Bedrock API key is set for this config.")
        return {"Content-Type": "application/json", "Authorization": f"Bearer {cfg['api_key']}"}
    return await asyncio.to_thread(_sigv4_headers, url, cfg["region"], payload)


async def bedrock_complete(cfg: Dict, messages: List[Dict], tools: List[Dict]) -> Dict:
    if not cfg.get("model"):
        raise AssistantUnavailable("Set a Bedrock model or inference profile ID for this config.")
    try:
        url = bedrock_url(cfg.get("region"), cfg["model"])
    except ValueError as e:
        raise AssistantUnavailable(str(e))
    payload = json.dumps(to_converse(messages, tools)).encode()
    headers = await bedrock_headers(cfg, url, payload)
    body = await _post(url, headers, payload, cfg.get("timeout_s", 120), cfg)
    return from_converse(body)
