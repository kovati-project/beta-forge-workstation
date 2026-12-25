"""
A loadout switch honours DISABLED_SERVICES (follow-up to #515).

#515 made a single start refuse an opted-out service, but activating
training-lora-image still started label-studio. Every switch path (POST
/activate, the scheduler, the assistant) now leaves it out, says so, and nothing
expects it to run afterwards.

docker is FakeDocker (conftest.py); docker/.env is the per-test file.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from test_loadout_assistant import _call, _chat, _set_backend, model  # noqa: F401
from test_vram_gate import _run_one_scheduler_pass

REPO = Path(__file__).resolve().parents[2]
PROFILE = "training-lora-image"          # kohya + label-studio
REASON = ("label-studio is listed in DISABLED_SERVICES in docker/.env, "
          "so this host does not start it")


def opt_out(h, *services):
    path = h.main.secrets_api.ENV_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"DISABLED_SERVICES={' '.join(services)}\n")


def unreadable(monkeypatch):
    from api import optional_services

    def fail(path):
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(optional_services, "disabled_services", fail)


def ups(h):
    return [c.cmd[c.cmd.index("-d") + 1:] for c in h.docker.starts]


def pulled(h):
    return [a for c in h.docker.pulls for a in c.cmd[c.cmd.index("--quiet") + 1:]]


def expected_metric(h):
    text = h.client.get("/metrics").text
    return sorted(re.findall(r'^loadout_service_expected\{.*service="([^"]+)"\}', text, re.M))


def activity(h):
    return [e["detail"] for e in h.client.get("/api/activity?n=50").json()["events"]]


@pytest.fixture(autouse=True)
def fresh_feed(lm):
    from api import activity as activity_api
    activity_api.activity_log.clear()


# ── the switch ───────────────────────────────────────────────────────────────

def test_activate_leaves_the_opted_out_service_out_and_says_so(lm):
    opt_out(lm, "label-studio")

    r = lm.activate(PROFILE)

    assert r.status_code == 200, r.text
    assert r.json()["skipped_services"] == [{"service": "label-studio", "reason": REASON}]
    assert "not starting label-studio" in r.json()["message"]
    assert ups(lm) == [["kohya"]] and pulled(lm) == ["kohya"]
    assert lm.state["active_profile"] == PROFILE and lm.state["last_error"] is None
    status = lm.client.get("/status").json()
    assert status["running_services"] == ["kohya"]
    assert status["skipped_services"] == [{"service": "label-studio", "reason": REASON}]
    assert lm.ws.events[-1]["skipped_services"] == status["skipped_services"]
    assert any(PROFILE in d and REASON in d for d in activity(lm))


def test_without_an_opt_out_the_whole_loadout_starts(lm):
    r = lm.activate(PROFILE)

    assert r.json()["skipped_services"] == []
    assert r.json()["message"] == f"Switching to '{PROFILE}'"
    assert ups(lm) == [["kohya", "label-studio"]]
    assert lm.state["skipped_services"] == []
    assert not any("started without" in d for d in activity(lm))


def test_a_loadout_reduced_to_nothing_runs_no_up(lm):
    """`up -d` with no service named would start every unprofiled one, the
    opted-out label-studio included."""
    opt_out(lm, "kohya", "label-studio")

    assert lm.activate(PROFILE).status_code == 200

    assert lm.docker.starts == [] and lm.docker.pulls == []
    assert lm.state["active_profile"] == PROFILE and lm.state["running_services"] == []


def test_the_vram_gate_does_not_ask_for_room_for_an_opted_out_service(lm):
    """inference-4gpu with whisper opted out: GPU2 needs vllm-4gpu's share only."""
    profile = lm.profiles["inference-4gpu"]
    needed = lm.main._vllm_gpu_fractions(profile)[2] * 24.0
    lm.set_free([24, 24, needed, 24])
    assert lm.activate("inference-4gpu").status_code == 409

    opt_out(lm, "whisper")
    assert lm.activate("inference-4gpu").status_code == 200
    assert ups(lm) == [["vllm-4gpu", "vllm-embed"]]
    gpu2 = lm.client.get("/status").json()["gpus"][2]
    assert gpu2["active_service"] == "vllm-4gpu"


def test_stop_and_the_next_switch_clear_the_skipped_list(lm):
    opt_out(lm, "label-studio")
    lm.activate(PROFILE)

    assert lm.client.post("/stop").status_code == 200
    assert lm.state["skipped_services"] == []

    lm.activate(PROFILE)
    assert lm.activate("idle").status_code == 200
    assert lm.state["skipped_services"] == []


def test_the_skipped_list_survives_a_restart(lm):
    opt_out(lm, "label-studio")
    lm.activate(PROFILE)
    lm.state.update(active_profile=None, running_services=[], skipped_services=[])

    lm.main.load_state()

    assert lm.state["skipped_services"] == [{"service": "label-studio", "reason": REASON}]


@pytest.mark.parametrize("saved", ["label-studio", 3, ["label-studio"], None])
def test_a_malformed_saved_list_is_dropped(lm, saved):
    lm.main.STATE_PATH.write_text(json.dumps({"active_profile": PROFILE,
                                              "skipped_services": saved}))
    lm.main.load_state()

    assert lm.state["skipped_services"] == []
    assert lm.state["active_profile"] == PROFILE


@pytest.mark.anyio
async def test_rollback_does_not_start_what_was_opted_out_since(lm):
    lm.make_active(PROFILE)
    opt_out(lm, "label-studio")

    def fail_inference(c):
        if c.verb == "up" and "compose.inference.yml" in c.compose_files:
            return subprocess.CompletedProcess(c.cmd, 1, "", "boom")
    lm.docker.rules.append(fail_inference)
    lm.main._claim_switch()

    await lm.main.do_switch("inference-4gpu")

    assert ups(lm)[-1] == ["kohya"]
    assert lm.state["running_services"] == ["kohya"]
    assert lm.state["skipped_services"] == [{"service": "label-studio", "reason": REASON}]
    assert "without label-studio" in lm.state["last_error"]


# ── the other switch paths ───────────────────────────────────────────────────

@pytest.mark.anyio
async def test_scheduled_switch_leaves_it_out(lm, monkeypatch):
    opt_out(lm, "label-studio")

    await _run_one_scheduler_pass(lm, monkeypatch, PROFILE)

    assert ups(lm) == [["kohya"]]
    assert lm.state["skipped_services"][0]["service"] == "label-studio"
    assert lm.main.schedule[0]["last_status"] == "fired"
    assert any("label-studio" in d for d in activity(lm))


def test_assistant_switch_says_and_leaves_it_out(lm, model):  # noqa: F811
    _set_backend(lm, base_url="https://api.example.com/v1")
    opt_out(lm, "label-studio")
    model.script += [[_call("activate_loadout", {"name": PROFILE})], "Please confirm."]

    (prop,) = _chat(lm).json()["proposals"]
    assert "label-studio will not be started (DISABLED_SERVICES)" in prop["summary"]
    r = lm.client.post("/api/assistant/confirm", json={"id": prop["id"]})

    assert r.status_code == 200, r.text
    assert r.json()["skipped_services"] == [{"service": "label-studio", "reason": REASON}]
    assert "not starting label-studio" in r.json()["message"]
    assert ups(lm) == [["kohya"]]
    assert lm.main._AssistantOps().status()["skipped_services"] == ["label-studio"]


# ── unreadable docker/.env ───────────────────────────────────────────────────

def test_unreadable_env_refuses_a_loadout_with_an_optional_service(lm, monkeypatch):
    lm.make_active("training-unsloth")
    unreadable(monkeypatch)
    lm.client.post("/stop")
    downs = len(lm.docker.downs)

    r = lm.activate(PROFILE)

    assert r.status_code == 503, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert str(lm.main.secrets_api.ENV_FILE) not in r.text
    assert lm.docker.starts == [] and len(lm.docker.downs) == downs
    assert lm.state["switching"] is False


@pytest.mark.parametrize("name", ["inference-4gpu", "idle"])
def test_unreadable_env_still_switches_the_other_loadouts(lm, monkeypatch, name):
    unreadable(monkeypatch)

    r = lm.activate(name)

    assert r.status_code == 200, r.text
    assert r.json()["skipped_services"] == []
    assert lm.state["active_profile"] == name and lm.state["last_error"] is None


@pytest.mark.anyio
async def test_unreadable_env_refuses_the_scheduled_switch(lm, monkeypatch):
    unreadable(monkeypatch)

    await _run_one_scheduler_pass(lm, monkeypatch, PROFILE)

    assert lm.docker.writes == []
    assert "DISABLED_SERVICES" in lm.main.schedule[0]["last_error"]


@pytest.mark.anyio
async def test_env_gone_unreadable_after_the_claim_stops_before_teardown(lm, monkeypatch):
    lm.make_active("training-unsloth")
    unreadable(monkeypatch)
    lm.main._claim_switch()

    await lm.main.do_switch(PROFILE)

    assert lm.docker.writes == []
    assert lm.state["active_profile"] == "training-unsloth"
    assert "DISABLED_SERVICES" in lm.state["last_error"]


@pytest.mark.anyio
async def test_unreadable_env_rollback_leaves_the_optional_service_down(lm, monkeypatch):
    lm.make_active(PROFILE)
    unreadable(monkeypatch)

    def fail_inference(c):
        if c.verb == "up" and "compose.inference.yml" in c.compose_files:
            return subprocess.CompletedProcess(c.cmd, 1, "", "boom")
    lm.docker.rules.append(fail_inference)
    lm.main._claim_switch()

    await lm.main.do_switch("inference-4gpu")

    assert ups(lm)[-1] == ["kohya"]
    assert lm.state["active_profile"] == PROFILE
    assert "cannot be read" in lm.state["skipped_services"][0]["reason"]


# ── what is expected to run ──────────────────────────────────────────────────

def test_metrics_do_not_expect_an_opted_out_service(lm):
    lm.make_active(PROFILE)
    assert expected_metric(lm) == ["kohya", "label-studio"]

    opt_out(lm, "label-studio")          # opted out after the switch

    assert expected_metric(lm) == ["kohya"]


def test_metrics_with_an_unreadable_env_keep_what_the_switch_left_out(lm, monkeypatch):
    opt_out(lm, "label-studio")
    lm.activate(PROFILE)

    unreadable(monkeypatch)

    assert expected_metric(lm) == ["kohya"]


def test_whisper_opted_out_is_not_expected_and_voice_says_why(lm):
    from api import voice, whisper_watch
    lm.make_active("inference-4gpu")
    assert whisper_watch._expected() is True
    opt_out(lm, "whisper")

    assert whisper_watch._expected() is False
    assert "whisper" not in expected_metric(lm)
    # started with it and still running: not reported as unavailable
    assert voice.whisper_unavailable_reason() is None

    lm.state["running_services"] = ["vllm-4gpu", "vllm-embed"]
    assert "DISABLED_SERVICES" in voice.whisper_unavailable_reason()


def _ps(h, names):
    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(c.cmd, 0, "\n".join(names) + "\n", "")
    h.docker.rules.append(rule)


def test_reconcile_adopts_a_stack_started_without_the_opted_out_service(lm):
    opt_out(lm, "label-studio")
    _ps(lm, ["kohya"])

    lm.main.reconcile_state()

    assert lm.state["active_profile"] == PROFILE
    assert lm.state["running_services"] == ["kohya"]
    assert lm.state["skipped_services"] == [{"service": "label-studio", "reason": REASON}]


def test_reconcile_does_not_match_a_loadout_the_opt_out_empties(lm):
    opt_out(lm, "kohya", "label-studio")
    _ps(lm, ["vllm-4gpu", "vllm-embed"])

    lm.main.reconcile_state()

    assert lm.state["active_profile"] == "inference-4gpu"


def test_reconcile_prefers_the_loadout_that_needs_no_opt_out(lm):
    """With vllm-embed opted out, inference-4gpu and -large look the same."""
    opt_out(lm, "vllm-embed")
    _ps(lm, ["vllm-4gpu", "whisper"])

    lm.main.reconcile_state()

    assert lm.state["active_profile"] == "inference-4gpu-large"


# ── invariants ───────────────────────────────────────────────────────────────

def test_the_optional_list_is_the_scripts_list():
    from api.optional_services import OPTIONAL_SERVICES
    text = (REPO / "scripts" / "lib" / "optional-services.sh").read_text()
    listed = re.search(r'^OPTIONAL_SERVICES="([^"]*)"', text, re.M)[1]
    assert OPTIONAL_SERVICES == set(listed.split())


def test_no_loadout_service_depends_on_an_optional_one():
    """`up` starts dependencies, so leaving a service out would not be enough."""
    from api.optional_services import OPTIONAL_SERVICES
    for name in ("compose.inference.yml", "compose.training.yml", "compose.studio.yml"):
        services = yaml.safe_load((REPO / "docker" / name).read_text())["services"]
        for svc, spec in services.items():
            needs = set(spec.get("depends_on") or []) | {
                link.split(":")[0] for link in spec.get("links") or []}
            assert not needs & OPTIONAL_SERVICES, (name, svc)
