"""custom-profiles.yaml that was emptied, or repeats a name or a 'loadouts:'
block, loses loadouts when it is read. Before a save replaces what still holds
them, that file is kept as <name>.damaged, and the Loadout page's list of what
is left out (GET /loadouts/catalog) says so."""

import logging
import os

import pytest

SPEC = {"description": "d", "services": ["comfyui"], "vram_required_gb": 8}
PENDING = "is copied before the next save"
KEPT = "holds what a save would have lost"


def _entry(name, description="d"):
    return (f"  {name}:\n    description: {description}\n    services: [comfyui]\n"
            f"    vram_required_gb: 8\n")


def _create(lm, name):
    return lm.client.post("/loadouts", json={"name": name, **SPEC})


def _path(lm):
    return lm.main.custom_loadouts.CUSTOM_PATH


def _file(lm, suffix):
    path = _path(lm)
    return path.with_name(path.name + suffix)


def _copies(lm):
    path = _path(lm)
    return {p.name[len(path.name):]: p.read_text()
            for p in path.parent.glob(path.name + ".damaged*")}


def _catalog(lm):
    return lm.client.get("/loadouts/catalog").json()


def _note(lm, about):
    """The note that says ``about``, or "" without one."""
    return "".join(n for n in _catalog(lm)["notes"] if about in n)


def _activity(lm):
    return [e["detail"] for e in lm.client.get("/api/activity?n=50").json()["events"]]


def _emptied(lm, content=""):
    """Two loadouts saved, then the file emptied: the .bak still has the first."""
    assert _create(lm, "old-one").status_code == 201
    assert _create(lm, "old-two").status_code == 201
    previous = _file(lm, ".bak").read_text()
    assert "old-one" in previous
    _path(lm).write_text(content)
    return previous


@pytest.mark.parametrize("content", ["", " \n\n", "# Custom loadouts written by\n", "{}\n",
                                     "loadouts:\n", "null\n"])
def test_the_previous_version_of_an_emptied_file_is_kept(lm, content):
    previous = _emptied(lm, content)
    assert _create(lm, "new-one").status_code == 201
    assert _create(lm, "new-two").status_code == 201     # .bak is of the new file by now
    assert "old-one" not in _file(lm, ".bak").read_text()
    assert _copies(lm) == {".damaged": previous}


def test_an_emptied_file_is_named_before_and_after_the_save(lm, caplog):
    _emptied(lm)
    name = _path(lm).name
    assert f"{name}.bak" in _note(lm, PENDING)
    assert not _note(lm, KEPT) and not _copies(lm)       # reading changes nothing
    assert _catalog(lm)["skipped"] == {}                 # and nothing is left out
    with caplog.at_level(logging.WARNING):
        r = _create(lm, "new-one")
    assert any(f"kept as {name}.damaged" in w for w in r.json()["warnings"])
    assert f"{name}.bak is kept as {name}.damaged" in caplog.text
    assert any(f"is kept as {name}.damaged" in d for d in _activity(lm))
    assert not _note(lm, PENDING) and f"{name}.damaged" in _note(lm, KEPT)
    assert _catalog(lm)["skipped"] == {}
    # nothing was written: the note goes with the copy
    _file(lm, ".damaged").unlink()
    assert _catalog(lm)["notes"] == []


@pytest.mark.parametrize("content,said", [
    ("loadouts:\n" + _entry("twin", "FIRST") + _entry("twin", "SECOND"), "['twin']"),
    ("loadouts:\n" + _entry("one") + "loadouts:\n" + _entry("two"), "more than one 'loadouts:'"),
    ("loadouts:\n" + _entry("one") + "loadouts:\n", "more than one 'loadouts:'"),
    ("loadouts:\n  one:\n    description: a\n    description: b\n    services: [comfyui]\n"
     "    vram_required_gb: 8\n", "twice in one entry"),
    ("loadouts:\n" + _entry("one") + "dedented:\n  description: d\n", "outside 'loadouts:'"),
    # of two merge keys only the last is applied: the description is lost
    ("loadouts:\n  one: &base\n    description: d\n    services: [comfyui]\n"
     "    vram_required_gb: 8\n  two:\n    <<: {description: lost}\n    <<: *base\n",
     "twice in one entry"),
])
def test_a_file_that_is_not_read_whole_is_kept(lm, content, said):
    _path(lm).write_text(content)
    assert said.lower() in _note(lm, PENDING).lower()
    assert _catalog(lm)["skipped"] == {}
    assert _create(lm, "new-one").status_code == 201
    assert _create(lm, "new-two").status_code == 201
    assert _copies(lm) == {".damaged": content}
    assert not _note(lm, PENDING) and _note(lm, KEPT)


@pytest.mark.parametrize("change", ["put", "delete"])
def test_a_change_and_a_delete_keep_it_too(lm, change):
    content = "loadouts:\n" + _entry("twin", "FIRST") + _entry("twin", "SECOND")
    _path(lm).write_text(content)
    r = (lm.client.put("/loadouts/twin", json=SPEC) if change == "put"
         else lm.client.delete("/loadouts/twin"))
    assert r.status_code == 200, r.text
    assert any("is kept as" in w for w in r.json()["warnings"])
    assert _copies(lm) == {".damaged": content}


def test_the_previous_version_of_a_removed_file_is_kept(lm):
    previous = _emptied(lm)
    _path(lm).unlink()
    name = _path(lm).name
    assert f"is missing, but {name}.bak" in _note(lm, PENDING)
    r = _create(lm, "new-one")
    assert any(f"kept as {name}.damaged" in w for w in r.json()["warnings"])
    assert _create(lm, "new-two").status_code == 201     # .bak is of the new file by now
    assert "old-one" not in _file(lm, ".bak").read_text()
    assert _copies(lm) == {".damaged": previous}


def test_a_file_that_cannot_be_read_has_no_note(lm):
    _emptied(lm, "- not a mapping\n")
    assert _catalog(lm)["notes"] == []      # nothing is copied: saves are refused
    assert "(custom loadouts file)" in _catalog(lm)["skipped"]


def test_a_note_does_not_wait_for_the_loadout_list_to_be_read_again(lm, monkeypatch):
    """load_profiles() keeps what it read while its files are as they were, and a
    removed custom loadouts file looks as it did before the first save."""
    stale = lm.main.load_profiles()
    _emptied(lm)
    _path(lm).unlink()
    monkeypatch.setattr(lm.main, "load_profiles", lambda: stale)
    assert _note(lm, PENDING)


def test_both_faults_at_once_keep_both_files(lm):
    previous = _emptied(lm, "loadouts:\nstray: {}\n")
    assert _create(lm, "new-one").status_code == 201
    assert _copies(lm) == {".damaged": "loadouts:\nstray: {}\n", ".damaged-2": previous}


@pytest.mark.parametrize("content", [
    None,                       # first install
    "",
    "loadouts: {}\n",
    "# by hand\nloadouts:\n" + _entry("one"),
    # an anchor shared by entries, one merge key, and one with a list, lose nothing
    "loadouts:\n  one: &base\n    description: d\n    services: [comfyui]\n"
    "    vram_required_gb: 8\n  two: &more\n    <<: *base\n    description: e\n"
    "  three:\n    <<: [*more, *base]\n",
])
def test_a_file_that_is_read_whole_is_not_copied(lm, content):
    if content is not None:
        _path(lm).write_text(content)
    assert _catalog(lm)["notes"] == []
    assert _create(lm, "new-one").status_code == 201
    r = _create(lm, "new-two")
    assert r.status_code == 201 and not [w for w in r.json()["warnings"] if "kept" in w]
    assert not _copies(lm) and _catalog(lm)["notes"] == []


@pytest.mark.parametrize("previous", ["", "loadouts: {}\n", "loadouts:\n", "null\n", "{}\n"])
def test_an_emptied_file_without_a_previous_loadout_is_not_copied(lm, previous):
    _path(lm).write_text("")
    _file(lm, ".bak").write_text(previous)
    assert _catalog(lm)["notes"] == []
    assert _create(lm, "new-one").status_code == 201
    assert not _copies(lm)


def test_deleting_the_last_loadout_is_not_damage(lm):
    assert _create(lm, "one").status_code == 201
    assert lm.client.delete("/loadouts/one").status_code == 200
    assert "loadouts: {}" in _path(lm).read_text()
    assert "one" in _file(lm, ".bak").read_text()        # the .bak does hold one
    assert _catalog(lm)["notes"] == []
    assert _create(lm, "two").status_code == 201
    assert not _copies(lm)


def test_an_emptied_previous_version_that_cannot_be_parsed_is_kept(lm):
    _emptied(lm)
    _file(lm, ".bak").write_bytes(b"loadouts: [\xff")
    assert _create(lm, "new-one").status_code == 201
    assert _file(lm, ".damaged").read_bytes() == b"loadouts: [\xff"


def test_a_save_that_fails_keeps_the_file_and_tries_again_with_the_same_copy(lm, monkeypatch):
    previous = _emptied(lm)
    mod = lm.main.custom_loadouts
    real = mod.state_files.copy_durably

    def full(source, copy):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(mod.state_files, "copy_durably", full)
    for _ in range(4):      # more tries than there are names
        assert _create(lm, "new-one").status_code == 500
    assert _path(lm).read_text() == ""
    monkeypatch.setattr(mod.state_files, "copy_durably", real)
    assert _create(lm, "new-one").status_code == 201
    assert _copies(lm) == {".damaged": previous}


def test_without_a_free_name_nothing_is_saved_and_no_copy_is_replaced(lm):
    for suffix in (".damaged", ".damaged-2", ".damaged-3"):
        _file(lm, suffix).write_text(f"earlier {suffix}\n")
    content = "loadouts:\n" + _entry("twin") + _entry("twin")
    _path(lm).write_text(content)
    r = _create(lm, "new-one")
    assert r.status_code == 503
    message = r.json()["detail"]["message"]
    assert "Nothing was changed" in message
    assert "On the host, in /data/loadout-manager, move those away" in message
    assert str(_path(lm).parent) not in r.text
    assert _path(lm).read_text() == content and not _file(lm, ".bak").exists()
    assert _copies(lm) == {s: f"earlier {s}\n" for s in (".damaged", ".damaged-2", ".damaged-3")}


def test_a_copy_has_the_mode_of_what_it_holds(lm):
    _path(lm).write_text("loadouts:\n" + _entry("twin") + _entry("twin"))
    _path(lm).chmod(0o640)
    before = os.umask(0o022)
    try:
        assert _create(lm, "new-one").status_code == 201
    finally:
        os.umask(before)
    assert _file(lm, ".damaged").stat().st_mode & 0o777 == 0o640
