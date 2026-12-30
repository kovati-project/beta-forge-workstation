"""
When each platform secret was last rotated (#580): GET /api/secrets gives the
time of the last rotation through the API, kept in api/rotation_times.py's file.

Only a rotation that changed the value counts; a refused, failed or rolled back
one leaves the record alone. A key without a record is "not_recorded", never
"never rotated". psql and docker compose go to FakeExec, as in
test_secrets_api.py.
"""

import hashlib
import importlib.util
import json
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ENV_SAMPLE

OLD = {"at": "2026-01-02T03:04:05Z", "all_services_recreated": True}
INCOMPLETE = {**OLD, "all_services_recreated": False}


@pytest.fixture
def rot(api, monkeypatch, tmp_path):
    """``api`` with the .env sample, running database containers and the
    rotation times in a file of its own (``rot.times``)."""
    from api import rotation_times

    api.env_file.write_text(ENV_SAMPLE)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.times = tmp_path / "data" / "loadout-manager" / "secret_rotations.json"
    monkeypatch.setattr(rotation_times, "PATH", api.times)
    api.rotation_times = rotation_times
    return api


def _listed(rot):
    r = rot.client.get("/api/secrets")
    assert r.status_code == 200
    return {s["key"]: s for s in r.json()["secrets"]}


def _shown(rot, key):
    s = _listed(rot)[key]
    return s["last_rotated"], s["rotation_record"], s["all_services_recreated"]


def _stored(rot):
    return json.loads(rot.times.read_text()) if rot.times.exists() else {}


def _seed_record(rot, *keys, record=OLD):
    rot.times.parent.mkdir(parents=True, exist_ok=True)
    rot.times.write_text(json.dumps({k: record for k in keys}))


def _fail_write(monkeypatch, rot, nth):
    """The ``nth`` write of the times file (1-based) finds the disk full."""
    real, writes = os.replace, []

    def replace(src, dst):
        if str(dst) == str(rot.times):
            writes.append(dst)
            if len(writes) == nth:
                raise OSError(28, "No space left on device")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)


def _env(rot):
    return dict(line.split("=", 1) for line in rot.env_file.read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def _compose(*words, service):
    return lambda a: all(w in a for w in words) and a[-1] == service


def _psql(a):
    return a[:2] == ["docker", "exec"] and "psql" in a


def _rotate(rot, key):
    r = rot.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 200, r.text
    return r.json()


def _is_recent(stamp, since):
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp), stamp
    at = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return since - timedelta(seconds=1) <= at <= datetime.now(timezone.utc)


# ── not recorded ────────────────────────────────────────────────────────────

def test_without_a_record_a_secret_is_not_recorded_and_never_says_never(rot):
    """Also for one that cannot be rotated here: it may have been, by hand."""
    for s in _listed(rot).values():
        assert (s["last_rotated"], s["rotation_record"], s["all_services_recreated"]) == (
            None, "not_recorded", None), s["key"]
    assert "never" not in json.dumps(
        [{k: v for k, v in s.items() if k != "note"} for s in _listed(rot).values()]).lower()
    assert not rot.times.exists()        # listing records nothing


def test_the_env_file_having_changed_is_not_a_rotation(rot):
    rot.env_file.write_text(ENV_SAMPLE.replace("minio-old", "changed-by-hand"))
    assert _shown(rot, "MINIO_ROOT_PASSWORD") == (None, "not_recorded", None)


# ── success ─────────────────────────────────────────────────────────────────

def test_a_rotation_is_recorded_for_its_key_only(rot):
    since = datetime.now(timezone.utc)
    assert _rotate(rot, "MINIO_ROOT_PASSWORD")["status"] == "rotated"
    at, record, complete = _shown(rot, "MINIO_ROOT_PASSWORD")
    assert _is_recent(at, since) and (record, complete) == ("recorded", True)
    assert list(_stored(rot)) == ["MINIO_ROOT_PASSWORD"]
    assert _shown(rot, "LANGFUSE_NEXTAUTH_SECRET") == (None, "not_recorded", None)


def test_a_later_rotation_replaces_the_time_and_keeps_the_others(rot):
    _seed_record(rot, "MINIO_ROOT_PASSWORD", "WEBUI_SECRET_KEY")
    since = datetime.now(timezone.utc)
    _rotate(rot, "MINIO_ROOT_PASSWORD")
    assert _is_recent(_stored(rot)["MINIO_ROOT_PASSWORD"]["at"], since)
    assert _stored(rot)["WEBUI_SECRET_KEY"] == OLD


def test_the_file_holds_times_only_no_value_or_hash(rot):
    old = _env(rot)["LANGFUSE_DB_PASSWORD"]
    _rotate(rot, "LANGFUSE_DB_PASSWORD")
    new = _env(rot)["LANGFUSE_DB_PASSWORD"]
    text = rot.times.read_text()
    for value in (old, new):
        assert value not in text
        for algorithm in ("md5", "sha1", "sha256", "sha512"):
            assert hashlib.new(algorithm, value.encode()).hexdigest()[:16] not in text
    assert set(_stored(rot)["LANGFUSE_DB_PASSWORD"]) == {"at", "all_services_recreated"}
    if os.name == "posix":
        assert rot.times.stat().st_mode & 0o777 == 0o600


def test_recorded_times_survive_a_restart(rot):
    _rotate(rot, "MINIO_ROOT_PASSWORD")
    before = _shown(rot, "MINIO_ROOT_PASSWORD")
    # a second, fresh copy of the module knows only what is on disk
    spec = importlib.util.spec_from_file_location("rotation_times_restarted",
                                                  rot.rotation_times.__file__)
    restarted = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restarted)
    restarted.PATH = rot.times
    assert restarted.load()["MINIO_ROOT_PASSWORD"]["at"] == before[0]
    # and the API serves a file an earlier process wrote
    _seed_record(rot, "WEBUI_SECRET_KEY", "MINIO_ROOT_PASSWORD")
    assert _shown(rot, "MINIO_ROOT_PASSWORD") == (OLD["at"], "recorded", True)


# ── refused, failed, rolled back ────────────────────────────────────────────

def _untouched(rot, key, post_status):
    """Rotating ``key`` answers ``post_status`` and leaves its old record."""
    _seed_record(rot, key)
    r = rot.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == post_status, r.text
    assert _stored(rot) == {key: OLD}
    return r


def test_a_failed_alter_role_is_not_recorded(rot):
    rot.exec.on(_psql, rc=1, lines=["ERROR: no"])
    _untouched(rot, "LANGFUSE_DB_PASSWORD", 502)


def test_a_rolled_back_env_write_is_not_recorded(rot, monkeypatch):
    def unwritable(path, values):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(rot.secrets, "set_env_values", unwritable)
    r = _untouched(rot, "LANGFUSE_DB_PASSWORD", 502)
    assert r.json()["detail"]["message"] == rot.secrets.ROTATION_ROLLED_BACK


def test_a_rotation_that_could_not_be_rolled_back_is_not_recorded(rot, monkeypatch):
    """It failed, so the time stays; the error says what state it left."""
    alters = []
    rot.exec.on(lambda a: _psql(a) and (alters.append(a) or len(alters) > 1),
                rc=1, lines=["ERROR: no"])

    def unwritable(path, values):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(rot.secrets, "set_env_values", unwritable)
    r = _untouched(rot, "LANGFUSE_DB_PASSWORD", 502)
    assert r.json()["detail"]["message"] == rot.secrets.ROTATION_NOT_ROLLED_BACK


def test_a_stopped_database_is_not_recorded(rot):
    rot.exec.rules.insert(0, lambda a: (0, ["false"]) if a[:3] == ["docker", "container", "inspect"]
                          else None)
    _untouched(rot, "LANGFUSE_DB_PASSWORD", 502)


def test_a_secret_that_cannot_be_rotated_is_not_recorded(rot):
    _untouched(rot, "AUTHENTIK_SECRET_KEY", 409)
    assert rot.client.post("/api/secrets/NOT_A_KEY/rotate").status_code == 400
    assert _stored(rot) == {"AUTHENTIK_SECRET_KEY": OLD}


# ── the value changed, but not every service has it ─────────────────────────

def test_a_failed_recreate_is_recorded_as_incomplete(rot):
    rot.exec.on(_compose("ps", service="langfuse"), lines=["c0ffee"])
    rot.exec.on(_compose("up", service="langfuse"), rc=1)
    since = datetime.now(timezone.utc)
    assert _rotate(rot, "LANGFUSE_NEXTAUTH_SECRET")["status"] == "partial"
    at, record, complete = _shown(rot, "LANGFUSE_NEXTAUTH_SECRET")
    assert _is_recent(at, since) and (record, complete) == ("recorded", False)


@pytest.mark.parametrize("status, complete", [
    ("recreated", True), ("not running", True), ("held back", False), ("error", False)])
def test_what_counts_as_every_service_recreated(rot, monkeypatch, status, complete):
    async def results(consumers, keys=()):
        return [{"service": service, "status": status} for _, service, _ in consumers]
    monkeypatch.setattr(rot.secrets, "recreate_consumers", results)
    _rotate(rot, "LANGFUSE_NEXTAUTH_SECRET")
    assert _shown(rot, "LANGFUSE_NEXTAUTH_SECRET")[2] is complete


def test_a_rotation_cut_off_during_the_recreate_is_recorded_as_incomplete(rot, monkeypatch):
    async def cut_off(consumers, keys=()):
        raise RuntimeError("cut off")
    monkeypatch.setattr(rot.secrets, "recreate_consumers", cut_off)
    with pytest.raises(RuntimeError, match="cut off"):
        rot.client.post("/api/secrets/LANGFUSE_NEXTAUTH_SECRET/rotate")
    assert _stored(rot)["LANGFUSE_NEXTAUTH_SECRET"]["all_services_recreated"] is False


# ── rotate-all ──────────────────────────────────────────────────────────────

def test_rotate_all_records_what_it_rotated_and_by_key_what_is_incomplete(rot, monkeypatch):
    _seed_record(rot, "LANGFUSE_DB_PASSWORD", "AUTHENTIK_SECRET_KEY")
    set_password = rot.secrets._set_role_password

    async def no_langfuse(container, user, db, role, value):
        if role == "langfuse":
            return 1, "ERROR: no"
        return await set_password(container, user, db, role, value)

    monkeypatch.setattr(rot.secrets, "_set_role_password", no_langfuse)
    rot.exec.on(_compose("ps", service="minio"), lines=["c0ffee"])
    rot.exec.on(_compose("up", service="minio"), rc=1)
    since = datetime.now(timezone.utc)
    body = rot.client.post("/api/secrets/rotate-all").json()
    assert [f["key"] for f in body["failed"]] == ["LANGFUSE_DB_PASSWORD"]
    assert "MINIO_ROOT_PASSWORD" in body["rotated"]
    stored = _stored(rot)
    assert set(stored) == set(body["rotated"]) | {"LANGFUSE_DB_PASSWORD", "AUTHENTIK_SECRET_KEY"}
    assert stored["LANGFUSE_DB_PASSWORD"] == OLD          # failed
    assert stored["AUTHENTIK_SECRET_KEY"] == OLD          # skipped
    for key in body["rotated"]:
        assert _is_recent(stored[key]["at"], since), key
        assert stored[key]["all_services_recreated"] is (key != "MINIO_ROOT_PASSWORD"), key


# ── the file itself ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("content", ["", "not json", "[1]", '{"MINIO_ROOT_PASSWORD": "then"}',
                                     '{"MINIO_ROOT_PASSWORD": {"at": 5}}', b"\xff\xfe"])
def test_an_unusable_file_records_nothing_and_is_replaced(rot, content):
    rot.times.parent.mkdir(parents=True, exist_ok=True)
    rot.times.write_bytes(content if isinstance(content, bytes) else content.encode())
    assert _shown(rot, "MINIO_ROOT_PASSWORD") == (None, "not_recorded", None)
    _rotate(rot, "MINIO_ROOT_PASSWORD")
    assert _shown(rot, "MINIO_ROOT_PASSWORD")[1] == "recorded"


def test_a_file_that_cannot_be_read_does_not_fail_the_listing_or_a_rotation(rot, caplog):
    rot.times.mkdir(parents=True)          # reading it is an OSError
    assert _shown(rot, "MINIO_ROOT_PASSWORD") == (None, "not_recorded", None)
    assert _rotate(rot, "MINIO_ROOT_PASSWORD")["status"] == "rotated"
    assert rot.times.is_dir() and "Could not record" in caplog.text


def test_a_failed_write_keeps_the_old_file_and_the_rotation_succeeds(rot, monkeypatch):
    _seed_record(rot, "MINIO_ROOT_PASSWORD")
    real = os.replace

    def no_space(src, dst):
        if str(dst) == str(rot.times):
            raise OSError(28, "No space left on device")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", no_space)
    before = _env(rot)["MINIO_ROOT_PASSWORD"]
    assert _rotate(rot, "MINIO_ROOT_PASSWORD")["status"] == "rotated"
    assert _env(rot)["MINIO_ROOT_PASSWORD"] != before
    assert _stored(rot) == {"MINIO_ROOT_PASSWORD": OLD}
    assert [p.name for p in rot.times.parent.iterdir() if p.name.endswith(".tmp")] == []


# ── only the rotation a record belongs to may complete it ───────────────────

@pytest.mark.parametrize("now", [None, OLD["at"]], ids=["later", "same second"])
def test_an_unwritten_rotation_does_not_complete_the_previous_one(rot, monkeypatch, now):
    """record_rotated cannot write, record_recreated could: the record left is
    the previous rotation's, also when both fall in the same second."""
    if now:
        class Stopped(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.strptime(OLD["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=tz)
        monkeypatch.setattr(rot.rotation_times, "datetime", Stopped)
    _seed_record(rot, "MINIO_ROOT_PASSWORD", record=INCOMPLETE)
    _fail_write(monkeypatch, rot, 1)
    assert _rotate(rot, "MINIO_ROOT_PASSWORD")["status"] == "rotated"
    assert _stored(rot) == {"MINIO_ROOT_PASSWORD": INCOMPLETE}


def test_rotate_all_completes_only_the_records_it_wrote(rot, monkeypatch):
    _seed_record(rot, *rot.secrets.MANAGED_SECRETS, record=INCOMPLETE)
    _fail_write(monkeypatch, rot, 1)       # the first key's record_rotated
    since = datetime.now(timezone.utc)
    body = rot.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "rotated"
    first, *others = body["rotated"]
    assert others
    stored = _stored(rot)
    assert stored[first] == INCOMPLETE
    for key in others:
        assert _is_recent(stored[key]["at"], since), key
        assert stored[key]["all_services_recreated"] is True, key


def test_a_record_replaced_during_the_recreate_is_left_alone(rot, monkeypatch):
    """E.g. the file restored from a backup while the services were recreated."""
    async def restored(consumers, keys=()):
        _seed_record(rot, "MINIO_ROOT_PASSWORD", record=INCOMPLETE)
        return [{"service": service, "status": "recreated"} for _, service, _ in consumers]

    monkeypatch.setattr(rot.secrets, "recreate_consumers", restored)
    _rotate(rot, "MINIO_ROOT_PASSWORD")
    assert _stored(rot) == {"MINIO_ROOT_PASSWORD": INCOMPLETE}


def test_the_new_file_is_on_disk_before_it_replaces_the_old_one(rot, monkeypatch):
    calls, fsync, replace = [], os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(("fsync", os.fstat(fd).st_ino)),
                                                 fsync(fd)))
    monkeypatch.setattr(os, "replace", lambda src, dst: (
        calls.append(("replace", os.stat(src).st_ino)) if str(dst) == str(rot.times) else None,
        replace(src, dst)))
    rot.rotation_times.record_rotated("MINIO_ROOT_PASSWORD")
    assert calls == [("fsync", rot.times.stat().st_ino), ("replace", rot.times.stat().st_ino),
                     ("fsync", rot.times.parent.stat().st_ino)]


def test_a_rotation_that_could_not_be_recorded_is_not_marked_and_does_not_fail(rot):
    """record_rotated returned None; the file may be writable again by now."""
    _seed_record(rot, "MINIO_ROOT_PASSWORD", record=INCOMPLETE)
    rot.rotation_times.record_recreated({"MINIO_ROOT_PASSWORD": None})
    assert _stored(rot) == {"MINIO_ROOT_PASSWORD": INCOMPLETE}


@pytest.mark.parametrize("at", ["\ud800", "2026-01-02T03:04:05Z\udcff"])
def test_a_time_no_answer_can_carry_is_not_recorded(rot, at):
    rot.times.parent.mkdir(parents=True, exist_ok=True)
    rot.times.write_text(json.dumps({"MINIO_ROOT_PASSWORD": {**OLD, "at": at},
                                     "LANGFUSE_NEXTAUTH_SECRET": OLD}))
    listed = _listed(rot)
    assert listed["MINIO_ROOT_PASSWORD"]["last_rotated"] is None
    assert listed["MINIO_ROOT_PASSWORD"]["rotation_record"] == "not_recorded"
    assert listed["LANGFUSE_NEXTAUTH_SECRET"]["last_rotated"] == OLD["at"]


def test_a_file_nested_too_deeply_records_nothing_and_is_left_alone(rot):
    rot.times.parent.mkdir(parents=True, exist_ok=True)
    rot.times.write_text("[" * 100_000)
    assert _shown(rot, "MINIO_ROOT_PASSWORD") == (None, "not_recorded", None)
    assert rot.rotation_times.record_rotated("MINIO_ROOT_PASSWORD") is None
    assert rot.times.read_text() == "[" * 100_000
