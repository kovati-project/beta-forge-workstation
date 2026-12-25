"""Services that save state on shutdown get longer than docker's 10 s after SIGTERM.

Static checks on the compose files; nothing is started.
"""
from pathlib import Path

import pytest
import yaml

DOCKER = Path(__file__).resolve().parents[2] / "docker"

# (compose file, service): the shortest acceptable stop_grace_period, in seconds.
FLOORS = {
    ("compose.storage.yml", "postgres"): 60,
    ("compose.auth.yml", "postgres"): 60,
    ("compose.agentic.yml", "dify-db"): 60,
    ("compose.auth.yml", "redis"): 30,
    ("compose.agentic.yml", "dify-redis"): 30,
    ("compose.storage.yml", "qdrant"): 60,
    ("compose.storage.yml", "minio"): 30,
    ("compose.monitoring.yml", "prometheus"): 60,
    ("compose.agentic.yml", "n8n"): 45,
    ("compose.agentic.yml", "dify-worker"): 30,
}


def _services(name):
    return yaml.safe_load((DOCKER / name).read_text(encoding="utf-8"))["services"]


def _seconds(value):
    # Only the plain "<n>s" form is used here; anything else fails loudly.
    assert isinstance(value, str) and value.endswith("s") and value[:-1].isdigit(), value
    return int(value[:-1])


@pytest.mark.parametrize("compose,service", sorted(FLOORS))
def test_stop_grace_period_is_at_least_its_floor(compose, service):
    svc = _services(compose)[service]
    assert "stop_grace_period" in svc, f"{compose}: {service} is killed 10 s after SIGTERM"
    assert _seconds(svc["stop_grace_period"]) >= FLOORS[(compose, service)]


def test_every_database_server_has_a_floor():
    """A new postgres or redis service must be given a grace period too."""
    found = set()
    for path in DOCKER.glob("compose*.yml"):
        for name, svc in _services(path.name).items():
            repo = svc.get("image", "").split(":")[0].rsplit("/", 1)[-1]
            # restart "no": the one-shot init containers that borrow these images.
            if repo in ("postgres", "redis") and svc.get("restart") != "no":
                found.add((path.name, name))
    assert found
    assert found <= set(FLOORS)


def test_the_images_stop_signal_is_not_overridden():
    """The postgres images stop on SIGINT (fast shutdown) by their own STOPSIGNAL.
    SIGTERM would be "smart" shutdown, which waits for every client to leave."""
    for compose, service in FLOORS:
        assert "stop_signal" not in _services(compose)[service], f"{compose}: {service}"
