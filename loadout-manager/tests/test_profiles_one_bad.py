"""
One bad entry, or one unreadable file, must not take the API down.

profiles.yaml and the compose files are edited by hand. A bad entry is left out
and named; a file that cannot be used at all answers 503 naming the file. What
is left out is never activatable or free to take, and where it may be the
running loadout nothing is assumed about what that holds.
"""

import logging
import os
import shutil
import subprocess

import pytest
import yaml

import docker_fakes

MARKER = "fake-content-marker-4c1e"
UNREADABLE = "Cannot read profiles.yaml; see the loadout-manager log"


@pytest.fixture
def edit_profiles(lm, monkeypatch, tmp_path):
    """edit_profiles(change) writes the shipped profiles.yaml after change(mapping
    of loadouts) and points every reader at it; a str or bytes is the whole file."""
    from api import runtime
    shipped = lm.main.CONFIG_PATH.read_text(encoding="utf-8")
    path = tmp_path / "profiles.yaml"
    monkeypatch.setattr(lm.main, "CONFIG_PATH", path)
    monkeypatch.setattr(runtime, "PROFILES_PATH", path)

    def write(change):
        if callable(change):
            doc = yaml.safe_load(shipped)
            change(doc["profiles"])
            change = yaml.safe_dump(doc, sort_keys=False)
        path.write_bytes(change.encode() if isinstance(change, str) else change)
        return path
    return write


def _put(name, entry):
    return lambda profiles: profiles.__setitem__(name, entry)


def _field(name, key, value):
    return lambda profiles: profiles[name].__setitem__(key, value)


def _without(name, key):
    return lambda profiles: profiles[name].pop(key)


def _message(response):
    return response.json()["detail"]["message"]


# ── one bad entry ────────────────────────────────────────────────────────────

BAD_ENTRIES = {
    "number": ("broken", _put("broken", 5), "it is not a mapping"),
    "null": ("broken", _put("broken", None), "it is not a mapping"),
    "list": ("broken", _put("broken", [MARKER]), "it is not a mapping"),
    "empty mapping": ("broken", _put("broken", {}), "'services' is missing"),
    "no services": ("training-unsloth", _without("training-unsloth", "services"),
                    "'services' is missing"),
    "services a string": ("training-unsloth", _field("training-unsloth", "services", MARKER),
                          "'services' is not"),
    "services with a number": ("training-unsloth", _field("training-unsloth", "services", [5]),
                               "'services' is not"),
    "gpus a number": ("training-unsloth",
                      _field("training-unsloth", "gpu_assignment", {"unsloth": 0}),
                      "'gpu_assignment' is not"),
    "exclusive_gpus text": ("training-unsloth",
                            _field("training-unsloth", "exclusive_gpus", [MARKER]),
                            "'exclusive_gpus' is not"),
    "incompatible_with a name": ("training-unsloth",
                                 _field("training-unsloth", "incompatible_with", MARKER),
                                 "'incompatible_with' is not"),
    "vram not a number": ("training-unsloth",
                          _field("training-unsloth", "vram_required_gb", float("nan")),
                          "'vram_required_gb' is not"),
    "description a mapping": ("training-unsloth",
                              _field("training-unsloth", "description", {MARKER: 1}),
                              "'description' is not"),
    "lone surrogate": ("broken", _put("broken", {"services": [], "description": "\ud800"}),
                       "not valid UTF-8"),
}


@pytest.mark.parametrize("case", BAD_ENTRIES)
def test_a_bad_entry_is_left_out_and_named(lm, edit_profiles, caplog, case):
    name, change, why = BAD_ENTRIES[case]
    edit_profiles(change)
    with caplog.at_level(logging.WARNING):
        listed = lm.client.get("/loadouts")
        catalog = lm.client.get("/loadouts/catalog")
        runbook = lm.client.get("/api/operations/runbook")
        status = lm.client.get("/status")
        metrics = lm.client.get("/metrics")

    assert [r.status_code for r in (listed, catalog, runbook, status, metrics)] == [200] * 5
    assert name not in listed.json() and "inference-4gpu" in listed.json()
    assert why in catalog.json()["skipped"][name]
    assert f"{name}: its entry in profiles.yaml cannot be used" in runbook.text
    assert f"loadout '{name}' is left out" in caplog.text
    for text in (listed.text, catalog.text, runbook.text, status.text, caplog.text):
        assert MARKER not in text


def test_an_entry_whose_name_is_not_text_is_left_out(lm, edit_profiles):
    edit_profiles(_put(5, {"services": []}))

    catalog = lm.client.get("/loadouts/catalog")

    assert catalog.status_code == 200
    assert "its name is not text" in catalog.json()["skipped"]["5"]


def test_the_service_listings_survive_a_bad_entry(lm, edit_profiles, monkeypatch):
    from api import runtime, services

    async def no_containers(names=None):
        return {}
    monkeypatch.setattr(runtime, "container_states", no_containers)
    monkeypatch.setattr(services, "docker_client", _Client())
    edit_profiles(_put("broken", 5))

    listed = lm.client.get("/api/services")
    ops = lm.client.get("/api/operations/services")

    assert listed.status_code == ops.status_code == 200
    assert listed.json()["vllm-4gpu"]["gpu"] is True


def test_the_shipped_file_has_no_unusable_entry(lm):
    assert lm.client.get("/loadouts/catalog").json()["skipped"] == {}


@pytest.mark.parametrize("key,value", [
    ("compose_files", None), ("gpu_assignment", None),
    ("gpu_assignment", {"unsloth": None}), ("exclusive_gpus", None),
    ("incompatible_with", None), ("compatible_with", None),
])
def test_a_blank_key_reads_as_empty(lm, edit_profiles, key, value):
    edit_profiles(_field("training-unsloth", key, value))

    listed = lm.client.get("/loadouts")

    assert listed.status_code == 200 and "training-unsloth" in listed.json()
    assert lm.client.get("/loadouts/catalog").json()["skipped"] == {}
    assert lm.activate("training-unsloth").status_code == 200


def test_blank_services_of_a_loadout_without_gpus_read_as_empty(lm, edit_profiles):
    edit_profiles(_field("idle", "services", None))
    assert "idle" in lm.client.get("/loadouts").json()
    assert lm.activate("idle").status_code == 200


def test_a_gpu_loadout_without_services_is_left_out(lm, edit_profiles):
    # its items commented out: a running service of it must not look unowned
    edit_profiles(lambda p: p["inference-4gpu"].update(services=None))
    assert "inference-4gpu" not in lm.client.get("/loadouts").json()
    assert "no 'services'" in lm.main.load_builtin_profiles().unusable["inference-4gpu"]


def test_a_blank_incompatible_with_leaves_the_other_side_s_word(lm, edit_profiles):
    edit_profiles(_field("training-unsloth", "incompatible_with", None))
    lm.make_active("inference-4gpu")

    r = lm.activate("training-unsloth")

    assert r.status_code == 409 and "incompatible" in _message(r), r.text


def test_the_gpu_annotation_warns_once_not_on_every_poll(lm, edit_profiles, caplog):
    edit_profiles("5\n")

    with caplog.at_level(logging.WARNING):
        assert [lm.client.get("/status").status_code for _ in range(3)] == [200] * 3

    assert caplog.text.count("Could not load profiles for GPU annotation") == 1


def test_a_loadout_left_out_cannot_be_activated(lm, edit_profiles):
    edit_profiles(_without("training-unsloth", "services"))

    r = lm.activate("training-unsloth")

    assert r.status_code == 409, r.text
    assert "cannot be activated" in _message(r) and "'services' is missing" in _message(r)
    assert lm.docker.writes == [] and lm.state["switching"] is False
    assert lm.activate("inference-4gpu").status_code == 200      # the rest still switch


def test_the_assistant_says_why_a_loadout_left_out_cannot_be_activated(lm, edit_profiles):
    import asyncio
    from api import assistant as assistant_api
    edit_profiles(_without("training-unsloth", "services"))

    with pytest.raises(assistant_api.ToolRefused) as refused:
        asyncio.run(lm.main._AssistantOps().propose_activate("training-unsloth"))

    assert "cannot be activated" in str(refused.value)
    assert "'services' is missing" in str(refused.value)


def test_a_new_loadout_cannot_take_the_name_of_one_left_out(lm, edit_profiles):
    edit_profiles(_put("broken", 5))

    r = lm.client.post("/loadouts", json={"name": "broken", "description": "d",
                                          "services": ["comfyui"], "vram_required_gb": 10})

    assert r.status_code == 403, r.text
    assert not lm.main.custom_loadouts.CUSTOM_PATH.exists()


def test_a_stored_loadout_does_not_replace_one_left_out(lm, edit_profiles):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(yaml.safe_dump({"loadouts": {
        "broken": {"description": "d", "services": ["comfyui"], "vram_required_gb": 10}}}))
    edit_profiles(_put("broken", 5))

    assert "broken" not in lm.client.get("/loadouts").json()
    assert lm.activate("broken").status_code == 409
    assert lm.client.delete("/loadouts/broken").status_code == 200     # the way out


def test_a_stored_loadout_may_still_name_one_left_out(lm, edit_profiles):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(yaml.safe_dump({"loadouts": {"mine": {
        "description": "d", "services": ["comfyui"], "vram_required_gb": 10,
        "incompatible_with": ["training-unsloth"]}}}))
    edit_profiles(_field("training-unsloth", "services", 5))

    assert "mine" in lm.client.get("/loadouts").json()


# ── the active loadout's own entry is the bad one ────────────────────────────

@pytest.fixture
def active_is_broken(lm, edit_profiles):
    lm.make_active("inference-4gpu")
    edit_profiles(_field("inference-4gpu", "services", MARKER))
    return lm


def test_no_switch_past_an_active_loadout_that_cannot_be_read(active_is_broken):
    lm = active_is_broken

    r = lm.activate("inference-pair-a")

    assert r.status_code == 409, r.text
    assert "'inference-4gpu' holds is not known" in _message(r)
    assert lm.docker.writes == [] and lm.state["active_profile"] == "inference-4gpu"
    assert lm.activate("idle").status_code == 200           # the way out


@pytest.mark.parametrize("action", ["start", "stop"])
def test_its_gpu_services_are_not_called_outsiders(active_is_broken, monkeypatch, action):
    from api import services
    monkeypatch.setattr(services, "docker_client", _Client())

    r = active_is_broken.client.post(f"/api/services/vllm-4gpu/{action}")

    assert r.status_code == 409, r.text
    assert "is not known" in _message(r) and "POST /stop" in _message(r)


def test_what_was_started_is_still_expected(active_is_broken):
    text = active_is_broken.client.get("/metrics").text

    assert 'loadout_service_expected{profile="inference-4gpu",service="vllm-4gpu"} 1' in text


def test_whisper_is_not_said_to_be_outside_it(active_is_broken):
    from api import voice
    active_is_broken.client.get("/loadouts")          # reads the file

    assert voice.whisper_unavailable_reason() is None


def _running(lm, *names):
    def rule(call):
        if call.cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(call.cmd, 0, "\n".join(names), "")
    lm.docker.rules.append(rule)


@pytest.mark.parametrize("bad,running", [
    # the rest of what runs would pass for inference-4gpu-large
    ("inference-4gpu", ["vllm-4gpu", "vllm-embed", "whisper"]),
    # ... and here for inference-pair-b
    ("image-studio", ["comfyui", "rembg", "vllm-pair-b"]),
])
def test_start_up_does_not_adopt_a_smaller_loadout(lm, edit_profiles, bad, running):
    _running(lm, *running)
    edit_profiles(_put(bad, 5))

    lm.main.reconcile_state()

    assert lm.state["active_profile"] is None


def test_start_up_still_adopts_when_nothing_is_left_over(lm, edit_profiles):
    _running(lm, "vllm-4gpu", "vllm-embed", "whisper")
    edit_profiles(_put("broken", 5))

    lm.main.reconcile_state()

    assert lm.state["active_profile"] == "inference-4gpu"



def test_start_up_adopts_past_a_service_left_over_that_uses_no_gpu(lm, edit_profiles):
    """Only a GPU service left over can say that an unusable entry is what runs."""
    _running(lm, "vllm-4gpu", "vllm-embed", "whisper", "label-studio")
    edit_profiles(_put("broken", 5))

    lm.main.reconcile_state()

    assert lm.state["active_profile"] == "inference-4gpu"


def test_start_up_does_not_adopt_when_the_compose_files_cannot_be_read(lm, edit_profiles,
                                                                       monkeypatch):
    from api import custom_loadouts
    _running(lm, "vllm-4gpu", "vllm-embed", "whisper")
    edit_profiles(_put("broken", 5))
    lm.main.load_profiles()             # read while the compose files still can be

    def cannot(*args, **kwargs):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(custom_loadouts, "compose_catalog", cannot)
    lm.main.reconcile_state()

    assert lm.state["active_profile"] is None

# ── the whole file ───────────────────────────────────────────────────────────

BAD_FILES = {
    "cannot be parsed": f"profiles:\n  a:\n    description: '{MARKER}\n",
    "not utf-8": f"# {MARKER} caf".encode() + b"\xe9\n",
    "a list": f"- {MARKER}\n",
    "a number": "5\n",
    "empty": "",
    "no profiles key": f"loadouts: {MARKER}\n",
    "profiles a list": f"profiles:\n  - {MARKER}\n",
    "profiles null": "profiles:\n",
    "permissions": None,
}


@pytest.mark.parametrize("case", BAD_FILES)
def test_an_unusable_file_is_named_and_the_rest_works(lm, edit_profiles, caplog, case):
    content = BAD_FILES[case]
    path = edit_profiles("profiles: {}\n" if content is None else content)
    if content is None:
        path.chmod(0)
        if os.access(path, os.R_OK):
            pytest.skip("this user reads the file whatever its mode (root)")

    with caplog.at_level(logging.WARNING):
        answers = [lm.client.get("/loadouts"), lm.activate("inference-4gpu"),
                   lm.client.post("/loadouts", json={"name": "mine"}),
                   lm.client.get("/loadouts/catalog")]
        others = [lm.client.get("/status"), lm.client.get("/metrics"),
                  lm.client.get("/api/operations/runbook"), lm.client.post("/stop")]
        lm.main.reconcile_state()          # must not stop the start-up

    assert [(r.status_code, _message(r)) for r in answers] == [(503, UNREADABLE)] * 4
    assert [r.status_code for r in others] == [200] * 4
    assert str(path) in caplog.text
    for text in [r.text for r in answers + others] + [caplog.text]:
        assert MARKER not in text
    assert str(path.parent) not in "".join(r.text for r in answers)


# ── compose files ────────────────────────────────────────────────────────────

class _Container:
    def __init__(self, name, status="running"):
        self.name, self.id, self.status = name, name.encode().hex().ljust(64, "0"), status
        self.attrs = {"State": {"StartedAt": "2026-01-01T00:00:00Z"},
                      "Config": {"Image": f"img/{name}:1"}}
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self, timeout=None):
        self.stopped += 1

    def reload(self):
        pass


class _Client:
    def __init__(self, *containers):
        self._c, self.containers = list(containers), self

    def list(self, all=False, filters=None, sparse=False):
        return docker_fakes.listed(self._c, all=all, sparse=sparse, filters=filters)

    def get(self, cid):
        return docker_fakes.by_id(self._c, cid)


@pytest.fixture
def compose(lm, monkeypatch, tmp_path):
    """A copy of docker/ that every reader uses. compose(file, service, spec)
    replaces one service's definition."""
    from api import services
    target = tmp_path / "compose"
    shutil.copytree(lm.main.secrets_api.COMPOSE_DIR, target,
                    ignore=shutil.ignore_patterns(".env*", "env-pending"))
    monkeypatch.setattr(lm.main.secrets_api, "COMPOSE_DIR", target)
    monkeypatch.setattr(services, "_COMPOSE_DIR", target)
    monkeypatch.setattr(services, "_ENV_FILE", tmp_path / "env" / ".env")

    def write(filename, service, spec):
        doc = yaml.safe_load((target / filename).read_text(encoding="utf-8"))
        doc["services"][service] = spec
        (target / filename).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    write.dir = target
    return write


@pytest.fixture
def n8n(lm, monkeypatch):
    from api import services
    container = _Container("n8n")

    async def checked(*args, **kwargs):
        pass
    monkeypatch.setattr(services, "docker_client", _Client(container, _Container("rembg")))
    monkeypatch.setattr(services, "_missing_secrets", lambda name: [])
    monkeypatch.setattr(services, "_check_started", checked)
    return container


@pytest.mark.parametrize("spec", [5, "text", ["a"], {"deploy": 5},
                                  {"deploy": {"resources": [1]}}])
def test_a_bad_compose_service_does_not_break_the_services(lm, compose, n8n, caplog, spec):
    compose("compose.studio.yml", "comfyui", spec)

    with caplog.at_level(logging.WARNING):
        listed = lm.client.get("/api/services")
        started = lm.client.post("/api/services/n8n/start")

    assert listed.status_code == 200, listed.text
    assert listed.json()["comfyui"]["gpu"] is True
    assert started.status_code == 200, started.text
    assert n8n.started == 1
    assert "definition of comfyui in compose.studio.yml" in caplog.text


@pytest.mark.parametrize("spec", [5, 0, None])
def test_a_service_that_may_use_a_gpu_is_not_started(lm, compose, monkeypatch, spec):
    """rembg is marked as a GPU service by its compose entry alone."""
    from api import services
    rembg = _Container("rembg", status="exited")
    monkeypatch.setattr(services, "docker_client", _Client(rembg))
    monkeypatch.setitem(services.SERVICE_MAP, "rembg", "rembg")
    compose("compose.studio.yml", "rembg", spec)

    r = lm.client.post("/api/services/rembg/start")

    assert r.status_code == 409, r.text
    assert "cannot be read" in _message(r) and rembg.started == 0


def test_a_bad_neighbour_in_the_same_file_does_not_stop_a_start(lm, compose, n8n):
    compose("compose.agentic.yml", "odd", 5)

    r = lm.client.post("/api/services/n8n/start")

    assert r.status_code == 200, r.text


@pytest.mark.parametrize("spec", [
    5, 0, "text", {"deploy": 5}, {"ports": 5}, {"container_name": ["a"]},
    {"deploy": {"resources": {"reservations": {"devices": [5]}}}},
])
def test_a_bad_compose_service_leaves_the_other_custom_loadouts(lm, compose, spec, caplog):
    from api import assistant

    def stored(service):
        return {"description": "d", "services": [service], "vram_required_gb": 10}
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(yaml.safe_dump(
        {"loadouts": {"trainer": stored("kohya"), "painter": stored("comfyui")}}))
    compose("compose.studio.yml", "comfyui", spec)

    with caplog.at_level(logging.WARNING):
        listed = lm.client.get("/loadouts")
        catalog = lm.client.get("/loadouts/catalog")
    created = lm.client.post("/loadouts", json={"name": "new-one", **stored("comfyui")})

    assert listed.status_code == catalog.status_code == 200, catalog.text
    assert "trainer" in listed.json() and "painter" not in listed.json()
    # what painter reserves is not known, so it counts as every GPU
    assert "painter" in listed.json()["trainer"]["incompatible_with"]
    offered, skipped = catalog.json()["services"], catalog.json()["skipped"]
    assert "comfyui" not in offered and "kohya" in offered
    assert "compose.studio.yml cannot be read" in skipped["service comfyui"]
    prompt = assistant._system_prompt(lm.main._loadout_catalog(), {"service": None}, None, 4, 24)
    assert "comfyui:" not in prompt and "kohya:" in prompt
    assert "service 'comfyui' cannot be used" in skipped["painter"]
    assert "definition of service comfyui in compose.studio.yml" in caplog.text
    assert created.status_code == 422, created.text
    assert "service 'comfyui' cannot be used" in str(created.json()["detail"]["errors"])
    assert "new-one" not in lm.main.custom_loadouts.load_specs()
    assert lm.activate("trainer").status_code == 200


def test_a_service_with_a_bad_definition_can_still_be_stopped(lm, compose, monkeypatch):
    from api import services
    rembg = _Container("rembg")
    monkeypatch.setattr(services, "docker_client", _Client(rembg))
    monkeypatch.setitem(services.SERVICE_MAP, "rembg", "rembg")
    compose("compose.studio.yml", "rembg", 5)

    r = lm.client.post("/api/services/rembg/stop")

    assert r.status_code == 200, r.text
    assert rembg.stopped == 1


def test_the_restart_refusal_says_the_active_loadout_cannot_be_checked(active_is_broken):
    r = active_is_broken.client.post("/api/operations/restart-service",
                                     json={"service": "vllm-4gpu"})

    assert r.status_code == 409, r.text
    assert "inference-4gpu cannot be checked" in _message(r)
    assert "stop it first" in _message(r)


def test_the_probe_reads_past_a_bad_definition(compose):
    from api import service_probe
    compose("compose.inference.yml", "vllm-4gpu", 5)

    names = service_probe._expected_names({"compose_files": ["compose.inference.yml"]})

    assert names["vllm-4gpu"] == [] and names["vllm-embed"]


@pytest.mark.parametrize("spec", [5, "text", ["a"]])
def test_a_bad_definition_keeps_no_deps(compose, spec):
    from api import compose_deps
    compose("compose.agentic.yml", "odd", spec)

    assert compose_deps.deps_flag(compose.dir, "compose.agentic.yml", "odd") == ["--no-deps"]


def test_the_database_gate_reads_past_a_bad_definition(compose):
    from api import db_gate
    compose("compose.agentic.yml", "odd", 5)

    assert db_gate.container_of(compose.dir, "compose.agentic.yml", "odd") == "odd"
    assert db_gate.dependencies(compose.dir, "compose.agentic.yml", "odd") == []


@pytest.fixture
def docker_dir_unreadable(lm, compose, monkeypatch):
    """docker/ with mode 000, docker/.env inside it."""
    from api import access, services, setup
    env = compose.dir / ".env"
    env.write_text(f"POSTGRES_PASSWORD={MARKER}\n")
    for module in (lm.main.secrets_api, setup, access):
        monkeypatch.setattr(module, "ENV_FILE", env)
    monkeypatch.setattr(services, "_ENV_FILE", env)
    monkeypatch.setattr(services, "docker_client", _Client())
    compose.dir.chmod(0)
    if os.access(compose.dir, os.R_OK):
        compose.dir.chmod(0o755)
        pytest.skip("this user reads the directory whatever its mode (root)")
    yield lm
    compose.dir.chmod(0o755)


def test_status_answers_with_docker_unreadable(docker_dir_unreadable):
    r = docker_dir_unreadable.client.get("/status")

    assert r.status_code == 200, r.text
    assert r.json()["env_write_pending"] is None


@pytest.mark.parametrize("method,url", [
    ("get", "/api/setup/network"), ("get", "/api/config"), ("post", "/api/setup/validate"),
    ("post", "/api/services/n8n/start"), ("post", "/activate/inference-4gpu"),
])
def test_what_needs_docker_env_says_it_cannot_be_read(docker_dir_unreadable, caplog, method, url):
    lm = docker_dir_unreadable

    with caplog.at_level(logging.WARNING):
        r = getattr(lm.client, method)(url)

    assert r.status_code == 503, r.text
    assert "docker/.env" in _message(r)
    assert str(lm.main.secrets_api.COMPOSE_DIR) not in r.text and MARKER not in r.text
    assert lm.docker.writes == [] and lm.state["switching"] is False


def test_a_switch_that_cannot_check_docker_env_keeps_the_state(docker_dir_unreadable):
    """The directory can become unreadable after the request was accepted."""
    lm = docker_dir_unreadable
    lm.make_active("inference-4gpu")
    lm.state["switching"] = True

    import asyncio
    asyncio.run(lm.main.do_switch("inference-pair-a"))

    assert lm.state["active_profile"] == "inference-4gpu" and lm.docker.downs == []
    assert "docker/.env cannot be read" in lm.state["last_error"]


def test_an_unchecked_write_is_not_reported_as_resolved(docker_dir_unreadable):
    lm = docker_dir_unreadable
    said = f"Not restarted, {lm.main._ROLLBACK_PENDING}; see the log"
    lm.state["last_error"] = said

    assert lm.client.get("/status").json()["last_error"] == said
