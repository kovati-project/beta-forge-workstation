"""
FR-18 (#132): the optional external Alertmanager receiver.

configs/prometheus/alertmanager-start.sh renders alertmanager.yml at container
start: the blocks between the `external-receiver` markers stay only when
ALERTMANAGER_EXTERNAL_WEBHOOK_URL is a http(s) URL. The script's own behaviour
is covered by scripts/tests/test-alertmanager-start.sh; here, that the config
is valid and self-consistent in BOTH renderings and that compose wires it up.
A real `amtool check-config` of both renderings runs in CI (tests.yml).
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
AM_YML = REPO / "configs" / "prometheus" / "alertmanager.yml"
MONITORING = REPO / "docker" / "compose.monitoring.yml"

_BLOCK = re.compile(r"[ \t]*# >>> external-receiver\n.*?[ \t]*# <<< external-receiver\n", re.S)
IN_APP = {"log-only", "critical-gpu", "critical-all", "training"}


def _rendered(enabled):
    text = AM_YML.read_text(encoding="utf-8")
    return yaml.safe_load(text if enabled else _BLOCK.sub("", text))


def _walk(route):
    yield route
    for child in route.get("routes") or []:
        yield from _walk(child)


def test_markers_are_balanced_and_cover_route_and_receiver():
    text = AM_YML.read_text(encoding="utf-8")
    assert text.count("# >>> external-receiver") == text.count("# <<< external-receiver") == 2
    assert len(_BLOCK.findall(text)) == 2


def test_every_route_receiver_is_defined_in_both_renderings():
    for enabled in (True, False):
        cfg = _rendered(enabled)
        defined = {r["name"] for r in cfg["receivers"]}
        used = {r["receiver"] for r in _walk(cfg["route"])}
        assert used <= defined, (enabled, used - defined)


def test_unset_leaves_only_the_in_app_receivers():
    cfg = _rendered(False)
    assert {r["name"] for r in cfg["receivers"]} == IN_APP
    for r in cfg["receivers"]:
        for hook in r["webhook_configs"]:
            assert hook["url"] == "http://loadout-manager:8800/api/alerts/webhook"


def test_enabled_adds_external_for_warning_and_critical_without_stealing_routes():
    cfg = _rendered(True)
    first = cfg["route"]["routes"][0]
    assert first["receiver"] == "external"
    assert first["continue"] is True          # later routes still apply
    assert first["matchers"] == ['severity =~ "warning|critical"']
    ext = next(r for r in cfg["receivers"] if r["name"] == "external")
    (hook,) = ext["webhook_configs"]
    # the secret URL comes from a file, never from the (committed) config
    assert hook == {"url_file": "/tmp/external-webhook-url", "send_resolved": True}
    # the in-app receivers are untouched
    assert {r["name"] for r in cfg["receivers"]} - {"external"} == IN_APP


def test_compose_runs_the_launcher_with_the_env_and_script_mounted():
    am = yaml.safe_load(MONITORING.read_text(encoding="utf-8"))["services"]["alertmanager"]
    assert "ALERTMANAGER_EXTERNAL_WEBHOOK_URL=${ALERTMANAGER_EXTERNAL_WEBHOOK_URL:-}" in am["environment"]
    assert am["entrypoint"] == ["/bin/sh", "/usr/local/bin/alertmanager-start.sh"]
    assert ("../configs/prometheus/alertmanager-start.sh:"
            "/usr/local/bin/alertmanager-start.sh:ro") in am["volumes"]
    # the launcher adds --config.file itself, pointing at the rendered copy
    assert not any(a.startswith("--config.file") for a in am["command"])
    assert (REPO / "configs" / "prometheus" / "alertmanager-start.sh").is_file()


def test_env_example_documents_the_variable_empty_by_default():
    text = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^ALERTMANAGER_EXTERNAL_WEBHOOK_URL=$", text, re.M)
