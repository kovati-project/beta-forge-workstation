"""A workflow that runs on pull requests and on main must start for the same files.

compose-images.yml did not run on main when only its own script or workflow file
changed, so main could be broken without a red run there.
"""
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def triggers(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data.get("on", data.get(True))  # YAML 1.1 reads a bare `on` as true


BOTH = [p for p in sorted(WORKFLOWS.glob("*.yml")) if {"push", "pull_request"} <= set(triggers(p))]


def test_the_workflows_are_found():
    assert "compose-images.yml" in {p.name for p in BOTH}


@pytest.mark.parametrize("path", BOTH, ids=lambda p: p.name)
def test_main_and_pull_requests_have_the_same_paths(path):
    on = triggers(path)
    for key in ("paths", "paths-ignore"):
        push, pull = ((on[event] or {}).get(key) or [] for event in ("push", "pull_request"))
        assert sorted(push) == sorted(pull), f"{path.name}: {key} differs between push and pull_request"
