"""#401 / #402: Alertmanager's config lives outside the git tree, and the inhibit
rule can match.

configs/alertmanager/init.sh is run with /bin/sh against scratch directories (its
paths and owner come from the environment); nothing else is started. That it works
on the image's busybox as root, and that the nobody user can read the result, is
not covered here.
"""
import hashlib
import importlib.util
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DEFAULT = REPO / "configs" / "alertmanager" / "alertmanager.yml"
LEGACY = REPO / "configs" / "prometheus" / "alertmanager.yml"
INIT = REPO / "configs" / "alertmanager" / "init.sh"


def _monitoring():
    doc = yaml.safe_load((REPO / "docker" / "compose.monitoring.yml").read_text(encoding="utf-8"))
    return doc["services"]


class Host:
    """A scratch copy of the three directories the init container mounts."""

    def __init__(self, tmp_path):
        self.default = tmp_path / "default.yml"
        self.legacy = tmp_path / "legacy.yml"
        self.live_dir = tmp_path / "live"
        self.live_dir.mkdir()
        self.live = self.live_dir / "alertmanager.yml"
        self.default.write_text(DEFAULT.read_text(encoding="utf-8"), encoding="utf-8")
        self.legacy.write_bytes(LEGACY.read_bytes())

    def init(self):
        env = {"PATH": os.environ["PATH"], "DEFAULT_CONFIG": str(self.default),
               "LEGACY_CONFIG": str(self.legacy), "LIVE_DIR": str(self.live_dir),
               "LIVE_OWNER": f"{os.getuid()}:{os.getgid()}"}
        r = subprocess.run(["/bin/sh", str(INIT)], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_a_new_host_gets_the_default(host):
    host.init()
    assert host.live.read_text() == host.default.read_text()


def test_a_legacy_file_changed_on_the_host_is_carried_over(host):
    edited = LEGACY.read_text(encoding="utf-8") + "# receivers added by the owner\n"
    host.legacy.write_text(edited, encoding="utf-8")
    out = host.init()
    assert host.live.read_text(encoding="utf-8") == edited
    assert "copied it to the live config" in out
    # and stays, run after run, also when the shipped default changes
    host.default.write_text(host.default.read_text() + "# newer\n")
    assert "keeping the edited live config" in host.init()
    assert host.live.read_text(encoding="utf-8") == edited


def test_an_unedited_live_file_follows_the_default(host):
    host.init()
    host.default.write_text(host.default.read_text() + "# newer\n")
    assert "updated it" in host.init()
    assert host.live.read_text() == host.default.read_text()
    assert host.init() == ""


def test_an_edited_live_file_is_never_overwritten(host):
    host.init()
    host.live.write_text("route: {receiver: mine}\n")          # PATCH alert-routing
    assert host.init() == ""
    host.default.write_text(host.default.read_text() + "# newer\n")
    host.init()
    assert host.live.read_text() == "route: {receiver: mine}\n"


def test_deleting_the_live_file_goes_back_to_the_default_not_the_legacy_file(host):
    host.legacy.write_text("# the owner's old edit\n")
    host.init()
    host.live.unlink()
    host.init()
    assert host.live.read_text() == host.default.read_text()


def test_the_live_files_are_not_world_readable(host):
    host.legacy.write_text("# with a webhook secret\n")
    host.legacy.chmod(0o644)
    host.init()
    assert stat.S_IMODE(host.live_dir.stat().st_mode) == 0o750
    for path in host.live_dir.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o640, path.name
    assert sorted(p.name for p in host.live_dir.iterdir()) == [".default.yml", "alertmanager.yml"]


def test_the_legacy_file_is_frozen():
    """Changing or deleting configs/prometheus/alertmanager.yml would make `git pull`
    abort on a host whose copy the UI rewrote. Edit configs/alertmanager/ instead."""
    digest = hashlib.sha256(LEGACY.read_bytes()).hexdigest()
    assert f"LEGACY_SHA256={digest}\n" in INIT.read_text(encoding="utf-8")


def test_the_init_container_runs_before_alertmanager_and_shares_its_directory():
    services = _monitoring()
    init, am = services["alertmanager-init-permissions"], services["alertmanager"]
    assert am["depends_on"] == {
        "alertmanager-init-permissions": {"condition": "service_completed_successfully"}}
    assert init["image"] == am["image"] and init["restart"] == "no"
    assert init["cap_drop"] == ["ALL"] and init["network_mode"] == "none"
    assert init["entrypoint"] == ["/bin/sh", "/defaults/init.sh"]
    assert set(init["volumes"]) == {"../configs/alertmanager:/defaults:ro",
                                    "../configs/prometheus:/legacy:ro",
                                    "/data/loadout-manager/alertmanager:/live"}


def test_the_manager_recreates_alertmanager_with_its_init():
    """A secret rotation or stack update runs `up` for alertmanager: with --no-deps the
    init would be skipped (api/compose_deps.py; loaded from its file, see
    test_compose_deps_68.py)."""
    spec = importlib.util.spec_from_file_location(
        "compose_deps_401", REPO / "loadout-manager" / "api" / "compose_deps.py")
    deps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deps)
    assert deps.deps_flag(REPO / "docker", "compose.monitoring.yml", "alertmanager") == []


def test_prometheus_mounts_its_config_directory():
    """A single-file mount keeps showing the old file after `git pull`."""
    volumes = _monitoring()["prometheus"]["volumes"]
    assert "../configs/prometheus:/etc/prometheus:ro" in volumes
    assert not any(v.startswith("../configs/prometheus/") for v in volumes)
    # the old Alertmanager config in that directory can hold the owner's tokens
    assert "/dev/null:/etc/prometheus/alertmanager.yml:ro" in volumes and LEGACY.is_file()


def _alert_labels():
    doc = yaml.safe_load((REPO / "configs" / "prometheus" / "alerts.yml").read_text(encoding="utf-8"))
    return {r["alert"]: r["labels"] for g in doc["groups"] for r in g["rules"] if "alert" in r}


def _matches(matchers, labels):
    """Alertmanager matchers `name = value` and `name =~ "regex"` (all must hold)."""
    for matcher in matchers:
        name, op, value = re.fullmatch(r'\s*(\w+)\s*(=~|=)\s*"?(.*?)"?\s*', matcher).groups()
        got = labels.get(name, "")
        if not (re.fullmatch(value, got) if op == "=~" else got == value):
            return False
    return True


def test_critical_temperature_inhibits_the_warnings_for_the_same_gpu():
    rules = [r for r in yaml.safe_load(DEFAULT.read_text(encoding="utf-8"))["inhibit_rules"]]
    alerts = {name: {**labels, "alertname": name} for name, labels in _alert_labels().items()}
    pairs = {(source, target) for rule in rules for source in alerts for target in alerts
             if _matches(rule["source_matchers"], alerts[source])
             and _matches(rule["target_matchers"], alerts[target])}
    assert pairs == {("GPUCriticalTemperature", "GPUHighTemperature"),
                     ("GPUCriticalTemperature", "GPUThermalThrottling")}
    assert all(rule["equal"] == ["gpu", "instance"] for rule in rules)
