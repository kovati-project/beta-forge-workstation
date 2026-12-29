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
    assert r.status_code == 503
    message = r.json()["detail"]["message"]
    assert message.startswith("Nothing was changed: ") and lm.main.custom_loadouts.CUSTOM_PATH.name in message
    assert lm.main.custom_loadouts.CUSTOM_PATH.read_text() == "loadouts: [unclosed\n"


def test_unreadable_compose_files_keep_builtins_and_say_why(lm, monkeypatch, tmp_path):
    assert _post(lm).status_code == 201
    monkeypatch.setattr(lm.main.secrets_api, "COMPOSE_DIR", tmp_path / "no-compose")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200 and "idle" in r.json() and "mine" not in r.json()
    assert (lm.main.custom_loadouts.skipped()["(custom loadouts)"]
            == lm.main.custom_loadouts.UNREADABLE_COMPOSE)


def _denied(*_a, **_kw):
    raise PermissionError(13, "Permission denied", "/data/SECRET-PATH-7731")


@pytest.mark.parametrize("read, reason", [
    ("compose_catalog", "UNREADABLE_COMPOSE"), ("load_specs", "UNREADABLE_FILE")])
def test_a_save_names_the_file_that_cannot_be_read(lm, monkeypatch, caplog, read, reason):
    custom = lm.main.custom_loadouts
    assert _post(lm).status_code == 201
    before = custom.CUSTOM_PATH.read_text()
    lm.main.load_builtin_profiles()
    monkeypatch.setattr(custom, read, _denied)
    with caplog.at_level(logging.ERROR):
        r = lm.client.post("/loadouts", json={"name": "other", "description": "d", "services": ["comfyui"],
                                              "vram_required_gb": 1})
    assert (r.status_code, r.json()["detail"]["message"]) == (
        503, f"Nothing was changed: {getattr(custom, reason)}")
    assert "SECRET-PATH-7731" in caplog.text and custom.CUSTOM_PATH.read_text() == before


# ── Why a stored loadout was skipped is served: no exception text in it ──────

MARKER = "SECRET-PATH-7731"


def _skipped_served(lm):
    """What GET /loadouts/catalog serves as `skipped`, as raw text too."""
    r = lm.client.get("/loadouts/catalog")
    assert r.status_code == 200, r.text
    return r.json()["skipped"], r.text


def test_unreadable_custom_file_reason_is_fixed_and_logged(lm, monkeypatch, caplog):
    custom = lm.main.custom_loadouts

    def unreadable(path=None):
        raise ValueError(f"/{MARKER}/custom-profiles.yaml: mapping values are not allowed here")

    monkeypatch.setattr(custom, "load_specs", unreadable)
    _stored(lm, "loadouts: {}\n")      # load_profiles() caches until the file changes
    with caplog.at_level(logging.ERROR, logger=custom.__name__):
        skipped, raw = _skipped_served(lm)
    assert skipped["(custom loadouts file)"] == custom.UNREADABLE_FILE
    assert MARKER not in raw
    assert MARKER in caplog.text


def test_unparsable_custom_file_reason_names_only_the_file_and_position(lm, caplog):
    """The redacted YamlParseError (#688) is still served; the directory is not."""
    custom = lm.main.custom_loadouts
    _stored(lm, f"loadouts: [{MARKER}\n")
    with caplog.at_level(logging.ERROR, logger=custom.__name__):
        skipped, raw = _skipped_served(lm)
    why = skipped["(custom loadouts file)"]
    assert why.startswith("unreadable: ") and "custom-profiles.yaml at line" in why
    assert MARKER not in raw and str(custom.CUSTOM_PATH.parent) not in raw
    assert str(custom.CUSTOM_PATH.parent) in caplog.text


def test_unreadable_compose_reason_is_fixed_and_logged(lm, monkeypatch, caplog):
    custom = lm.main.custom_loadouts
    assert _post(lm).status_code == 201

    def broken(*a, **k):
        raise OSError(f"cannot open /{MARKER}/compose.yml")

    # GET /loadouts/catalog would answer its own fixed 503 first; ask merge() directly.
    monkeypatch.setattr(custom, "compose_catalog", broken)
    with caplog.at_level(logging.ERROR, logger=custom.__name__):
        lm.main.load_profiles()
    skipped = custom.skipped()
    assert skipped == {"(custom loadouts)": custom.UNREADABLE_COMPOSE}
    assert MARKER not in json.dumps(skipped)
    assert MARKER in caplog.text


def test_entry_that_fails_unexpectedly_has_a_fixed_reason(lm, monkeypatch, caplog):
    custom = lm.main.custom_loadouts
    _stored(lm, "loadouts:\n  broken: {description: d, services: [comfyui]}\n")

    def failing(*a, **k):
        raise RuntimeError(f"internal state at /{MARKER}")

    monkeypatch.setattr(custom, "normalize", failing)
    with caplog.at_level(logging.WARNING, logger=custom.__name__):
        skipped, raw = _skipped_served(lm)
    assert skipped == {"broken": custom.INVALID_ENTRY}
    assert MARKER not in raw
    assert MARKER in caplog.text


def test_entry_the_spec_makes_invalid_still_says_what_to_fix(lm):
    """A LoadoutError describes the stored spec, not the server: it is kept."""
    _stored(lm, "loadouts:\n  broken: {description: d, services: [no-such-service]}\n")
    skipped, _ = _skipped_served(lm)
    assert "no-such-service" in skipped["broken"]
    assert "not defined in the managed compose files" in skipped["broken"]


def test_switch_refusal_past_a_skipped_active_loadout_has_no_exception_text(
        lm, monkeypatch, caplog):
    custom = lm.main.custom_loadouts
    assert _post(lm).status_code == 201
    lm.main.state["active_profile"] = "mine"

    def failing(*a, **k):
        raise RuntimeError(f"internal state at /{MARKER}")

    monkeypatch.setattr(custom, "normalize", failing)
    _stored(lm, custom.CUSTOM_PATH.read_text() + "\n")     # a new mtime: merge again
    with caplog.at_level(logging.WARNING, logger=custom.__name__):
        lm.main.load_profiles()
    message = lm.main.activation_gates._check_incompatibility(
        "comfyui-only", {"comfyui-only": {"services": ["comfyui"]}}, lm.main.state)
    assert message is not None and custom.INVALID_ENTRY in message
    assert MARKER not in message
    assert MARKER in caplog.text


SURROGATE = "\ud800"


@pytest.mark.parametrize("over", [
    {"description": SURROGATE},
    {"name": SURROGATE},
    {"services": [SURROGATE]},
    {"incompatible_with": [SURROGATE]},
    {"accent": SURROGATE},
    {SURROGATE: 1},
], ids=["description", "name", "service", "incompatible", "accent", "key"])
def test_text_that_is_not_utf8_is_refused_before_saving(lm, over):
    """A lone surrogate was saved, and every GET /loadouts after it was a 500."""
    _refused(lm, _post(lm, **over), "UTF-8")
    assert lm.client.get("/loadouts").status_code == 200


HUGE = 10 ** 400
BAD_GPUS = [["x"], [None], [[0]], ["\u00b2"]]
BAD_GPU_IDS = ["letter", "null", "nested", "superscript"]


@pytest.mark.parametrize("gpus", BAD_GPUS, ids=BAD_GPU_IDS)
def test_bad_gpu_index_with_too_much_vram_is_a_422(lm, gpus):
    _refused(lm, _post(lm, exclusive_gpus=gpus, services=["comfyui"], vram_required_gb=60),
             "not reserved")


def test_vram_too_large_for_a_float_is_a_422(lm):
    _refused(lm, _post(lm, vram_required_gb=HUGE), "exceeds")


@pytest.mark.parametrize("name", ["mine\n", "\nmine"])
def test_name_with_a_line_break_is_refused(lm, name):
    _refused(lm, _post(lm, name=name), "name must be")


GOOD = "{description: d, services: [comfyui], vram_required_gb: 8}"
UNUSABLE = {
    "bad-gpu": "bad: {description: d, services: [comfyui], exclusive_gpus: [x], vram_required_gb: 60}",
    "huge-vram": f"bad: {{description: d, services: [comfyui], vram_required_gb: {HUGE}}}",
    "mixed-keys": "bad: {1: a, foo: b}",
    "number-name": f"123: {GOOD}",
    "null-name": f"~: {GOOD}",
    "surrogate-name": f'"\\uD800": {GOOD}',
    "surrogate-text": 'bad: {description: "\\uD800", services: [comfyui], vram_required_gb: 8}',
}


@pytest.mark.parametrize("entry", UNUSABLE.values(), ids=UNUSABLE.keys())
def test_an_unusable_entry_costs_only_itself(lm, entry):
    """Its neighbour on the same GPU stays listed, and nothing answers 500."""
    _stored(lm, f"loadouts:\n  {entry}\n  good: {GOOD}\n")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200, r.text
    assert "good" in r.json() and "idle" in r.json()
    skipped = lm.client.get("/loadouts/catalog")
    assert skipped.status_code == 200 and len(skipped.json()["skipped"]) == 1
    assert lm.client.post("/activate/idle").status_code == 200
    assert _post(lm).status_code == 201
    assert lm.client.delete("/loadouts/mine").status_code == 200


@pytest.mark.parametrize("field", ["accent", "exclusive_gpus", "nonsense"])
@pytest.mark.parametrize("depth", [40, 500, 2000])
def test_deeply_nested_spec_is_a_422(lm, field, depth):
    """A few hundred levels was a RecursionError, answered as a 500."""
    body = json.dumps({"name": "mine", **SPEC, field: None})
    body = body.replace(f'"{field}": null', f'"{field}": {"[" * depth}{"]" * depth}')
    r = lm.client.post("/loadouts", content=body, headers={"content-type": "application/json"})
    _refused(lm, r, "nested more than 32 levels deep")


def test_deeply_nested_update_leaves_the_file_alone(lm):
    assert _post(lm).status_code == 201
    path = lm.main.custom_loadouts.CUSTOM_PATH
    before = path.read_text()
    body = f'{{"accent": {"[" * 500}{"]" * 500}}}'
    r = lm.client.put("/loadouts/mine", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    assert path.read_text() == before


HEX_INT = "0x" + "f" * 5000      # past Python's int-to-text limit, which YAML hex avoids


def test_huge_integer_name_in_the_file_does_not_break_anything(lm):
    """GET /loadouts was a 500: the name could not be turned into text."""
    ref = "{services: [comfyui], incompatible_with: [mine]}"
    _stored(lm, f"loadouts:\n  ? {HEX_INT}\n  : {ref}\n  good: {GOOD}\n")
    r = lm.client.get("/loadouts")
    assert r.status_code == 200 and "good" in r.json(), r.text
    skipped = lm.client.get("/loadouts/catalog").json()["skipped"]
    assert [k[:6] for k in skipped] == ["0xffff"] and len(next(iter(skipped))) < 50
    assert _post(lm).status_code == 201
    r = lm.client.delete("/loadouts/mine")       # the huge entry refers to it
    assert r.status_code == 409 and "0xffff" in r.json()["detail"]["message"], r.text


@pytest.mark.parametrize("entry", [
    f"bad: {{description: d, services: [comfyui], vram_required_gb: {HEX_INT}}}",
    f"bad: {{description: d, services: [comfyui], vram_required_gb: -{HEX_INT}}}",
    f"? {HEX_INT}\n  : {GOOD}",
], ids=["value", "negative", "key"])
def test_huge_stored_integer_does_not_stop_a_save(lm, entry):
    """safe_dump refused it, so every create, update and delete was a 500."""
    custom = lm.main.custom_loadouts
    _stored(lm, f"loadouts:\n  {entry}\n")
    before = custom.load_specs()
    assert _post(lm).status_code == 201
    after = custom.load_specs()
    assert after.pop("mine") == SPEC and after == before
    assert lm.client.put("/loadouts/mine", json=SPEC).status_code == 200
    assert lm.client.delete("/loadouts/mine").status_code == 200
    assert custom.load_specs() == before


def test_deeply_nested_stored_entry_is_named_not_a_500(lm):
    # Deep enough that dumping recurses out, shallow enough that loading does not.
    _stored(lm, f"loadouts:\n  bad: {'[' * 400}{']' * 400}\n")
    path = lm.main.custom_loadouts.CUSTOM_PATH
    before = path.read_text()
    assert lm.client.get("/loadouts").status_code == 200
    r = _post(lm)
    assert r.status_code == 422, r.text
    assert "'bad'" in r.json()["detail"]["errors"][0]
    assert path.read_text() == before
    assert lm.client.delete("/loadouts/bad").status_code == 200
    assert _post(lm).status_code == 201


def test_self_containing_stored_value_still_saves(lm):
    """A YAML anchor loop is not depth: safe_dump writes it back as an anchor."""
    _stored(lm, "loadouts:\n  bad: &a [*a]\n")
    assert _post(lm).status_code == 201


def test_delete_names_referencing_loadouts_of_mixed_types(lm):
    assert _post(lm).status_code == 201
    path = lm.main.custom_loadouts.CUSTOM_PATH
    ref = "{services: [comfyui], incompatible_with: [mine]}"
    path.write_text(path.read_text() +
                    f'  123: {ref}\n  other: {ref}\n  "\\uD800": {ref}\n')
    r = lm.client.delete("/loadouts/mine")
    assert r.status_code == 409, r.text
    assert "123" in r.json()["detail"]["message"] and "other" in r.json()["detail"]["message"]
