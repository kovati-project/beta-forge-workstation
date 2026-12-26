"""A vLLM slot link that leads nowhere is reported before the loadout starts.

vllm-pair-a, vllm-pair-b and vllm-4gpu load /models/current, current-b and large,
links in /data/models/vllm. With a broken one the container starts, so the switch
succeeds, and vLLM then exits because it finds no model.
"""

import errno
import logging
import os
from pathlib import Path

import pytest
import yaml

PAIR_A = "inference-pair-a"
REASON = ("vllm-pair-a has no model to load: the slot link 'current' {why}. "
          "Set slot pair-a under Resources > Models")
GONE = REASON.format(why="points to a directory that does not exist")
MISSING = REASON.format(why="does not exist")


def _model(path):
    path.mkdir(parents=True)
    (path / "config.json").write_text("{}")


@pytest.fixture
def slots(monkeypatch, tmp_path):
    """The vLLM model directory with a finished model, and link(slot name, target)."""
    from api import models
    root = tmp_path / "vllm"
    _model(root / "good")
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", root)

    def link(name, target):
        try:
            os.symlink(target, root / name, target_is_directory=True)
        except OSError as e:   # Windows without the symlink privilege
            pytest.skip(f"symlinks not available: {type(e).__name__}")

    link.root = root
    link.warnings = models.slot_warnings
    return link


# ── slot_warnings ────────────────────────────────────────────────────────────

def test_a_link_to_a_model_is_fine(slots):
    slots("current", "good")
    assert slots.warnings(["vllm-pair-a", "vllm-embed"]) == []


def test_a_broken_link(slots):
    slots("current", "deleted")
    assert slots.warnings(["vllm-pair-a"]) == [GONE]


def test_no_link_at_all(slots):
    assert slots.warnings(["vllm-pair-a"]) == [MISSING]


def test_each_slot_and_only_those_the_loadout_uses(slots):
    all_three = slots.warnings(["vllm-pair-a", "vllm-pair-b", "vllm-4gpu", "whisper"])
    assert [w.split("'")[1] for w in all_three] == ["current", "current-b", "large"]
    assert slots.warnings(["vllm-huihui", "vllm-embed", "comfyui"]) == []
    assert slots.warnings([]) == []


def test_an_incomplete_download(slots):
    (slots.root / "half").mkdir()
    (slots.root / "half" / ".downloading").write_text("org/half")
    slots("current", "half")
    assert slots.warnings(["vllm-pair-a"]) == [REASON.format(why="points to an incomplete download")]


def test_a_file_instead_of_a_directory(slots):
    (slots.root / "current").write_text("x")
    assert slots.warnings(["vllm-pair-a"]) == [REASON.format(why="is not a directory")]


def test_a_directory_without_a_model(slots):
    (slots.root / "current").mkdir()
    why = "points to a directory without a model (no config.json)"
    assert slots.warnings(["vllm-pair-a"]) == [REASON.format(why=why)]
    (slots.root / "current" / "params.json").write_text("{}")
    assert slots.warnings(["vllm-pair-a"]) == []


@pytest.mark.parametrize("registered", [True, False])
def test_a_model_the_vllm_container_cannot_see(slots, tmp_path, registered):
    """current -> mine -> /data/checkpoints/mine: the manager mounts that, vLLM does not."""
    _model(tmp_path / "checkpoints" / "mine")
    slots("mine", tmp_path / "checkpoints" / "mine")
    slots("current", "mine" if registered else os.path.join("..", "checkpoints", "mine"))
    [warning] = slots.warnings(["vllm-pair-a"])
    assert "which the vLLM container does not see; copy the model there" in warning


def test_the_vllm_containers_see_the_model_directory_only():
    """When #84 mounts the other roots, _leaves_model_dir has to allow them."""
    compose = Path(__file__).resolve().parents[2] / "docker" / "compose.inference.yml"
    services = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
    for name in ("vllm-pair-a", "vllm-pair-b", "vllm-4gpu"):
        mounted = [v for v in services[name]["volumes"]
                   if v.startswith(("/data/models", "/data/checkpoints")) and "hf-cache" not in v]
        assert mounted == ["/data/models/vllm:/models"], name


def _stat_fails(slots, monkeypatch, code):
    from api import models
    real, link = os.stat, slots.root / "current"

    def fake(path, *args, **kwargs):
        if path == link:
            raise OSError(code, "refused", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(models.os, "stat", fake)


def test_what_cannot_be_read_is_not_called_missing(slots, monkeypatch):
    _stat_fails(slots, monkeypatch, errno.EACCES)
    assert slots.warnings(["vllm-pair-a"]) == []


def test_a_link_loop(slots, monkeypatch):
    _stat_fails(slots, monkeypatch, errno.ELOOP)
    assert slots.warnings(["vllm-pair-a"]) == [REASON.format(why="does not lead to a directory")]


def test_no_model_directory_means_unknown(slots, monkeypatch):
    from api import models
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", slots.root / "not-mounted")
    assert slots.warnings(["vllm-pair-a"]) == []


# ── where it is said ─────────────────────────────────────────────────────────

def test_the_loadout_list_says_it_beforehand(slots, lm):
    _model(slots.root / "large")
    listed = lm.client.get("/loadouts").json()
    assert listed[PAIR_A]["model_warnings"] == [MISSING]
    assert listed["inference-4gpu"]["model_warnings"] == []
    assert listed["idle"]["model_warnings"] == []


def test_activation_goes_on_and_carries_the_warning(slots, lm, caplog):
    with caplog.at_level(logging.WARNING):
        r = lm.activate(PAIR_A)
    assert r.status_code == 200, r.text
    assert r.json()["model_warnings"] == [MISSING]
    assert r.json()["message"] == f"Switching to '{PAIR_A}'. Warning: {MISSING}"
    assert lm.state["active_profile"] == PAIR_A
    # The switch itself logs it: a scheduled one has no answer to put it in.
    assert any(MISSING in rec.getMessage() for rec in caplog.records)
    events = lm.client.get("/api/activity?n=50").json()["events"]
    assert any(PAIR_A in e["detail"] and MISSING in e["detail"] for e in events)


def test_no_warning_leaves_the_answer_as_it_was(slots, lm):
    _model(slots.root / "current")
    r = lm.activate(PAIR_A)
    assert r.json()["model_warnings"] == []
    assert r.json()["message"] == f"Switching to '{PAIR_A}'"


def test_a_failing_check_does_not_stop_a_claimed_switch(slots, lm, monkeypatch):
    """The slot is taken when the answer is built: an error there would leave the
    manager 'switching' for good."""
    monkeypatch.setattr(lm.main, "load_profiles",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert lm.main._model_warnings(PAIR_A) == []
