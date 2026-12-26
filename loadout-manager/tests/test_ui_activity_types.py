"""
The dashboard's activity list colours each event by its type
(ui/src/components/ActivityFeed.jsx). It once listed types the API never writes
(SWITCH, BACKUP, ...), so every tag was gray. The types written by log_event()
calls must be the ones the UI lists, and the mock API must send no other.
"""

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANAGER = REPO / "loadout-manager"
FEED = REPO / "ui" / "src" / "components" / "ActivityFeed.jsx"
MOCK_DATA = REPO / "ui" / "tools" / "mock-api" / "data.js"


def _api_types():
    found = set()
    for f in sorted(MANAGER.rglob("*.py")):
        if "tests" in f.relative_to(MANAGER).parts:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name != "log_event":
                continue
            kind = node.args[0] if node.args else None
            assert isinstance(kind, ast.Constant) and isinstance(kind.value, str), (
                f"{f.name}:{node.lineno}: write the event type as a string, so that it can be checked")
            found.add(kind.value)
    return found


def _ui_types():
    text = FEED.read_text(encoding="utf-8")
    body = re.search(r"const TYPE_VARIANTS = \{(.*?)\n\};", text, re.S).group(1)
    return set(re.findall(r"^\s*(\w+):", body, re.M))


def test_the_ui_colours_exactly_the_types_the_api_writes():
    api, ui = _api_types(), _ui_types()
    assert {"alert", "loadout"} <= api, "the log_event() calls were not found"
    assert not api - ui, f"no colour in ActivityFeed.jsx for: {sorted(api - ui)}"
    assert not ui - api, f"ActivityFeed.jsx lists types the API never writes: {sorted(ui - api)}"


def test_the_mock_api_sends_only_those_types():
    text = MOCK_DATA.read_text(encoding="utf-8")
    body = re.search(r"export const activity = .*?\n\}\);", text, re.S).group(0)
    sent = set(re.findall(r"type: '([^']*)'", body))
    assert sent and not sent - _api_types(), f"mock activity types: {sorted(sent)}"
