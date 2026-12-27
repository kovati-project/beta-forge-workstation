"""
/api/operations/* — the Operations panel's actions (OPS-1..3, #171) and the
diagnostics check (OPS-4, #124).

OPS-1..3 used to report success while doing nothing and were strict xfails:

  POST /api/operations/backup           runs the same backup as /api/backup/run
  POST /api/operations/restart-service  recreates through secrets._compose
  POST /api/operations/system-update    501, with where the update really lives

Docker is FakeDockerHost (test_no_fabricated_data) and every subprocess is
FakeExec. These prove which commands are built and how failures surface; they
cannot prove that a live compose or Docker accepts them.
"""

import asyncio
import io
from types import SimpleNamespace

import pytest

from test_no_fabricated_data import DOCKER, FakeDockerHost, dk  # noqa: F401  (dk is a fixture)


def _sse(response):
    return [l[len("data: "):] for l in response.text.split("\n\n") if l.startswith("data: ")]


def _is_backup(argv):
    return "backup.sh" in " ".join(argv)


# ── OPS-1: backup ────────────────────────────────────────────────────────────

def test_operations_backup_runs_backup_sh_like_the_backups_api(api):
    r = api.client.post("/api/operations/backup")
    assert r.status_code == 200
    (cmd,) = [c for c in api.exec.calls if _is_backup(c)]
    repo = "/srv/beta-workstation"
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert cmd[-2:] == [f"{repo}/scripts/backup.sh", "all"]
    assert f"{repo}:{repo}:ro" in cmd
    assert _sse(r)[-1] == "✓ Backup complete"


def test_operations_backup_command_is_the_backups_api_command(api):
    api.client.post("/api/operations/backup")
    api.client.post("/api/backup/run")
    ops, backups = [c for c in api.exec.calls if _is_backup(c)]
    assert ops == backups


def test_operations_backup_reports_a_failed_run(api):
    api.exec.on(_is_backup, rc=1, lines=["=== Backup FAILED ==="])
    lines = _sse(api.client.post("/api/operations/backup"))
    assert lines[-1].startswith("✗ Backup failed (exit 1)")


def test_operations_backup_without_host_path_is_503(api, monkeypatch):
    monkeypatch.setattr(api.backup, "HOST_COMPOSE_DIR", "")
    assert api.client.post("/api/operations/backup").status_code == 503
    assert api.exec.calls == []


@pytest.mark.anyio
async def test_operations_backup_while_one_runs_is_409(api):
    await api.backup._run_lock.acquire()
    try:
        assert api.client.post("/api/operations/backup").status_code == 409
    finally:
        api.backup._run_lock.release()
    assert api.exec.calls == []


def test_operations_backup_ignores_the_old_backup_type_and_made_up_id(api):
    r = api.client.post("/api/operations/backup", json={"backup_type": "full"})
    assert r.status_code == 200
    assert "backup-" not in r.text and "estimated_duration" not in r.text


# ── OPS-2: restart-service ───────────────────────────────────────────────────

def _up(api):
    return [c for c in api.exec.calls if "up" in c and "--force-recreate" in c]


def test_restart_recreates_through_compose_with_the_json_body(dk):
    dk.host.add("open-webui", "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": "open-webui"})
    assert r.status_code == 200, r.text
    (cmd,) = _up(dk)
    assert cmd[:2] == ["docker", "compose"]
    assert cmd[cmd.index("--env-file") + 1] == str(dk.env_file)
    assert cmd[cmd.index("-f") + 1] == str(DOCKER / "compose.webui.yml")
    assert cmd[-5:] == ["up", "-d", "--no-deps", "--force-recreate", "open-webui"]
    body = r.json()
    assert body["status"] == "restarted" and body["service"] == "open-webui"
    assert body["previous_status"] == "running" and body["current_status"] == "running"


def test_restart_still_accepts_the_query_parameter(dk):
    dk.host.add("open-webui", "running")
    r = dk.client.post("/api/operations/restart-service", params={"service": "open-webui"})
    assert r.status_code == 200
    assert _up(dk)[0][-1] == "open-webui"


def test_restart_starts_an_exited_container(dk):
    dk.host.add("grafana", "exited")

    def starts(argv):
        dk.host.containers["grafana"].status = "running"
    dk.exec.on(lambda a: "--force-recreate" in a, effect=starts)
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 200 and r.json()["previous_status"] == "exited"


def test_restart_needs_a_service(dk):
    for kwargs in ({}, {"json": {}}, {"json": {"service": "  "}}):
        assert dk.client.post("/api/operations/restart-service", **kwargs).status_code == 400
    assert dk.exec.calls == []


def test_restart_unknown_service_is_404(dk):
    r = dk.client.post("/api/operations/restart-service", json={"service": "nope"})
    assert r.status_code == 404 and dk.exec.calls == []


@pytest.mark.parametrize("name", ["vllm-pair-a", "vllm-4gpu", "vllm-embed", "comfyui", "kohya"])
def test_restart_refuses_services_in_a_loadouts_gpu_assignment(dk, name):
    dk.host.add(name, "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": name})
    assert r.status_code == 409
    assert "GPU service" in r.json()["detail"]["message"] and "Activate" in r.json()["detail"]["message"]
    assert dk.exec.calls == []


def test_restart_refusal_names_the_loadouts_that_use_the_service(dk):
    dk.host.add("kohya", "running")
    detail = dk.client.post("/api/operations/restart-service",
                            json={"service": "kohya"}).json()["detail"]["message"]
    kohya_loadouts = [n for n, p in dk.runtime.load_profiles().items()
                      if "kohya" in (p.get("gpu_assignment") or {})]
    assert kohya_loadouts and all(n in detail for n in kohya_loadouts)


@pytest.mark.parametrize("active", [None, "inference-4gpu"])
def test_restart_refusal_says_to_activate_a_loadout_that_is_not_active(dk, lm, active):
    dk.host.add("kohya", "running")
    lm.state["active_profile"] = active
    detail = dk.client.post("/api/operations/restart-service",
                            json={"service": "kohya"}).json()["detail"]["message"]
    assert "Activate one of: " in detail and "training-lora-image" in detail
    assert "stop it" not in detail


def test_restart_refusal_says_to_stop_the_active_loadout_first(dk, lm):
    # its Activate button is disabled, so "Activate one of" naming it cannot be done
    dk.host.add("kohya", "running")
    lm.state["active_profile"] = "training-lora-image"
    r = dk.client.post("/api/operations/restart-service", json={"service": "kohya"})
    detail = r.json()["detail"]["message"]
    assert r.status_code == 409 and dk.exec.calls == []
    assert "The loadout training-lora-image is active: stop it and activate it again." in detail
    assert "Activate one of" not in detail


@pytest.mark.parametrize("service, over", [
    ("kohya", {"services": ["kohya", "label-studio"]}),      # also in a built-in
    ("vllm-pair-b", {"services": ["vllm-pair-b", "comfyui"]}),
])
def test_restart_refusal_knows_an_active_custom_loadout(dk, lm, service, over):
    r = lm.client.post("/loadouts", json={"name": "mine", "description": "d", "vram_required_gb": 20, **over})
    assert r.status_code == 201, r.text
    dk.host.add(service, "running")
    lm.state["active_profile"] = "mine"
    detail = dk.client.post("/api/operations/restart-service",
                            json={"service": service}).json()["detail"]["message"]
    assert "The loadout mine is active: stop it and activate it again." in detail
    assert "Activate" not in detail


def test_restart_refusal_lists_a_custom_loadout_that_is_not_active(dk, lm):
    r = lm.client.post("/loadouts", json={"name": "mine", "description": "d", "vram_required_gb": 20,
                                          "services": ["kohya"]})
    assert r.status_code == 201, r.text
    dk.host.add("kohya", "running")
    detail = dk.client.post("/api/operations/restart-service",
                            json={"service": "kohya"}).json()["detail"]["message"]
    assert "Activate one of: " in detail and "mine" in detail


def test_restart_refuses_whisper_outside_the_active_loadout(dk):
    # whisper uses GPU memory, so it is a loadout member (#250): refused while
    # no loadout (or one without it) is active.
    entry = dk.runtime.find_service("whisper")
    assert entry["device_ids"]
    assert any("whisper" in (p.get("gpu_assignment") or {}) for p in dk.runtime.load_profiles().values())
    dk.host.add(entry["container"], "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": "whisper"})
    assert r.status_code == 409 and dk.exec.calls == []


def test_restart_refuses_a_gpu_service_by_container_name(dk):
    entry = dk.runtime.find_service("whisper")
    r = dk.client.post("/api/operations/restart-service", json={"service": entry["container"]})
    assert r.status_code == 409


def test_restart_refuses_loadout_manager_itself(dk):
    dk.host.add("loadout-manager", "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": "loadout-manager"})
    assert r.status_code == 409 and "itself" in r.json()["detail"]["message"]
    assert dk.exec.calls == []


def test_restart_of_an_undeployed_service_is_409(dk):
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 409 and "not deployed" in r.json()["detail"]["message"]
    assert dk.exec.calls == []


def test_restart_with_docker_down_is_503(dk):
    dk.host.error = dk.host.DockerException("socket gone")
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 503 and r.json()["detail"]["message"] == "Docker not available"
    assert "socket gone" not in r.text
    assert dk.exec.calls == []


def test_restart_reports_a_compose_failure(dk):
    dk.host.add("grafana", "running")
    dk.exec.on(lambda a: "--force-recreate" in a, rc=1, lines=["pull access denied for grafana"])
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 502
    assert "exit 1" in r.json()["detail"]["message"] and "pull access denied" not in r.json()["detail"]["message"]


def test_restart_reports_a_container_that_did_not_come_up(dk):
    dk.host.add("grafana", "running")

    def crashes(argv):
        dk.host.containers["grafana"].status = "restarting"
    dk.exec.on(lambda a: "--force-recreate" in a, effect=crashes)
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 502 and "restarting" in r.json()["detail"]["message"]


def test_restart_of_a_profile_gated_service_passes_its_profile(dk):
    dk.host.add("mcp-code-exec", "running")
    assert dk.client.post("/api/operations/restart-service",
                          json={"service": "mcp-code-exec"}).status_code == 200
    cmd = _up(dk)[0]
    assert cmd[cmd.index("--profile") + 1] == "code-exec"


def test_restart_uses_the_compose_file_of_the_container_that_was_named(dk):
    # "postgres" is two services: the shared database and Authentik's own.
    dk.host.add("authentik-postgres", "running")
    dk.host.add("postgres", "running")
    dk.client.post("/api/operations/restart-service", json={"service": "authentik-postgres"})
    dk.client.post("/api/operations/restart-service", json={"service": "postgres"})
    # both hold a database, so both are restarted as they are, never recreated
    assert [c for c in dk.exec.calls if c[:2] == ["docker", "restart"]] == [
        ["docker", "restart", "authentik-postgres"], ["docker", "restart", "postgres"]]
    assert _up(dk) == []


def test_services_list_marks_gpu_services(dk):
    by = {s["name"]: s for s in dk.client.get("/api/operations/services").json()["services"]}
    assert by["vllm-pair-a"]["gpu"] is True and by["whisper"]["gpu"] is True
    assert by["open-webui"]["gpu"] is False and by["caddy"]["gpu"] is False


# ── OPS-3: system-update ─────────────────────────────────────────────────────

def test_system_update_is_501_and_says_where_updates_live(api):
    r = api.client.post("/api/operations/system-update")
    assert r.status_code == 501
    detail = r.json()["detail"]["message"]
    assert "scripts/update-system.sh" in detail and "/api/stack/update" in detail
    assert api.exec.calls == [] and api.docker.calls == []


def test_system_update_is_not_an_alias_for_the_stack_update(api):
    assert "update_queued" not in api.client.post("/api/operations/system-update").text


# ── OPS-4: diagnostics ───────────────────────────────────────────────────────

def test_diagnostics_reflect_gpu_telemetry(api, lm):
    """OPS-4: GPU memory is not reported as passing while NVML is unreachable."""
    lm.telemetry_down()
    checks = api.client.get("/api/operations/diagnostics").json()["diagnostics"]
    gpu = next(c for c in checks if c["check"] == "GPU Memory")
    assert gpu["status"] != "pass"


def test_restart_finishes_even_if_the_client_disconnects_mid_request(dk, monkeypatch):
    """Recreating Caddy drops the connection the request came in on; the recreate
    and its verification must not be cancelled with the request."""
    import asyncio
    from api import operations
    dk.host.add("caddy", "running")
    finished = []

    async def slow_recreate(entry, previous_status, report=None):
        await gate.wait()
        finished.append(entry["name"])
        return {"status": "restarted", "service": entry["name"]}

    monkeypatch.setattr(operations, "_recreate_and_verify", slow_recreate)
    gate = None

    async def drive():
        nonlocal gate
        gate = asyncio.Event()
        req = asyncio.ensure_future(
            operations.restart_service(body=operations.RestartRequest(service="caddy"), service=None))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if operations.service_locks._DETACHED:
                break
        req.cancel()                          # the client went away
        try:
            await req
        except asyncio.CancelledError:
            pass
        assert finished == []
        gate.set()
        await asyncio.sleep(0.05)

    asyncio.run(drive())
    assert finished == ["caddy"]


# ── #68: init-backed services are recreated without --no-deps ────────────────
# caddy, minio and qdrant run as non-root users on files their one-shot
# <svc>-init-permissions hands them. `up` with --no-deps would skip that init; plain
# `up` runs it and waits for it (it is their only dependency, compose test checks).

@pytest.mark.parametrize("service,compose_file", [("caddy", "compose.caddy.yml"),
                                                  ("minio", "compose.storage.yml")])
def test_restart_of_an_init_backed_service_lets_compose_run_its_init(dk, service, compose_file):
    dk.host.add(service, "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": service})
    assert r.status_code == 200, r.text
    (cmd,) = _up(dk)
    assert cmd[cmd.index("-f") + 1] == str(DOCKER / compose_file)
    assert cmd[-4:] == ["up", "-d", "--force-recreate", service]
    assert "--no-deps" not in cmd


# ── edges of restart-service, diagnostics and health ─────────────────────────

@pytest.mark.anyio
async def test_compose_restarts_of_different_services_run_one_at_a_time(
        dk, async_client, monkeypatch):
    from api import operations
    for name in ("n8n", "caddy"):
        dk.host.add(name, "running")
    monkeypatch.setattr(operations, "_restart_lock", asyncio.Lock())    # a lock of this loop
    real, started, release = operations.secrets_api._run, [], asyncio.Event()

    async def run(argv, *args, **kwargs):
        if "up" in argv:
            started.append(argv[-1])
            if len(started) == 1:
                await release.wait()
        return await real(argv, *args, **kwargs)
    monkeypatch.setattr(operations.secrets_api, "_run", run)

    def restart(client, service):
        return asyncio.ensure_future(
            client.post("/api/operations/restart-service", json={"service": service}))

    async with async_client as client:
        first = restart(client, "n8n")
        for _ in range(500):
            if started:
                break
            await asyncio.sleep(0.01)
        second = restart(client, "caddy")
        await asyncio.sleep(0.3)
        assert started == ["n8n"]
        release.set()
        assert [(await first).status_code, (await second).status_code] == [200, 200]
    assert started == ["n8n", "caddy"]


def test_a_restart_that_docker_cannot_confirm_says_unknown_not_failed(dk, monkeypatch):
    from api import operations
    dk.host.add("n8n", "running")
    real, asked = operations.runtime.container_states, []

    async def states():
        if asked:
            raise operations.runtime.DockerUnavailable("the daemon went away")
        asked.append(None)
        return await real()
    monkeypatch.setattr(operations.runtime, "container_states", states)
    r = dk.client.post("/api/operations/restart-service", json={"service": "n8n"})
    assert r.status_code == 200, r.text
    assert r.json()["current_status"] == "unknown" and _up(dk)


def test_a_gpu_service_is_refused_when_the_loadouts_cannot_be_read(dk, lm, monkeypatch):
    def broken():
        raise ValueError("profiles.yaml is broken")
    monkeypatch.setattr(lm.main, "load_profiles", broken)
    r = dk.client.post("/api/operations/restart-service", json={"service": "vllm-4gpu"})
    assert r.status_code == 409, r.text
    assert "Activate a loadout that includes it" in r.json()["detail"]["message"]
    assert not _up(dk)


@pytest.mark.parametrize("used, health, check, overall", [
    (899, "healthy", "pass", "pass"),
    (900, "degraded", "fail", "fail"),              # 90% is full
    (None, "unknown", "unknown", "unknown"),
])
def test_the_data_disk_is_full_from_90_percent(dk, monkeypatch, used, health, check, overall):
    from api import operations

    def usage(path):
        if used is None:
            raise OSError("cannot stat")
        return SimpleNamespace(total=1000, used=used, free=1000 - used)
    monkeypatch.setattr(operations.shutil, "disk_usage", usage)
    assert dk.client.get("/api/operations/health").json()["status"] == health
    body = dk.client.get("/api/operations/diagnostics").json()
    checks = {c["check"]: c["status"] for c in body["diagnostics"]}
    assert checks["Storage Capacity"] == check
    assert body["overall"] == overall, body


def test_uptime_is_the_time_since_boot(dk, monkeypatch):
    from api import operations
    # /proc/uptime: seconds since boot, then the idle time summed over all CPUs
    monkeypatch.setattr(operations, "open", lambda *a, **kw: io.StringIO("120.57 9000.00\n"),
                        raising=False)
    assert dk.client.get("/api/operations/health").json()["uptime_seconds"] == 120


def test_runbook_commands_use_the_published_port_of_the_api(dk):
    runbook = dk.client.get("/api/operations/runbook").json()["runbook"]
    steps = [step for section in runbook for step in section["steps"]]
    assert any("curl -X POST http://localhost:8800/activate/" in step for step in steps)
