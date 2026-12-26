"""#68: read-only root filesystems.

A service is only made read-only together with a container test that proves it
still works that way. These checks start nothing: they keep the compose files and
those tests in step. The tests themselves start the services from the compose
files, so the `read_only` and `tmpfs` settings exist in one place only. Their one
override takes the host ports away, so that a runner's own listeners cannot fail
the run.
"""
import json
import os
import re
import subprocess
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


def test_the_script_adds_nothing_but_its_own_port_override():
    """Another override file or a `docker run --read-only` would test other
    settings than the ones deployed."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert set(re.findall(r"docker compose -f (\S+)", text)) == {'"$REPO_ROOT/docker/compose.$file.yml"'}
    assert re.findall(r'\.yml" -f (\S+)', text) == ['"$WORK/ci.$file.yml"']
    assert re.findall(r'> *("\$WORK/ci\.[^"]*")', text) == ['"$WORK/ci.$file.yml"']
    assert not re.search(r"--read-only|--tmpfs|COMPOSE_FILE", text)


RESET = "!reset"


class _OverrideLoader(yaml.SafeLoader):
    pass


_OverrideLoader.add_constructor(RESET, lambda loader, node: RESET)


@pytest.mark.parametrize("dollar", ["$$", "$"], ids=["config-escapes", "config-does-not"])
@pytest.mark.parametrize("stack", sorted({stack for stack, _, _ in LISTED}))
def test_the_override_only_takes_host_ports_away(stack, dollar):
    """ci_override() of the script, with `docker compose config` stubbed."""
    function = re.search(r"^ci_override\(\) \{.*?^\}$", SCRIPT.read_text(encoding="utf-8"),
                         re.M | re.S).group(0)
    services = {name: svc for (s, name), svc in SERVICES.items() if s == stack}
    # what `config` prints: variables filled in, a literal $ possibly escaped again
    config = (json.dumps({"services": services})
              .replace("${NODE_EXPORTER_DOCKER_GATEWAY:-172.17.0.1}", "172.17.0.1")
              .replace("$$", dollar))
    out = subprocess.run(
        ["bash", "-c",
         "set -uo pipefail\n"
         'docker() { case "$*" in *--services) echo "$NAMES";; *) echo "$CONFIG";; esac; }\n'
         f'{function}\nREPO_ROOT=/repo NODE_EXPORTER_PORT=45678\nci_override "$1"',
         "bash", stack],
        env={**os.environ, "NAMES": "\n".join(services), "CONFIG": config},
        capture_output=True, text=True, check=True).stdout
    override = yaml.load(out, Loader=_OverrideLoader)["services"]

    assert set(override) == set(services)
    for name, changes in override.items():
        if name != "node-exporter":
            assert changes == {"ports": RESET}, name
            continue
        deployed = services[name]

        def moved(args):
            return [a.replace("${NODE_EXPORTER_DOCKER_GATEWAY:-172.17.0.1}", "172.17.0.1")
                    .replace(":9100", ":45678") for a in args]

        assert changes == {"ports": RESET,
                           "command": moved(deployed["command"]),
                           "healthcheck": {"test": moved(deployed["healthcheck"]["test"])}}
        assert changes["command"] != deployed["command"]
        assert changes["healthcheck"]["test"] != deployed["healthcheck"]["test"]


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
