"""#68: read-only root filesystems.

A service is only made read-only together with a container test that proves it
still works that way. These checks start nothing: they keep the compose files and
those tests in step. The tests themselves start the services from the compose
files, so the `read_only` and `tmpfs` settings exist in one place only.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"
SCRIPT = REPO / "scripts" / "tests" / "test-readonly-rootfs.sh"
WORKFLOW = REPO / ".github" / "workflows" / "readonly-rootfs.yml"

# Read-only services that another workflow starts and tests.
TESTED_ELSEWHERE = {
    ("agentic", "mcp-filesystem"): "mcp-code-exec.yml",
    ("agentic", "mcp-fetch"): "mcp-code-exec.yml",
    ("agentic", "mcp-browser"): "mcp-code-exec.yml",
    ("agentic", "mcp-code-exec"): "mcp-code-exec.yml",
    ("agentic", "mcp-relay"): "mcp-code-exec.yml",
    ("agentic", "mcp-egress"): "mcp-code-exec.yml",
}


def _compose_services():
    for path in sorted(DOCKER.glob("compose.*.yml")):
        stack = path.name.split(".")[1]
        for name, svc in yaml.safe_load(path.read_text(encoding="utf-8"))["services"].items():
            yield stack, name, svc


SERVICES = {(stack, name): svc for stack, name, svc in _compose_services()}
READ_ONLY = {key for key, svc in SERVICES.items() if svc.get("read_only")}


def _listed(array):
    """[(stack, service, container)] of a bash array in the test script."""
    text = SCRIPT.read_text(encoding="utf-8")
    body = re.search(rf"^{array}=\(\n(.*?)^\)$", text, re.M | re.S).group(1)
    entries = [tuple(line.strip().strip('"').split()) for line in body.splitlines()]
    assert entries and all(len(e) == 3 for e in entries), array
    return entries


LISTED = _listed("LONG_RUNNING") + _listed("ONE_SHOT")


def test_every_read_only_service_has_a_container_test_and_no_entry_is_stale():
    tested = [(stack, service) for stack, service, _ in LISTED]
    assert len(tested) == len(set(tested))
    assert not set(tested) & set(TESTED_ELSEWHERE)
    assert set(tested) | set(TESTED_ELSEWHERE) == READ_ONLY


@pytest.mark.parametrize("stack,service,container", LISTED,
                         ids=[f"{s}-{n}" for s, n, _ in LISTED])
def test_the_script_names_the_container_compose_creates(stack, service, container):
    assert SERVICES[stack, service]["container_name"] == container


def test_one_shot_services_are_listed_as_one_shot():
    for stack, service, _ in _listed("ONE_SHOT"):
        assert SERVICES[stack, service]["restart"] == "no", service
    for stack, service, _ in _listed("LONG_RUNNING"):
        assert SERVICES[stack, service]["restart"] != "no", service


def test_the_script_starts_the_compose_files_without_overrides():
    """An override file or a `docker run --read-only` would test other settings
    than the ones deployed."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r"docker compose -f (\S+)", text) == ['"$REPO_ROOT/docker/compose.$file.yml"']
    assert not re.search(r"--read-only|--tmpfs|COMPOSE_FILE", text)


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_workflow_runs_when_a_covered_compose_file_changes(event):
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    paths = doc.get("on", doc.get(True))[event]["paths"]      # YAML 1.1 reads `on` as true
    for stack in {stack for stack, _, _ in LISTED}:
        assert f"docker/compose.{stack}.yml" in paths, stack
    assert "scripts/tests/test-readonly-rootfs.sh" in paths


def test_the_workflow_runs_the_script():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    runs = [step.get("run") for job in doc["jobs"].values() for step in job["steps"]]
    assert "bash scripts/tests/test-readonly-rootfs.sh" in runs
