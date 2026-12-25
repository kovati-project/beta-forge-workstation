"""#402: every alert rule has a promtool case that fires it, the hardware-fault
counters are alerted on, and the DCGM dashboard only queries exported fields.

Static checks; the rules themselves are run by promtool (tests.yml).
"""
import json
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
PROM = REPO / "configs" / "prometheus"


def _rules():
    doc = yaml.safe_load((PROM / "alerts.yml").read_text(encoding="utf-8"))
    return {r["alert"]: r for g in doc["groups"] for r in g["rules"] if "alert" in r}


def _rule_tests():
    doc = yaml.safe_load((PROM / "tests" / "alerts_test.yml").read_text(encoding="utf-8"))
    return [case for t in doc["tests"] for case in t.get("alert_rule_test", [])]


def _enabled_counters():
    csv = (REPO / "configs" / "dcgm" / "counters.csv").read_text(encoding="utf-8")
    return {line.split(",")[0].strip() for line in csv.splitlines()
            if line.strip() and not line.startswith("#")}


def test_ci_promtool_is_the_prometheus_that_compose_runs():
    compose = (REPO / "docker" / "compose.monitoring.yml").read_text(encoding="utf-8")
    workflow = (REPO / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    pinned = re.findall(r"prom/prometheus:\$\{PROMETHEUS_TAG:-([^}]+)\}", compose)
    assert len(pinned) == 1
    assert re.findall(r"prom/prometheus:(\S+)", workflow) == pinned


def test_every_alert_has_a_promtool_case_that_fires_it():
    fired = {c["alertname"] for c in _rule_tests() if c.get("exp_alerts")}
    assert sorted(set(_rules()) - fired) == []


def test_promtool_cases_name_only_existing_alerts():
    """A case for a removed rule passes forever with exp_alerts: [] and tests nothing."""
    assert sorted({c["alertname"] for c in _rule_tests()} - set(_rules())) == []


def test_row_remap_counters_are_alerted():
    rules = _rules()
    failure = rules["GPURowRemapFailure"]
    assert failure["expr"] == "DCGM_FI_DEV_ROW_REMAP_FAILURE > 0"
    assert failure["labels"] == {"severity": "critical", "component": "gpu"}
    rows = rules["GPUUncorrectableRemappedRows"]
    assert rows["expr"] == "increase(DCGM_FI_DEV_UNCORRECTABLE_REMAPPED_ROWS[1h]) > 0"
    assert rows["labels"]["component"] == "gpu"


def test_dashboards_query_only_exported_dcgm_fields():
    dashboards = REPO / "configs" / "grafana" / "provisioning" / "dashboards" / "json"
    used = {}
    for path in dashboards.glob("*.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        for metric in re.findall(r"\bDCGM_FI_[A-Z0-9_]+", json.dumps(doc)):
            used.setdefault(metric, path.name)
    assert used, "no DCGM metric found in any dashboard: the check is not looking at them"
    assert {m: f for m, f in used.items() if m not in _enabled_counters()} == {}
