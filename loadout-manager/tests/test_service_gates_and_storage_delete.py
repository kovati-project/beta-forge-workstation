"""
FR-11 (#126): /api/services/{name}/start|stop must respect the loadout gates and
find containers by exact name.
FR-12 (#127): DELETE /api/storage/file may only touch datasets/outputs
and never a directory a running container has mounted.

Nothing here talks to Docker: the services module gets a fake client whose
containers record start/stop calls.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import docker_fakes


# ── fakes ────────────────────────────────────────────────────────────────────

class FakeContainer:
    def __init__(self, name, status="running", mounts=(), cid=None, ro_mounts=()):
        self.name = name
        self.id = cid or (name.lstrip("/").encode().hex() + "0" * 64)[:64]
        self.status = status
        # Engine API mount entries carry RW (false for ":ro").
        self.attrs = {"Mounts": [{"Type": "bind", "Source": str(s), "Destination": "/x", "RW": True}
                                 for s in mounts]
                                + [{"Type": "bind", "Source": str(s), "Destination": "/x", "RW": False}
                                   for s in ro_mounts],
                      "State": {"StartedAt": "2026-01-01T00:00:00Z"},
                      # #165: images are reported by the reference the container started with
                      "Config": {"Image": f"img/{name.lstrip('/')}:1"}}
        self.image = SimpleNamespace(tags=[f"img/{name.lstrip('/')}:1"], id="sha256:" + "a" * 64)
        self.started = 0
        self.stopped = 0
        self.fail_start = None

    def start(self):
        if self.fail_start:
            raise self.fail_start
        self.started += 1
        self.status = "running"

    def stop(self, timeout=10):
        self.stopped += 1
        self.status = "exited"

    def reload(self):
        pass

    def logs(self, tail=200, timestamps=False, **kw):
        return f"logs of {self.name}\n".encode()


class FakeDockerClient:
    def __init__(self, *containers):
        self._c = list(containers)
        self.containers = self
        self.list_error = None
        self.get_calls = []

    def list(self, all=False, filters=None, sparse=False):
        if self.list_error:
            raise self.list_error
        return docker_fakes.listed(self._c, all=all, sparse=sparse)

    def get(self, name):
        # The full ID of a listed container (api/runtime.py list_inspected) is
        # exact; anything else must never be used for name lookup.
        if any(docker_fakes.container_id(c) == name for c in self._c):
            return docker_fakes.by_id(self._c, name)
        self.get_calls.append(name)
        raise AssertionError("containers.get matches ID prefixes; use list + exact name")


class _NoSleepAsyncio:
    """services.asyncio with sleep() free (start waits 2 s for liveness)."""

    def __getattr__(self, name):
        import asyncio
        return getattr(asyncio, name)

    async def sleep(self, delay, *a, **kw):
        return None


@pytest.fixture
def svc(api, monkeypatch, tmp_path):
    """api/services with a fake docker client, secrets satisfied, no real sleep."""
    from api import services

    env = tmp_path / "svc.env"
    env.write_text("POSTGRES_ADMIN_PASSWORD=x\nAUTHENTIK_SECRET_KEY=x\n"
                   "AUTHENTIK_REDIS_PASSWORD=x\nAUTHENTIK_PG_PASSWORD=x\n")
    monkeypatch.setattr(services, "_ENV_FILE", env)
    monkeypatch.setattr(services, "asyncio", _NoSleepAsyncio())

    def install(*containers):
        client = FakeDockerClient(*containers)
        monkeypatch.setattr(services, "docker_client", client)
        return client

    return SimpleNamespace(api=api, mod=services, install=install, main=api.client.app)


def start(api, name):
    return api.client.post(f"/api/services/{name}/start")


def stop(api, name):
    return api.client.post(f"/api/services/{name}/stop")


# ── exact container matching ────────────────────────────────────────────────

def test_start_vllm_huihui_does_not_touch_the_coder(lm, svc):
    lm.make_active("inference-huihui-4gpu")
    coder = FakeContainer("vllm-huihui-coder", "exited")
    base = FakeContainer("vllm-huihui", "exited")
    svc.install(coder, base)               # the longer name comes first, as docker lists it

    r = svc.api.client.post("/api/services/vllm-huihui/start")
    assert r.status_code == 200, r.text
    assert (base.started, coder.started) == (1, 0)


def test_stop_vllm_huihui_coder_does_not_touch_the_base(lm, svc):
    lm.make_active("inference-huihui-coder-4gpu")
    base = FakeContainer("vllm-huihui")
    coder = FakeContainer("vllm-huihui-coder")
    svc.install(base, coder)

    assert svc.api.client.post("/api/services/vllm-huihui-coder/stop").status_code == 200
    assert (coder.stopped, base.stopped) == (1, 0)


def test_start_postgres_does_not_start_authentik_postgres(lm, svc):
    auth_pg = FakeContainer("authentik-postgres", "exited")
    pg = FakeContainer("postgres", "exited")
    svc.install(auth_pg, pg)

    assert svc.api.client.post("/api/services/postgres/start").status_code == 200
    assert (pg.started, auth_pg.started) == (1, 0)


def test_missing_container_is_404_not_a_lookalike(lm, svc):
    other = FakeContainer("piper-openai")
    auth_pg = FakeContainer("authentik-postgres")
    svc.install(other, auth_pg)

    assert svc.api.client.post("/api/services/piper-tts/stop").status_code == 404
    assert other.stopped == 0
    assert svc.api.client.get("/api/services/postgres/logs").status_code == 404


def test_authentik_does_not_match_its_worker_or_postgres(lm, svc):
    worker = FakeContainer("authentik-worker", "exited")
    apg = FakeContainer("authentik-postgres", "exited")
    ak = FakeContainer("authentik", "exited")
    svc.install(worker, apg, ak)

    assert svc.api.client.post("/api/services/authentik/start").status_code == 200
    assert (ak.started, worker.started, apg.started) == (1, 0, 0)


def test_leading_slash_names_are_matched(lm, svc):
    other = FakeContainer("/piper-openai")
    piper = FakeContainer("/piper")
    svc.install(other, piper)

    assert svc.api.client.post("/api/services/piper-tts/stop").status_code == 200
    assert (piper.stopped, other.stopped) == (1, 0)


def test_list_services_reports_each_container_by_exact_name(lm, svc):
    svc.install(FakeContainer("vllm-huihui-coder", "running"),
                FakeContainer("vllm-huihui", "exited"),
                FakeContainer("authentik-postgres", "running"))
    body = svc.api.client.get("/api/services").json()

    assert body["vllm-huihui"]["status"] == "stopped"
    assert body["vllm-huihui-coder"]["status"] == "running"
    assert body["vllm-huihui"]["image"] == "img/vllm-huihui:1"
    # postgres has no container of its own; authentik-postgres must not stand in
    assert body["postgres"]["status"] == "stopped" and body["postgres"]["image"] is None


def test_logs_come_from_the_exact_container(lm, svc):
    svc.install(FakeContainer("vllm-huihui-coder"), FakeContainer("vllm-huihui"))
    assert svc.api.client.get("/api/services/vllm-huihui/logs").json() == {
        "logs": ["logs of vllm-huihui"]}


def test_every_service_map_name_is_a_real_container_name():
    """Exact matching only works if SERVICE_MAP holds container_names."""
    import config
    docker_dir = Path(__file__).resolve().parents[2] / "docker"
    names = set()
    services = {}
    for f in docker_dir.glob("compose.*.yml"):
        for key, spec in (yaml.safe_load(f.read_text()).get("services") or {}).items():
            names.add((spec or {}).get("container_name"))
            services[(f.name, key)] = (spec or {}).get("container_name")
    for ui_name, container in config.SERVICE_MAP.items():
        assert container in names, f"{ui_name} -> {container} is not a compose container_name"
        compose_svc = config.COMPOSE_SERVICE_NAME.get(ui_name, container)
        assert services.get((config.COMPOSE_FILES[ui_name], compose_svc)) == container, ui_name


def test_container_lookup_never_uses_get_by_id_prefix(lm, svc):
    client = svc.install(FakeContainer("minio"))
    assert svc.api.client.post("/api/services/minio/stop").status_code == 200
    assert client.get_calls == []


# ── GPU gate ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["vllm-4gpu", "vllm-pair-a", "vllm-huihui", "vllm-embed",
                                  "kohya", "axolotl", "comfyui"])
def test_gpu_service_start_is_refused_with_no_active_profile(lm, svc, name):
    c = FakeContainer(config_name(name), "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 409, r.text
    assert "/activate" in r.json()["detail"]["message"]
    assert c.started == 0
    assert lm.state["switching"] is False


def config_name(ui_name):
    import config
    return config.SERVICE_MAP[ui_name]


def test_gpu_start_outside_the_active_profile_is_refused(lm, svc):
    """The FR-11 scenario: vllm-4gpu while a pair is active."""
    lm.make_active("inference-pair-a")
    c = FakeContainer("vllm-4gpu", "exited")
    svc.install(c)
    r = start(svc.api, "vllm-4gpu")
    assert r.status_code == 409
    assert "inference-pair-a" in r.json()["detail"]["message"]
    assert "inference-4gpu" in r.json()["detail"]["message"]      # names a profile that has it
    assert c.started == 0
    assert lm.state["active_profile"] == "inference-pair-a"
    assert lm.state["switching"] is False


def test_gpu_stop_outside_the_active_profile_is_refused(lm, svc):
    lm.make_active("inference-pair-a")
    c = FakeContainer("vllm-pair-b")
    svc.install(c)
    assert stop(svc.api, "vllm-pair-b").status_code == 409
    assert c.stopped == 0


# whisper-stt uses GPU memory, so it is gated like any other GPU service (#250):
# only a member of the active loadout may be started or stopped by hand.

@pytest.mark.parametrize("active", [None, "inference-pair-a", "inference-pair-b", "idle"])
def test_whisper_outside_the_active_loadout_is_refused(lm, svc, active):
    if active:
        lm.make_active(active)
    c = FakeContainer("whisper", "exited")
    svc.install(c)
    r = start(svc.api, "whisper-stt")
    assert r.status_code == 409, r.text
    assert "/activate" in r.json()["detail"]["message"] and "inference-4gpu" in r.json()["detail"]["message"]
    assert c.started == 0
    running = FakeContainer("whisper")
    svc.install(running)
    assert stop(svc.api, "whisper-stt").status_code == 409
    assert running.stopped == 0
    assert lm.state["switching"] is False


@pytest.mark.parametrize("active", ["inference-4gpu", "inference-huihui-4gpu",
                                    "inference-huihui-coder-4gpu", "inference-huihui-fp8-dual"])
def test_whisper_in_the_active_loadout_can_be_restarted(lm, svc, active):
    lm.make_active(active)
    c = FakeContainer("whisper", "exited")
    svc.install(c)
    assert start(svc.api, "whisper-stt").status_code == 200
    assert c.started == 1 and lm.state["switching"] is False
    assert stop(svc.api, "whisper-stt").status_code == 200
    assert c.stopped == 1


def test_whisper_start_is_refused_while_a_switch_runs(lm, svc):
    lm.make_active("inference-4gpu")
    lm.state["switching"] = True
    c = FakeContainer("whisper", "exited")
    svc.install(c)
    assert start(svc.api, "whisper-stt").status_code == 409
    assert c.started == 0
    assert lm.state["switching"] is True


def test_whisper_is_created_from_the_inference_file_behind_its_compose_profile(lm, svc, monkeypatch):
    """A missing container is created through compose: the inference file and
    the `whisper` profile (a bare `up` never creates a GPU service)."""
    lm.make_active("inference-4gpu")
    svc.install()
    seen = []

    async def fake_compose(compose_file, *args, profile=None):
        seen.append((compose_file, args, profile))
        return 0, ""
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    assert start(svc.api, "whisper-stt").status_code == 200
    assert seen == [("compose.inference.yml", ("up", "-d", "--no-deps", "whisper"), "whisper")]


def test_restart_of_an_active_profile_member_is_allowed(lm, svc):
    """ModelsTab 'Restart Service': stop then start, same footprint."""
    lm.make_active("inference-pair-a")
    c = FakeContainer("vllm-pair-a")
    svc.install(c)
    assert stop(svc.api, "vllm-pair-a").status_code == 200
    assert start(svc.api, "vllm-pair-a").status_code == 200
    assert (c.stopped, c.started) == (1, 1)
    assert lm.state["switching"] is False              # slot released
    assert lm.main._maintenance == []
    assert lm.state["active_profile"] == "inference-pair-a"


def test_active_member_start_is_refused_while_a_switch_runs(lm, svc):
    lm.make_active("inference-pair-a")
    lm.state["switching"] = True
    c = FakeContainer("vllm-pair-a", "exited")
    svc.install(c)
    r = start(svc.api, "vllm-pair-a")
    assert r.status_code == 409 and c.started == 0
    assert r.json()["detail"]["code"] == "busy"
    assert lm.state["switching"] is True               # not released by the refused call


SWITCH_BUSY = {"message": "A loadout switch or stop is in progress; retry when it finishes",
               "code": "busy"}
ROTATION_BUSY = {"message": "A secret rotation is in progress; retry when it finishes",
                 "code": "busy"}


@pytest.mark.parametrize("action", [start, stop])
def test_a_switch_refusal_names_the_switch(lm, svc, action):
    lm.make_active("inference-pair-a")
    lm.state["switching"] = True
    c = FakeContainer("vllm-pair-a", "exited" if action is start else "running")
    svc.install(c)
    r = action(svc.api, "vllm-pair-a")
    assert r.status_code == 409
    assert r.json()["detail"] == SWITCH_BUSY
    assert (c.started, c.stopped) == (0, 0)


@pytest.mark.parametrize("action", [start, stop])
def test_a_gpu_service_is_refused_while_a_secret_rotation_runs(lm, svc, action):
    """A rotation recreates containers and holds the switch slot; a GPU start
    or stop then is refused, naming the rotation, and claims nothing."""
    lm.make_active("inference-pair-a")
    assert lm.main._claim_rotation()
    try:
        c = FakeContainer("vllm-pair-a", "exited" if action is start else "running")
        svc.install(c)
        r = action(svc.api, "vllm-pair-a")
        assert r.status_code == 409
        assert r.json()["detail"] == ROTATION_BUSY
        assert (c.started, c.stopped) == (0, 0)
        assert lm.main._maintenance == []
        assert lm.state["rotating"] is True             # not released by the refused call
    finally:
        lm.main._release_rotation()
    # once the rotation is done the same call goes ahead
    assert action(svc.api, "vllm-pair-a").status_code == 200


def test_a_rotation_does_not_hold_back_non_gpu_services(lm, svc):
    """Only GPU services take the gate; the rotation's own recreate waits for a
    non-GPU service's claim instead (api/service_locks.py)."""
    lm.make_active("inference-pair-a")
    assert lm.main._claim_rotation()
    try:
        for name, cname in [("postgres", "postgres"), ("rembg", "rembg")]:
            c = FakeContainer(cname, "exited")
            svc.install(c)
            assert start(svc.api, name).status_code == 200, name
            assert c.started == 1
        c = FakeContainer("rembg", "running")
        svc.install(c)
        assert stop(svc.api, "rembg").status_code == 200
        assert c.stopped == 1
    finally:
        lm.main._release_rotation()


def test_gate_keeps_switches_out_during_the_call(lm, svc):
    """The call keeps a switch out (main._claim_maintenance) but is not a switch
    itself: `switching` stays false, so /status does not show one and the
    ProfileServiceDown alert is not muted (#275)."""
    lm.make_active("inference-pair-a")
    seen = []
    c = FakeContainer("vllm-pair-a")
    real_stop = c.stop
    c.stop = lambda timeout=10: (seen.append((lm.state["switching"], lm.main._claim_switch(),
                                              list(lm.main._maintenance),
                                              lm.main.expected_services())),
                                 real_stop(timeout))[1]
    svc.install(c)
    assert stop(svc.api, "vllm-pair-a").status_code == 200
    assert seen == [(False, False, ["stopping vllm-pair-a"],
                     lm.profiles["inference-pair-a"]["services"])]
    assert lm.state["switching"] is False
    assert lm.main._maintenance == []


def test_slot_is_released_when_the_start_fails(lm, svc):
    lm.make_active("inference-pair-a")
    c = FakeContainer("vllm-pair-a", "exited")
    c.fail_start = RuntimeError("boom")
    svc.install(c)
    assert start(svc.api, "vllm-pair-a").status_code == 500
    assert lm.state["switching"] is False


def test_slot_is_released_when_compose_hangs(lm, svc, monkeypatch):
    """#289/#361: the container does not exist, so the start goes through
    services._compose, and that `docker compose up` never returns. The call
    times out, the process is killed, and the GPU gate's hold is released, so
    the next switch is not refused forever."""
    import asyncio
    lm.make_active("inference-pair-a")
    svc.install()                                    # no container: compose creates it
    during = []

    class Hung:
        returncode = None
        killed = False

        async def communicate(self):
            during.append((list(lm.main._maintenance), lm.main._claim_switch()))
            await asyncio.sleep(3600)

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return -9

    proc = Hung()

    async def fake_exec(*argv, **kwargs):
        return proc
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(svc.mod, "COMPOSE_TIMEOUT_S", 0.05)

    r = start(svc.api, "vllm-pair-a")
    assert r.status_code == 500 and "exit 124" in r.json()["detail"]["message"]
    assert proc.killed
    assert during == [(["starting vllm-pair-a"], False)]    # held while compose ran
    assert lm.main._maintenance == []                       # ...and released after
    assert lm.state["switching"] is False
    assert lm.activate("idle").status_code == 200
    assert lm.state["active_profile"] == "idle"


def test_non_gpu_services_are_untouched_by_the_gate(lm, svc):
    lm.make_active("inference-pair-a")
    for name, cname in [("postgres", "postgres"), ("open-webui", "open-webui")]:
        c = FakeContainer(cname, "exited")
        svc.install(c)
        assert start(svc.api, name).status_code == 200, name
        assert c.started == 1
    assert lm.state["switching"] is False


def test_service_listed_in_a_gpu_profile_without_gpus_is_not_gated(lm, svc):
    """rembg is in image-studio but has no gpu_assignment and no device_ids."""
    c = FakeContainer("rembg", "exited")
    svc.install(c)
    assert start(svc.api, "rembg").status_code == 200


def test_unknown_service_is_still_404(lm, svc):
    svc.install()
    assert start(svc.api, "nope").status_code == 404


def test_gpu_service_set_is_derived_from_profiles_and_compose(lm, svc):
    gpu = svc.mod._gpu_services(lm.profiles)
    assert {"vllm-4gpu", "vllm-embed", "vllm-pair-a", "vllm-pair-b", "vllm-huihui",
            "vllm-huihui-coder", "kohya", "axolotl", "unsloth", "comfyui"} <= gpu
    assert "whisper" in gpu                 # compose device_ids only
    assert not gpu & {"postgres", "open-webui", "rembg", "label-studio", "prometheus"}


def test_compose_scan_finds_device_ids(svc, tmp_path, monkeypatch):
    (tmp_path / "compose.x.yml").write_text(yaml.safe_dump({"services": {
        "g": {"deploy": {"resources": {"reservations": {"devices": [
            {"driver": "nvidia", "device_ids": ["1"], "capabilities": ["gpu"]}]}}}},
        "all": {"deploy": {"resources": {"reservations": {"devices": [
            {"driver": "nvidia", "count": "all", "capabilities": ["gpu"]}]}}}},
        "plain": {"image": "x"}}}))
    monkeypatch.setattr(svc.mod, "_COMPOSE_DIR", tmp_path)
    assert svc.mod._compose_gpu_services() == {"g"}


# ── DELETE /api/storage/file ─────────────────────────────────────────────────

@pytest.fixture
def data(api, monkeypatch, tmp_path):
    from api import storage

    root = tmp_path / "srv-data"
    for d in ("datasets/text", "datasets/images", "outputs/comfyui", "checkpoints/axolotl",
              "models/vllm/qwen", "models/hf-cache", "loadout-manager", "backups/run1"):
        (root / d).mkdir(parents=True)
    (root / "datasets/text/a.jsonl").write_text("{}\n")
    (root / "datasets/images/b.png").write_text("x")
    (root / "outputs/comfyui/o.png").write_text("x")
    (root / "checkpoints/axolotl/ck.bin").write_text("x")
    (root / "models/vllm/qwen/model.safetensors").write_text("weights")
    (root / "loadout-manager/api_keys.json").write_text("{}")
    (root / "loadout-manager/state.json").write_text("{}")
    (root / "backups/run1/dump.sql").write_text("x")
    monkeypatch.setattr(storage, "DATA_DIR", root)
    monkeypatch.setattr(storage.services_api, "docker_client", FakeDockerClient())
    return SimpleNamespace(root=root, storage=storage, mp=monkeypatch)


def delete(api, path):
    return api.client.delete("/api/storage/file", params={"path": path})


@pytest.mark.parametrize("path", ["datasets/text/a.jsonl", "outputs/comfyui/o.png",
                                  "datasets/images"])
def test_allowlisted_roots_are_deletable(api, data, path):
    assert delete(api, path).status_code == 200
    assert not (data.root / path).exists()


def test_absolute_path_form_used_by_the_ui_works(api, data):
    assert delete(api, str(data.root / "datasets/text/a.jsonl")).status_code == 200


@pytest.mark.parametrize("path", [
    "models/vllm/qwen", "models/vllm/qwen/model.safetensors", "models/vllm",
    "models/hf-cache", "models", "checkpoints/axolotl/ck.bin", "checkpoints/axolotl", "loadout-manager/api_keys.json",
    "loadout-manager/state.json", "loadout-manager", "backups/run1/dump.sql", "backups/run1",
    "nonexistent/thing"])
def test_everything_outside_the_allowlist_is_refused(api, data, path):
    before = sorted(str(p) for p in data.root.rglob("*"))
    r = delete(api, path)
    assert r.status_code in (400, 403), (path, r.status_code, r.text)
    assert sorted(str(p) for p in data.root.rglob("*")) == before


def test_denylist_still_applies_if_an_allowlist_entry_is_added(api, data, monkeypatch):
    monkeypatch.setattr(data.storage, "DELETABLE_ROOTS", ("datasets", "models", "loadout-manager"))
    for path in ("models/vllm/qwen", "loadout-manager/api_keys.json"):
        assert delete(api, path).status_code == 403
    assert (data.root / "models/vllm/qwen/model.safetensors").exists()
    assert (data.root / "loadout-manager/api_keys.json").exists()
    assert delete(api, "models/hf-cache").status_code == 200       # allowed by the edit


def test_ancestor_of_a_denied_path_is_refused(api, data, monkeypatch):
    monkeypatch.setattr(data.storage, "DELETABLE_ROOTS", ("models",))
    assert delete(api, "models").status_code == 400                 # top-level
    # a nested ancestor of the denylist entry
    monkeypatch.setattr(data.storage, "DELETE_DENYLIST", ("models/vllm/qwen",))
    assert delete(api, "models/vllm").status_code == 403


def test_symlinked_directory_into_the_model_store_is_refused(api, data, symlinks):
    os.symlink(data.root / "models/vllm", data.root / "datasets/sneaky")
    r = delete(api, "datasets/sneaky/qwen")
    assert r.status_code == 403
    assert (data.root / "models/vllm/qwen/model.safetensors").exists()


def test_symlink_in_datasets_is_removed_without_touching_its_target(api, data, symlinks):
    os.symlink(data.root / "models/vllm/qwen", data.root / "datasets/link")
    assert delete(api, "datasets/link").status_code == 200
    assert not (data.root / "datasets/link").is_symlink()
    assert (data.root / "models/vllm/qwen/model.safetensors").exists()


def test_traversal_is_still_refused(api, data):
    assert delete(api, "datasets/../../outside").status_code == 400
    assert delete(api, "datasets/../models/vllm/qwen").status_code == 403


def test_missing_file_under_an_allowed_root_is_404(api, data):
    assert delete(api, "datasets/text/none.jsonl").status_code == 404


# mounted by a running container

def mounts(data, *containers):
    from api import storage
    data.mp.setattr(storage.services_api, "docker_client", FakeDockerClient(*containers))


def test_file_inside_a_running_containers_mount_is_refused(api, data):
    mounts(data, FakeContainer("axolotl", mounts=[data.root / "datasets/text"]))
    r = delete(api, "datasets/text/a.jsonl")
    assert r.status_code == 409 and "axolotl" in r.json()["detail"]["message"]
    assert (data.root / "datasets/text/a.jsonl").exists()


def test_directory_containing_a_running_containers_mount_is_refused(api, data):
    mounts(data, FakeContainer("kohya", mounts=[data.root / "datasets/images"]))
    (data.root / "datasets/sub").mkdir()
    (data.root / "datasets/sub/deeper").mkdir()
    mounts(data, FakeContainer("kohya", mounts=[data.root / "datasets/sub/deeper"]))
    assert delete(api, "datasets/sub").status_code == 409
    assert (data.root / "datasets/sub/deeper").is_dir()


def test_unrelated_mount_does_not_block(api, data):
    mounts(data, FakeContainer("kohya", mounts=[data.root / "datasets/images"]))
    assert delete(api, "datasets/text/a.jsonl").status_code == 200


def test_sibling_with_a_common_name_prefix_does_not_block(api, data):
    """datasets/text-old is not inside datasets/text."""
    (data.root / "datasets/text-old").mkdir()
    (data.root / "datasets/text-old/x").write_text("x")
    mounts(data, FakeContainer("axolotl", mounts=[data.root / "datasets/text"]))
    assert delete(api, "datasets/text-old/x").status_code == 200


def test_stopped_containers_do_not_block(api, data):
    mounts(data, FakeContainer("axolotl", "exited", mounts=[data.root / "datasets/text"]))
    assert delete(api, "datasets/text/a.jsonl").status_code == 200


def test_this_container_and_host_wide_mounts_do_not_block(api, data):
    mounts(data,
           FakeContainer("loadout-manager", mounts=[data.root / "datasets"]),
           FakeContainer("cadvisor", mounts=["/"]),
           FakeContainer("node-exporter", mounts=["/proc", "/"]))
    assert delete(api, "datasets/text/a.jsonl").status_code == 200


def test_read_only_mounts_do_not_block(api, data):
    """mcp-filesystem mounts /data/datasets and /data/outputs :ro."""
    mounts(data, FakeContainer("mcp-filesystem",
                               ro_mounts=[data.root / "datasets", data.root / "outputs"]))
    assert delete(api, "datasets/text/a.jsonl").status_code == 200


def test_read_only_mount_does_not_hide_a_writable_one(api, data):
    mounts(data,
           FakeContainer("mcp-filesystem", ro_mounts=[data.root / "datasets"]),
           FakeContainer("axolotl", mounts=[data.root / "datasets/text"]))
    r = delete(api, "datasets/text/a.jsonl")
    assert r.status_code == 409 and "axolotl" in r.json()["detail"]["message"]


def test_mount_without_rw_flag_counts_as_writable(api, data):
    c = FakeContainer("axolotl")
    c.attrs["Mounts"] = [{"Type": "bind", "Source": str(data.root / "datasets/text"), "Destination": "/x"}]
    mounts(data, c)
    assert delete(api, "datasets/text/a.jsonl").status_code == 409


def test_whole_datasets_mount_blocks_while_it_runs(api, data):
    """label-studio and jupyterlab mount /data/datasets."""
    mounts(data, FakeContainer("label-studio", mounts=[data.root / "datasets"]))
    assert delete(api, "datasets/text/a.jsonl").status_code == 409


def test_unreadable_docker_state_fails_closed(api, data):
    client = FakeDockerClient(FakeContainer("axolotl"))
    client.list_error = RuntimeError("daemon down")
    data.mp.setattr(data.storage.services_api, "docker_client", client)
    r = delete(api, "datasets/text/a.jsonl")
    assert r.status_code == 503
    assert (data.root / "datasets/text/a.jsonl").exists()


def test_without_a_docker_client_nothing_is_deleted(api, data):
    """Docker unreachable when the manager started: what running containers use
    is unknown, not "nothing" (#440, as #420 for models)."""
    data.mp.setattr(data.storage.services_api, "docker_client", None)
    r = delete(api, "datasets/text/a.jsonl")
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == "Cannot check running containers' mounts, refusing to delete"
    assert (data.root / "datasets/text/a.jsonl").exists()
    assert delete(api, "models/vllm/qwen").status_code == 403      # the static rules first


def test_first_start_of_minio_runs_its_init_container(lm, svc, monkeypatch):
    """#68: a never-created minio is brought up without --no-deps, so compose runs
    minio-init-permissions (it hands /data/minio to the minio user) and waits for it."""
    svc.install()
    seen = []

    async def fake_compose(compose_file, *args, profile=None):
        seen.append((compose_file, args, profile))
        return 0, ""
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    monkeypatch.setattr(svc.mod, "_COMPOSE_DIR", Path(__file__).resolve().parents[2] / "docker")
    with open(svc.mod._ENV_FILE, "a") as f:       # minio's required secret
        f.write("MINIO_ROOT_PASSWORD=x\n")
    r = start(svc.api, "minio")
    assert r.status_code == 200, r.text
    assert seen == [("compose.storage.yml", ("up", "-d", "minio"), None)]


# ── required secrets (#440) ──────────────────────────────────────────────────

@pytest.mark.parametrize("line,missing", [
    ('POSTGRES_ADMIN_PASSWORD=""', True),
    ("POSTGRES_ADMIN_PASSWORD=''", True),
    ('POSTGRES_ADMIN_PASSWORD="" # not set yet', True),
    ('POSTGRES_ADMIN_PASSWORD="s3cret"', False),
    ("export POSTGRES_ADMIN_PASSWORD=s3cret", False),
])
def test_required_secrets_are_read_as_compose_reads_them(monkeypatch, tmp_path, line, missing):
    from api import services
    env = tmp_path / ".env"
    env.write_text(line + "\n")
    monkeypatch.setattr(services, "_ENV_FILE", env)
    assert services._missing_secrets("postgres") == (["POSTGRES_ADMIN_PASSWORD"] if missing else [])
