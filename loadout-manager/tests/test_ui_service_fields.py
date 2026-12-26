"""
Every field the React UI reads as ``service.<field>`` from a GET /api/services
entry must be one the API sends, and the mock API must send the same fields (#705: the Tools card read
``managed_by_loadout`` for months while the API never sent it, so its lock never
showed). test_ui_api_contract.py checks routes; this checks the fields of this
one reply.

The UI is scanned for ``service.<field>`` and ``service?.<field>``, the name the
Tools and Dashboard components give an entry of state.services, with comments
left out. Not caught: fields read by destructuring or under another name (such
as ``s.<field>``); name an entry ``service`` where a field of it is read.
"""

import re
from pathlib import Path

from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
UI_SRC = REPO / "ui" / "src"
MOCK_DATA = REPO / "ui" / "tools" / "mock-api" / "data.js"
# Not part of a longer name or a host (my-service.local, x.service.y).
FIELD = re.compile(r"(?<![\w$.\-])service\??\.([A-Za-z_]\w*)\b")
# /* ... */ and // to the end of the line (not the // of a URL in a string).
COMMENT = re.compile(r"/\*.*?\*/|(?:^|(?<=\s))//[^\n]*", re.S | re.M)

# Read by the UI but not sent by GET /api/services, on purpose. Remove an entry
# when the API sends it; test_not_sent_list_is_not_stale fails until you do.
NOT_SENT = {
    "name": "added by ServiceGroup from the key of state.services",
    "cpu_pct": "no CPU figure is sent; the card shows a dash",
    "mem_gb": "no memory figure is sent; the card shows nothing",
}


def _ui_fields():
    found = {}
    for f in sorted(UI_SRC.rglob("*.js*")):
        for m in FIELD.finditer(COMMENT.sub("", f.read_text(encoding="utf-8"))):
            found.setdefault(m.group(1), f.relative_to(REPO).as_posix())
    return found


def _api_fields(svc):
    svc.install(FakeContainer("searxng", "running"))
    body = svc.api.client.get("/api/services").json()
    keys = {tuple(sorted(s)) for s in body.values()}
    assert len(keys) == 1, "every entry of GET /api/services has the same fields"
    return set(keys.pop())


def test_the_ui_was_scanned():
    assert {"status", "managed_by_loadout", "disabled_reason"} <= set(_ui_fields())


def test_comments_and_longer_names_are_not_fields():
    text = ("// see service.yml\n/* service.compose */ const u = 'http://my-service.local';\n"
            "x.service.port; service?.status; f(service.image)")
    assert [m.group(1) for m in FIELD.finditer(COMMENT.sub("", text))] == ["status", "image"]


def test_every_field_the_ui_reads_is_sent(lm, svc):
    sent = _api_fields(svc)
    missing = {f: src for f, src in _ui_fields().items() if f not in sent and f not in NOT_SENT}
    assert not missing, f"the UI reads fields GET /api/services does not send: {missing}"


def test_not_sent_list_is_not_stale(lm, svc):
    sent = _api_fields(svc)
    ui = _ui_fields()
    assert not (set(NOT_SENT) & sent), "sent now: remove from NOT_SENT"
    assert set(NOT_SENT) <= set(ui), "the UI no longer reads it: remove from NOT_SENT"


def _mock_fields():
    """The keys of the entry object literal in data.js services(): its
    top-level items, each ``key: value`` or a shorthand ``key``."""
    text = MOCK_DATA.read_text(encoding="utf-8")
    start = text.index("export function services()")
    i = text.index("    {\n", start) + len("    {\n")
    items, depth, cur = [], 0, ""
    while depth >= 0:
        ch = text[i]
        depth += {"{": 1, "(": 1, "[": 1, "}": -1, ")": -1, "]": -1}.get(ch, 0)
        if (ch == "," and depth == 0) or depth < 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    keys = {m.group(1) for it in items if (m := re.match(r"\s*([A-Za-z_]\w*)\s*(?::|$)", it))}
    assert len(keys) == len([it for it in items if it.strip()]), items
    return keys


def test_the_mock_api_sends_what_the_api_sends(lm, svc):
    """ui/tools/mock-api/data.js services(): the same fields, so the vitest
    suites see the reply the UI really gets."""
    assert _mock_fields() == _api_fields(svc)
