"""
TASK-026 / issue #16 — training-vs-inference incompatibility gate.

Key question: is `incompatible_with` ENFORCED by the backend, or only exposed as
data in GET /loadouts (for the UI to grey cards out)? It was only data (BUG-1)
and the YAML had one-way declarations (BUG-2). Both are fixed: POST /activate
and the scheduler refuse a target that is incompatible with the active profile
in either direction, and the operator must /stop first.

The VRAM gate is made irrelevant here (all GPUs fully free) so that any refusal
could only come from a compatibility check.
"""

import itertools

import pytest


def is_4xx(resp):
    return 400 <= resp.status_code < 500


def incompatible_pairs(profiles, direction="target_lists_active"):
    """(active, target) pairs the data says must not be combined."""
    pairs = []
    for a, pa in profiles.items():
        for t, pt in profiles.items():
            if a == t:
                continue
            target_lists_active = a in pt.get("incompatible_with", [])
            active_lists_target = t in pa.get("incompatible_with", [])
            if direction == "target_lists_active" and target_lists_active:
                pairs.append((a, t))
            elif direction == "either" and (target_lists_active or active_lists_target):
                pairs.append((a, t))
    return pairs


# ── The listing exposes the data (this part works) ───────────────────────────

def test_listing_exposes_incompatible_with_from_yaml(lm):
    body = lm.client.get("/loadouts").json()
    assert set(body) == set(lm.profiles)
    for name, p in lm.profiles.items():
        assert body[name]["incompatible_with"] == p.get("incompatible_with", [])
        assert body[name]["compatible_with"] == p.get("compatible_with", [])


def test_listing_marks_only_the_active_profile(lm):
    lm.make_active("training-unsloth")
    body = lm.client.get("/loadouts").json()
    assert [n for n, p in body.items() if p["active"]] == ["training-unsloth"]


# ── ...but nothing enforces it ───────────────────────────────────────────────

@pytest.mark.parametrize("active,target", [
    ("inference-4gpu", "training-lora-text"),      # inference -> training
    ("training-lora-text", "inference-4gpu"),      # training  -> inference
    ("inference-pair-a", "training-unsloth"),      # shared GPU0/GPU3
    ("training-unsloth", "inference-pair-a"),
    ("inference-huihui-fp8-dual", "training-lora-image"),
    ("training-lora-image", "inference-pair-b"),   # shared GPU1/GPU2
    ("inference-pair-a", "image-studio"),          # shared GPU0/GPU1
    ("training-unsloth", "image-studio"),          # shared GPU0
])
def test_incompatible_activation_is_refused_and_starts_nothing(lm, active, target):
    lm.make_active(active)
    r = lm.activate(target)
    assert is_4xx(r), f"{target} was accepted while {active} is active"
    assert lm.docker.writes == []
    assert lm.state["active_profile"] == active


def test_every_declared_incompatible_pair_is_refused(lm):
    pairs = incompatible_pairs(lm.profiles, "target_lists_active")
    assert len(pairs) > 40, "sanity: data should declare dozens of pairs"
    accepted = []
    for active, target in pairs:
        lm.docker.calls.clear()
        lm.make_active(active)
        if not is_4xx(lm.activate(target)):
            accepted.append((active, target))
    assert accepted == [], f"{len(accepted)}/{len(pairs)} incompatible pairs accepted"


def test_reverse_direction_of_an_asymmetric_pair_is_also_refused(lm):
    lm.make_active("inference-pair-a")
    r = lm.activate("training-lora-image")
    assert is_4xx(r)
    assert lm.docker.starts == []


def test_it_is_enough_that_the_active_profile_declares_the_pair(lm, monkeypatch):
    profiles = dict(lm.profiles)
    profiles["inference-pair-a"] = {**profiles["inference-pair-a"],
                                    "incompatible_with": ["inference-pair-b"]}
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)
    lm.make_active("inference-pair-a")
    r = lm.activate("inference-pair-b")
    assert r.status_code == 409, r.text
    assert lm.docker.writes == []


# ── Compatible combinations and same-profile activation ─────────────────────

@pytest.mark.parametrize("active,target", [
    ("inference-pair-a", "inference-pair-b"),     # GPU0/3 vs GPU1/2, listed by neither
    ("inference-pair-b", "inference-pair-a"),
    ("training-unsloth", "inference-pair-b"),     # GPU0/3 vs GPU1/2, listed by neither
])
def test_compatible_combination_is_accepted(lm, active, target):
    # Must keep passing once a gate exists: these are NOT declared incompatible
    # in either direction (checked by the next test).
    assert target not in lm.profiles[active].get("incompatible_with", [])
    lm.make_active(active)
    r = lm.activate(target)
    assert r.status_code == 200
    assert lm.state["active_profile"] == target


def test_compat_fixture_pairs_really_are_undeclared(lm):
    p = lm.profiles
    assert "inference-pair-a" not in p["inference-pair-b"].get("incompatible_with", [])
    assert "inference-pair-b" not in p["inference-pair-a"].get("incompatible_with", [])
    assert "inference-pair-b" not in p["training-unsloth"].get("incompatible_with", [])
    assert "training-unsloth" not in p["inference-pair-b"].get("incompatible_with", [])


def test_activating_the_already_active_profile_restarts_it(lm):
    """
    Characterisation. Re-activating the active profile is neither refused nor a
    no-op: it tears the stacks down and brings the same profile back up. That is
    a restart, which is a defensible reading of 'same profile'. (The VRAM gate
    no longer counts the restarting profile's own memory against it, BUG-4.)
    """
    lm.make_active("inference-pair-a")
    r = lm.activate("inference-pair-a")
    assert r.status_code == 200
    assert len(lm.docker.downs) == 3
    assert len(lm.docker.starts) == 1
    assert lm.state["active_profile"] == "inference-pair-a"


def test_no_profile_lists_itself_as_incompatible(lm):
    for name, p in lm.profiles.items():
        assert name not in p.get("incompatible_with", []), name


def test_incompatible_with_references_only_known_profiles(lm):
    known = set(lm.profiles)
    for name, p in lm.profiles.items():
        for key in ("incompatible_with", "compatible_with"):
            assert set(p.get(key, [])) <= known, (name, key)


def test_incompatible_with_is_symmetric(lm):
    asym = [(a, b) for a, b in incompatible_pairs(lm.profiles, "either")
            if not (a in lm.profiles[b].get("incompatible_with", [])
                    and b in lm.profiles[a].get("incompatible_with", []))]
    assert asym == []


# Built-in pairs that share a GPU and may still follow each other directly, with the
# GPU and the reason. A switch stops the old loadout first either way.
ALLOWED_OVERLAPS = {
    # vllm-embed is small and not in inference-pair-a's exclusive_gpus; the VRAM
    # gate counts it.
    frozenset({"inference-pair-a", "inference-pair-b"}): {"1"},
}


def _gpus(profile):
    """Every GPU the loadout uses, exclusively or not."""
    assigned = {str(g) for gpus in (profile.get("gpu_assignment") or {}).values() for g in gpus or []}
    return assigned | {str(g) for g in profile.get("exclusive_gpus") or []}


def test_every_built_in_pair_that_shares_a_gpu_declares_it(lm):
    """Custom loadouts get this automatically (api/custom_loadouts.py); the built-ins
    are written by hand, and image-studio was missing from two of them."""
    undeclared, allowed = [], {}
    for a, b in itertools.combinations(lm.profiles, 2):
        shared = _gpus(lm.profiles[a]) & _gpus(lm.profiles[b])
        declared = (b in lm.profiles[a].get("incompatible_with", []),
                    a in lm.profiles[b].get("incompatible_with", []))
        if not shared or declared == (True, True):
            continue
        if ALLOWED_OVERLAPS.get(frozenset({a, b})) == shared:
            allowed[frozenset({a, b})] = shared
        else:
            undeclared.append((a, b, sorted(shared), declared))
    assert undeclared == []
    assert allowed == ALLOWED_OVERLAPS, "an exception that is no longer needed"


def test_compatible_with_pairs_do_not_share_exclusive_gpus(lm):
    """Was BUG-2 (inference-small and image-studio, both on GPU0); that pair
    went with the Ollama-only inference-small profile."""
    clashes = []
    for a, pa in lm.profiles.items():
        for b in pa.get("compatible_with", []):
            shared = set(pa["exclusive_gpus"]) & set(lm.profiles[b]["exclusive_gpus"])
            if shared:
                clashes.append((a, b, sorted(shared)))
    assert clashes == []


def test_compatible_with_cannot_be_honoured_because_every_switch_tears_down(lm):
    """
    Semantic finding, passes today: a switch always runs `down` on all three
    managed stacks, so 'compatible_with: can run simultaneously' (plan step 06)
    is unrealisable through /activate. Activating inference-pair-b over
    training-unsloth (disjoint GPUs, declared incompatible by neither) stops
    training-unsloth; the two never co-exist.
    """
    lm.make_active("training-unsloth")
    assert lm.activate("inference-pair-b").status_code == 200
    downs_before_up = [c for c in lm.docker.downs if c.seq < lm.docker.starts[0].seq]
    assert {f for c in downs_before_up for f in c.compose_files} == {
        "compose.inference.yml", "compose.training.yml", "compose.studio.yml"}
    assert lm.state["running_services"] == lm.profiles["inference-pair-b"]["services"]


def test_idle_is_reachable_from_every_profile(lm):
    """idle is the way out of any profile, so nothing may declare it incompatible."""
    for name in lm.profiles:
        lm.docker.calls.clear()
        lm.make_active(name)
        assert lm.activate("idle").status_code == 200, name
        assert lm.state["active_profile"] == "idle"


def test_activation_after_stop_is_not_blocked_by_the_previous_profile(lm):
    lm.make_active("inference-4gpu")
    assert is_4xx(lm.activate("training-lora-text"))
    assert lm.client.post("/stop").status_code == 200
    assert lm.activate("training-lora-text").status_code == 200
    assert lm.state["active_profile"] == "training-lora-text"


def test_idle_is_reachable_when_the_active_profile_was_removed_from_yaml(lm):
    """Review item 7: an active profile missing from profiles.yaml cannot be
    checked for compatibility, so GPU profiles are refused, but idle (no
    services) is the way out and must still work."""
    lm.main.state.update(active_profile="retired-profile",
                         running_services=["old-svc"], switching=False)
    assert lm.activate("training-lora-image").status_code == 409
    assert lm.docker.writes == []
    assert lm.activate("idle").status_code == 200
    assert lm.state["active_profile"] == "idle"
