"""
Every /api/... URL the React UI calls must be served by a backend route.

URLs are scraped from ui/src (string and template literals); ``${...}`` becomes a
placeholder segment. The path tests match by path only. A second set of tests
parses each ``fetch(url, {method})`` call and also requires the route to accept
that HTTP method, so a POST to a path that only has GET (e.g. POST /api/keys)
is caught.

This replaces the old test_step*.py scripts, which only checked that hand-listed
routes existed on each router.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
UI_SRC = REPO / "ui" / "src"
URL = re.compile(r"""['"`](/api/[^'"`?\s]*)""")

# Template URLs whose variables pick a route rather than an id.
EXPAND = {
    "/api/services/x/x": ["/api/services/x/start", "/api/services/x/stop"],
}

# UI calls with no backend route today (UI-1). Remove an entry when the
# endpoint is added; strict xfail fails the run until you do.
MISSING = {
    # The two below are the unbuilt part of the Resources panel (plan/UI/Steps/06-resources-panel.md)
    # and each needs a product decision, not just a route:
    #  - upload: where files land, size limits and a writable mount (datasets/ is a bind
    #    mount shared with the training containers).
    #  - re-embed: which embedding model and source to re-embed with, and the VRAM it needs.
    # Not listed any more: GET /api/storage/buckets/{bucket} (the Datasets/Checkpoints tabs wanted
    # {raw, formatted, images} and {runs: [{name, type, date, base_model, files}]}, i.e. a dataset and
    # checkpoint layout the trainers do not write today, and DatasetsTab's preview wants columns).
    # Those tabs no longer call it: they say "listing is not available yet" until that layout is decided.
    "/api/storage/upload":       "no upload endpoint; Datasets upload cannot work",
    "/api/vectors/re-embed":     "no re-embed endpoint",
}

# UI calls whose path exists but whose HTTP method does not (UI-1b). Keyed by
# "METHOD path". Strict xfail, like MISSING.
WRONG_METHOD = {}

FETCH = re.compile(r"\bfetch\(")
METHOD = re.compile(r"""\bmethod\s*:\s*['"`](\w+)['"`]""")


def _fetch_calls():
    """Yield (METHOD, path, source) for every fetch(<api url literal>, ...) call."""
    for f in sorted(UI_SRC.rglob("*.js*")):
        text = f.read_text(encoding="utf-8")
        for m in FETCH.finditer(text):
            depth, i = 1, m.end()
            while i < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            call = text[m.end():i]
            u = URL.match(call.lstrip())
            if not u:
                continue
            mm = METHOD.search(call)
            method = mm.group(1).upper() if mm else "GET"
            path = re.sub(r"\$\{[^}]*\}", "x", u.group(1)).rstrip("/")
            yield method, path, f.relative_to(REPO).as_posix()


def _ui_paths():
    paths = {}
    for f in sorted(UI_SRC.rglob("*.js*")):
        for m in URL.finditer(f.read_text(encoding="utf-8")):
            p = re.sub(r"\$\{[^}]*\}", "x", m.group(1)).rstrip("/")
            paths.setdefault(p, f.relative_to(REPO).as_posix())
    return paths


UI_PATHS = _ui_paths()


def _params():
    for path, source in sorted(UI_PATHS.items()):
        marks = []
        if path in MISSING:
            marks.append(pytest.mark.xfail(
                strict=True, reason=f"UI-1: {source} calls {path}; {MISSING[path]}"))
        yield pytest.param(path, id=path, marks=marks)


@pytest.fixture(scope="module")
def api_routes(main_module):
    # The OpenAPI schema, not app.routes: newer FastAPI wraps included routers
    # lazily, so walking app.routes does not see them.
    paths = [p for p in main_module.app.openapi()["paths"] if p.startswith("/api")]
    return [re.compile("[^/]+".join(map(re.escape, re.split(r"\{[^}]+\}", p))) + "$")
            for p in paths]


def test_ui_source_was_scanned():
    assert len(UI_PATHS) > 50, "URL scrape found almost nothing; did ui/src move?"


def test_missing_list_is_not_stale():
    assert set(MISSING) <= set(UI_PATHS), set(MISSING) - set(UI_PATHS)


@pytest.mark.parametrize("path", _params())
def test_ui_call_has_a_backend_route(path, api_routes):
    for concrete in EXPAND.get(path, [path]):
        assert any(r.match(concrete) for r in api_routes), concrete


UI_CALLS = {}
for _m, _p, _src in _fetch_calls():
    UI_CALLS.setdefault((_m, _p), _src)


def _method_params():
    for (method, path), source in sorted(UI_CALLS.items()):
        key = f"{method} {path}"
        marks = []
        if path in MISSING:
            marks.append(pytest.mark.xfail(
                strict=True, reason=f"UI-1: {source} calls {path}; {MISSING[path]}"))
        elif key in WRONG_METHOD:
            marks.append(pytest.mark.xfail(
                strict=True, reason=f"UI-1b: {source} {key}; {WRONG_METHOD[key]}"))
        yield pytest.param(method, path, id=key, marks=marks)


@pytest.fixture(scope="module")
def api_methods(main_module):
    """[(path regex, {METHODS})] from the OpenAPI schema."""
    out = []
    for p, ops in main_module.app.openapi()["paths"].items():
        if p.startswith("/api"):
            rx = re.compile("[^/]+".join(map(re.escape, re.split(r"\{[^}]+\}", p))) + "$")
            out.append((rx, {m.upper() for m in ops}))
    return out


def test_fetch_calls_were_scanned():
    assert len(UI_CALLS) > 50, "fetch scrape found almost nothing"


def test_wrong_method_list_is_not_stale():
    assert set(WRONG_METHOD) <= {f"{m} {p}" for m, p in UI_CALLS}


@pytest.mark.parametrize("method,path", _method_params())
def test_ui_call_method_is_served(method, path, api_methods):
    for concrete in EXPAND.get(path, [path]):
        allowed = set().union(*(ms for rx, ms in api_methods if rx.match(concrete)))
        assert method in allowed, f"{method} {concrete}: route allows {sorted(allowed)}"
