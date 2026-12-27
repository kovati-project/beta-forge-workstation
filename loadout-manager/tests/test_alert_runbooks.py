"""Every alert rule links to a runbook section that exists.

Each active rule in configs/prometheus/alerts.yml carries annotations.runbook_url:
a GitHub link to docs/runbooks/alerts.md on main, with the anchor GitHub makes from
the section heading, which is the alert name. Static checks; promtool
(configs/prometheus/tests/alerts_test.yml) checks the rendered annotations.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RULES = REPO / "configs" / "prometheus" / "alerts.yml"
RUNBOOK = "docs/runbooks/alerts.md"
BASE = f"https://github.com/kovati-project/beta-forge-workstation/blob/main/{RUNBOOK}#"


def _rules():
    doc = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    return {r["alert"]: r for g in doc["groups"] for r in g["rules"] if "alert" in r}


def _github_anchor(heading: str) -> str:
    """The id GitHub gives a markdown heading: lower case, punctuation other than
    '-' and '_' dropped, spaces to '-'."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _headings(level="## "):
    """Headings of the runbook at one level, outside code blocks."""
    headings, fenced = [], False
    for line in (REPO / RUNBOOK).read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith(level):
            headings.append(line[len(level):].strip())
    return headings


def _sections():
    """The alert sections: the level-2 headings."""
    return _headings("## ")


def test_rules_are_found():
    assert len(_rules()) >= 20


@pytest.mark.parametrize("name", sorted(_rules()))
def test_rule_links_to_its_own_runbook_section(name):
    url = _rules()[name].get("annotations", {}).get("runbook_url")
    assert url, f"{name} has no annotations.runbook_url"
    assert url.startswith(BASE), f"{name}: runbook_url must start with {BASE}"
    anchor = url[len(BASE):]
    by_anchor = {_github_anchor(h): h for h in _sections()}
    assert anchor in by_anchor, f"{name}: no heading in {RUNBOOK} has the anchor #{anchor}"
    assert by_anchor[anchor] == name, f"{name}: #{anchor} is the section of {by_anchor[anchor]}"


def test_every_runbook_section_names_an_alert_rule():
    stale = set(_sections()) - set(_rules())
    assert not stale, f"sections in {RUNBOOK} for alerts that no rule has: {sorted(stale)}"


def test_section_headings_are_unique():
    headings = _sections()
    assert len(headings) == len(set(headings))


def test_runbook_links_inside_the_runbook_resolve():
    text = (REPO / RUNBOOK).read_text(encoding="utf-8")
    anchors = {_github_anchor(h) for level in ("## ", "### ") for h in _headings(level)}
    for target in re.findall(r"\]\(#([^)]+)\)", text):
        assert target in anchors, f"#{target} in {RUNBOOK} points to no section"
