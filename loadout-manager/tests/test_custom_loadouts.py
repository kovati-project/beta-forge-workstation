"""Custom loadouts: created from the GUI or the assistant, stored outside the
read-only profiles.yaml, merged into load_profiles(), and run through the same
gates and switch as the built-ins. GPU fields are derived from compose."""

import json
import threading

import pytest

from api.limits import MAX_LIST_ITEMS

PAIR_B_COMFY = {
    "description": "Second model on pair B plus ComfyUI on GPU0",
    "services": ["vllm-pair-b", "comfyui"],
    "vram_required_gb": 60,
}


def _create(lm, name="pair-b-comfy", **over):
    return lm.client.post("/loadouts", json={"name": name, **{**PAIR_B_COMFY, **over}})


def test_catalog_derives_gpus_from_compose(lm):
    r = lm.client.get("/loadouts/catalog")
    assert r.status_code == 200
    svcs = r.json()["services"]
    assert svcs["vllm-pair-a"]["gpus"] == ["0", "3"]
    assert svcs["vllm-4gpu"]["gpus"] == ["0", "1", "2", "3"]
    assert svcs["comfyui"]["gpus"] == ["0"]
    assert svcs["rembg"]["gpus"] == []
    # Only the managed files: a switch could never tear anything else down.
    assert "open-webui" not in svcs and "n8n" not in svcs
    assert {e["compose_file"] for e in svcs.values()} == {
        "compose.inference.yml", "compose.training.yml", "compose.studio.yml"}


def test_create_merges_into_loadouts_with_derived_fields(lm):
    r = _create(lm)
    assert r.status_code == 201, r.text
    listed = lm.client.get("/loadouts").json()
    p = listed["pair-b-comfy"]
    assert p["custom"] is True and listed["inference-4gpu"]["custom"] is False
    assert p["exclusive_gpus"] == ["0", "1", "2"]
    full = lm.main.load_profiles()["pair-b-comfy"]
    assert full["gpu_assignment"] == {"vllm-pair-b": ["1", "2"], "comfyui": ["0"]}
    assert full["compose_files"] == ["compose.inference.yml", "compose.studio.yml"]
    # Overlapping GPUs => incompatible, as the built-ins declare it.
    assert "inference-4gpu" in p["incompatible_with"]
    assert "idle" not in p["incompatible_with"]


@pytest.mark.parametrize("override,needle", [
    ({"services": ["vllm-pair-b", "open-webui"]}, "not defined in the managed compose"),
    ({"services": []}, "non-empty list"),
    ({"services": ["vllm-pair-b", {}]}, "non-empty list"),
    ({"vram_required_gb": 500}, "exceeds"),
    ({"vram_required_gb": None}, "positive number"),
    ({"exclusive_gpus": ["3"]}, "not reserved"),
    ({"incompatible_with": ["no-such-loadout"]}, "unknown loadout"),
    ({"gpu_assignment": {"comfyui": ["3"]}}, "unknown field"),
    ({"accent": "pink"}, "accent"),
])
def test_invalid_specs_are_refused_with_reasons(lm, override, needle):
    r = _create(lm, **override)
    assert r.status_code == 422, r.text
    assert any(needle in e for e in r.json()["detail"]["errors"]), r.json()
    assert "pair-b-comfy" not in lm.main.load_profiles()


def test_bad_name_is_refused(lm):
    r = _create(lm, name="Bad Name!")
    assert r.status_code == 422


def test_builtins_are_read_only(lm):
    assert _create(lm, name="inference-4gpu").status_code == 403
    r = lm.client.put("/loadouts/inference-4gpu", json=PAIR_B_COMFY)
    assert r.status_code == 403
    assert lm.client.delete("/loadouts/idle").status_code == 403


def test_duplicate_create_conflicts(lm):
    assert _create(lm).status_code == 201
    assert _create(lm).status_code == 409


def test_update_and_delete(lm):
    assert _create(lm).status_code == 201
    r = lm.client.put("/loadouts/pair-b-comfy",
                      json={**PAIR_B_COMFY, "services": ["vllm-pair-b"], "vram_required_gb": 44})
    assert r.status_code == 200, r.text
    assert lm.main.load_profiles()["pair-b-comfy"]["services"] == ["vllm-pair-b"]
    assert lm.client.delete("/loadouts/pair-b-comfy").status_code == 200
    assert "pair-b-comfy" not in lm.main.load_profiles()
    assert lm.client.delete("/loadouts/pair-b-comfy").status_code == 404


def test_active_loadout_cannot_be_edited_or_deleted(lm):
    assert _create(lm).status_code == 201
    lm.profiles = lm.main.load_profiles()
    lm.make_active("pair-b-comfy")
    assert lm.client.put("/loadouts/pair-b-comfy", json=PAIR_B_COMFY).status_code == 409
    assert lm.client.delete("/loadouts/pair-b-comfy").status_code == 409


def test_scheduled_loadout_cannot_be_deleted(lm, monkeypatch):
    assert _create(lm).status_code == 201
    monkeypatch.setattr(lm.main, "schedule", [{"id": "s1", "profile": "pair-b-comfy"}])
    assert lm.client.delete("/loadouts/pair-b-comfy").status_code == 409


def test_corrupt_custom_file_never_hides_builtins(lm):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text("loadouts: [this, is: not valid")
    profiles = lm.main.load_profiles()
    assert "inference-4gpu" in profiles and "idle" in profiles


def test_stale_custom_loadout_is_skipped(lm):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(
        "loadouts:\n  gone:\n    description: x\n    services: [removed-service]\n"
        "    vram_required_gb: 10\n")
    assert "gone" not in lm.main.load_profiles()


def test_a_retired_builtin_in_incompatible_with_does_not_hide_the_loadout(lm):
    # Written while the built-in `dual-stack` still existed (#18).
    assert "dual-stack" not in lm.profiles
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(
        "loadouts:\n  mine:\n    description: x\n    services: [vllm-pair-b]\n"
        "    vram_required_gb: 44\n    incompatible_with: [dual-stack, idle]\n")
    declared = lm.main.load_profiles()["mine"]["incompatible_with"]
    assert "idle" in declared and "dual-stack" not in declared


def _hand_written(lm):
    """A saved loadout with an incompatibility added by hand, one the GPUs do not give."""
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(
        "loadouts:\n  mine:\n    description: x\n    services: [vllm-pair-b]\n"
        "    vram_required_gb: 44\n    incompatible_with: [idle]\n")


def _listed_and_stored(lm, name="mine"):
    listed = lm.client.get("/loadouts").json()[name]
    stored = lm.main.custom_loadouts.load_specs()[name]
    return listed["incompatible_with"], stored.get("incompatible_with")


@pytest.mark.parametrize("sent", [{}, {"incompatible_with": None}], ids=["left-out", "null"])
def test_an_update_without_incompatible_with_keeps_the_stored_list(lm, sent):
    _hand_written(lm)
    r = lm.client.put("/loadouts/mine", json={**PAIR_B_COMFY, **sent})
    assert r.status_code == 200, r.text
    listed, stored = _listed_and_stored(lm)
    assert stored == ["idle"]
    assert {"idle", "inference-4gpu"} <= set(listed)


@pytest.mark.parametrize("sent", [[], ["inference-pair-a"]], ids=["emptied", "replaced"])
def test_an_update_with_incompatible_with_replaces_the_stored_list(lm, sent):
    _hand_written(lm)
    r = lm.client.put("/loadouts/mine", json={**PAIR_B_COMFY, "incompatible_with": sent})
    assert r.status_code == 200, r.text
    listed, stored = _listed_and_stored(lm)
    assert stored == sent
    assert "idle" not in listed and "inference-4gpu" in listed


def test_custom_loadout_activates_through_the_normal_switch(lm):
    assert _create(lm).status_code == 201
    r = lm.activate("pair-b-comfy")
    assert r.status_code == 200, r.text
    ups = [c for c in lm.docker.starts if c.verb == "up"]
    started = {s for c in ups for s in c.cmd[c.cmd.index("-d") + 1:]}
    assert started == {"vllm-pair-b", "comfyui"}
    assert lm.state["active_profile"] == "pair-b-comfy"


def test_gates_apply_to_custom_loadouts(lm):
    assert _create(lm).status_code == 201
    lm.make_active("inference-4gpu")
    r = lm.activate("pair-b-comfy")
    assert r.status_code == 409 and "incompatible" in r.json()["detail"]["message"]
    assert not lm.docker.starts


# ── review fixes (#140) ─────────────────────────────────────────────────────

def test_exclusive_gpus_cannot_be_narrowed_below_what_the_services_reserve(lm):
    """vllm-4gpu reserves GPUs 0-3; claiming only GPU0 would shrink the VRAM gate."""
    r = _create(lm, name="narrow", services=["vllm-4gpu"], vram_required_gb=1,
                exclusive_gpus=["0"])
    assert r.status_code == 422
    assert any("must include every GPU" in e for e in r.json()["detail"]["errors"])
    # Spelling all of them out is the same as the default and is fine.
    assert _create(lm, name="full", services=["vllm-4gpu"], vram_required_gb=88,
                   exclusive_gpus=["0", "1", "2", "3"]).status_code == 201


def _ps(lm, names):
    import subprocess

    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(c.cmd, 0, "\n".join(names) + "\n", "")
    lm.docker.rules.append(rule)


def test_custom_copy_of_a_builtin_does_not_block_startup_adoption(lm):
    assert _create(lm, name="my-4gpu", services=["vllm-4gpu", "vllm-embed"],
                   vram_required_gb=88).status_code == 201
    _ps(lm, ["vllm-4gpu", "vllm-embed", "open-webui"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == "inference-4gpu"


def test_two_custom_copies_of_each_other_are_still_ambiguous(lm):
    for n in ("copy-one", "copy-two"):
        assert _create(lm, name=n, services=["vllm-pair-b", "comfyui"]).status_code == 201
    _ps(lm, ["vllm-pair-b", "comfyui"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] is None


def test_deleting_a_loadout_another_one_lists_as_incompatible_is_refused(lm):
    assert _create(lm, name="base-one", services=["vllm-pair-b"],
                   vram_required_gb=44).status_code == 201
    assert _create(lm, name="needs-base", services=["comfyui"], vram_required_gb=10,
                   incompatible_with=["base-one"]).status_code == 201
    r = lm.client.delete("/loadouts/base-one")
    assert r.status_code == 409 and "needs-base" in r.json()["detail"]["message"]
    assert "needs-base" in lm.main.load_profiles()
    assert lm.client.delete("/loadouts/needs-base").status_code == 200
    assert lm.client.delete("/loadouts/base-one").status_code == 200


def test_loadouts_that_stop_validating_are_reported_not_just_logged(lm):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(
        "loadouts:\n  gone:\n    description: x\n    services: [removed-service]\n"
        "    vram_required_gb: 10\n")
    r = lm.client.get("/loadouts/catalog")
    assert "gone" in r.json()["skipped"] and "removed-service" in r.json()["skipped"]["gone"]
    assert "gone" not in lm.client.get("/loadouts").json()


def test_refusal_names_why_an_active_custom_loadout_vanished(lm):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(
        "loadouts:\n  gone:\n    description: x\n    services: [removed-service]\n"
        "    vram_required_gb: 10\n")
    lm.main.state.update(active_profile="gone", running_services=["removed-service"])
    r = lm.activate("inference-4gpu")
    assert r.status_code == 409 and "removed-service" in r.json()["detail"]["message"]
    assert lm.activate("idle").status_code == 200          # the way out stays open


# ── what is read from compose ────────────────────────────────────────────────

def _catalog(lm, tmp_path, services):
    path = tmp_path / "compose.test.yml"
    path.write_text(json.dumps({"services": services}))     # JSON is YAML
    return lm.main.custom_loadouts.compose_catalog(tmp_path, [path.name])


@pytest.mark.parametrize("devices, gpus", [
    ([{"driver": "nvidia", "device_ids": ["1", "3"]}], ["1", "3"]),
    ([{"capabilities": ["gpu"], "device_ids": [2]}], ["2"]),
    ([{"capabilities": [["gpu", "compute"]], "device_ids": ["0"]}], ["0"]),
    ([{"driver": "nvidia", "count": "all"}], ["0", "1", "2", "3"]),
    ([{"driver": "nvidia", "count": 2}], ["0", "1"]),
    ([{"driver": "nvidia", "count": 9}], ["0", "1", "2", "3"]),
    ([{"driver": "tpu", "capabilities": ["tpu"], "device_ids": ["1"]}], []),
    (["not a mapping", {"driver": "nvidia", "device_ids": ["1"]}], ["1"]),
])
def test_gpu_reservations_are_read_from_compose(lm, tmp_path, monkeypatch, devices, gpus):
    monkeypatch.setattr(lm.main.custom_loadouts, "GPU_COUNT", 4)
    deploy = {"resources": {"reservations": {"devices": devices}}}
    catalog = _catalog(lm, tmp_path, {"model": {"deploy": deploy}, "bare": None})
    assert catalog["model"]["gpus"] == gpus
    assert catalog["bare"]["gpus"] == [] and catalog["bare"]["container_name"] == "bare"


def test_published_host_ports_are_read_from_every_form(lm, tmp_path):
    """The assistant finds the service that answers it by these (assistant.py)."""
    ports = ["8001:8000", "127.0.0.1:8002:8000", {"published": "8003", "target": 8000},
             "9000-9001:9000-9001", "7000", 7001, {"target": 7002}]
    assert _catalog(lm, tmp_path, {"s": {"ports": ports}})["s"]["host_ports"] == [
        8001, 8002, 8003, 9000]


# ── limits and incompatibility ───────────────────────────────────────────────

def _entry(*gpus):
    return {"compose_file": "compose.test.yml", "gpus": list(gpus)}


def _normalize(lm, spec, builtins=(), services=10):
    catalog = {f"s{i}": _entry("0", "1") for i in range(services)}
    spec = {"description": "d", "services": ["s0"], "vram_required_gb": 1, **spec}
    return lm.main.custom_loadouts.normalize("mine", spec, dict(builtins), catalog)


@pytest.mark.parametrize("field, accepted, refused", [
    ("description", "d" * 200, "d" * 201),
    ("services", [f"s{i}" for i in range(8)], [f"s{i}" for i in range(9)]),
    ("vram_required_gb", 48, 48.5),                 # two cards of 24 GiB
    ("vram_required_gb", 0.5, 0),
    ("exclusive_gpus", ["0"] + ["1"] * (MAX_LIST_ITEMS - 1), ["0"] + ["1"] * MAX_LIST_ITEMS),
], ids=["description", "services", "vram-capacity", "vram-zero", "exclusive-gpus"])
def test_a_limit_is_met_and_not_exceeded(lm, monkeypatch, field, accepted, refused):
    monkeypatch.setattr(lm.main.custom_loadouts, "CARD_VRAM_GB", 24)
    _normalize(lm, {field: accepted})
    with pytest.raises(lm.main.custom_loadouts.LoadoutError):
        _normalize(lm, {field: refused})


@pytest.mark.parametrize("reserves", [{"exclusive_gpus": [1]},
                                      {"gpu_assignment": {"other": [1]}}])
def test_a_builtin_on_the_same_gpu_is_incompatible(lm, reserves):
    profile, _ = _normalize(lm, {}, builtins={"taken": reserves,
                                              "elsewhere": {"exclusive_gpus": [3]}})
    assert profile["incompatible_with"] == ["taken"]


def test_two_services_on_one_gpu_are_warned_about(lm):
    _, warnings = _normalize(lm, {"services": ["s0", "s1"]})
    assert warnings and all("s0 and s1" in w for w in warnings)
    assert _normalize(lm, {})[1] == []


def test_custom_loadouts_are_incompatible_only_where_they_share_gpus(lm):
    for name, service in (("on-pair-b", "vllm-pair-b"), ("on-gpu0", "comfyui"),
                          ("on-pair-a", "vllm-pair-a")):
        assert _create(lm, name=name, services=[service],
                       vram_required_gb=10).status_code == 201
    listed = lm.client.get("/loadouts").json()
    custom = {n for n in listed if listed[n]["custom"]}
    assert {n: custom & set(listed[n]["incompatible_with"]) for n in custom} == {
        "on-pair-b": set(),                     # GPUs 1 and 2, nobody else's
        "on-gpu0": {"on-pair-a"},
        "on-pair-a": {"on-gpu0"},               # GPUs 0 and 3
    }


def test_a_loadout_without_gpus_needs_no_vram(lm):
    spec = {"description": "d", "services": ["rembg"]}
    assert lm.client.post("/loadouts", json={"name": "cpu-none", **spec}).status_code == 201
    assert lm.client.post("/loadouts", json={"name": "cpu-zero", **spec,
                                             "vram_required_gb": 0}).status_code == 201
    r = lm.client.post("/loadouts", json={"name": "cpu-five", **spec, "vram_required_gb": 5})
    assert r.status_code == 422, r.text
    assert "cpu-five" not in lm.main.load_profiles()


@pytest.mark.parametrize("accent", ["cyan", "amber", "purple"])
def test_the_chosen_accent_is_kept(lm, accent):
    assert _create(lm, accent=accent).status_code == 201
    assert lm.main.load_profiles()["pair-b-comfy"]["accent"] == accent


# ── the stored file ──────────────────────────────────────────────────────────

def test_updating_a_loadout_that_does_not_exist_creates_nothing(lm):
    r = lm.client.put("/loadouts/never-made", json=PAIR_B_COMFY)
    assert r.status_code == 404, r.text
    assert "never-made" not in lm.main.load_profiles()


@pytest.mark.parametrize("value", ["[one, two]", "one two"])
def test_a_file_whose_loadouts_are_not_a_mapping_is_left_alone(lm, value):
    path = lm.main.custom_loadouts.CUSTOM_PATH
    path.write_text(f"loadouts: {value}\n")
    assert "inference-4gpu" in lm.main.load_profiles()
    assert "(custom loadouts file)" in lm.client.get("/loadouts/catalog").json()["skipped"]
    assert _create(lm).status_code == 500
    assert path.read_text() == f"loadouts: {value}\n"


def test_two_saves_at_once_keep_both_loadouts(lm, monkeypatch):
    store = lm.main.custom_loadouts
    real_save = store._save_specs
    in_save, release, paused = threading.Event(), threading.Event(), []

    def pausing_save(specs, path):
        if not paused:
            paused.append(None)
            in_save.set()
            assert release.wait(10), "test bug: the first save was never released"
        real_save(specs, path)

    monkeypatch.setattr(store, "_save_specs", pausing_save)

    def create(name):
        store.write("create", name, PAIR_B_COMFY, lm.main.load_builtin_profiles(),
                    lm.main.secrets_api.COMPOSE_DIR, lm.main.switch_steps.MANAGED_COMPOSE_FILES)

    first = threading.Thread(target=create, args=("first-one",))
    second = threading.Thread(target=create, args=("second-one",))
    first.start()
    assert in_save.wait(10)
    second.start()
    second.join(0.5)        # it has to wait until the first has saved
    release.set()
    first.join(10)
    second.join(10)
    assert set(store.load_specs()) == {"first-one", "second-one"}


# ── a file edited by hand, and saves that must not lose anything ──────────────

_MINE = "  mine:\n    description: x\n    services: [vllm-pair-b]\n    vram_required_gb: 44\n"


def _file(lm, entries):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text("loadouts:\n" + entries)


def _skipped(lm):
    return lm.client.get("/loadouts/catalog").json()["skipped"]


def test_a_stored_entry_cannot_replace_a_built_in(lm):
    built_in = lm.main.load_profiles()["inference-4gpu"]
    _file(lm, _MINE.replace("mine:", "inference-4gpu:"))
    assert lm.main.load_profiles()["inference-4gpu"] == built_in
    assert "inference-4gpu" in _skipped(lm)


def test_a_yes_is_not_a_memory_figure(lm):
    _file(lm, _MINE.replace("44", "yes"))
    assert "mine" not in lm.main.load_profiles()
    assert "mine" in _skipped(lm)


def test_a_value_that_contains_itself_does_not_stall_the_list(lm):
    _file(lm, _MINE + "    incompatible_with: &again [*again]\n")
    found = []
    # a thread, so that a list that never ends fails the test instead of hanging it
    worker = threading.Thread(target=lambda: found.append(lm.main.load_profiles()), daemon=True)
    worker.start()
    worker.join(5)
    assert found and "inference-4gpu" in found[0] and "mine" not in found[0]


def test_a_save_keeps_the_previous_file_beside_the_new_one(lm):
    path = lm.main.custom_loadouts.CUSTOM_PATH
    assert _create(lm).status_code == 201
    before = path.read_bytes()
    assert lm.client.delete("/loadouts/pair-b-comfy").status_code == 200
    assert path.with_name(path.name + ".bak").read_bytes() == before


def test_the_first_loadout_is_saved_on_a_host_without_the_directory(lm, tmp_path, monkeypatch):
    path = tmp_path / "data" / "loadout-manager" / "custom-profiles.yaml"
    monkeypatch.setattr(lm.main.custom_loadouts, "CUSTOM_PATH", path)
    assert _create(lm).status_code == 201
    assert "pair-b-comfy" in lm.main.load_profiles()
