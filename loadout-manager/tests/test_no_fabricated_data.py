"""
The API must return real data, or {"available": false, "reason": ...}; never
made-up data presented as live (#124, FR-09).

  GET  /api/operations/{services,logs,diagnostics,runbook}
  GET  /api/network
  GET  /api/backup/config
  GET  /api/admin/users, POST /api/admin/users/{id}/{promote,demote}, DELETE /api/admin/users/{id}
       (Admin > Users; the /api/auth/users routes were removed in #288)
  GET  /api/admin/{oauth2-apps,security-policies,auth-logs}
  POST /api/training/{start,stop,export}, GET /api/training/status
  POST /api/models/load-lora

Docker is replaced by FakeDockerHost (the SDK surface runtime.py uses),
Authentik by FakeAuthentik behind httpx.MockTransport, psutil by a stub, and
`wg` / `systemctl` by FakeExec. These prove the request flow and that nothing is
hard-coded; they can NOT prove that a live Docker, Authentik or systemd answers
the way the fakes do (see the PR's list of host checks).
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"
API_DIR = REPO / "loadout-manager" / "api"


# ── fake Docker ──────────────────────────────────────────────────────────────

class FakeContainer:
    def __init__(self, name, status, health, logs):
        self.name = name
        self.status = status
        self.attrs = {"State": {"Health": {"Status": health}} if health else {}}
        self._logs = logs
        self.log_calls = []

    def logs(self, **kwargs):
        self.log_calls.append(kwargs)
        return self._logs


class FakeDockerHost:
    def __init__(self):
        self.containers = {}
        self.error = None
        self.version = "27.3.1"

    def add(self, name, status="running", health=None, logs=b""):
        self.containers[name] = FakeContainer(name, status, health, logs)
        return self.containers[name]

    # what runtime.py calls
    def from_env(self, **options):
        if self.error:
            raise self.error
        host = self
        return SimpleNamespace(
            containers=SimpleNamespace(
                list=lambda all=False: list(host.containers.values()),
                get=host._get),
            version=lambda: {"Version": host.version},
            close=lambda: None)

    def _get(self, name):
        from docker.errors import NotFound
        if name not in self.containers:
            raise NotFound(name)
        return self.containers[name]


@pytest.fixture
def dk(api, monkeypatch):
    """The api/* harness with Docker faked and the repo's real compose files."""
    from api import runtime
    from docker.errors import DockerException, NotFound
    host = FakeDockerHost()
    monkeypatch.setattr(runtime, "docker", SimpleNamespace(
        from_env=host.from_env, errors=SimpleNamespace(NotFound=NotFound)))
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    host.DockerException = DockerException
    api.host = host
    api.runtime = runtime
    return api


# ── GET /api/operations/services ─────────────────────────────────────────────

def _services(api):
    r = api.client.get("/api/operations/services")
    assert r.status_code == 200
    return r.json()


def test_services_are_exactly_the_compose_services(dk):
    import yaml
    in_compose = set()
    for f in DOCKER.glob("compose.*.yml"):
        in_compose |= set(yaml.safe_load(f.read_text())["services"])
    body = _services(dk)
    assert {s["name"] for s in body["services"]} == in_compose
    assert body["total"] == len(body["services"])
    # not the old hard-coded list
    names = {s["name"] for s in body["services"]}
    assert not any("Qwen" in n or " " in n for n in names)


def test_status_comes_from_docker_not_a_constant(dk):
    dk.host.add("open-webui", "running")
    dk.host.add("grafana", "exited")
    dk.host.add("vllm-4gpu", "running", health="unhealthy")
    body = _services(dk)
    by = {s["name"]: s for s in body["services"]}
    assert by["open-webui"]["status"] == "running"
    assert by["grafana"]["status"] == "exited"
    assert by["vllm-4gpu"]["status"] == "running" and by["vllm-4gpu"]["health"] == "unhealthy"
    assert by["langfuse"]["status"] == "not_deployed"       # never reported "running"
    assert body["running"] == 2
    assert body["available"] is True


def test_service_ports_are_the_published_compose_ports(dk):
    by = {s["name"]: s for s in _services(dk)["services"]}
    assert by["vllm-4gpu"]["port"] == 8002 and by["vllm-4gpu"]["compose_file"] == "compose.inference.yml"
    assert by["open-webui"]["port"] == 3000
    assert by["langfuse"]["port"] == 3002
    assert by["mcp-fetch"]["port"] is None                  # not published (#138): reached by container name
    assert by["axolotl"]["port"] is None                    # publishes nothing
    assert by["unsloth"]["ports"] == [8501, 8889]
    assert by["vllm-pair-a"]["profiles"] == ["pair-a"]


def test_services_unavailable_when_docker_is_not(dk, caplog):
    dk.host.error = dk.host.DockerException("Error while fetching server API version")
    with caplog.at_level("WARNING", logger="api.operations"):
        r = dk.client.get("/api/operations/services")
    # #289: 503, not 200 {"available": false}; Docker's text goes to the log (it can name the socket)
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "Docker cannot be queried; see the loadout-manager log"}}
    assert "fetching server API version" in caplog.text


# ── GET /api/operations/logs ─────────────────────────────────────────────────

LOG_BYTES = (b"2026-11-28T10:00:00.000000001Z INFO:     started\n"
             b"2026-11-28T10:00:01.000000000Z \x1b[31mERROR\x1b[0m: boom\n"
             b"2026-11-28T10:00:02.000000000Z level=warn msg=slow\n"
             b"2026-11-28T10:00:03.000000000Z plain line\n")


def test_logs_are_docker_logs_newest_first(dk):
    c = dk.host.add("loadout-manager", logs=LOG_BYTES)
    r = dk.client.get("/api/operations/logs", params={"limit": 3})
    body = r.json()
    assert body["available"] is True and body["service"] == "loadout-manager"
    assert [l["message"] for l in body["logs"]] == [
        "plain line", "level=warn msg=slow", "ERROR: boom", "INFO:     started"]
    assert [l["level"] for l in body["logs"]] == ["UNKNOWN", "WARNING", "ERROR", "INFO"]
    assert body["logs"][0]["timestamp"] == "2026-11-28T10:00:03.000000000Z"
    assert body["total"] == 4                                # lines returned, not a made-up 342
    assert c.log_calls == [{"tail": 3, "timestamps": True, "stdout": True, "stderr": True}]


def test_logs_for_a_named_service_at_the_maximum_limit(dk):
    c = dk.host.add("grafana", logs=b"")
    body = dk.client.get("/api/operations/logs", params={"service": "grafana", "limit": 500}).json()
    assert body["available"] is True and body["logs"] == []
    assert c.log_calls[0]["tail"] == 500


def test_logs_default_limit_is_50(dk):
    c = dk.host.add("loadout-manager", logs=b"")
    assert dk.client.get("/api/operations/logs").status_code == 200
    assert c.log_calls[0]["tail"] == 50


@pytest.mark.parametrize("limit, kind", [(501, "less_than_equal"), (99999, "less_than_equal"),
                                         (0, "greater_than_equal"), (-5, "greater_than_equal")])
def test_logs_limit_out_of_range_is_422_before_docker_is_asked(dk, limit, kind):
    """It was clamped to 1..500; now refused, and `docker logs --tail` never runs."""
    c = dk.host.add("grafana", logs=b"")
    r = dk.client.get("/api/operations/logs", params={"service": "grafana", "limit": limit})
    _out_of_range(r, "limit", kind)
    assert c.log_calls == []


def _out_of_range(r, param, kind):
    """422 in the API's error shape, naming the query parameter and the bound."""
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith(f"{param}: ")
    [err] = detail["errors"]
    assert err["loc"] == ["query", param] and err["type"] == kind
    assert set(err) == {"loc", "msg", "type"}           # not the submitted value


def test_logs_by_container_name_for_the_service_name_clash(dk):
    """`postgres` exists in two compose files; authentik's container is authentik-postgres."""
    dk.host.add("authentik-postgres", logs=b"2026-11-28T10:00:00Z hello\n")
    body = dk.client.get("/api/operations/logs", params={"service": "authentik-postgres"}).json()
    assert body["container"] == "authentik-postgres" and body["logs"][0]["message"] == "hello"


def test_logs_for_a_service_not_in_compose_is_404(dk):
    assert dk.client.get("/api/operations/logs", params={"service": "nope"}).status_code == 404


def test_logs_of_an_undeployed_service_say_so(dk):
    r = dk.client.get("/api/operations/logs", params={"service": "langfuse"})
    assert r.status_code == 503 and "does not exist" in r.json()["detail"]["message"]


def test_logs_unavailable_when_docker_is_not(dk):
    dk.host.error = dk.host.DockerException("no socket")
    r = dk.client.get("/api/operations/logs")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "Docker cannot be queried; see the loadout-manager log"}}


# ── GET /api/operations/diagnostics ──────────────────────────────────────────

def _checks(api):
    body = api.client.get("/api/operations/diagnostics").json()
    return body, {c["check"]: c for c in body["diagnostics"]}


def test_diagnostics_report_what_was_measured(dk, lm):
    lm.set_free([10, 24, 24, 24])
    body, checks = _checks(dk)
    assert checks["GPU Memory"]["status"] == "pass"
    assert "4 GPU(s)" in checks["GPU Memory"]["detail"] and "96.0 GiB" in checks["GPU Memory"]["detail"]
    assert checks["Docker Daemon"]["detail"] == "Version 27.3.1"
    text = json.dumps(body)
    for invented in ("A5500", "550.xx", "NVLink", "10GbE", "3.2TB"):
        assert invented not in text


def test_diagnostics_fail_when_docker_is_down(dk, lm):
    dk.host.error = dk.host.DockerException("no socket")
    body, checks = _checks(dk)
    assert checks["Docker Daemon"]["status"] == "fail"
    assert checks["Docker Daemon"]["detail"].startswith("cannot connect to Docker: ")
    assert body["overall"] == "fail"


def test_storage_check_is_unknown_when_the_path_cannot_be_read(dk, monkeypatch):
    import shutil

    def boom(path):
        raise FileNotFoundError(path)
    monkeypatch.setattr(shutil, "disk_usage", boom)
    _, checks = _checks(dk)
    assert checks["Storage Capacity"]["status"] == "unknown"


# ── GET /api/operations/health ───────────────────────────────────────────────

def _health(api):
    return api.client.get("/api/operations/health").json()


def _fake_disk(monkeypatch, used, total):
    import shutil
    from types import SimpleNamespace
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=total, used=used, free=total - used))


def test_health_is_healthy_only_when_measurements_say_so(dk, monkeypatch):
    _fake_disk(monkeypatch, used=100 * 10**9, total=1000 * 10**9)
    body = _health(dk)
    assert body["status"] == "healthy" and body["reasons"] == []
    assert body["disk_percent"] == 10.0 and body["disk_total_gb"] == 1000.0
    assert isinstance(body["uptime_seconds"], int)


def test_disk_fullness_counts_reserved_blocks_as_used(dk, monkeypatch):
    import shutil
    from types import SimpleNamespace
    # as ext4 reports it: 85 used, 5 of the other 15 reserved for root
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=100 * 10**12, used=85 * 10**12,
                                                     free=10 * 10**12))
    body = _health(dk)
    assert body["disk_percent"] == 90.0 and body["disk_used_gb"] == 90000.0
    assert body["status"] == "degraded" and body["reasons"] == ["data disk 90.0% full"]
    _, checks = _checks(dk)
    assert checks["Storage Capacity"]["status"] == "fail"
    assert "90.00 TB used / 100.00 TB total (90%)" in checks["Storage Capacity"]["detail"]


def test_health_is_degraded_when_docker_is_down(dk, monkeypatch):
    _fake_disk(monkeypatch, used=100 * 10**9, total=1000 * 10**9)
    dk.host.error = dk.host.DockerException("no socket")
    body = _health(dk)
    assert body["status"] == "degraded"
    assert any(r.startswith("Docker daemon unavailable: cannot connect to Docker: ")
               for r in body["reasons"])


def test_health_is_degraded_when_the_disk_is_nearly_full(dk, monkeypatch):
    _fake_disk(monkeypatch, used=950 * 10**9, total=1000 * 10**9)
    body = _health(dk)
    assert body["status"] == "degraded" and any("95.0% full" in r for r in body["reasons"])


def test_health_unreadable_figures_are_null_not_zero_and_not_healthy(dk, monkeypatch):
    import builtins
    import shutil

    def boom(path):
        raise FileNotFoundError(path)
    monkeypatch.setattr(shutil, "disk_usage", boom)
    real_open = builtins.open

    def no_proc(path, *a, **kw):
        if str(path) == "/proc/uptime":
            raise OSError("no /proc")
        return real_open(path, *a, **kw)
    monkeypatch.setattr(builtins, "open", no_proc)
    body = _health(dk)
    assert body["status"] == "unknown"
    assert body["uptime_seconds"] is None
    assert body["disk_total_gb"] is None and body["disk_used_gb"] is None and body["disk_percent"] is None


def _disk_lines(caplog):
    return [r.getMessage() for r in caplog.records if "data disk" in r.getMessage()]


@pytest.mark.parametrize("fails,why", [("usage", "Input/output error"), ("empty", "size is 0")])
def test_health_logs_why_the_disk_could_not_be_read_and_not_on_every_call(
        dk, monkeypatch, caplog, fails, why):
    import shutil
    from api import log_limit
    monkeypatch.setattr(log_limit, "_warned", {})
    if fails == "usage":
        def boom(path):
            raise OSError(5, "Input/output error")
        monkeypatch.setattr(shutil, "disk_usage", boom)
    else:
        _fake_disk(monkeypatch, used=0, total=0)
    for _ in range(3):
        body = _health(dk)
    assert body["status"] == "unknown" and body["reasons"] == ["data disk could not be read"]
    (line,) = _disk_lines(caplog)
    assert why in line


def test_health_does_not_measure_the_next_path_when_the_data_disk_cannot_be_read(
        dk, monkeypatch, caplog):
    """A mount that fails on stat is no missing directory: /data after it is the
    container's own filesystem, which would read as healthy."""
    import os
    from api import log_limit
    monkeypatch.setattr(log_limit, "_warned", {})
    _fake_disk(monkeypatch, used=1, total=10)
    real_stat = os.stat

    def stat(path, *a, **kw):
        if str(path) == "/data/models":
            raise OSError(107, "Transport endpoint is not connected")
        return real_stat(path, *a, **kw)
    monkeypatch.setattr(os, "stat", stat)
    body = _health(dk)
    assert body["status"] == "unknown"
    assert body["disk_path"] is None and body["disk_percent"] is None
    (line,) = _disk_lines(caplog)
    assert "/data/models" in line and "Transport endpoint is not connected" in line


def test_the_storage_check_does_not_measure_the_next_path_either(dk, monkeypatch, caplog):
    import os
    _fake_disk(monkeypatch, used=1, total=10)
    real_stat = os.stat

    def stat(path, *a, **kw):
        if str(path) == "/data/models":
            raise OSError(107, "Transport endpoint is not connected")
        return real_stat(path, *a, **kw)
    monkeypatch.setattr(os, "stat", stat)
    _, checks = _checks(dk)
    assert checks["Storage Capacity"]["status"] == "unknown"
    assert checks["Storage Capacity"]["detail"] == (
        "cannot read /data/models: OSError (see the loadout-manager log)")


def test_health_does_not_shell_out_to_df(dk, monkeypatch):
    _fake_disk(monkeypatch, used=1, total=10)
    _health(dk)
    assert dk.exec.find("df") == []


# ── GET /api/operations/runbook ──────────────────────────────────────────────

def _runbook_text(api):
    body = api.client.get("/api/operations/runbook").json()
    return body, "\n".join(f"{s['section']}\n" + "\n".join(s["steps"]) for s in body["runbook"])


def test_runbook_is_generated_from_profiles_and_compose(dk, lm):
    import yaml
    body, text = _runbook_text(dk)
    assert body["generated_from"]
    profiles = yaml.safe_load((REPO / "loadout-manager" / "profiles.yaml").read_text())["profiles"]
    for name in profiles:
        assert f"{name}:" in text                                   # every loadout is listed
    for name in re.findall(r"/activate/([a-z0-9-]+)", text):
        assert name in profiles                                     # none is invented
    for port in (":8002", ":8003", ":3002", ":8800", ":9091"):
        assert port in text                                         # ports from compose
    assert "vllm-huihui" in text and "compose.inference.yml" in text
    # vram_required_gb is GiB, the unit the gate compares it in.
    assert "needs 44 GiB free VRAM" in text and not re.search(r"\bGB free VRAM", text)


def test_runbook_has_no_stale_host_details(dk):
    _, text = _runbook_text(dk)
    for stale in ("10.10.10.2", "10.10.10.1", "kasemo", "A5500", "start-all.sh", "MinIO"):
        assert stale not in text
    assert "<WORKSTATION_HOST>" in text                             # unset: a placeholder


def test_runbook_uses_the_configured_workstation_host(dk):
    dk.env_file.write_text("WORKSTATION_HOST=192.168.1.102\n")
    _, text = _runbook_text(dk)
    assert "ssh <user>@192.168.1.102" in text and "http://192.168.1.102:8800" in text


def test_runbook_describes_the_real_backup_timer(dk):
    _, text = _runbook_text(dk)
    assert "install-backup-timer.sh" in text and "setup-systemd-service" not in text


# ── GET /api/network ─────────────────────────────────────────────────────────

class _Addr:
    def __init__(self, address, family=2):
        self.address, self.family = address, family


def _fake_psutil(monkeypatch, addrs, stats):
    import sys
    mod = SimpleNamespace(net_if_addrs=lambda: addrs, net_if_stats=lambda: stats)
    monkeypatch.setitem(sys.modules, "psutil", mod)


def _net(api):
    r = api.client.get("/api/network")
    assert r.status_code == 200
    return r.json()


def test_interfaces_are_the_ones_psutil_reports(dk, monkeypatch):
    _fake_psutil(monkeypatch,
                 {"lo": [_Addr("127.0.0.1")], "docker0": [_Addr("172.17.0.1")],
                  "eno1": [_Addr("192.168.1.102"), _Addr("fe80::1", 10)],
                  "enp5s0": [_Addr("10.0.7.2")], "veth12": [_Addr("1.1.1.1")]},
                 {"eno1": SimpleNamespace(isup=True, speed=1000),
                  "enp5s0": SimpleNamespace(isup=False, speed=0)})
    ifs = _net(dk)["interfaces"]
    assert ifs["available"] is True
    assert ifs["items"] == [
        {"name": "eno1", "ip": "192.168.1.102", "ips": ["192.168.1.102"], "is_up": True, "speed_mbps": 1000},
        {"name": "enp5s0", "ip": "10.0.7.2", "ips": ["10.0.7.2"], "is_up": False, "speed_mbps": None}]
    assert ifs["scope"] in ("container", "host")


def test_interfaces_unavailable_when_psutil_fails(dk, monkeypatch):
    import sys

    def boom():
        raise PermissionError("denied")
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(net_if_addrs=boom, net_if_stats=boom))
    ifs = _net(dk)["interfaces"]
    assert ifs["available"] is False and ifs["items"] == []
    assert ifs["reason"] == "cannot read interfaces: PermissionError; see the loadout-manager log"


def test_network_has_none_of_the_old_hard_coded_values(dk):
    text = json.dumps(_net(dk))
    for invented in ("192.168.1.100", "10.0.0.5", "10GbE", "1GbE"):
        assert invented not in text
    assert "management_if" not in text and "data_if" not in text


@pytest.mark.parametrize("state,running", [("running", True), ("exited", False)])
def test_caddy_state_is_the_containers(dk, state, running):
    dk.host.add("caddy", state)
    body = _net(dk)
    assert body["caddy_running"] is running and body["caddy_status"] == state


def test_caddy_not_deployed_is_not_running(dk):
    body = _net(dk)
    assert body["caddy_running"] is False and body["caddy_status"] == "not_deployed"


def test_caddy_is_unknown_when_docker_is_unreachable(dk):
    dk.host.error = dk.host.DockerException("no socket")
    body = _net(dk)
    assert body["caddy_running"] is None and body["caddy_status"] == "unknown"
    assert body["caddy_reason"] == ("cannot connect to Docker: DockerException; "
                                    "see the loadout-manager log")


def test_wireguard_is_unknown_when_wg_cannot_run(dk):
    dk.exec.on(lambda a: a[0] == "wg", rc=127, lines=["No such file or directory"])
    body = _net(dk)
    assert body["wireguard_connected"] is None and body["wireguard_peers"] is None
    assert "wg" in body["wireguard_reason"]


def test_wireguard_peers_and_handshake_are_parsed(dk):
    dk.exec.on(lambda a: a[0] == "wg", lines=[
        "interface: wg0", "  public key: abc", "  listening port: 51820", "",
        "peer: KEY1", "  endpoint: 1.2.3.4:51820", "  latest handshake: 12 seconds ago", "",
        "peer: KEY2", "  allowed ips: 10.8.0.3/32"])
    body = _net(dk)
    assert body["wireguard_peers"] == 2 and body["wireguard_connected"] is True


def test_wireguard_peer_without_handshake_is_not_connected(dk):
    dk.exec.on(lambda a: a[0] == "wg", lines=["interface: wg0", "peer: KEY1", "  allowed ips: 10.8.0.3/32"])
    body = _net(dk)
    assert body["wireguard_peers"] == 1 and body["wireguard_connected"] is False


# ── GET /api/backup/config ───────────────────────────────────────────────────

def test_backup_timer_is_unknown_when_systemd_is_not_visible(api, monkeypatch):
    monkeypatch.setattr(api.backup, "SYSTEMD_UNIT_DIR", api.tmp / "no-units")
    api.exec.on(lambda a: a[0] == "systemctl", rc=1, lines=["Failed to connect to bus"])
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["timer"] == "unknown" and cfg["schedule"] is None
    assert "unknown" in cfg["schedule_source"] and "install-backup-timer.sh" in cfg["schedule_source"]
    assert "setup-systemd-service" not in json.dumps(cfg)
    assert "02:00" not in json.dumps(cfg)


def test_backup_timer_from_systemctl(api):
    api.exec.on(lambda a: a[:2] == ["systemctl", "show"], lines=[
        "LoadState=loaded", "ActiveState=active", "UnitFileState=enabled",
        "TimersCalendar={ OnCalendar=*-*-* 03:30:00 ; next_elapse=Sun 2026-11-29 03:34:12 UTC }"])
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["timer"] == "active" and cfg["timer_enabled"] == "enabled"
    assert cfg["schedule"] == "*-*-* 03:30:00"
    assert "install-backup-timer.sh" in cfg["schedule_source"]


def test_backup_timer_not_installed(api):
    api.exec.on(lambda a: a[:2] == ["systemctl", "show"], lines=["LoadState=not-found", "ActiveState=inactive"])
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["timer"] == "not_installed" and cfg["schedule"] is None


def test_backup_timer_from_a_visible_unit_file(api, monkeypatch):
    api.exec.on(lambda a: a[0] == "systemctl", rc=1, lines=["Failed to connect to bus"])
    units = api.tmp / "units"
    units.mkdir()
    (units / "ai-workstation-backup.timer").write_text("[Timer]\nOnCalendar=*-*-* 01:15:00\nPersistent=true\n")
    monkeypatch.setattr(api.backup, "SYSTEMD_UNIT_DIR", units)
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["schedule"] == "*-*-* 01:15:00" and cfg["timer"] == "installed"
    assert "not known" in cfg["schedule_source"]


# ── training and LoRA: 501, not a pretend success ────────────────────────────

@pytest.mark.parametrize("method,path,kwargs", [
    ("post", "/api/training/start", {"json": {"engine": "axolotl", "model": "m", "dataset_path": "/d",
                                               "lora_config": {}}}),
    ("post", "/api/training/start", {}),
    ("post", "/api/training/stop", {}),
    ("post", "/api/training/export", {"json": {"run_name": "r1"}}),
    ("post", "/api/training/export", {"params": {"run_name": "r1"}}),
    ("post", "/api/models/load-lora", {"json": {"path": "/data/checkpoints/x", "base_model": "m"}}),
    ("post", "/api/models/load-lora", {"params": {"name": "x"}}),
])
def test_unimplemented_actions_answer_501_and_do_nothing(api, method, path, kwargs):
    r = getattr(api.client, method)(path, **kwargs)
    assert r.status_code == 501
    assert len(r.json()["detail"]["message"]) > 40
    assert not api.exec.calls and not api.docker.calls


def test_training_501_says_what_to_do_instead(api):
    detail = api.client.post("/api/training/start").json()["detail"]["message"]
    assert "training-lora-text" in detail and "/activate/" in detail


def test_training_status_does_not_claim_idle(dk):
    dk.host.add("axolotl", "running")
    body = dk.client.get("/api/training/status").json()
    assert body["status"] == "unknown" and body["active"] is None and body["available"] is False
    assert body["containers"] == {"axolotl": "running", "kohya": "not_deployed", "unsloth": "not_deployed"}
    assert "loss" not in body and "step" not in body


def test_training_status_survives_docker_being_down(dk):
    dk.host.error = dk.host.DockerException("no socket")
    body = dk.client.get("/api/training/status").json()
    assert body["status"] == "unknown" and "Docker cannot be queried" in body["reason"]


# ── fake Authentik ───────────────────────────────────────────────────────────

ADMINS = "aaaaaaaa-0000-0000-0000-000000000001"
OPS = "aaaaaaaa-0000-0000-0000-000000000002"      # a second superuser group
DEVS = "bbbbbbbb-0000-0000-0000-000000000001"


class FakeAuthentik:
    def __init__(self):
        self.groups = {
            ADMINS: {"pk": ADMINS, "name": "authentik Admins", "is_superuser": True, "parent_name": None},
            DEVS: {"pk": DEVS, "name": "Developer", "is_superuser": False, "parent_name": None},
        }
        self.users = {}
        self.next_pk = 10
        self.calls = []
        self.fail = {}                  # (method, path regex) -> status
        self.ignore_membership = False  # accept add/remove but change nothing
        self.page_size = 100
        self.events = []                # {"action": ..., ...}

    def add_user(self, username, groups=(), active=True, **extra):
        pk = self.next_pk
        self.next_pk += 1
        self.users[pk] = {"pk": pk, "username": username, "name": username.title(),
                          "email": f"{username}@lab.test", "is_active": active, "groups": list(groups),
                          "last_login": "2026-11-27T09:00:00Z", "type": "internal", **extra}
        return pk

    def _out(self, u):
        out = dict(u)
        out["groups_obj"] = [dict(self.groups[g]) for g in u["groups"]]
        out["is_superuser"] = any(self.groups[g]["is_superuser"] for g in u["groups"])
        return out

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def _page(self, request, items):
        page = int(request.url.params.get("page", 1))
        chunk = items[(page - 1) * self.page_size: page * self.page_size]
        more = page * self.page_size < len(items)
        return httpx.Response(200, json={
            "pagination": {"count": len(items), "current": page, "next": page + 1 if more else 0},
            "results": chunk})

    def handler(self, request):
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        if request.headers.get("authorization") != "Bearer test-token":
            return httpx.Response(403)
        for (m, rx), status in self.fail.items():
            if m == method and re.fullmatch(rx, path):
                return httpx.Response(status, json={"detail": "injected"})
        body = json.loads(request.content) if request.content else {}

        if path == "/api/v3/core/groups/" and method == "GET":
            return self._page(request, sorted(self.groups.values(), key=lambda g: g["name"]))
        m = re.fullmatch(r"/api/v3/core/groups/([^/]+)/", path)
        if m and method == "GET":
            g = self.groups.get(m.group(1))
            if g is None:
                return httpx.Response(404)
            members = [{"pk": u["pk"], "username": u["username"], "is_active": u["is_active"]}
                       for u in self.users.values() if g["pk"] in u["groups"]]
            return httpx.Response(200, json={**g, "users_obj": members})
        m = re.fullmatch(r"/api/v3/core/groups/([^/]+)/(add_user|remove_user)/", path)
        if m and method == "POST":
            gpk, action = m.groups()
            user = self.users.get(body.get("pk"))
            if gpk not in self.groups or user is None:
                return httpx.Response(404)
            if not self.ignore_membership:
                if action == "add_user" and gpk not in user["groups"]:
                    user["groups"].append(gpk)
                if action == "remove_user" and gpk in user["groups"]:
                    user["groups"].remove(gpk)
            return httpx.Response(204)
        if path == "/api/v3/core/users/" and method == "GET":
            return self._page(request, [self._out(u) for u in self.users.values()])
        m = re.fullmatch(r"/api/v3/core/users/(\d+)/", path)
        if m:
            user = self.users.get(int(m.group(1)))
            if user is None:
                return httpx.Response(404)
            if method == "GET":
                return httpx.Response(200, json=self._out(user))
            if method == "DELETE":
                del self.users[user["pk"]]
                return httpx.Response(204)
            if method == "PATCH":
                user.update(body)
                return httpx.Response(200, json=self._out(user))
        if path == "/api/v3/providers/oauth2/" and method == "GET":
            return self._page(request, self.providers)
        if path == "/api/v3/events/events/" and method == "GET":
            action = request.url.params.get("action")
            size = int(request.url.params.get("page_size", 20))
            assert request.url.params.get("ordering") == "-created"
            items = sorted((e for e in self.events if e["action"] == action),
                           key=lambda e: e["created"], reverse=True)
            return httpx.Response(200, json={"pagination": {"count": len(items), "next": 0},
                                             "results": items[:size]})
        return httpx.Response(404, json={"detail": f"fake has no {method} {path}"})

    providers = []


@pytest.fixture
def ak(api, monkeypatch):
    """The api/* harness plus a FakeAuthentik wired into api.admin."""
    from api import admin
    fake = FakeAuthentik()
    fake.providers = []
    real = httpx.AsyncClient
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real(*a, transport=transport, **kw))
    monkeypatch.setattr(admin, "AUTHENTIK_URL", "http://authentik.test")
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "test-token")
    monkeypatch.setattr(admin, "ADMIN_GROUP", "authentik Admins")
    api.fake, api.admin = fake, admin
    return api


def _no_token(ak, monkeypatch):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "")
    monkeypatch.setenv("ENV_FILE", str(ak.tmp / "no-such.env"))


# ── GET /api/admin/users ─────────────────────────────────────────────────────

def test_users_are_authentiks_not_a_fake_admin(ak):
    ak.fake.add_user("alice", [ADMINS, DEVS])
    bob = ak.fake.add_user("bob")
    body = ak.client.get("/api/admin/users").json()
    assert body["count"] == 2
    users = {u["username"]: u for u in body["users"]}
    assert users["alice"]["is_superuser"] is True
    assert users["alice"]["group_names"] == ["Developer", "authentik Admins"]
    assert users["bob"]["is_superuser"] is False and users["bob"]["pk"] == bob
    assert users["alice"]["last_login"] == "2026-11-27T09:00:00Z"
    assert "admin@example.com" not in json.dumps(body)


def test_users_follow_pagination(ak):
    # Settings > Auth's list read every page; Admin > Users does too now (#288).
    for i in range(5):
        ak.fake.add_user(f"u{i}")
    ak.fake.page_size = 2
    body = ak.client.get("/api/admin/users").json()
    assert len(body["users"]) == 5 and body["count"] == 5


def test_users_unavailable_without_a_token(ak, monkeypatch):
    _no_token(ak, monkeypatch)
    r = ak.client.get("/api/admin/users")
    assert r.status_code == 503             # #289: was 200 {"available": false}
    assert "AUTHENTIK_TOKEN" in r.json()["detail"]["message"] and ak.fake.calls == []


def test_users_report_an_authentik_error(ak):
    # 503, not 502: a read that Authentik cannot answer is "unavailable" (#414, #60).
    ak.fake.fail[("GET", "/api/v3/core/users/")] = 500
    r = ak.client.get("/api/admin/users")
    assert r.status_code == 503 and "500" in r.json()["detail"]["message"]


def test_users_report_authentik_unreachable(ak, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _Refusing())
    r = ak.client.get("/api/admin/users")
    assert r.status_code == 503 and r.json()["detail"]["message"] == "Authentik is unreachable"


class _Refusing:
    """An AsyncClient whose every request fails to connect."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **kw):
        raise httpx.ConnectError("connection refused")

    post = delete = get


# ── promote / demote / delete (Admin > Users, #288) ────────────────────────────────────────────────

def test_promote_adds_the_user_to_the_superuser_group_and_verifies(ak):
    pk = ak.fake.add_user("bob", [DEVS])
    r = ak.client.post(f"/api/admin/users/{pk}/promote")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "promoted", "user_id": pk, "role": "admin", "group": "authentik Admins"}
    assert sorted(ak.fake.users[pk]["groups"]) == sorted([DEVS, ADMINS])       # kept their other group
    assert ("POST", f"/api/v3/core/groups/{ADMINS}/add_user/") in ak.fake.calls


def test_promote_of_an_admin_changes_nothing(ak):
    pk = ak.fake.add_user("alice", [ADMINS])
    body = ak.client.post(f"/api/admin/users/{pk}/promote").json()
    assert body["status"] == "unchanged" and ak.fake.writes() == []


def test_promote_fails_loudly_if_authentik_did_not_apply_it(ak):
    pk = ak.fake.add_user("bob")
    ak.fake.ignore_membership = True
    r = ak.client.post(f"/api/admin/users/{pk}/promote")
    assert r.status_code == 502 and "does not report them as an admin" in r.json()["detail"]["message"]


def test_promote_with_several_superuser_groups_needs_a_choice(ak):
    ak.fake.groups[OPS] = {"pk": OPS, "name": "Ops", "is_superuser": True, "parent_name": None}
    ak.admin.ADMIN_GROUP = "Nonexistent"
    pk = ak.fake.add_user("bob")
    r = ak.client.post(f"/api/admin/users/{pk}/promote")
    assert r.status_code == 409 and "AUTHENTIK_ADMIN_GROUP" in r.json()["detail"]["message"]
    assert ak.fake.writes() == []
    ak.admin.ADMIN_GROUP = "Ops"                                                # a configured name resolves it
    assert ak.client.post(f"/api/admin/users/{pk}/promote").json()["group"] == "Ops"


def test_promote_without_any_superuser_group_is_409(ak):
    ak.fake.groups[ADMINS]["is_superuser"] = False
    pk = ak.fake.add_user("bob")
    r = ak.client.post(f"/api/admin/users/{pk}/promote")
    assert r.status_code == 409 and "no superuser group" in r.json()["detail"]["message"]


def test_demote_removes_superuser_membership_and_verifies(ak):
    ak.fake.add_user("root", [ADMINS])
    pk = ak.fake.add_user("alice", [ADMINS, DEVS])
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "demoted" and r.json()["role"] == "user"
    assert ak.fake.users[pk]["groups"] == [DEVS]


def test_demote_refuses_the_last_admin(ak):
    pk = ak.fake.add_user("alice", [ADMINS])
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 409 and "only active admin" in r.json()["detail"]["message"]
    assert ak.fake.users[pk]["groups"] == [ADMINS] and ak.fake.writes() == []


def test_an_inactive_admin_does_not_count_as_another_admin(ak):
    ak.fake.add_user("ghost", [ADMINS], active=False)
    pk = ak.fake.add_user("alice", [ADMINS])
    assert ak.client.post(f"/api/admin/users/{pk}/demote").status_code == 409


def test_demote_of_a_non_admin_changes_nothing(ak):
    pk = ak.fake.add_user("bob", [DEVS])
    body = ak.client.post(f"/api/admin/users/{pk}/demote").json()
    assert body["status"] == "unchanged" and ak.fake.writes() == []


def test_demote_fails_loudly_if_authentik_did_not_apply_it(ak):
    ak.fake.add_user("root", [ADMINS])
    pk = ak.fake.add_user("alice", [ADMINS])
    ak.fake.ignore_membership = True
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 502 and "still reports them as an admin" in r.json()["detail"]["message"]


def test_delete_removes_the_user_from_authentik(ak):
    pk = ak.fake.add_user("bob", [DEVS])
    r = ak.client.delete(f"/api/admin/users/{pk}")
    assert r.status_code == 200 and r.json() == {"status": "deleted", "user_id": pk}
    assert pk not in ak.fake.users


def test_delete_refuses_the_last_admin_but_not_one_of_several(ak):
    last = ak.fake.add_user("alice", [ADMINS])
    assert ak.client.delete(f"/api/admin/users/{last}").status_code == 409
    assert last in ak.fake.users
    ak.fake.add_user("root", [ADMINS])
    assert ak.client.delete(f"/api/admin/users/{last}").status_code == 200


def test_delete_reports_authentik_failure(ak):
    pk = ak.fake.add_user("bob")
    ak.fake.fail[("DELETE", f"/api/v3/core/users/{pk}/")] = 500
    assert ak.client.delete(f"/api/admin/users/{pk}").status_code == 502


@pytest.mark.parametrize("method,suffix", [("post", "/promote"), ("post", "/demote"), ("delete", "")])
def test_unknown_user_is_404_and_bad_id_is_422(ak, method, suffix):
    assert getattr(ak.client, method)(f"/api/admin/users/999{suffix}").status_code == 404
    assert getattr(ak.client, method)(f"/api/admin/users/abc{suffix}").status_code == 422
    assert ak.fake.writes() == []


@pytest.mark.parametrize("method,suffix", [("post", "/promote"), ("post", "/demote"), ("delete", "")])
def test_user_actions_without_a_token_are_503_not_success(ak, monkeypatch, method, suffix):
    _no_token(ak, monkeypatch)
    r = getattr(ak.client, method)(f"/api/admin/users/10{suffix}")
    assert r.status_code == 503 and ak.fake.calls == []


# ── PATCH keeps an admin (#288: the same guard as demote and delete) ─────────

def test_patch_refuses_to_deactivate_the_last_admin(ak):
    pk = ak.fake.add_user("alice", [ADMINS])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"is_active": False, "email": "a@x"})
    assert r.status_code == 409 and "only active admin" in r.json()["detail"]["message"]
    assert ak.fake.users[pk]["is_active"] is True and ak.fake.writes() == []


def test_patch_refuses_to_drop_the_last_admins_superuser_group(ak):
    pk = ak.fake.add_user("alice", [ADMINS, DEVS])
    for groups in (["Developer"], []):
        r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": groups})
        assert r.status_code == 409 and "only active admin" in r.json()["detail"]["message"]
    assert ak.fake.users[pk]["groups"] == [ADMINS, DEVS] and ak.fake.writes() == []


def test_patch_may_deactivate_or_drop_an_admin_when_another_admin_remains(ak):
    ak.fake.add_user("root", [ADMINS])
    pk = ak.fake.add_user("alice", [ADMINS, DEVS])
    assert ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["Developer"]}).status_code == 200
    assert ak.fake.users[pk]["groups"] == [DEVS]
    other = ak.fake.add_user("carol", [ADMINS])
    assert ak.client.patch(f"/api/admin/users/{other}", json={"is_active": False}).status_code == 200
    assert ak.fake.users[other]["is_active"] is False


def test_patch_that_leaves_admin_status_alone_still_works_for_the_last_admin(ak):
    pk = ak.fake.add_user("alice", [ADMINS])
    r = ak.client.patch(f"/api/admin/users/{pk}",
                        json={"email": "new@lab.test", "name": "Alice A", "is_active": True,
                              "groups": ["authentik Admins", "Developer"]})
    assert r.status_code == 200, r.text
    u = ak.fake.users[pk]
    assert u["email"] == "new@lab.test" and u["name"] == "Alice A" and u["is_active"] is True
    assert sorted(u["groups"]) == sorted([ADMINS, DEVS])


def test_patch_of_a_non_admin_is_not_guarded(ak):
    pk = ak.fake.add_user("bob", [DEVS])
    assert ak.client.patch(f"/api/admin/users/{pk}", json={"is_active": False, "groups": []}).status_code == 200
    assert ak.fake.users[pk]["is_active"] is False and ak.fake.users[pk]["groups"] == []


# ── #288: Settings > Auth's user API is gone; only /api/auth/status stays ────

@pytest.mark.parametrize("method,path", [
    ("get", "/api/auth/users"),
    ("post", "/api/auth/users/10/promote"),
    ("post", "/api/auth/users/10/demote"),
    ("delete", "/api/auth/users/10"),
])
def test_removed_auth_user_routes_are_gone_and_touch_nothing(ak, method, path):
    # No handler is left. When the built UI is present (static/), its GET-only
    # mount at / still matches the path, so a POST or DELETE is 405 there.
    pk = ak.fake.add_user("bob", [DEVS])
    assert pk == 10
    r = getattr(ak.client, method)(path)
    assert r.status_code in ((404,) if method == "get" else (404, 405)), r.text
    assert ak.fake.calls == [] and pk in ak.fake.users


def test_auth_status_route_stays(ak):
    r = ak.client.get("/api/auth/status")
    assert r.status_code == 200 and {"running", "port"} <= set(r.json())


# ── GET /api/admin/oauth2-apps ───────────────────────────────────────────────

def test_oauth2_apps_come_from_authentik_providers(ak):
    ak.fake.providers = [
        {"pk": 1, "name": "Provider for Grafana", "client_id": "grafana-id",
         "assigned_application_name": "Grafana", "assigned_application_slug": "grafana",
         "redirect_uris": "http://192.168.1.102:3001/login/generic_oauth\nhttp://lab:3001/cb"},
        {"pk": 2, "name": "Provider for WebUI", "client_id": "webui-id",
         "assigned_application_name": "Open WebUI", "assigned_application_slug": "open-webui",
         "redirect_uris": [{"matching_mode": "strict", "url": "http://192.168.1.102:3000/oauth/callback"}]},
        {"pk": 3, "name": "orphan", "client_id": "o", "assigned_application_name": None,
         "assigned_application_slug": None, "redirect_uris": ""},
    ]
    body = ak.client.get("/api/admin/oauth2-apps").json()
    assert body["available"] is True and body["count"] == 3
    apps = {a["client_id"]: a for a in body["applications"]}
    assert apps["grafana-id"]["name"] == "Grafana"
    assert apps["grafana-id"]["redirect_uris"] == ["http://192.168.1.102:3001/login/generic_oauth", "http://lab:3001/cb"]
    assert apps["webui-id"]["redirect_uris"] == ["http://192.168.1.102:3000/oauth/callback"]
    assert apps["o"]["name"] == "orphan" and apps["o"]["redirect_uris"] == []
    assert "10.10.10.2" not in json.dumps(body)
    assert ("GET", "/api/v3/providers/oauth2/") in ak.fake.calls          # the real endpoint


def test_oauth2_apps_unavailable_without_a_token_has_no_stub_data(ak, monkeypatch):
    _no_token(ak, monkeypatch)
    r = ak.client.get("/api/admin/oauth2-apps")
    body = r.json()
    assert r.status_code == 503 and "AUTHENTIK_TOKEN" in body["detail"]["message"]
    assert ak.fake.calls == []
    assert "Stub" not in json.dumps(body) and "10.10.10.2" not in json.dumps(body)


def test_oauth2_apps_unavailable_when_authentik_rejects_the_token(ak):
    ak.fake.fail[("GET", "/api/v3/providers/oauth2/")] = 403
    r = ak.client.get("/api/admin/oauth2-apps")
    assert r.status_code == 503 and "403" in r.json()["detail"]["message"]


# ── GET /api/admin/security-policies ─────────────────────────────────────────

def test_security_policies_report_the_live_configuration(ak, monkeypatch):
    monkeypatch.delenv("LOADOUT_REQUIRE_AUTH", raising=False)
    monkeypatch.setattr("api.access.ENV_FILE", ak.tmp / "none.env")
    body = ak.client.get("/api/admin/security-policies").json()
    assert body["available"] is True
    assert body["policies"]["require_auth"] is False
    from api import access
    assert body["policies"]["trusted_proxies"] == [f"{access.DEFAULT_CADDY_IP}/32"]
    # default-deny: the report lists what is OPEN, not what is protected
    open_routes = body["policies"]["open_without_credentials"]
    assert "/status" in open_routes and "/api/admin/users" not in open_routes
    assert "/api/secrets" not in open_routes and "/api/secrets" in body["policies"]["admin_only_prefixes"]
    # With enforcement on, the HTTP route itself needs credentials: call the handler.
    import asyncio
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "10.1.0.0/16, 192.168.5.4")
    assert ak.client.get("/api/admin/security-policies").status_code == 401
    body = asyncio.run(ak.admin.get_security_policies())
    assert body["policies"]["require_auth"] is True
    assert body["policies"]["trusted_proxies"] == ["10.1.0.0/16", "192.168.5.4/32"]


# require_auth is the effective state: the switch or appliance mode (#723).
AUTH_CASES = [
    # (LOADOUT_REQUIRE_AUTH, KOVATI_OS_MODE, require_auth, require_auth_source)
    (None, None, False, None),
    ("false", "workstation", False, None),
    ("true", None, True, "env"),
    (None, "appliance", True, "appliance"),
    ("true", "appliance", True, "both"),
]


def _auth_settings(ak, monkeypatch, switch, mode):
    monkeypatch.setattr("api.access.ENV_FILE", ak.tmp / "none.env")
    for name, value in (("LOADOUT_REQUIRE_AUTH", switch), ("KOVATI_OS_MODE", mode)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


@pytest.mark.parametrize("switch,mode,required,source", AUTH_CASES)
def test_security_policies_report_the_effective_require_auth(ak, monkeypatch, switch, mode, required, source):
    import asyncio
    _auth_settings(ak, monkeypatch, switch, mode)
    body = asyncio.run(ak.admin.get_security_policies())
    assert body["policies"]["require_auth"] is required
    assert body["policies"]["require_auth_source"] == source
    assert "KOVATI_OS_MODE" in body["source"] and "LOADOUT_REQUIRE_AUTH" in body["source"]


@pytest.mark.parametrize("switch,mode,required,source", AUTH_CASES)
def test_security_policies_agree_with_the_middleware(ak, monkeypatch, switch, mode, required, source):
    """The report and the auth middleware read the same helpers, and the HTTP
    route itself is refused without credentials exactly when the report says so."""
    import asyncio
    from api import access
    _auth_settings(ak, monkeypatch, switch, mode)
    assert access.auth_enforced() is required
    assert (access.auth_enforcement_source() is not None) is access.auth_enforced()
    reported = asyncio.run(ak.admin.get_security_policies())["policies"]["require_auth"]
    status = ak.client.get("/api/admin/security-policies").status_code
    assert status == (401 if reported else 200)


def test_security_policies_never_pair_off_with_a_reason(ak, monkeypatch):
    """A settings change between the two reads must not report "off" with a source."""
    import asyncio
    monkeypatch.setattr(ak.admin.access, "auth_enforced", lambda: False)
    monkeypatch.setattr(ak.admin.access, "auth_enforcement_source", lambda: "env")
    policies = asyncio.run(ak.admin.get_security_policies())["policies"]
    assert policies["require_auth"] is False and policies["require_auth_source"] is None


def test_security_policies_have_none_of_the_old_constants(ak):
    text = json.dumps(ak.client.get("/api/admin/security-policies").json())
    for invented in ("password_min_length", "session_timeout_minutes", "login_attempts_limit",
                     "mfa_enabled", "tls_enforced", "network_isolation", "ip_whitelist_enabled"):
        assert invented not in text
    assert "Authentik" in text                      # says where those settings live instead


# ── GET /api/admin/auth-logs ─────────────────────────────────────────────────

def _event(action, created, user="alice", ip="192.168.1.50", app="authentik.events", ctx=None):
    return {"pk": f"{action}-{created}", "action": action, "created": created, "client_ip": ip, "app": app,
            "user": {"pk": 1, "username": user}, "context": ctx or {}}


def test_auth_logs_are_authentiks_events_merged_newest_first(ak):
    ak.fake.events = [
        _event("login", "2026-11-28T09:00:00Z"),
        _event("login_failed", "2026-11-28T10:00:00Z", user="mallory", ip="203.0.113.9"),
        _event("authorize_application", "2026-11-28T09:30:00Z",
               ctx={"authorized_application": {"name": "Grafana", "slug": "grafana"}}),
        _event("logout", "2026-11-28T08:00:00Z"),
        _event("model_created", "2026-11-28T11:00:00Z"),            # not an authentication event
    ]
    body = ak.client.get("/api/admin/auth-logs").json()
    assert body["available"] is True and body["total"] == 4
    assert [(l["event"], l["user"]) for l in body["logs"]] == [
        ("login_failed", "mallory"), ("authorize_application", "alice"), ("login", "alice"), ("logout", "alice")]
    assert body["logs"][0]["ip"] == "203.0.113.9" and body["logs"][0]["timestamp"] == "2026-11-28T10:00:00Z"
    assert body["logs"][1]["application"] == "Grafana"
    assert "2026-06-06" not in json.dumps(body)


def test_auth_logs_limit_trims_the_merged_list_but_total_is_authentiks(ak):
    ak.fake.events = [_event("login", f"2026-11-28T09:0{i}:00Z") for i in range(5)]
    body = ak.client.get("/api/admin/auth-logs", params={"limit": 2}).json()
    assert len(body["logs"]) == 2 and body["total"] == 5
    assert body["logs"][0]["timestamp"] == "2026-11-28T09:04:00Z"


def test_auth_logs_default_and_maximum_limit(ak):
    ak.fake.events = [_event("login", f"2026-11-{1 + i // 24:02d}T{i % 24:02d}:00:00Z") for i in range(250)]
    assert len(ak.client.get("/api/admin/auth-logs").json()["logs"]) == 50
    body = ak.client.get("/api/admin/auth-logs", params={"limit": 200}).json()
    assert len(body["logs"]) == 200 and body["total"] == 250


@pytest.mark.parametrize("limit, kind", [(201, "less_than_equal"), (0, "greater_than_equal"),
                                         (-1, "greater_than_equal")])
def test_auth_logs_limit_out_of_range_is_422_and_authentik_is_not_asked(ak, limit, kind):
    """It was clamped to 1..200; now refused."""
    r = ak.client.get("/api/admin/auth-logs", params={"limit": limit})
    _out_of_range(r, "limit", kind)
    assert ak.fake.calls == []


def test_auth_logs_unavailable_without_a_token(ak, monkeypatch):
    _no_token(ak, monkeypatch)
    r = ak.client.get("/api/admin/auth-logs")
    assert r.status_code == 503
    assert "AUTHENTIK_TOKEN" in r.json()["detail"]["message"] and ak.fake.calls == []


def test_auth_logs_unavailable_when_authentik_errors(ak):
    ak.fake.fail[("GET", "/api/v3/events/events/")] = 403
    r = ak.client.get("/api/admin/auth-logs")
    assert r.status_code == 503 and "403" in r.json()["detail"]["message"]


@pytest.mark.parametrize("path", ["/api/admin/oauth2-apps", "/api/admin/auth-logs"])
def test_these_views_are_503_when_authentik_is_unreachable(ak, monkeypatch, path):
    async def refused(self, request):
        raise httpx.ConnectError("refused", request=request)
    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", refused)
    r = ak.client.get(path)
    assert r.status_code == 503, r.text


def test_auth_logs_take_events_with_parts_missing(ak):
    """A failed login has no user object, only the name that was tried."""
    ak.fake.events = [
        {"action": "login_failed", "created": "2026-11-28T10:00:00Z", "user": None,
         "context": {"username": "mallory"}},
        {"action": "login", "created": None, "user": {"username": "alice"}, "context": None,
         "app": "authentik.events"},
    ]
    r = ak.client.get("/api/admin/auth-logs")
    assert r.status_code == 200, r.text
    assert [(l["user"], l["application"]) for l in r.json()["logs"]] == [
        ("mallory", None), ("alice", "authentik.events")]


def test_oauth2_redirect_uris_are_only_the_uris(ak):
    ak.fake.providers = [
        {"name": "a", "client_id": "a", "redirect_uris": None},
        {"name": "b", "client_id": "b", "redirect_uris": "http://lab/cb\n\n  \n"},
        {"name": "c", "client_id": "c", "redirect_uris": [None, {"url": "http://lab/c"}]},
    ]
    body = ak.client.get("/api/admin/oauth2-apps").json()
    assert [a["redirect_uris"] for a in body["applications"]] == [
        [], ["http://lab/cb"], ["http://lab/c"]]


# ── access control covers the data that is now real ──────────────────────────

def test_real_user_and_log_reads_need_credentials_when_enforcement_is_on():
    from api import access
    assert access.is_protected("GET", "/api/admin/users")
    assert access.is_protected("GET", "/api/operations/logs")
    assert access.is_protected("POST", "/api/admin/users/3/promote")
    assert not access.is_protected("GET", "/api/auth/status")
    # Default-deny (FR-02): only the dashboard's polled reads are open; the rest of
    # /api/operations needs credentials too.
    assert access.is_protected("GET", "/api/operations/services")
    assert not access.is_protected("GET", "/api/services")


# ── nothing hard-coded is left in the API ────────────────────────────────────

@pytest.mark.parametrize("needle", ["10.10.10.2", "192.168.1.100", "10.0.0.5", "admin@example.com",
                                     "setup-systemd-service", "342"])
def test_known_fabricated_values_are_gone_from_the_api_source(needle):
    for f in API_DIR.glob("*.py"):
        text = f.read_text()
        # api/admin.py's explanatory comment names the old fakes; skip comment lines
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        assert needle not in code, f"{f.name} still contains {needle!r}"
