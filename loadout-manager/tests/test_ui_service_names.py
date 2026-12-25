"""
#270: the UI's lists of special services must use the backend's service names.

ui/src/utils/serviceRegistry.js ALWAYS_ON_SERVICES used "authentik-server" and
"postgresql" while SERVICE_MAP has "authentik" and "postgres", so Authentik got
an ordinary start/stop toggle and one click could lock the user out of SSO.
"""

import re
from pathlib import Path

REGISTRY = Path(__file__).resolve().parents[2] / "ui/src/utils/serviceRegistry.js"


def _set_literal(name: str) -> list:
    src = REGISTRY.read_text(encoding="utf-8")
    m = re.search(rf"export const {name} = new Set\(\[(.*?)\]\)", src, re.S)
    assert m, f"{name} not found in {REGISTRY.name}"
    return re.findall(r"'([^']+)'", m.group(1))


def test_always_on_services_are_backend_service_names(lm):
    from config import SERVICE_MAP
    names = _set_literal("ALWAYS_ON_SERVICES")
    assert names
    unknown = [n for n in names if n not in SERVICE_MAP]
    assert unknown == [], f"not in SERVICE_MAP: {unknown}"


def test_the_sign_in_path_is_always_on(lm):
    # Authentik and what it runs on, and the reverse proxy in front of it.
    assert {"authentik", "postgres", "redis", "caddy"} <= set(_set_literal("ALWAYS_ON_SERVICES"))


def test_batch_services_are_backend_service_names(lm):
    from config import SERVICE_MAP
    unknown = [n for n in _set_literal("BATCH_SERVICES") if n not in SERVICE_MAP]
    assert unknown == []


def test_every_tools_page_group_name_is_a_backend_service_name(lm):
    """A name the backend does not report renders no card (dify, openhands ... did not)."""
    from config import SERVICE_MAP
    src = REGISTRY.read_text(encoding="utf-8")
    block = src.split("export const SERVICE_GROUPS = [", 1)[1].split("\n];", 1)[0]
    names = [n for items in re.findall(r"services: \[(.*?)\]", block, re.S)
             for n in re.findall(r"'([^']+)'", items)]
    assert names
    unknown = [n for n in names if n not in SERVICE_MAP]
    assert unknown == [], f"not in SERVICE_MAP: {unknown}"


def test_the_api_refuses_to_stop_exactly_the_always_on_services(lm):
    """What has no toggle is what POST /api/services/{name}/stop refuses."""
    from config import SYSTEM_SERVICES
    assert set(_set_literal("ALWAYS_ON_SERVICES")) == set(SYSTEM_SERVICES)
