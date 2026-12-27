"""#291: the OpenHands overseer's compose service (compose.codegen.yml).

Static checks on the compose file and the overseer's Dockerfile; nothing is started.
"""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def _overseer():
    doc = yaml.safe_load((REPO / "docker" / "compose.codegen.yml").read_text(encoding="utf-8"))
    return doc["services"]["openhands-overseer"]


def _seconds(value):
    m = re.fullmatch(r"(\d+)s", str(value))
    assert m, value
    return int(m.group(1))


def test_overseer_has_a_compose_healthcheck_on_its_health_route():
    hc = _overseer()["healthcheck"]
    probe = " ".join(hc["test"])
    assert hc["test"][0] == "CMD"
    assert hc["test"][1] == "python"  # python:3.12.16-slim has no curl
    assert "http://localhost:8080/health" in probe
    # /health bounds its own OpenHands check to 3 s (overseer/overseer/api.py),
    # the client gives up at 4 s, and Docker at the timeout: in that order.
    assert "timeout=4" in probe
    assert _seconds(hc["timeout"]) >= 5
    assert hc["retries"] >= 3
    assert "start_period" in hc


def test_compose_and_dockerfile_probe_the_same_url():
    dockerfile = (REPO / "overseer" / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"HEALTHCHECK.*?urlopen\('([^']+)'", dockerfile, re.S)
    assert m, "overseer/Dockerfile has no HEALTHCHECK"
    assert m.group(1) in " ".join(_overseer()["healthcheck"]["test"])


def test_overseer_is_opt_in_and_waits_for_a_healthy_openhands():
    svc = _overseer()
    assert svc["profiles"] == ["overseer"]
    assert svc["depends_on"]["openhands"]["condition"] == "service_healthy"
    assert "OVERSEER_API_TOKEN=${OVERSEER_API_TOKEN:-}" in svc["environment"]


def test_overseer_image_is_never_asked_of_a_registry():
    """`update-system.sh images --all-profiles` pulls every profile; the image is
    built here and published nowhere, so asking for it would fail the pull."""
    svc = _overseer()
    assert svc["build"] == "../overseer"
    assert svc["pull_policy"] == "never"


def test_overseer_drops_all_capabilities():
    svc = _overseer()
    assert svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in svc["security_opt"]


def test_overseer_restores_the_llm_key_openhands_runs_with():
    """After an escalated run the overseer writes this key back into OpenHands' settings.
    With a fixed value, every later run would get 401 once LLM_PROXY_API_KEY is set."""
    doc = yaml.safe_load((REPO / "docker" / "compose.codegen.yml").read_text(encoding="utf-8"))

    def value(service, name):
        env = dict(e.split("=", 1) for e in doc["services"][service]["environment"])
        return env[name]

    assert value("openhands-overseer", "LOCAL_LLM_API_KEY") == value("openhands", "LLM_API_KEY")
