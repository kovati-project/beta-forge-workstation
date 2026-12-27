"""
Per-profile `environment:` reaches `docker compose` (issue #182).

* inference-4gpu-large's TP/PP env is passed to `pull` and `up` as process env.
* Every other profile is started with no env override at all (env=None, so the
  subprocess inherits exactly what it did before this change).
* The profile schema accepts only allowlisted keys with well-formed values;
  anything else is rejected when profiles.yaml is read and, as a second check,
  again right before compose is called.

What this can NOT prove: that a real `docker compose` interpolates the values
into vllm-4gpu's command (checked by hand with `docker compose config`, see the
PR) or what a running vLLM does with them. Host validation is a
needs:profile-switch item.
"""

import asyncio
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

LARGE = "inference-4gpu-large"
LARGE_ENV = {"VLLM_TENSOR_PARALLEL_SIZE": "2", "VLLM_PIPELINE_PARALLEL_SIZE": "2"}

COMPOSE_INFERENCE = Path(__file__).resolve().parents[2] / "docker" / "compose.inference.yml"


def _with_services(profiles):
    return [n for n, p in profiles.items() if p.get("services")]


# ── passing env to compose ───────────────────────────────────────────────────

def test_large_profile_env_is_passed_to_pull_and_up(lm):
    lm.make_active("idle")
    assert lm.activate(LARGE).status_code == 200, lm.state["last_error"]
    assert lm.state["active_profile"] == LARGE

    (up,) = lm.docker.starts
    (pull,) = lm.docker.pulls
    for call in (up, pull):
        assert call.env is not None, call
        for key, value in LARGE_ENV.items():
            assert call.env[key] == value
        # The manager's own environment is inherited, plus exactly the overrides.
        assert call.env == {**os.environ, **LARGE_ENV}


def test_teardown_gets_no_profile_env(lm):
    """`down` stops whatever the outgoing profile started; it takes no overrides."""
    lm.make_active("idle")
    assert lm.activate(LARGE).status_code == 200, lm.state["last_error"]
    assert lm.docker.downs
    assert all(c.env is None for c in lm.docker.downs)


def test_profile_without_environment_passes_no_env(lm):
    profiles = lm.profiles
    # Guard the guard: the large profile is the only one that sets env.
    assert [n for n, p in profiles.items() if p.get("environment")] == [LARGE]
    targets = [n for n in _with_services(profiles) if n != LARGE]
    assert targets
    for name in targets:
        lm.docker.calls.clear()
        lm.make_active("idle")
        resp = lm.activate(name)
        assert resp.status_code == 200, (name, resp.text)
        assert lm.state["last_error"] is None, (name, lm.state["last_error"])
        assert lm.docker.starts, name
        assert [c.env for c in lm.docker.calls] == [None] * len(lm.docker.calls), name


def test_env_does_not_leak_into_the_next_profile(lm):
    lm.make_active("idle")
    assert lm.activate(LARGE).status_code == 200
    lm.docker.calls.clear()
    lm.make_active("idle")     # large is incompatible with inference-4gpu
    assert lm.activate("inference-4gpu").status_code == 200, lm.state["last_error"]
    assert lm.docker.starts
    assert all(c.env is None for c in lm.docker.calls)


def test_shipped_profile_sets_tp_pp_and_compose_reads_them(main_module):
    profiles = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "profiles.yaml").read_text())["profiles"]
    assert profiles[LARGE]["environment"] == LARGE_ENV
    compose = COMPOSE_INFERENCE.read_text()
    # Every allowlisted key must feed a ${KEY:-default} in compose, and the
    # default keeps today's 2 x 2 so profiles without env are unchanged.
    for key in main_module.PROFILE_ENV_ALLOWLIST:
        assert "${%s:-2}" % key in compose, key
    assert "--tensor-parallel-size ${VLLM_TENSOR_PARALLEL_SIZE:-2}" in compose
    assert "--pipeline-parallel-size ${VLLM_PIPELINE_PARALLEL_SIZE:-2}" in compose


# ── schema validation ────────────────────────────────────────────────────────

def test_valid_env_is_accepted_and_normalised(main_module):
    v = main_module.validate_profile_env
    assert v("p", None) == {}
    assert v("p", {}) == {}
    assert v("p", LARGE_ENV) == LARGE_ENV
    assert v("p", {"VLLM_TENSOR_PARALLEL_SIZE": 4}) == {"VLLM_TENSOR_PARALLEL_SIZE": "4"}


@pytest.mark.parametrize("key", [
    "VLLM_TAG",                      # image tag: a real compose var, not allowlisted
    "POSTGRES_PASSWORD",             # a secret compose reads from docker/.env
    "LD_PRELOAD", "PATH", "DOCKER_HOST", "COMPOSE_FILE",
    "vllm_tensor_parallel_size",     # case matters
    "VLLM_TENSOR_PARALLEL_SIZE ",    # trailing space
    "VLLM_TENSOR_PARALLEL_SIZE=2",
    "",
])
def test_unknown_keys_are_rejected(main_module, key):
    with pytest.raises(ValueError, match="not allowed"):
        main_module.validate_profile_env("p", {key: "2"})


def test_one_unknown_key_rejects_the_whole_mapping(main_module):
    with pytest.raises(ValueError, match="not allowed"):
        main_module.validate_profile_env("p", {**LARGE_ENV, "VLLM_TAG": "latest"})


@pytest.mark.parametrize("value", [
    "2 --trust-remote-code",         # extra vLLM flag through the command line
    "2\n--trust-remote-code",
    "${VLLM_TAG}", "$(id)", "`id`", "2;ls",
    "", " 2", "2 ", "0", "9", "10", "-1", "2.0", "two",
])
def test_bad_values_are_rejected(main_module, value):
    with pytest.raises(ValueError, match="does not match"):
        main_module.validate_profile_env("p", {"VLLM_TENSOR_PARALLEL_SIZE": value})


@pytest.mark.parametrize("value", [True, 2.0, None, ["2"], {"a": 2}])
def test_non_scalar_values_are_rejected(main_module, value):
    with pytest.raises(ValueError, match="string or integer"):
        main_module.validate_profile_env("p", {"VLLM_PIPELINE_PARALLEL_SIZE": value})


@pytest.mark.parametrize("raw", [["VLLM_TENSOR_PARALLEL_SIZE=2"], "VLLM_TENSOR_PARALLEL_SIZE=2", 2])
def test_environment_must_be_a_mapping(main_module, raw):
    with pytest.raises(ValueError, match="must be a mapping"):
        main_module.validate_profile_env("p", raw)


def test_non_string_key_is_rejected(main_module):
    with pytest.raises(ValueError, match="not allowed"):
        main_module.validate_profile_env("p", {2: "2"})


def _write_profiles(tmp_path, env_block):
    p = tmp_path / "profiles.yaml"
    p.write_text(
        "profiles:\n"
        "  idle:\n"
        "    services: []\n"
        "  demo:\n"
        "    services: [vllm-4gpu]\n"
        f"{env_block}")
    return p


def test_one_bad_profile_does_not_break_loading_the_others(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "CONFIG_PATH", _write_profiles(
        tmp_path, "    environment:\n      LD_PRELOAD: /tmp/x.so\n"))
    profiles = lm.main.load_profiles()             # does not raise
    assert "demo" in profiles and "idle" in profiles
    # left as written, so every later check still sees the bad key
    assert profiles["demo"]["environment"] == {"LD_PRELOAD": "/tmp/x.so"}
    with pytest.raises(ValueError, match="LD_PRELOAD"):
        lm.main.validate_profile_env("demo", profiles["demo"]["environment"])


def test_bad_profile_is_refused_on_activation_only(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "CONFIG_PATH", _write_profiles(
        tmp_path, "    environment:\n      LD_PRELOAD: /tmp/x.so\n"))
    assert lm.main.load_profiles()["idle"]
    lm.make_active("idle")
    r = lm.activate("demo")
    assert r.status_code == 409 and "LD_PRELOAD" in r.json()["detail"]["message"]
    assert lm.docker.calls == []
    assert lm.state["active_profile"] == "idle" and lm.state["switching"] is False
    assert lm.activate("idle").status_code == 200          # the rest still switch


def test_a_bad_value_in_the_file_is_refused_on_activation(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "CONFIG_PATH", _write_profiles(
        tmp_path, '    environment:\n      VLLM_TENSOR_PARALLEL_SIZE: "2 --x"\n'))
    lm.make_active("idle")
    r = lm.activate("demo")
    assert r.status_code == 409 and "VLLM_TENSOR_PARALLEL_SIZE" in r.json()["detail"]["message"]
    assert lm.docker.calls == []


def test_load_profiles_normalises_unquoted_integers(lm, monkeypatch, tmp_path):
    monkeypatch.setattr(lm.main, "CONFIG_PATH", _write_profiles(
        tmp_path, "    environment:\n      VLLM_TENSOR_PARALLEL_SIZE: 4\n"))
    assert lm.main.load_profiles()["demo"]["environment"] == {"VLLM_TENSOR_PARALLEL_SIZE": "4"}


def test_load_profiles_accepts_the_shipped_file(lm):
    # Harness() already loaded it; this keeps the failure message obvious.
    assert lm.main.load_profiles()[LARGE]["environment"] == LARGE_ENV


def test_switch_rechecks_env_before_calling_compose(lm, monkeypatch, caplog):
    """A profile dict that bypassed the gate and load_profiles() must not reach compose."""
    profiles = lm.main.load_profiles()
    profiles[LARGE]["environment"] = {"VLLM_TAG": "evil", **LARGE_ENV}
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)
    lm.make_active("idle")
    assert lm.main._claim_switch()
    asyncio.run(lm.main.do_switch(LARGE))
    assert lm.docker.calls == [], "nothing may be stopped or started"
    assert lm.state["active_profile"] == "idle" and lm.state["switching"] is False
    assert "(environment: ValueError)" in lm.state["last_error"]
    assert "VLLM_TAG" in caplog.text     # not in last_error, which is open (#434)


def test_switch_rechecks_bad_value_before_calling_compose(lm, monkeypatch, caplog):
    profiles = lm.main.load_profiles()
    profiles[LARGE]["environment"] = {"VLLM_PIPELINE_PARALLEL_SIZE": "2 --trust-remote-code"}
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)
    lm.make_active("idle")
    assert lm.main._claim_switch()
    asyncio.run(lm.main.do_switch(LARGE))
    assert lm.docker.calls == []
    assert lm.state["active_profile"] == "idle"
    assert "(environment: ValueError)" in lm.state["last_error"]
    assert re.search(r"VLLM_PIPELINE_PARALLEL_SIZE", caplog.text)


# ── the active profile's env reaches every other compose call ──────────────

def test_active_profile_env_resolves_for_the_running_profile(lm):
    lm.make_active(LARGE)
    assert lm.main.active_profile_compose_env() == {**os.environ, **LARGE_ENV}


@pytest.mark.parametrize("active", [None, "idle", "inference-4gpu"])
def test_active_profile_env_is_none_when_the_profile_sets_nothing(lm, active):
    if active:
        lm.make_active(active)
    assert lm.main.active_profile_compose_env() is None


def test_active_profile_env_is_none_not_an_error_for_a_bad_profile(lm, monkeypatch):
    profiles = lm.main.load_profiles()
    profiles[LARGE]["environment"] = {"LD_PRELOAD": "x"}
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)
    lm.make_active(LARGE)
    assert lm.main.active_profile_compose_env() is None


@pytest.mark.parametrize("state", ["running", "exited"])     # exited: recreated, not started
def test_secret_rotation_recreate_keeps_the_profile_env(api, lm, state):
    from conftest import ENV_SAMPLE
    api.env_file.write_text(ENV_SAMPLE)
    lm.make_active(LARGE)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.exec.on(lambda a: "ps" in a and state in a, lines=["abc123"])    # the consumer
    r = api.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    ups = [(argv, kw) for argv, kw in zip(api.exec.calls, api.exec.kwargs) if "up" in argv]
    assert ups, "expected a force-recreate"
    for argv, kw in ups:
        assert kw.get("env") == {**os.environ, **LARGE_ENV}, argv


def test_single_service_start_by_compose_keeps_the_profile_env(lm, api, monkeypatch):
    from api import services
    lm.make_active(LARGE)
    monkeypatch.setattr(services, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False, filters=None: [])))
    r = api.client.post("/api/services/vllm-4gpu/start")
    ups = [(a, kw) for a, kw in zip(api.exec.calls, api.exec.kwargs) if "up" in a]
    assert ups, (r.status_code, r.text)
    assert ups[0][1].get("env") == {**os.environ, **LARGE_ENV}


def test_stack_update_recreate_keeps_the_profile_env(api, lm):
    from api import stack
    lm.make_active(LARGE)
    api.exec.on(lambda a: "ps" in a and "-q" in a, lines=["abc123"])
    asyncio.run(stack._apply_service("vllm-4gpu", "compose.inference.yml"))
    (up,) = [kw for a, kw in zip(api.exec.calls, api.exec.kwargs) if "up" in a]
    assert up.get("env") == {**os.environ, **LARGE_ENV}
