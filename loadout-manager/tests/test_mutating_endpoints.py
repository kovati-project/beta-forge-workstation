"""
Mutating endpoints must report what happened (#125, FR-10).

  POST  /api/stack/update
  PATCH /api/config/{key}
  PATCH /api/network
  PATCH /api/operations/alert-routing
  GET   /api/admin/status

Everything outside the process is faked: docker compose / docker exec go to
FakeExec (asyncio.create_subprocess_exec), Authentik and Alertmanager to
httpx.MockTransport, files to tmp_path. So these prove the request flow, the
command lines and the error handling. They can NOT prove that a real
`docker compose` accepts those command lines or that a real Alertmanager takes
the rewritten file; both need a check on the host (see the PR).
"""

import asyncio
import errno
import logging
import os
import re
import stat
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"


def _env(api):
    out = {}
    for line in api.env_file.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def _running(api, *services):
    """`compose ps` reports exactly these services as running."""
    api.exec.on(lambda a: "ps" in a and a[-1] in services, lines=["c0ffee"])


def _ups(api):
    return [c for c in api.exec.calls if "up" in c]


# ── POST /api/stack/update ──────────────────────────────────────────────────

@pytest.fixture
def stack(api, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    # compose files are read from the same dir the rest of the API uses
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text("X=1\n")
    api.stack = stack_mod
    return api


def _post_update(api):
    r = api.client.post("/api/stack/update")
    return r, re.findall(r"^data: (.*)$", r.text, re.M)


def test_update_takes_no_request_parameter(stack):
    """`request` used to be an untyped parameter, which FastAPI made a required
    query parameter: the UI's bare POST got a 422."""
    r, _ = _post_update(stack)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert stack.client.app.openapi()["paths"]["/api/stack/update"]["post"].get("parameters") is None


def test_update_pulls_with_the_compose_invocation_the_api_uses(stack):
    _post_update(stack)
    pulls = stack.exec.find("pull")
    files = {Path(c[c.index("-f") + 1]).name for c in pulls}
    assert "compose.storage.yml" in files and "compose.inference.yml" in files
    for c in pulls:
        assert c[:3] == ["docker", "compose", "--ansi"]
        assert c[c.index("--project-directory") + 1] == "/srv/beta-workstation/docker"
        assert c[c.index("--env-file") + 1] == str(stack.env_file)
        assert c[c.index("-f") + 1].startswith(str(DOCKER))   # not /docker
        assert "--ignore-buildable" in c


def test_update_success_says_so(stack):
    r, lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    assert not any(l.startswith("ERROR") for l in lines)


def test_failed_pull_is_reported_and_that_stack_is_not_applied(stack):
    stack.exec.on(lambda a: "pull" in a and "compose.storage.yml" in " ".join(a),
                  rc=1, lines=["Error response from daemon: pull access denied"])
    _running(stack, "langfuse", "prometheus")
    r, lines = _post_update(stack)
    assert any("pull access denied" in l for l in lines)
    assert any(l.startswith("ERROR: pull failed for compose.storage.yml") for l in lines)
    assert lines[-1].startswith("Update finished with 1 error(s)")
    ups = _ups(stack)
    assert not any("langfuse" in c for c in ups)             # storage stack left alone
    assert any("prometheus" in c for c in ups)               # others still applied


def test_missing_compose_file_is_an_error_not_a_pull_of_nothing(stack, monkeypatch, tmp_path):
    monkeypatch.setattr(stack.secrets, "COMPOSE_DIR", tmp_path)
    r, lines = _post_update(stack)
    assert stack.exec.find("pull") == []
    assert lines[-1].startswith("Update finished with")
    assert any("not found" in l for l in lines)


def test_update_never_ups_gpu_or_profile_services(stack):
    """Even with every service running, GPU/loadout services are not `up`ed:
    that would start them outside the active loadout."""
    from api.stack import GPU_ASSIGNMENT, SERVICE_PROFILES
    stack.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    r, lines = _post_update(stack)
    gpu = set(GPU_ASSIGNMENT) | set(SERVICE_PROFILES)
    upped = {c[-1] for c in _ups(stack)}
    assert upped, "non-GPU running services should still be applied"
    assert not upped & gpu
    assert not any(c for c in stack.exec.calls if "ps" in c and c[-1] in gpu)
    skipped = next(l for l in lines if l.startswith("Skipped GPU/loadout services"))
    for name in ("vllm-4gpu", "vllm-embed", "kohya", "comfyui", "axolotl"):
        assert name in skipped
    assert "stop the current loadout and activate it again" in skipped
    assert lines[-1] == "Update complete"


def test_only_running_services_are_applied_without_force_recreate(stack):
    _running(stack, "langfuse")
    _post_update(stack)
    (up,) = _ups(stack)
    assert up[-4:] == ["up", "-d", "--no-deps", "langfuse"]
    assert "--force-recreate" not in up


def test_failed_up_is_reported(stack):
    _running(stack, "langfuse")
    stack.exec.on(lambda a: "up" in a, rc=1, lines=["Error: no such image"])
    r, lines = _post_update(stack)
    assert any(l.startswith("ERROR: langfuse: up -d failed (exit 1)") and "no such image" in l
               for l in lines)
    assert lines[-1].startswith("Update finished with 1 error(s)")


def test_status_check_failure_is_reported(stack):
    stack.exec.on(lambda a: "ps" in a and a[-1] == "grafana", rc=1, lines=["no such service"])
    r, lines = _post_update(stack)
    assert any(l.startswith("ERROR: grafana: could not check") for l in lines)
    assert lines[-1].startswith("Update finished with 1 error(s)")


def test_caddy_and_authentik_are_applied_last_caddy_the_very_last(stack):
    """Recreating Caddy drops the stream the client is watching, so everything
    else must already be applied by then."""
    stack.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    r, lines = _post_update(stack)
    order = [c[-1] for c in _ups(stack)]
    # the worker rides right behind the server (same image), still before Caddy
    assert order[-3:] == ["authentik", "authentik-worker", "caddy"]
    assert len(order) > 3 and "caddy" not in order[:-1] and "authentik" not in order[:-3]
    assert "authentik-worker" not in order[:-2]
    assert lines.index("Applying caddy last: this connection may drop while it restarts; "
                       "the update continues on the server.") > lines.index("✓ authentik is up to date")
    assert lines[-1] == "Update complete"


def test_caddy_apply_finishes_even_if_the_client_disconnects_mid_apply(stack, monkeypatch):
    """The client's connection dies when Caddy is recreated: the apply must not be
    cancelled with it (that could leave Caddy removed and not yet recreated)."""
    import asyncio
    finished = []

    async def fake_apply(name, compose_file, report=None, changing=None):
        if name == "caddy":
            await gate.wait()
            finished.append(name)
        return ([f"✓ {name} is up to date"], None)

    async def drive():
        nonlocal gate
        gate = asyncio.Event()
        monkeypatch.setattr(stack.stack, "_apply_service", fake_apply)
        resp = await stack.stack.update_all_services()
        seen = []

        async def consume():
            async for chunk in resp.body_iterator:
                seen.append(chunk)

        t = asyncio.ensure_future(consume())
        for _ in range(200):
            await asyncio.sleep(0)
            if any("Applying caddy last" in c for c in seen):
                break
        await asyncio.sleep(0)
        t.cancel()                       # the client went away
        try:
            await t
        except asyncio.CancelledError:
            pass
        assert finished == []            # still applying
        gate.set()
        await asyncio.sleep(0.05)
        return seen

    gate = None
    seen = asyncio.run(drive())
    assert any("Applying caddy last" in c for c in seen)
    assert finished == ["caddy"]


def test_update_without_docker_is_503(stack, monkeypatch):
    monkeypatch.setattr(stack.stack, "docker_client", None)
    assert stack.client.post("/api/stack/update").status_code == 503


# ── PATCH /api/config/{key} ─────────────────────────────────────────────────

@pytest.fixture
def cfg(api, monkeypatch):
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text("HUGGINGFACE_TOKEN=old\nOTHER=keep\n")
    return api


def _patch_config(api, key, value):
    return api.client.patch(f"/api/config/{key}", json={"value": value})


def test_running_service_is_recreated_with_the_new_env(cfg):
    _running(cfg, "axolotl")
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "updated"
    assert body["services"] == [{"service": "axolotl", "status": "recreated"},
                                {"service": "unsloth", "status": "not running"}]
    assert _env(cfg) == {"HUGGINGFACE_TOKEN": "hf_new", "OTHER": "keep"}
    assert cfg.exec.find("restart") == []              # restart does not re-read .env
    (up,) = _ups(cfg)
    assert up[-4:] == ["-d", "--no-deps", "--force-recreate", "axolotl"]
    assert up[up.index("--env-file") + 1] == str(cfg.env_file)
    assert up[up.index("--project-directory") + 1] == "/srv/beta-workstation/docker"
    assert up[up.index("--profile") + 1] == "training"
    assert up[up.index("-f") + 1] == str(DOCKER / "compose.training.yml")


def test_stopped_services_are_not_started(cfg):
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 200
    assert {s["status"] for s in r.json()["services"]} == {"not running"}
    assert _ups(cfg) == []


def test_failed_recreate_is_a_502_that_says_the_value_was_saved(cfg):
    _running(cfg, "axolotl")
    cfg.exec.on(lambda a: "up" in a, rc=1, lines=["Error response from daemon: boom"])
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 502
    detail = r.json()["detail"]["message"]
    assert "saved" in detail and "not applied" in detail
    assert "axolotl" in detail and "exit 1" in detail
    assert "boom" not in detail          # docker output goes to the log
    assert _env(cfg)["HUGGINGFACE_TOKEN"] == "hf_new"


@pytest.mark.parametrize("value", ["••••••", " •••••• ", "•••••", "•••••••", "•"])
def test_the_masked_placeholder_is_refused_and_nothing_changes(cfg, value):
    # GET /api/config shows sensitive values as "••••••"; sending that back
    # must not overwrite the real token or recreate anything (#288).
    _running(cfg, "axolotl")
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", value)
    assert r.status_code == 400
    assert "masked placeholder" in r.json()["detail"]["message"]
    assert _env(cfg)["HUGGINGFACE_TOKEN"] == "old"
    assert _ups(cfg) == []


def test_a_value_that_only_contains_a_bullet_is_saved(cfg):
    # Only a value made entirely of mask characters is refused (#288).
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_•new")
    assert r.status_code == 200
    assert _env(cfg)["HUGGINGFACE_TOKEN"] == "hf_•new"


def test_status_check_failure_is_a_502(cfg):
    cfg.exec.on(lambda a: "ps" in a, rc=1, lines=["cannot connect to the Docker daemon"])
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 502
    assert "ps failed (exit 1)" in r.json()["detail"]["message"]
    assert "cannot connect" not in r.json()["detail"]["message"]


def test_setting_with_no_affected_services_runs_nothing(cfg):
    r = _patch_config(cfg, "GHCR_USER", "octocat")
    assert r.status_code == 200
    assert r.json()["services"] == []
    assert cfg.exec.calls == []
    assert _env(cfg)["GHCR_USER"] == "octocat"


def test_unknown_key_and_multiline_values_are_refused(cfg):
    assert _patch_config(cfg, "NOT_A_SETTING", "x").status_code == 400
    assert _patch_config(cfg, "HUGGINGFACE_TOKEN", "a\nEVIL=1").status_code == 400
    assert _env(cfg)["HUGGINGFACE_TOKEN"] == "old"
    assert cfg.exec.calls == []


def test_env_write_failure_is_500_and_nothing_is_recreated(cfg, monkeypatch):
    from api import config as config_api

    def fails(*_a, **_kw):
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr(config_api, "set_env_values", fails)
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 500
    assert cfg.exec.calls == []


def test_env_that_cannot_be_read_is_503_and_nothing_is_recreated(cfg):
    cfg.env_file.unlink()
    cfg.env_file.mkdir()     # open() on a directory raises OSError
    r = _patch_config(cfg, "HUGGINGFACE_TOKEN", "hf_new")
    assert r.status_code == 503     # refused before the write, as setup does
    assert "cannot be read, so nothing was changed" in r.json()["detail"]["message"]
    assert cfg.exec.calls == []


def test_every_affected_service_resolves_to_a_compose_file_that_defines_it():
    from api import config as config_api
    from config import CONFIG_SCHEMA, SERVICE_MAP
    for _cat, key, _d, _s, affects in CONFIG_SCHEMA:
        for svc in affects:
            f = config_api._compose_file(svc)
            assert f, f"{key} affects {svc}, which has no compose file"
            services = yaml.safe_load((DOCKER / f).read_text())["services"]
            assert SERVICE_MAP.get(svc, svc) in services, f"{svc} is not in {f}"


# ── PATCH /api/network ──────────────────────────────────────────────────────

@pytest.fixture
def net(api):
    api.env_file.write_text("KEEP=1\n")
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


def _reloads(api):
    return api.exec.find("exec", "caddy", "reload")


@pytest.mark.parametrize("kwargs", [
    {"json": {"jumpbox_ip": "10.20.0.1"}},
    {"json": {"jumpbox_ip": "not-an-ip\nEVIL=1"}},
    {"params": {"jumpbox_ip": "10.20.0.9"}},
    {"content": b"{not json", "headers": {"Content-Type": "application/json"}},
    {},
])
def test_patch_from_an_old_ui_is_ignored_and_says_so(net, kwargs):
    """JUMPBOX_IP was removed (#218); a cached older UI may still send it."""
    r = net.client.patch("/api/network", **kwargs)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ignored"
    assert body["persisted"] is False and body["applied"] is False
    assert "nothing was saved" in body["note"]
    assert "--docker-user`, then add --apply" in body["note"]   # anything less restricts nothing
    assert "jumpbox_ip" not in body
    assert _env(net) == {"KEEP": "1"}
    assert net.exec.calls == []


def test_get_network_has_no_jumpbox_field_even_with_an_old_env_line(net, monkeypatch):
    net.env_file.write_text("JUMPBOX_IP=10.20.0.7\n")
    monkeypatch.setenv("JUMPBOX_IP", "10.20.0.8")
    body = net.client.get("/api/network").json()
    assert not [k for k in body if "jumpbox" in k]
    assert net.env_file.read_text() == "JUMPBOX_IP=10.20.0.7\n"   # harmless, left alone


def test_jumpbox_ip_is_not_referenced_by_the_stack():
    for f in [*DOCKER.glob("compose*.yml"), DOCKER / ".env.example",
              *(REPO / "configs" / "caddy").glob("*"),
              *(REPO / "loadout-manager" / "api").glob("*.py")]:
        assert "JUMPBOX_IP" not in f.read_text(), f"{f} references JUMPBOX_IP"


# ── PATCH /api/operations/alert-routing ─────────────────────────────────────

class FakeAlertmanager:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.body = ""
        self.error = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if self.error:
            raise self.error
        return httpx.Response(self.status, text=self.body)


@pytest.fixture
def am(lm, monkeypatch, tmp_path):
    from api import operations
    directory = tmp_path / "configs" / "prometheus"
    directory.mkdir(parents=True)
    path = directory / "alertmanager.yml"
    path.write_text((REPO / "configs/prometheus/alertmanager.yml").read_text())
    path.chmod(0o644)
    fake = FakeAlertmanager()
    transport = httpx.MockTransport(fake.handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(operations, "httpx", SimpleNamespace(
        AsyncClient=lambda *a, **kw: real_client(*a, transport=transport, **kw)))
    monkeypatch.setattr(operations, "ALERTMANAGER_CONFIG", str(path))
    monkeypatch.setattr(operations, "ALERTMANAGER_URL", "http://alertmanager.test")
    return SimpleNamespace(client=lm.client, fake=fake, path=path, dir=directory,
                           original=path.read_text(), operations=operations)


GOOD_ROUTE = {"receiver": "critical-all", "group_by": ["alertname"], "group_wait": "10s"}


def _leftovers(am):
    return [p.name for p in am.dir.iterdir() if p.name != "alertmanager.yml"]


def test_valid_update_is_written_atomically_and_reloaded(am):
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 200
    assert r.json() == {"status": "updated", "reload_status": 200, "config_path": str(am.path)}
    assert am.fake.calls == [("POST", "/-/reload")]
    saved = yaml.safe_load(am.path.read_text())
    assert saved["route"] == GOOD_ROUTE
    original = yaml.safe_load(am.original)
    assert saved["receivers"] == original["receivers"]          # untouched fields kept
    assert saved["inhibit_rules"] == original["inhibit_rules"]
    assert saved["global"] == original["global"]
    assert _leftovers(am) == []
    assert stat.S_IMODE(am.path.stat().st_mode) == 0o644         # Alertmanager must still read it


def test_write_goes_through_a_rename_so_a_reader_never_sees_a_partial_file(am, monkeypatch):
    seen = []
    real = os.replace

    def spy(src, dst):
        seen.append((Path(src).parent, Path(dst)))
        assert yaml.safe_load(Path(src).read_text())["route"] == GOOD_ROUTE   # complete before rename
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    assert am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE}).status_code == 200
    assert seen == [(am.dir, am.path)]


def test_failed_write_is_500_and_leaves_the_original_and_no_temp_file(am, monkeypatch):
    def boom(src, dst):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(os, "replace", boom)
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 500 and "Failed to write" in r.json()["detail"]["message"]
    assert "Read-only" not in r.json()["detail"]["message"]
    assert am.path.read_text() == am.original
    assert _leftovers(am) == []
    assert am.fake.calls == []


@pytest.mark.parametrize("payload, needle", [
    ({"route": {"receiver": "nope"}}, "not a defined receiver"),
    ({"route": {"receiver": "critical-all", "routes": [{"receiver": "ghost"}]}}, "ghost"),
    ({"route": {"group_by": ["alertname"]}}, "route.receiver is required"),
    ({"route": {"receiver": "critical-all", "routes": "oops"}}, "routes must be a list"),
    ({"receivers": []}, "non-empty list"),
    ({"receivers": [{"name": "a"}, {"name": "a"}]}, "duplicate receiver"),
    ({"receivers": [{"webhook_configs": []}]}, "non-empty string name"),
    ({"inhibit_rules": ["not-a-mapping"]}, "inhibit_rules"),
])
def test_invalid_config_is_422_and_nothing_is_written_or_reloaded(am, payload, needle):
    r = am.client.patch("/api/operations/alert-routing", json=payload)
    assert r.status_code == 422, r.text
    assert needle in " ".join(r.json()["detail"]["errors"])
    assert am.path.read_text() == am.original
    assert am.fake.calls == []
    assert _leftovers(am) == []


def test_wrong_json_types_are_rejected_by_the_schema(am):
    r = am.client.patch("/api/operations/alert-routing", json={"receivers": "not-a-list"})
    assert r.status_code == 422
    assert am.path.read_text() == am.original


def test_empty_patch_is_400(am):
    r = am.client.patch("/api/operations/alert-routing", json={})
    assert r.status_code == 400
    assert am.fake.calls == []


def test_receivers_and_route_can_change_together(am):
    r = am.client.patch("/api/operations/alert-routing", json={
        "receivers": [{"name": "only"}], "route": {"receiver": "only"}})
    assert r.status_code == 200
    assert yaml.safe_load(am.path.read_text())["receivers"] == [{"name": "only"}]


def test_alertmanager_rejecting_the_reload_restores_the_old_config(am, caplog):
    am.fake.status = 500
    am.fake.body = "failed to reload config: yaml: unmarshal errors"
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 502
    detail = r.json()["detail"]["message"]
    # Alertmanager's text can name its config path: logged, not returned (#364)
    assert "rejected" in detail and "restored" in detail and "unmarshal" not in detail
    assert "unmarshal" in caplog.text
    assert am.path.read_text() == am.original
    assert _leftovers(am) == []


def test_unreachable_alertmanager_is_reported_and_the_old_config_restored(am):
    am.fake.error = httpx.ConnectError("name resolution failed")
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 502
    assert "unreachable" in r.json()["detail"]["message"]
    assert "name resolution failed" not in r.json()["detail"]["message"]
    assert am.path.read_text() == am.original


def test_failed_restore_is_reported_too(am, monkeypatch):
    am.fake.status = 500
    real = os.replace
    n = {"calls": 0}

    def flaky(src, dst):
        n["calls"] += 1
        if n["calls"] == 2:       # the restore
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 502
    assert "ALSO failed" in r.json()["detail"]["message"] and "No space left" in r.json()["detail"]["message"]


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT, errno.EIO],
                         ids=["full", "over quota", "another error"])
def test_a_write_that_fails_says_whether_the_disk_is_full(am, monkeypatch, code):
    from api.errors import DISK_FULL_ADVICE

    def fsync(fd):
        raise OSError(code, os.strerror(code), str(am.path))

    monkeypatch.setattr(os, "fsync", fsync)
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    why = "; see the loadout-manager log" if code == errno.EIO else f". {DISK_FULL_ADVICE}"
    assert (r.status_code, r.json()) == (500, {"detail": {
        "message": f"Failed to write the Alertmanager config{why}"}})
    assert am.path.read_text() == am.original
    assert am.fake.calls == [] and _leftovers(am) == []


def test_missing_config_is_404(am):
    am.path.unlink()
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 404
    assert am.fake.calls == []


def test_unparseable_current_config_is_500_and_untouched(am):
    am.path.write_text("route: [unclosed\n")
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 500
    assert am.path.read_text() == "route: [unclosed\n"
    assert am.fake.calls == []


def test_the_shipped_alertmanager_config_passes_validation():
    from api.operations import _validate_alertmanager_config
    cfg = yaml.safe_load((REPO / "configs/alertmanager/alertmanager.yml").read_text())
    assert _validate_alertmanager_config(cfg) == []


def test_alertmanager_config_is_mounted_where_the_api_reads_it():
    """/configs was not mounted, so GET/PATCH alert-routing 404'd live. Since #401
    the live file is under /data/loadout-manager, outside the git tree."""
    from api import operations
    loadout = yaml.safe_load((DOCKER / "compose.loadout.yml").read_text())
    vols = loadout["services"]["loadout-manager"]["volumes"]
    assert "/data/loadout-manager:/data/loadout-manager" in vols       # read-write
    # nothing in the checkout is writable for the API any more
    assert not any(isinstance(v, str) and v.startswith("../configs") for v in vols)
    # The default, not the running value: conftest points ALERTMANAGER_CONFIG
    # at the session's scratch dir so tests never read the host's (#289).
    src = Path(operations.__file__).read_text(encoding="utf-8")
    default = re.search(r'ALERTMANAGER_CONFIG = os\.getenv\(\s*"ALERTMANAGER_CONFIG",\s*(?:#[^\n]*\n\s*)?"([^"]+)"', src)
    assert default and default.group(1) == "/data/loadout-manager/alertmanager/alertmanager.yml"


def test_alertmanager_sees_the_renamed_file():
    """A rename replaces the inode; a single-file bind mount would keep the old one."""
    monitoring = yaml.safe_load((DOCKER / "compose.monitoring.yml").read_text())
    am = monitoring["services"]["alertmanager"]
    assert "/data/loadout-manager/alertmanager:/etc/alertmanager:ro" in am["volumes"]
    assert not any(isinstance(v, str) and v.endswith("alertmanager.yml") for v in am["volumes"])
    # command is a flag list, or (since the webhook token is written to a file
    # before alertmanager starts, #161) one shell script holding the flags
    command = am["command"]
    flags = command if isinstance(command, str) else "\n".join(map(str, command))
    assert "--config.file=/etc/alertmanager/alertmanager.yml" in flags


# ── GET /api/admin/status ───────────────────────────────────────────────────

# What Authentik sends at /api/v3/root/config/ (the parts the check reads), with 200.
AUTHENTIK_CONFIG = {"error_reporting": {"enabled": False}, "capabilities": [],
                    "cache_timeout_flows": 300, "cache_timeout_policies": 300}


class FakeHealth:
    def __init__(self):
        self.status = 200
        self.body = {"json": AUTHENTIK_CONFIG}
        self.error = None
        self.calls = []

    def handler(self, request):
        self.calls.append(request.url.path)
        if self.error:
            raise self.error
        return httpx.Response(self.status, **self.body)


@pytest.fixture
def adm(lm, monkeypatch, tmp_path):
    from api import admin, authentik_probe
    fake = FakeHealth()
    transport = httpx.MockTransport(fake.handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(authentik_probe, "httpx", SimpleNamespace(
        AsyncClient=lambda *a, **kw: real_client(*a, transport=transport, **kw)))
    monkeypatch.setattr(admin, "AUTHENTIK_URL", "http://authentik.test")
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "test-token")
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "no-such.env"))
    return SimpleNamespace(client=lm.client, fake=fake, admin=admin, tmp=tmp_path)


def test_status_ready_when_authentik_is_live_and_a_token_is_set(adm):
    r = adm.client.get("/api/admin/status")
    assert r.status_code == 200
    assert r.json() == {"authentik": "ready", "url": "http://authentik.test", "token_configured": True}
    assert adm.fake.calls == ["/api/v3/root/config/"]


def test_missing_token_is_reported_as_such_not_as_authentik_down(adm, monkeypatch):
    monkeypatch.setattr(adm.admin, "AUTHENTIK_TOKEN", "")
    r = adm.client.get("/api/admin/status")
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["authentik"] == "token_not_configured"
    assert "AUTHENTIK_TOKEN" in d["message"] and "running" in d["message"]


def test_token_saved_in_docker_env_counts(adm, monkeypatch):
    env = adm.tmp / ".env"
    env.write_text("AUTHENTIK_TOKEN=from-dotenv\n")
    monkeypatch.setattr(adm.admin, "AUTHENTIK_TOKEN", "")
    monkeypatch.setenv("ENV_FILE", str(env))
    assert adm.client.get("/api/admin/status").status_code == 200


def test_unreachable_authentik_is_503_not_200_error(adm):
    adm.fake.error = httpx.ConnectError("connection refused")
    r = adm.client.get("/api/admin/status")
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["authentik"] == "unreachable" and d["message"] == "Authentik is unreachable"
    assert "connection refused" not in d["message"]


def test_unready_authentik_is_503_with_its_status(adm):
    adm.fake.status = 502
    r = adm.client.get("/api/admin/status")
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["authentik"] == "not_ready" and "502" in d["message"]


def test_a_proxy_s_200_page_is_not_a_ready_authentik(adm):
    adm.fake.body = {"text": "<html>Sign in</html>"}
    r = adm.client.get("/api/admin/status")
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["authentik"] == "not_ready" and d["url"] == "http://authentik.test"
    assert "AUTHENTIK_URL" in d["message"] and "authentik.test" not in d["message"]


def test_down_is_reported_ahead_of_a_missing_token(adm, monkeypatch):
    monkeypatch.setattr(adm.admin, "AUTHENTIK_TOKEN", "")
    adm.fake.error = httpx.ConnectError("connection refused")
    assert adm.client.get("/api/admin/status").json()["detail"]["authentik"] == "unreachable"


@pytest.mark.anyio
async def test_a_refused_update_does_not_take_a_later_one_back(am, async_client, monkeypatch):
    """The second update waits: without that, the first one's rollback would
    write the file of before both of them."""
    monkeypatch.setattr(am.operations, "_alert_routing_lock", asyncio.Lock())   # of this loop
    reloading, refuse, seen = asyncio.Event(), asyncio.Event(), []

    async def reload(request):
        seen.append(request.url.path)
        if len(seen) == 1:
            reloading.set()
            await refuse.wait()
            return httpx.Response(400, text="rejected")
        return httpx.Response(200)

    transport = httpx.MockTransport(reload)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(am.operations, "httpx", SimpleNamespace(
        AsyncClient=lambda *a, **kw: real_client(*a, transport=transport, **kw)))

    def save(client, body):
        return asyncio.ensure_future(client.patch("/api/operations/alert-routing", json=body))

    async with async_client as client:
        first = save(client, {"route": GOOD_ROUTE})
        await asyncio.wait_for(reloading.wait(), 5)
        second = save(client, {"inhibit_rules": []})
        await asyncio.sleep(0.3)
        refuse.set()
        assert [(await first).status_code, (await second).status_code] == [502, 200]
    saved, before = yaml.safe_load(am.path.read_text()), yaml.safe_load(am.original)
    assert saved["inhibit_rules"] == [] and saved["route"] == before["route"]


def test_the_rewritten_config_keeps_its_owner(am, monkeypatch):
    """Alertmanager is not root: a file handed to root could stop being readable."""
    owned = am.path.stat()
    given = []
    monkeypatch.setattr(am.operations.os, "chown",
                        lambda path, uid, gid: given.append((str(path), uid, gid)))
    r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    assert r.status_code == 200
    (path, uid, gid), = given
    assert (uid, gid) == (owned.st_uid, owned.st_gid) and Path(path).parent == am.dir


def test_get_alert_routing_gives_up_on_a_file_that_does_not_answer(am, monkeypatch):
    from api import log_limit
    release, real, threads = threading.Event(), am.operations.receiver_mask.load_config, []

    def hang(f):
        threads.append(threading.current_thread().name)
        release.wait(5)     # only a broken build waits this out
        return real(f)
    monkeypatch.setattr(am.operations.receiver_mask, "load_config", hang)
    monkeypatch.setattr(am.operations, "ROUTING_READ_TIMEOUT_S", 0.05, raising=False)
    monkeypatch.setattr(log_limit, "_warned", {})
    try:
        r = am.client.get("/api/operations/alert-routing")
    finally:
        release.set()
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == (
        "Reading the Alertmanager config timed out; see the loadout-manager log")
    assert threads[0].startswith("alert-routing")   # not asyncio's pool


@pytest.mark.parametrize("value", [".nan", "-.inf", "!!binary /w=="])
def test_get_alert_routing_with_a_value_the_answer_cannot_carry(am, caplog, value):
    am.path.write_text(f"route: {{receiver: a, x: {value}}}\nreceivers: [{{name: a}}]\n")
    r = am.client.get("/api/operations/alert-routing")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "The Alertmanager config holds a value that cannot "
                                              "be shown (such as .nan or .inf); see the "
                                              "loadout-manager log"}}
    assert str(am.path) in caplog.text
