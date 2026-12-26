"""The provisioned Grafana dashboards query only metrics that Prometheus collects here.

node-exporter leaves some collectors off, and the host has no fans or power
supplies it can read; a panel for either stays empty for ever. The DCGM fields
are checked in test_monitoring_rules_402.py.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DASHBOARDS = sorted((REPO / "configs/grafana/provisioning/dashboards/json").glob("*.json"))

# Metric prefix -> the node-exporter collector (off by default) that exports it.
OPTIONAL = {
    "node_processes_": "processes",
    "node_tcp_connection_states": "tcpstat",
    "node_interrupts_": "interrupts",
    "node_systemd_": "systemd",
    "node_softirqs_": "softirqs",
    "node_ethtool_": "ethtool",
    "node_wifi_": "wifi",
    "node_qdisc_": "qdisc",
    "node_buddyinfo_": "buddyinfo",
    "node_slabinfo_": "slabinfo",
    "node_zoneinfo_": "zoneinfo",
    "node_ksmd_": "ksmd",
    "node_mountstats_": "mountstats",
    "node_swap_": "swap",
    "node_memory_numa_": "meminfo_numa",
    "node_tainted_": "tainted",
    "node_pcidevice_": "pcidevice",
    "node_cgroups_": "cgroups",
}
# Asked of the host's Prometheus on 2026-12-25: the hardware or kernel lacks them.
ABSENT = {
    "node_pressure_irq_stalled_seconds_total",
    "node_hwmon_temp_crit_alarm_celsius",
    "node_hwmon_temp_crit_hyst_celsius",
    "node_hwmon_fan_rpm",
    "node_hwmon_fan_min_rpm",
    "node_cpu_core_throttles_total",
    "node_power_supply_online",
    "node_power_supply_present",
}


def _panels(panels):
    for panel in panels:
        yield panel
        yield from _panels(panel.get("panels") or [])


def _queries(path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    return [(p["title"], t["expr"]) for p in _panels(doc["panels"])
            for t in p.get("targets") or [] if t.get("expr")]


def _enabled():
    doc = yaml.safe_load((REPO / "docker/compose.monitoring.yml").read_text(encoding="utf-8"))
    return {m.group(1) for arg in doc["services"]["node-exporter"]["command"]
            if (m := re.fullmatch(r"--collector\.([a-z_0-9]+)", arg))}


def _dead(expr, enabled):
    metrics = set(re.findall(r"\bnode_[a-z0-9_]+", expr))
    return sorted(m for m in metrics if m in ABSENT or any(
        m.startswith(prefix) and collector not in enabled
        for prefix, collector in OPTIONAL.items()))


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_no_panel_uses_a_metric_nothing_exports(path):
    queries = _queries(path)
    assert queries, "no query found: the check is not looking at the panels"
    enabled = _enabled()
    assert {title: dead for title, expr in queries if (dead := _dead(expr, enabled))} == {}


def test_enabled_collectors_have_a_panel():
    used = " ".join(expr for path in DASHBOARDS for _, expr in _queries(path))
    assert _enabled() == {"processes", "tcpstat"}
    assert "node_processes_state" in used and "node_tcp_connection_states" in used


def test_the_check_finds_a_dead_metric():
    assert _dead("rate(node_systemd_units[5m])", {"processes"}) == ["node_systemd_units"]
    assert _dead("node_processes_pids", set()) == ["node_processes_pids"]
    assert _dead("node_processes_pids", {"processes"}) == []
    assert _dead("node_hwmon_fan_rpm * node_load1", set()) == ["node_hwmon_fan_rpm"]


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_no_row_or_panel_is_empty_and_none_overlap(path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    groups = [doc["panels"]]
    for panel in _panels(doc["panels"]):
        if panel["type"] == "row":
            if panel.get("collapsed"):
                assert panel["panels"], panel["title"]
                groups.append(panel["panels"])
        elif panel["type"] != "text":
            assert panel.get("targets"), panel["title"]
    for group in groups:
        cells = {}
        for panel in group:
            g = panel["gridPos"]
            for x in range(g["x"], g["x"] + g["w"]):
                for y in range(g["y"], g["y"] + g["h"]):
                    assert (x, y) not in cells, (panel["title"], cells[(x, y)])
                    cells[(x, y)] = panel["title"]
