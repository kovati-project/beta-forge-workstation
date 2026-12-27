"""The Caddy version is written in docker/compose.caddy.yml only. The `caddy`
workflow and deploy-phase13.sh read it from there, so they check the Caddyfile with
the version that runs."""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "docker" / "compose.caddy.yml"
READERS = [".github/workflows/caddy.yml", "scripts/deploy-phase13.sh"]


def test_both_caddy_services_use_one_image():
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    images = {services[name]["image"] for name in ("caddy", "caddy-init-permissions")}
    assert len(images) == 1


@pytest.mark.parametrize("reader", READERS)
def test_the_version_is_read_from_the_compose_file(reader):
    text = (REPO / reader).read_text(encoding="utf-8")
    assert not re.findall(r"caddy:[0-9][\w.-]*", text)
    patterns = set(re.findall(r"grep -m1 -oE '(caddy:[^']+)'", text))
    assert len(patterns) == 1
    pattern = patterns.pop()                  # grep works line by line
    found = [m.group() for m in map(re.compile(pattern).search, COMPOSE.read_text(encoding="utf-8").splitlines()) if m]
    assert found[0] == yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["caddy"]["image"]
