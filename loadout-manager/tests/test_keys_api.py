"""
API key lifecycle (TASK-113, #61): generate / list / touch / delete.

Checks that the key is returned exactly once, never stored or listed in the
clear, persisted with mode 0600, and that old plaintext stores are upgraded.

Enforcement (LOADOUT_REQUIRE_AUTH) is covered in test_api_access.py.
"""

import asyncio
import json
import os
import stat
import sys
import threading

import pytest


@pytest.fixture
def keys(lm, monkeypatch, tmp_path):
    from api import keys as keys_mod
    path = tmp_path / "loadout-manager" / "api_keys.json"
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(path))
    keys_mod.path = path
    return keys_mod


def _generate(lm, name):
    return lm.client.post("/api/keys/generate", params={"name": name})


def test_default_store_is_on_the_persisted_volume(lm):
    from api import keys as keys_mod
    if not os.getenv("API_KEYS_FILE"):
        assert keys_mod.KEYS_FILE.startswith("/data/loadout-manager/")


def test_full_cycle(lm, keys):
    r = _generate(lm, "ci-runner")
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    assert key.startswith("nk_") and len(key) > 40

    listed = lm.client.get("/api/keys").json()
    assert listed["count"] == 1
    entry = listed["keys"][0]
    assert entry["name"] == "ci-runner"
    assert entry["prefix"] == key[:10] + "..."
    assert entry["last_used"] is None
    assert key not in json.dumps(listed)

    r = lm.client.post("/api/keys/ci-runner/touch")
    assert r.status_code == 200 and r.json()["last_used"]
    assert lm.client.get("/api/keys").json()["keys"][0]["last_used"] == r.json()["last_used"]

    assert lm.client.delete("/api/keys/ci-runner").json() == {"status": "deleted", "name": "ci-runner"}
    assert lm.client.get("/api/keys").json() == {"keys": [], "count": 0}
    assert lm.client.delete("/api/keys/ci-runner").status_code == 404
    assert lm.client.post("/api/keys/ci-runner/touch").status_code == 404


def test_raw_key_is_never_stored(lm, keys):
    key = _generate(lm, "a").json()["key"]
    on_disk = keys.path.read_text()
    assert key not in on_disk
    assert key[10:] not in on_disk
    assert json.loads(on_disk)["a"]["hash"] == keys._hash(key)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_store_is_private(lm, keys):
    _generate(lm, "a")
    assert stat.S_IMODE(keys.path.stat().st_mode) == 0o600


def test_duplicate_name_is_rejected(lm, keys):
    assert _generate(lm, "dup").status_code == 200
    assert _generate(lm, "dup").status_code == 409


@pytest.mark.parametrize("name", ["", "has space", "../escape", "a/b", "-lead", "x" * 65])
def test_invalid_names_are_rejected(lm, keys, name):
    assert _generate(lm, name).status_code in (400, 404, 405, 422)
    assert lm.client.get("/api/keys").json()["count"] == 0


def test_name_with_a_trailing_newline_is_rejected(lm, keys):
    bad = _generate(lm, "has space")
    r = _generate(lm, "mine\n")
    assert r.status_code == bad.status_code == 400, r.text
    assert r.json() == bad.json()
    assert lm.client.get("/api/keys").json()["count"] == 0


def test_verify_api_key(lm, keys):
    key = _generate(lm, "svc").json()["key"]
    assert keys.verify_api_key(key) == "svc"
    assert lm.client.get("/api/keys").json()["keys"][0]["last_used"] is not None
    assert keys.verify_api_key(key[:-1] + ("A" if key[-1] != "A" else "B")) is None
    assert keys.verify_api_key("") is None
    assert keys.verify_api_key("not-a-key") is None
    lm.client.delete("/api/keys/svc")
    assert keys.verify_api_key(key) is None


def test_plaintext_store_from_old_version_is_upgraded(lm, keys):
    old_key = "nk_" + "x" * 43
    keys.path.parent.mkdir(parents=True)
    keys.path.write_text(json.dumps({"legacy": {
        "key": old_key, "created": "2026-09-01T00:00:00Z", "last_used": None}}))

    listed = lm.client.get("/api/keys").json()
    assert listed["keys"][0]["prefix"] == old_key[:10] + "..."
    stored = json.loads(keys.path.read_text())["legacy"]
    assert "key" not in stored and stored["hash"] == keys._hash(old_key)
    assert keys.verify_api_key(old_key) == "legacy"


def test_corrupt_store_is_not_listed_as_empty(lm, keys):
    keys.path.parent.mkdir(parents=True)
    keys.path.write_text("{not json")
    assert lm.client.get("/api/keys").status_code == 503
    assert keys.key_count() is None         # no key of it is accepted


# ── concurrent read-modify-write ─────────────────────────────────────────────

@pytest.mark.parametrize("other", ["generate", "delete"])
def test_overlapping_operations_do_not_lose_updates(lm, keys, monkeypatch, other):
    """A touch is paused between its load and its save; a second operation runs
    in that window. Without the store lock the touch then writes back its stale
    snapshot, losing a newly generated key or resurrecting a deleted one."""
    assert _generate(lm, "a").status_code == 200
    assert _generate(lm, "victim").status_code == 200

    real_save = keys._save_keys
    in_save, release = threading.Event(), threading.Event()
    paused = []

    def pausing_save(store):
        if threading.current_thread().name == "touch" and not paused:
            paused.append(True)
            in_save.set()
            assert release.wait(10), "test bug: touch was never released"
        real_save(store)

    monkeypatch.setattr(keys, "_save_keys", pausing_save)

    if other == "generate":
        op = lambda: asyncio.run(keys.generate_api_key("fresh"))
    else:
        op = lambda: asyncio.run(keys.delete_api_key("victim"))
    touch = threading.Thread(name="touch", target=lambda: asyncio.run(keys.touch_api_key("a")))
    second = threading.Thread(name="second", target=op)

    touch.start()
    assert in_save.wait(10)
    second.start()
    # Locked: the second operation waits here. Unlocked: it finishes (and writes)
    # while the touch still holds its stale snapshot.
    second.join(0.3)
    release.set()
    touch.join(10)
    second.join(10)
    assert not touch.is_alive() and not second.is_alive()

    stored = json.loads(keys.path.read_text())
    assert stored["a"]["last_used"] is not None
    if other == "generate":
        assert "fresh" in stored
    else:
        assert "victim" not in stored


@pytest.mark.parametrize("reader", ["verify", "list", "count"])
def test_a_read_that_writes_cannot_bring_a_deleted_key_back(lm, keys, monkeypatch, reader):
    """Verifying a key records last_used, and listing or counting upgrades old
    entries: all three save the store. A delete in that window must survive."""
    raw = _generate(lm, "a").json()["key"]
    assert _generate(lm, "victim").status_code == 200
    if reader != "verify":          # an entry to upgrade makes the read save
        stored = json.loads(keys.path.read_text())
        stored["a"]["scope"] = "vllm-embed"
        keys.path.write_text(json.dumps(stored))

    real_save = keys._save_keys
    in_save, release = threading.Event(), threading.Event()

    def pausing_save(store):
        if threading.current_thread().name == "reader":
            in_save.set()
            assert release.wait(10), "test bug: the reader was never released"
        real_save(store)

    monkeypatch.setattr(keys, "_save_keys", pausing_save)
    read = {"verify": lambda: keys.verify_api_key(raw),
            "list": lambda: asyncio.run(keys.list_api_keys()),
            "count": keys.key_count}[reader]
    first = threading.Thread(name="reader", target=read)
    delete = threading.Thread(name="delete",
                              target=lambda: asyncio.run(keys.delete_api_key("victim")))
    first.start()
    assert in_save.wait(10)
    delete.start()
    delete.join(0.3)        # it has to wait until the reader has saved
    release.set()
    first.join(10)
    delete.join(10)
    assert not first.is_alive() and not delete.is_alive()
    assert set(json.loads(keys.path.read_text())) == {"a"}


def test_every_key_in_use_gets_its_own_last_used(lm, keys):
    first, second = (_generate(lm, name).json()["key"] for name in ("first", "second"))
    assert keys.verify_api_key(first) == "first"
    assert keys.verify_api_key(second) == "second"
    stored = json.loads(keys.path.read_text())
    assert stored["first"]["last_used"] and stored["second"]["last_used"]


# ── scope (FR-02): the UI's API Keys page sends one ──────────────────────────

def test_scope_is_stored_and_listed_via_query(lm, keys):
    r = lm.client.post("/api/keys/generate", params={"name": "svc", "scope": "read-only"})
    assert r.status_code == 200 and r.json()["scope"] == "read-only"
    assert json.loads(keys.path.read_text())["svc"]["scope"] == "read-only"
    assert lm.client.get("/api/keys").json()["keys"][0]["scope"] == "read-only"


def test_ui_json_body_creates_a_key_with_its_scope(lm, keys):
    """exposeAPI.createAPIKey: POST /api/keys {name, scope}; the UI reads result.key."""
    r = lm.client.post("/api/keys", json={"name": "ui-key", "scope": "read-only"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["key"].startswith("nk_") and body["scope"] == "read-only"
    assert lm.client.get("/api/keys").json()["keys"][0]["scope"] == "read-only"
    assert body["key"] not in keys.path.read_text()


def test_scope_is_optional_and_validated(lm, keys):
    assert lm.client.post("/api/keys/generate", params={"name": "plain"}).json()["scope"] is None
    listed = lm.client.get("/api/keys").json()["keys"][0]
    assert listed["scope"] is None and listed["access"] == "admin"   # no scope = legacy = full
    assert lm.client.post("/api/keys", json={"name": "c"}).status_code == 200
    # Unknown labels are refused (a typo must not silently yield an admin key).
    for bad in ("has space", "read_only", "superuser", "x" * 70):
        r = lm.client.post("/api/keys", json={"name": "b", "scope": bad})
        assert r.status_code == 400 and "Valid scopes" in r.json()["detail"]["message"], bad
    assert lm.client.post("/api/keys", json={"name": "d", "scope": ""}).json()["scope"] is None


@pytest.mark.parametrize("scope", ["admin", "read-only"])
def test_every_scope_the_ui_offers_is_accepted_and_mapped(lm, keys, scope):
    r = lm.client.post("/api/keys", json={"name": "k", "scope": scope})
    assert r.status_code == 200, r.text
    assert r.json()["access"] == scope
    assert lm.client.get("/api/keys").json()["keys"][0]["access"] == scope


# ── retired inference labels (#214) ──────────────────────────────────────────

RETIRED = ["all-inference", "vllm-4gpu", "vllm-embed", "vllm-pair-a"]


@pytest.mark.parametrize("label", RETIRED)
def test_creating_with_a_retired_label_gives_a_read_only_key(lm, keys, label):
    for r in (lm.client.post("/api/keys/generate", params={"name": "q", "scope": label}),
              lm.client.post("/api/keys", json={"name": "j", "scope": label})):
        assert r.status_code == 200, r.text
        assert r.json()["scope"] == r.json()["access"] == "read-only"
    stored = json.loads(keys.path.read_text())
    assert [stored[n]["scope"] for n in ("q", "j")] == ["read-only", "read-only"]


def test_stored_retired_labels_are_migrated_on_load(keys):
    raws = {label: f"nk_old-{label}" for label in RETIRED}
    store = {label: {"hash": keys._hash(raw), "prefix": raw[:10], "created": "c",
                     "last_used": "u", "scope": label} for label, raw in raws.items()}
    others = {"full": "admin", "legacy": None, "ro": "read-only", "odd": "hand-edited"}
    for name, scope in others.items():
        store[name] = {"hash": name, "prefix": "p", "created": "c", "scope": scope}
    store["ancient"] = {"key": "nk_plain-text", "scope": "vllm-embed"}
    keys.path.parent.mkdir(parents=True, exist_ok=True)
    keys.path.write_text(json.dumps(store))

    for label, raw in raws.items():
        assert keys.lookup_api_key(raw, touch=False) == (label, "read-only")
    assert keys.lookup_api_key("nk_plain-text", touch=False) == ("ancient", "read-only")

    migrated = json.loads(keys.path.read_text())
    for label in RETIRED:
        assert migrated[label] == {**store[label], "scope": "read-only", "former_scope": label}
    for name in others:                       # everything else is left alone
        assert migrated[name] == store[name]
    assert "key" not in migrated["ancient"] and migrated["ancient"]["scope"] == "read-only"

    before = keys.path.stat()                 # second load: nothing left to write
    assert keys.key_count() == len(store)
    after = keys.path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_retired_label_stays_read_only_when_the_migration_cannot_be_saved(keys, monkeypatch):
    keys.path.parent.mkdir(parents=True, exist_ok=True)
    keys.path.write_text(json.dumps(
        {"e": {"hash": keys._hash("nk_e"), "scope": "vllm-embed"}}))

    def fail(store):
        raise OSError("read-only volume")
    monkeypatch.setattr(keys, "_save_keys", fail)
    assert keys.lookup_api_key("nk_e", touch=False) == ("e", "read-only")


def test_access_for_scope_defaults_and_fails_closed(keys):
    assert keys.access_for_scope(None) == "admin" and keys.access_for_scope("") == "admin"
    assert keys.access_for_scope("admin") == "admin"
    assert keys.access_for_scope("something-hand-edited") == "read-only"


def test_scope_ui_options_are_all_known(lm):
    """ui/src/utils/keyScopes.js (used by both the Expose and Admin key forms since
    #269) offers exactly the backend's scopes."""
    import re
    from pathlib import Path
    from api import keys as keys_mod
    js = Path(__file__).resolve().parents[2] / "ui/src/utils/keyScopes.js"
    ids = re.findall(r"\{ id: '([^']+)', label:", js.read_text())
    assert ids, "KEY_SCOPES list not found in keyScopes.js"
    assert sorted(ids) == sorted(keys_mod.ACCESS_FOR_SCOPE)


def test_bootstrap_refuses_to_overwrite_a_corrupt_store(lm, keys):
    """A damaged key file reads as 'no keys'; bootstrap must not replace it."""
    keys.path.parent.mkdir(parents=True, exist_ok=True)
    keys.path.write_text("{ not json")
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        keys.create_key("admin", only_if_empty=True)
    assert e.value.status_code == 409 and "refusing to overwrite" in e.value.detail
    assert keys.path.read_text() == "{ not json"
    keys.path.write_text("[]")                      # valid JSON, wrong shape
    with pytest.raises(HTTPException):
        keys.create_key("admin", only_if_empty=True)
    keys.path.write_text("{}")                      # genuinely empty store: fine
    assert keys.create_key("admin", only_if_empty=True)["name"] == "admin"
    keys.path.unlink()                              # missing file: fresh install
    assert keys.create_key("again", only_if_empty=True)["name"] == "again"


# ── verify_api_key: throttled, non-fatal last_used writes (#136) ─────────────

def _stored_key(lm, keys):
    return _generate(lm, "svc").json()["key"]


def test_verify_throttles_last_used_writes(lm, keys, monkeypatch):
    key = _stored_key(lm, keys)
    saves = []
    real_save = keys._save_keys
    monkeypatch.setattr(keys, "_save_keys", lambda s: (saves.append(1), real_save(s)))
    monkeypatch.setattr(keys, "TOUCH_INTERVAL_SECONDS", 3600.0)
    for _ in range(5):
        assert keys.verify_api_key(key) == "svc"
    assert len(saves) == 1
    assert json.loads(keys.path.read_text())["svc"]["last_used"] is not None


def test_verify_writes_again_after_the_interval(lm, keys, monkeypatch):
    key = _stored_key(lm, keys)
    monkeypatch.setattr(keys, "TOUCH_INTERVAL_SECONDS", 0.0)
    saves = []
    real_save = keys._save_keys
    monkeypatch.setattr(keys, "_save_keys", lambda s: (saves.append(1), real_save(s)))
    keys.verify_api_key(key)
    keys.verify_api_key(key)
    assert len(saves) == 2


def test_verify_survives_an_unwritable_store(lm, keys, monkeypatch):
    key = _stored_key(lm, keys)

    def readonly(store):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(keys, "_save_keys", readonly)
    assert keys.verify_api_key(key) == "svc"
    assert keys.verify_api_key("nk_wrong") is None


def test_unwritable_store_is_not_retried_on_every_request(lm, keys, monkeypatch):
    key = _stored_key(lm, keys)
    attempts = []

    def readonly(store):
        attempts.append(1)
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(keys, "_save_keys", readonly)
    monkeypatch.setattr(keys, "TOUCH_INTERVAL_SECONDS", 3600.0)
    for _ in range(4):
        assert keys.verify_api_key(key) == "svc"
    assert len(attempts) == 1


@pytest.mark.parametrize("raw,expected", [("30", 30.0), ("abc", 60.0), ("", 60.0), ("-5", 0.0)])
def test_malformed_touch_interval_does_not_crash_import(keys, monkeypatch, raw, expected):
    monkeypatch.setenv("API_KEYS_TOUCH_INTERVAL", raw)
    assert keys._touch_interval() == expected
