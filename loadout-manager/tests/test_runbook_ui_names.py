"""The Operations runbook names pages and buttons as the UI has them, and its
curl lines to the API carry a key."""

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "ui" / "src"


def _source(name):
    return (SRC / name).read_text(encoding="utf-8")


def _component(name):
    return next(SRC.rglob(f"{name}.jsx")).read_text(encoding="utf-8")


def _navigation():
    """Page label -> {tab or panel name: the component it shows, or None}."""
    pages = {label.strip(): to for to, label in re.findall(
        r'<NavItem to="(/[a-z]+)"[^>]*>\s*([^<{]+?)\s*(?:</NavItem>|\{)', _source("components/Sidebar.jsx"))}
    tabs = dict(re.findall(r"case '([a-z]+)':\s*return <(\w+)", _source("pages/Resources.jsx")))
    listed = re.search(r"const TABS = \[([^\]]*)\]", _source("components/ResourcesTabs.jsx")).group(1)
    places = {
        "/settings": dict(re.findall(r'<Panel title="([^"]+)">\s*<(\w+)', _source("pages/Settings.jsx"))),
        "/resources": {tab.capitalize(): tabs[tab] for tab in re.findall(r"'([a-z]+)'", listed)},
        "/admin": dict.fromkeys(re.findall(r"label: ['`]([^'`(]+?)(?: \(|['`])",
                                           _source("components/AdminPanel.jsx"))),
    }
    return {label: places.get(to, {}) for label, to in pages.items()}


# "Page > Place". Both capitalised, so that a shell redirect is not taken for one;
# the place runs to the punctuation that ends it.
_NAMED = re.compile(r"\b([A-Z]\w+) > ([A-Z][^,.;:()'\n]*)")


def _named(text):
    return [(page, place.strip()) for page, place in _NAMED.findall(text)]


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
    named = _named(text)
    assert named, "no page is named"
    for page, place in named:
        assert page in pages, f"no such page: {page} > {place}"
        assert place in pages[page], f"{page} has no {place!r}"


def test_every_button_the_runbook_quotes_is_on_the_page_it_names(steps):
    pages = _navigation()
    quoted = 0
    for step in _written(steps).splitlines():
        for found in re.finditer(r"'([A-Z][^'\n]*)'", step):
            label = found.group(1)
            before = _named(step[:found.start()])
            assert before, f"{label!r}: the step names no page for it"
            page, place = before[-1]
            # As a text the component shows, not as part of a comment.
            shown = re.compile(r"""['">]\s*%s\s*['"<]""" % re.escape(label))
            assert shown.search(_component(pages[page][place])), f"{page} > {place} has no {label!r}"
            quoted += 1
    assert quoted, "no button is named"


@pytest.mark.parametrize("step", ["Save the log: docker logs caddy > caddy.log 2>&1",
                                  'nvidia-smi > "$HOME/gpus.txt"', "echo a > B"])
def test_a_shell_redirect_is_not_read_as_a_page_name(step):
    assert _named(step) == []


def test_curl_lines_to_the_api_send_the_key_from_a_variable(steps):
    text = _written(steps)
    curls = [s for name in _WRITTEN for s in steps[name] if "curl -X" in s]
    assert len(curls) == 2
    for step in curls:
        assert '-H "Authorization: Bearer $LOADOUT_API_KEY"' in step
    assert "read -rs LOADOUT_API_KEY" in text and "nk_" not in text
