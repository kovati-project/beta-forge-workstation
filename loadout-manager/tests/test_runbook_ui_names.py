"""The Operations runbook names pages and buttons as the UI has them, and its
curl lines to the API carry a key."""

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "ui" / "src"


def _source(name):
    return (SRC / name).read_text(encoding="utf-8")


def _navigation():
    """Page label -> the labels of the tabs or panels on that page."""
    pages = {label.strip(): to for to, label in re.findall(
        r'<NavItem to="(/[a-z]+)"[^>]*>\s*([^<{]+?)\s*(?:</NavItem>|\{)', _source("components/Sidebar.jsx"))}
    resources = re.search(r"const TABS = \[([^\]]*)\]", _source("components/ResourcesTabs.jsx")).group(1)
    places = {
        "/settings": re.findall(r'<Panel title="([^"]+)"', _source("pages/Settings.jsx")),
        "/resources": [tab.capitalize() for tab in re.findall(r"'([a-z]+)'", resources)],
        "/admin": re.findall(r"label: ['`]([^'`(]+?)(?: \(|['`])", _source("components/AdminPanel.jsx")),
    }
    return {label: places.get(to, []) for label, to in pages.items()}


@pytest.fixture
def steps(api):
    body = api.client.get("/api/operations/runbook").json()
    return {s["section"]: s["steps"] for s in body["runbook"]}


# The sections written here; the others list what profiles.yaml and compose say.
_WRITTEN = ("Startup Sequence", "Common Tasks", "Maintenance", "Troubleshooting")


def _written(steps):
    return "\n".join(step for name in _WRITTEN for step in steps[name])


def test_every_page_the_runbook_names_is_in_the_navigation(steps):
    pages = _navigation()
    assert {"Resources", "Settings", "Admin", "Monitor"} <= set(pages)
    text = _written(steps)
    assert set(re.findall(r"(\w+) page\b", text)) <= set(pages)
    named = [m.start() for m in re.finditer(" > ", text)]
    assert named, "no page is named"
    for at in named:
        before, after = text[:at], text[at + 3:]
        page = next((p for p in pages if before.endswith(p)), None)
        assert page, f"no such page: ...{before[-30:]} >"
        assert any(after.startswith(place) for place in pages[page]), \
            f"{page} has no {after[:30]!r}"


def test_every_button_the_runbook_quotes_is_in_the_ui(steps):
    ui = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.jsx"))
    quoted = re.findall(r"'([A-Z][^'\n]*)'", _written(steps))
    assert quoted, "no button is named"
    for label in quoted:
        assert label in ui, label


def test_curl_lines_to_the_api_send_the_key_from_a_variable(steps):
    text = _written(steps)
    curls = [s for name in _WRITTEN for s in steps[name] if "curl -X" in s]
    assert len(curls) == 2
    for step in curls:
        assert '-H "Authorization: Bearer $LOADOUT_API_KEY"' in step
    assert "read -rs LOADOUT_API_KEY" in text and "nk_" not in text
