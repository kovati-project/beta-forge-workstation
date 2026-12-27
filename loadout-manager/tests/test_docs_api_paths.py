"""The API calls the docs, help pages and scripts name must exist.

test_ui_api_contract.py checks what the UI calls; this checks what people are
told to call. Two forms are read, because they can only mean this API (or are on
the short list in OTHER):

* a URL on port 8800 (the API) or 8801 (the model endpoint), anywhere in a doc,
  a help page, a script or a config. On a ``curl`` line the method is checked
  too (``-X``, else POST with a body, else GET);
* a code span that is an ``/api/...`` path, or a method and a path, in the docs
  and help pages: ```GET /api/alerts```, ``<span className="help-code">``.

A path written without a method may name a group (`/api/admin/*`, `/api/mcp`).
``<name>``, ``{name}``, ``$name`` and ``*`` stand for one segment, ``a|b`` and
``{a,b}`` for each of them. plan/deployment/ is read like the docs. Not read:
the rest of plan/ (plan/steps/ and plan/UI/ are design specs that keep routes as
first planned), docs/validation/ (dated reports), CHANGELOG.md and
scripts/archive/ (history).
"""

import itertools
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

# Code-span /api paths that are not routes of this app, each allowed only in the
# files named here. A path its file no longer names fails the run.
OTHER = {
    # The Whisper server's loaded-model list.
    "/api/ps": {"docs/troubleshooting-runbook.md"},
    # OpenHands' own settings route.
    "/api/settings": {"docs/runbooks/adapress-catchup-2026-12.md"},
    # Removed in #288; the security doc says it answers 404.
    "/api/auth/users": {"docs/security-api-access.md"},
}

# Read for URLs only: its /api paths are those of the apps behind Caddy.
NO_SPANS = {"docs/runbooks/caddy-subpaths.md"}

PROSE = ("README.md", "scripts/README.md", "docs/*.md", "docs/runbooks/*.md", "docs/security/*.md",
         "plan/deployment/*.md", "ui/src/components/help/sections/*.jsx")
COMMANDS = PROSE + ("scripts/*.sh", "scripts/*.ps1", "scripts/*.py", "scripts/lib/*.sh", "configs/**/*")

URL = re.compile(r":(8800|8801)(/[^\s'\"`|;,()\[\]\\]*)")
SPAN = re.compile(r"`([^`\n]+)`|className=\"help-code\">([^<{]+)<")
VERB = r"(?:GET|POST|PUT|PATCH|DELETE)"
CALL = re.compile(rf"^(?:({VERB}(?:[|/]{VERB})*) +)?(/\S*)")
ROOT_WRITES = ("/activate", "/stop", "/loadouts", "/status", "/schedule")
ANY = None      # a segment the doc leaves open


def _read(patterns):
    for pattern in patterns:
        for path in sorted(REPO.glob(pattern)):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            # A command continued with a backslash is one command.
            yield path.relative_to(REPO).as_posix(), re.sub(r"\\\n\s*", " ", text)


def _curl_method(command):
    """The method a curl command line sends, or "" when it is not one."""
    if not re.search(r"\bcurl\b", command):
        return ""
    explicit = re.search(rf"(?:\s-[A-Za-z]*X\s*|--request[ =])({VERB})\b", command)
    if explicit:
        return explicit.group(1)
    return "POST" if re.search(r"\s(-d|--data\S*|-F|--form\S*|--json)\s", command) else "GET"


def url_mentions(text):
    """(port, methods, path) for every URL on 8800/8801."""
    for line in text.split("\n"):
        # `a; curl ...` and `curl ... | jq` are separate commands.
        for command in re.split(r";\s|&&|\|\||\s\|\s", line):
            for port, path in URL.findall(command):
                yield port, _curl_method(command), path


def span_mentions(text):
    """(methods, path) for every code span that names a call to this API."""
    for match in SPAN.finditer(text):
        call = CALL.match((match.group(1) or match.group(2)).strip())
        if not call:
            continue
        methods, path = call.group(1) or "", call.group(2)
        if path.startswith("/api/") or (methods and path.startswith(ROOT_WRITES)):
            yield methods, path


def _variants(path):
    """The segment lists a written path stands for, and whether it names a group."""
    path = path.split("?")[0].rstrip(".:…")
    group = path.endswith(("*", "/"))
    path = re.sub(r"<[^>]*>?|\$\{[^}]*\}|\$\([^)]*\)|\$\w+|\{[^},]*\}", "*", path)
    path = path.rstrip("*/") if group else path
    segments = []
    for segment in filter(None, path.split("/")):
        listed = re.fullmatch(r"\{(.*,.*)\}", segment)
        choices = listed.group(1).split(",") if listed else segment.split("|")
        segments.append([ANY if "*" in c else c for c in choices])
    return [list(v) for v in itertools.product(*segments)], group


def served(routes, methods, path):
    """Whether every variant of `path` is a route that takes one of `methods`."""
    variants, group = _variants(path)
    wanted = set(re.findall(VERB, methods))

    def fits(doc, route):
        if len(doc) > len(route) or (len(doc) < len(route) and wanted and not group):
            return False
        return all(d is ANY or r.startswith("{") or d == r for d, r in zip(doc, route))

    return all(any(fits(v, route) and (not wanted or wanted & verbs) for route, verbs in routes)
               for v in variants)


def _table(app, extra):
    routes = [(p.strip("/"), {m.upper() for m in ops}) for p, ops in app.openapi()["paths"].items()]
    return [([s for s in p.split("/") if s], verbs) for p, verbs in routes + extra]


@pytest.fixture(scope="module")
def apps(main_module):
    """Route tables by port. The extras are served but not in the OpenAPI schema."""
    from api import llm_proxy

    extra = [(p, {"GET"}) for p in ("", "docs", "redoc", "openapi.json", "ws")]
    proxy = [(["v1", "models"], {"GET"}), (["v1", "models", "{id}"], {"GET"})]
    proxy += [(["v1"] + ["{p}"] * n, {"GET", "POST"}) for n in (1, 2, 3)]
    assert llm_proxy.app.openapi_url is None      # hence the table written out above
    return {"8800": _table(main_module.app, extra), "8801": proxy}


def test_urls_on_the_api_ports_are_served(apps):
    seen, wrong = 0, []
    for name, text in _read(COMMANDS):
        for port, method, path in url_mentions(text):
            seen += 1
            if not served(apps[port], method, path):
                wrong.append(f"{name}: {method or 'any method'} :{port}{path}")
    assert seen > 100, "the scan found almost nothing; did the docs move?"
    assert not wrong, "no such route:\n" + "\n".join(wrong)


def test_api_paths_in_docs_and_help_are_served(apps):
    seen, used, wrong = 0, set(), []
    for name, text in _read(PROSE):
        if name in NO_SPANS:
            continue
        for methods, path in span_mentions(text):
            seen += 1
            if served(apps["8800"], methods, path):
                continue
            other = next((o for o, files in OTHER.items() if name in files
                          and (path == o or path.startswith((o + "/", o + "?")))), None)
            if other:
                used.add((other, name))
            else:
                wrong.append(f"{name}: {methods or 'any method'} {path}")
    assert seen > 50, "the scan found almost nothing; did the docs move?"
    assert not wrong, "no such route:\n" + "\n".join(wrong)
    unused = {(o, f) for o, files in OTHER.items() for f in files} - used
    assert not unused, f"OTHER allows paths these files no longer name: {unused}"


@pytest.mark.parametrize("methods,path,expected", [
    ("", "/api/alerts", True),
    ("GET", "/api/alerts?x=1", True),
    ("POST", "/api/alerts", False),                       # wrong method
    ("GET", "/api/models", False),                        # a group is not a call
    ("", "/api/models", True),
    ("", "/api/storage/upload", False),                   # never built
    ("", "/api/keys/<name>/rotate", False),
    ("POST", "/api/services/{name}/start|stop", True),
    ("POST", "/api/training/start|pause", False),
    ("GET", "/api/metrics/{gpu,system}", True),
    ("", "/api/metrics/*/history", True),
    ("", "/api/admin/*", True),
    ("POST", "/activate/<profile>", True),
    ("GET", "/activate/<profile>", False),
])
def test_the_matcher(apps, methods, path, expected):
    assert served(apps["8800"], methods, path) is expected


def test_curl_lines_are_read_with_their_method():
    text = ("curl -sX POST http://localhost:8800/stop; curl http://h:8800/status | jq\n"
            "curl -d '{}' \\\n  http://localhost:8800/schedule\n"
            "see http://localhost:8800/docs")
    text = re.sub(r"\\\n\s*", " ", text)
    assert list(url_mentions(text)) == [("8800", "POST", "/stop"), ("8800", "GET", "/status"),
                                        ("8800", "POST", "/schedule"), ("8800", "", "/docs")]
