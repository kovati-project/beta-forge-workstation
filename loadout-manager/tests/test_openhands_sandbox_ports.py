"""
Host ports of the OpenHands sandbox containers (#217).

OpenHands 0.59 starts one openhands-runtime-* container per conversation and publishes
its command server, VS Code and two app ports on SANDBOX_RUNTIME_BINDING_ADDRESS
(default 0.0.0.0, i.e. the LAN). The openhands container reaches them through
host.docker.internal, so both must name the same host address, and it cannot be
loopback: a bridge-network container cannot reach the host's 127.0.0.1.

The "invariant" security analyzer is the one other container OpenHands can start, and it
publishes on every address, so compose mounts an analyzer list that refuses it.

These check the compose file, that list and the firewall port table only, not a running
sandbox.
"""

import ast
import ipaddress
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
EXPR = "${OPENHANDS_SANDBOX_BIND_IP:-172.17.0.1}"
ANALYZERS = REPO / "configs" / "openhands" / "security-options.py"
# docker_runtime.py: EXECUTION_SERVER_, VSCODE_ and APP_PORT_RANGE_1/2 on Linux
SANDBOX_PORTS = range(30000, 60000)


def _openhands():
    text = (REPO / "docker" / "compose.codegen.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["services"]["openhands"]


def _env():
    return dict(item.split("=", 1) for item in _openhands()["environment"])


def test_the_pinned_version_is_the_one_the_setting_was_checked_against():
    assert _openhands()["image"].endswith("openhands:0.59"), \
        "re-check SANDBOX_RUNTIME_BINDING_ADDRESS in the new version's docker_runtime.py, " \
        "and configs/openhands/security-options.py against its security/options.py"


def test_sandbox_ports_are_bound_to_the_address_openhands_connects_to():
    # ':-' matters: OpenHands ignores an empty value and falls back to 0.0.0.0
    assert _env()["SANDBOX_RUNTIME_BINDING_ADDRESS"] == EXPR
    assert _openhands()["extra_hosts"] == [f"host.docker.internal:{EXPR}"]


def test_the_default_address_is_the_bridge_gateway_not_the_lan_or_loopback():
    address = ipaddress.ip_address(re.fullmatch(r"\$\{\w+:-(.+)\}", EXPR).group(1))
    assert not address.is_unspecified and not address.is_loopback
    assert address in ipaddress.ip_network("172.16.0.0/12")    # setup-ufw.sh's Docker subnets


def test_nothing_overrides_the_network_mode_or_the_runtime_url():
    env = _env()
    # with host networking the binding address is ignored
    assert env.get("SANDBOX_USE_HOST_NETWORK", "false").lower() not in ("true", "1")
    assert "DOCKER_HOST_ADDR" not in env
    assert "SANDBOX_LOCAL_RUNTIME_URL" not in env      # image: http://host.docker.internal


def test_the_analyzer_list_is_mounted_over_openhands_own():
    mount = "../configs/openhands/security-options.py:/app/openhands/security/options.py:ro"
    assert mount in _openhands()["volumes"]
    # a missing source would be mounted as an empty directory
    assert (REPO / "docker" / mount.split(":")[0]).resolve() == ANALYZERS
    assert ANALYZERS.is_file()


def test_the_invariant_analyzer_cannot_start_its_container():
    """Its entry must raise, not disappear: OpenHands falls back to the base
    SecurityAnalyzer for an unknown name, which never asks for confirmation."""
    stubs = {}
    for module, name in (("analyzer", "SecurityAnalyzer"),
                         ("grayswan.analyzer", "GraySwanAnalyzer"),
                         ("llm.analyzer", "LLMRiskAnalyzer")):
        stubs[f"openhands.security.{module}"] = (name, type(name, (), {}))
    tree = ast.parse(ANALYZERS.read_text(encoding="utf-8"))
    # the invariant analyzer's module (the only one that starts a container) stays out
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert sorted(node.module for node in imports) == sorted(stubs)

    tree.body = [node for node in tree.body if node not in imports]
    namespace = {"__name__": "security_options", **dict(stubs.values())}
    exec(compile(tree, str(ANALYZERS), "exec"), namespace)
    analyzers = namespace["SecurityAnalyzers"]
    assert sorted(analyzers) == ["grayswan", "invariant", "llm"]
    assert analyzers["llm"] is namespace["LLMRiskAnalyzer"]
    assert analyzers["grayswan"] is namespace["GraySwanAnalyzer"]
    with pytest.raises(RuntimeError, match="#217"):
        analyzers["invariant"]()


def test_env_example_documents_the_override_without_setting_it():
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "# OPENHANDS_SANDBOX_BIND_IP=172.17.0.1" in example


def test_the_firewall_port_table_opens_no_sandbox_port():
    """setup-ufw.sh --docker-user drops published ports that are not in PORT_TABLE."""
    script = (REPO / "scripts" / "setup-ufw.sh").read_text(encoding="utf-8")
    table = re.search(r"<<'EOF' \|\| true\n(.*?)\nEOF\n", script, re.S).group(1)
    rows = [line.split() for line in table.splitlines() if line.strip() and not line.startswith("#")]
    assert ["edge", "443"] in [row[:2] for row in rows]  # the table was found and parsed
    for row in rows:
        low, _, high = row[1].partition(":")
        if row[2] == "tcp":
            assert int(high or low) < SANDBOX_PORTS.start or int(low) >= SANDBOX_PORTS.stop, row
