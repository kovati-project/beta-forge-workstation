"""Two tabs edit one custom loadout: a save that sends the `version` it read is
refused (409, code "changed") when the stored entry has changed since, so the
other edit is not undone. Callers that send none save as before."""

import threading

import pytest

SPEC = {"description": "first", "services": ["vllm-pair-b"], "vram_required_gb": 44}
BOTH = {"description": "first", "services": ["vllm-pair-b", "comfyui"], "vram_required_gb": 60}


def _create(lm, name="shared", **over):
    r = lm.client.post("/loadouts", json={"name": name, **SPEC, **over})
    assert r.status_code == 201, r.text


def _listed(lm, name="shared"):
    return lm.client.get("/loadouts").json()[name]


def _put(lm, body, name="shared"):
    return lm.client.put(f"/loadouts/{name}", json=body)


def _stored(lm):
    return lm.main.custom_loadouts.load_specs()


def _file(lm):
    return lm.main.custom_loadouts.CUSTOM_PATH.read_text()


def test_the_second_tab_does_not_undo_the_first(lm):
    _create(lm)
    opened = _listed(lm)["version"]          # both tabs
    assert _put(lm, {**BOTH, "version": opened}).status_code == 200
    saved = _file(lm)
    r = _put(lm, {**SPEC, "description": "tab two", "version": opened})
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "message": "'shared' has been changed since it was opened, so nothing was saved",
        "code": "changed"}
    assert _file(lm) == saved
    assert _listed(lm)["services"] == ["vllm-pair-b", "comfyui"]


def test_the_current_version_can_be_saved_over(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    assert _put(lm, {**BOTH, "version": opened}).status_code == 200
    current = _listed(lm)["version"]
    assert current != opened
    assert _put(lm, {**SPEC, "description": "tab two", "version": current}).status_code == 200
    assert _stored(lm)["shared"]["description"] == "tab two"
    assert "version" not in _stored(lm)["shared"]       # it is not part of the loadout


@pytest.mark.parametrize("sent", [{}, {"version": None}])
def test_a_save_without_a_version_is_as_before(lm, sent):
    _create(lm)
    assert _put(lm, BOTH).status_code == 200
    assert _put(lm, {**SPEC, **sent}).status_code == 200
    assert _listed(lm)["services"] == ["vllm-pair-b"]


@pytest.mark.parametrize("sent", ["", "0000000000000000", 7, ["x"], {"a": 1}])
def test_any_other_version_is_refused(lm, sent):
    _create(lm)
    before = _file(lm)
    r = _put(lm, {**BOTH, "version": sent})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "changed"
    assert _file(lm) == before


@pytest.mark.parametrize("over", [
    {"description": 'Umlaute \u00e4, a tab\t, a next-line\x85, \u2028, a "quote" # and: more'},
    {"description": "  padded  ", "vram_required_gb": 44.5, "accent": "amber"},
    {"exclusive_gpus": ["2", "1"], "incompatible_with": ["idle"]},
])
def test_the_version_holds_from_one_read_to_the_save(lm, over):
    _create(lm, **over)
    version = _listed(lm)["version"]
    lm.main._profiles_cache.clear()          # as after a restart
    assert _listed(lm)["version"] == version
    assert _put(lm, {**SPEC, **over, "version": version}).status_code == 200


def test_built_ins_have_no_version(lm):
    _create(lm)
    listed = lm.client.get("/loadouts").json()
    assert [n for n, p in listed.items() if "version" in p] == ["shared"]


def test_a_change_by_hand_or_by_the_assistant_counts(lm):
    _create(lm)
    path = lm.main.custom_loadouts.CUSTOM_PATH
    opened = _listed(lm)["version"]
    path.write_text("# a comment\n" + path.read_text())
    assert _listed(lm)["version"] == opened                      # nothing changed
    lm.main._AssistantOps().write("update", "shared", dict(BOTH))    # sends no version
    assert _put(lm, {**SPEC, "version": opened}).status_code == 409
    opened = _listed(lm)["version"]
    path.write_text(path.read_text().replace("description: first", "description: hand"))
    assert _put(lm, {**SPEC, "version": opened}).status_code == 409
    assert _stored(lm)["shared"]["description"] == "hand"


def test_the_order_of_the_keys_is_no_change(lm):
    path = lm.main.custom_loadouts.CUSTOM_PATH
    lines = ["    description: first\n", "    services: [vllm-pair-b]\n",
             "    vram_required_gb: 44\n"]
    path.write_text("loadouts:\n  shared:\n" + "".join(lines))
    opened = _listed(lm)["version"]
    path.write_text("loadouts:\n  shared:\n" + "".join(reversed(lines)))
    assert _put(lm, {**BOTH, "version": opened}).status_code == 200


def test_a_change_of_the_list_the_editor_does_not_send_counts(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    assert _put(lm, {**SPEC, "incompatible_with": ["idle"]}).status_code == 200
    assert _put(lm, {**SPEC, "version": opened}).status_code == 409
    assert _stored(lm)["shared"]["incompatible_with"] == ["idle"]


def test_another_loadout_being_saved_is_no_change(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    _create(lm, name="other", services=["comfyui"], vram_required_gb=8)
    assert _put(lm, {**BOTH, "version": opened}).status_code == 200


def test_deleted_in_the_other_tab_is_a_404_and_stays_deleted(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    assert lm.client.delete("/loadouts/shared").status_code == 200
    r = _put(lm, {**SPEC, "version": opened})
    assert r.status_code == 404
    assert "shared" not in _stored(lm)


def test_deleted_and_made_anew_under_the_name_is_a_change(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    assert lm.client.delete("/loadouts/shared").status_code == 200
    _create(lm, description="another one")
    assert _put(lm, {**SPEC, "version": opened}).status_code == 409


def test_the_conflict_is_said_before_the_fields_are_judged(lm):
    _create(lm)
    opened = _listed(lm)["version"]
    assert _put(lm, BOTH).status_code == 200
    r = _put(lm, {**SPEC, "vram_required_gb": -1, "version": opened})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "changed"


def test_of_two_saves_at_once_with_one_version_only_one_is_taken(lm, monkeypatch):
    _create(lm)
    store = lm.main.custom_loadouts
    opened = _listed(lm)["version"]
    real_save = store._save_specs
    in_save, release, paused, refused = threading.Event(), threading.Event(), [], []

    def pausing_save(specs, path):
        if not paused:
            paused.append(None)
            in_save.set()
            assert release.wait(10), "test bug: the first save was never released"
        real_save(specs, path)

    monkeypatch.setattr(store, "_save_specs", pausing_save)

    def update(spec):
        try:
            store.write("update", "shared", spec, lm.main.load_builtin_profiles(),
                        lm.main.secrets_api.COMPOSE_DIR,
                        lm.main.switch_steps.MANAGED_COMPOSE_FILES, version=opened)
        except store.Changed:
            refused.append(spec["description"])

    first = threading.Thread(target=update, args=({**BOTH, "description": "one"},))
    second = threading.Thread(target=update, args=({**SPEC, "description": "two"},))
    first.start()
    assert in_save.wait(10)
    second.start()
    second.join(0.5)        # it has to wait until the first has saved
    release.set()
    first.join(10)
    second.join(10)
    assert refused == ["two"] and _stored(lm)["shared"]["description"] == "one"
