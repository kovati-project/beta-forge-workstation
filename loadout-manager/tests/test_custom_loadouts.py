"""Custom loadouts: created from the GUI or the assistant, stored outside the
read-only profiles.yaml, merged into load_profiles(), and run through the same
gates and switch as the built-ins. GPU fields are derived from compose."""

import pytest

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
