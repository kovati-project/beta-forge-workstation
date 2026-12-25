"""Error paths of custom loadouts (api/custom_loadouts.py): refused specs and a
hand-edited custom-profiles.yaml. A bad request must be a 422 that saves nothing,
and a bad stored entry must never take the loadout list down with it."""

import json
import logging

import pytest

SPEC = {
    "description": "Second model on pair B plus ComfyUI on GPU0",
    "services": ["vllm-pair-b", "comfyui"],
    "vram_required_gb": 60,
}


def _post(lm, **over):
    # json.dumps, not json=: NaN and Infinity are what Starlette's parser accepts.
    return lm.client.post("/loadouts", content=json.dumps({"name": "mine", **SPEC, **over}),
                          headers={"content-type": "application/json"})


def _stored(lm, text):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(text)


def _refused(lm, r, needle):
    assert r.status_code == 422, r.text
    assert any(needle in e for e in r.json()["detail"]["errors"]), r.json()
    assert not lm.main.custom_loadouts.CUSTOM_PATH.exists()


@pytest.mark.parametrize("vram", [float("nan"), float("inf")])
def test_non_finite_vram_is_refused_and_not_saved(lm, vram):
    """NaN passed every comparison: it was saved, GET /loadouts was then a 500, and
    the VRAM gate let a loadout without vLLM start on full GPUs."""
    _refused(lm, _post(lm, vram_required_gb=vram), "vram_required_gb")
    assert lm.client.get("/loadouts").status_code == 200


def test_stored_nan_vram_is_skipped_not_served(lm):
    _stored(lm, "loadouts:\n  mine: {description: d, services: [comfyui], vram_required_gb: .nan}\n")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200 and "mine" not in r.json()
    assert "vram_required_gb" in lm.client.get("/loadouts/catalog").json()["skipped"]["mine"]


@pytest.mark.parametrize("accent", [["cyan"], {"a": 1}])
def test_unhashable_accent_is_refused(lm, accent):
    _refused(lm, _post(lm, accent=accent), "accent")


@pytest.mark.parametrize("name", [["mine"], {"a": 1}, 7])
def test_non_string_name_is_refused(lm, name):
    _refused(lm, _post(lm, name=name), "name must be")


@pytest.mark.parametrize("over, needle", [
    ({"description": "  "}, "description is required"),
    ({"description": "x" * 201}, "longer than 200"),
    ({"services": ["comfyui"] * 2}, "duplicates"),
    ({"services": [f"s{i}" for i in range(9)]}, "at most 8"),
    ({"exclusive_gpus": "0"}, "must be a list of GPU indices"),
    ({"incompatible_with": "idle"}, "must be a list of loadout names"),
])
def test_malformed_field_is_refused(lm, over, needle):
    _refused(lm, _post(lm, **over), needle)


MALFORMED = {
    "entry-is-a-string": "hello",
    "entry-is-a-list": "[1]",
    "services-is-a-number": "{services: 5}",
}


@pytest.mark.parametrize("entry", MALFORMED.values(), ids=MALFORMED.keys())
def test_malformed_stored_entry_is_skipped_and_others_still_work(lm, entry):
    """merge() is documented never to raise; one such entry made /loadouts,
    create and delete all answer 500."""
    _stored(lm, f"loadouts:\n  broken: {entry}\n")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200, r.text
    assert "idle" in r.json() and "broken" not in r.json()
    assert "broken" in lm.client.get("/loadouts/catalog").json()["skipped"]

    assert _post(lm).status_code == 201
    assert lm.client.delete("/loadouts/mine").status_code == 200
    assert lm.client.delete("/loadouts/broken").status_code == 200


@pytest.mark.parametrize("refs", ["5", "not-mine-at-all"])
def test_non_list_incompatible_with_does_not_block_a_delete(lm, refs):
    """A number made DELETE a 500; a string matched by substring and blocked it."""
    assert _post(lm).status_code == 201
    path = lm.main.custom_loadouts.CUSTOM_PATH
    path.write_text(path.read_text() +
                    f"  other: {{services: [comfyui], incompatible_with: {refs}}}\n")
    assert lm.client.delete("/loadouts/mine").status_code == 200


def test_unparsable_file_is_not_overwritten_by_a_create(lm, caplog):
    _stored(lm, "loadouts: [unclosed\n")
    with caplog.at_level(logging.ERROR):
        r = _post(lm)
    assert r.status_code == 500
    assert r.json()["detail"]["message"] == "Could not save custom loadouts; see the loadout-manager log"
    assert lm.main.custom_loadouts.CUSTOM_PATH.read_text() == "loadouts: [unclosed\n"


def test_unreadable_compose_files_keep_builtins_and_say_why(lm, monkeypatch, tmp_path):
    assert _post(lm).status_code == 201
    monkeypatch.setattr(lm.main.secrets_api, "COMPOSE_DIR", tmp_path / "no-compose")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200 and "idle" in r.json() and "mine" not in r.json()
    assert "compose files" in lm.main.custom_loadouts.skipped()["(custom loadouts)"]
