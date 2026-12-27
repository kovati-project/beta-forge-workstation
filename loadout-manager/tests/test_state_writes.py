"""State files are on disk before they replace the old ones, so that a power cut
cannot leave an empty file, and an empty one that is read is logged."""

import errno
import logging
import os
import stat

import pytest


@pytest.fixture
def paths(lm, monkeypatch, tmp_path):
    """Every state file the app keeps, under this test's folder."""
    from api import alerts, keys, rotation_times, stack
    files = {
        "keys": tmp_path / "api_keys.json",
        "assistant": lm.main.assistant_api.CONFIG_PATH,
        "alerts": tmp_path / "alert-history.json",
        "custom loadouts": lm.main.custom_loadouts.CUSTOM_PATH,
        "schedule marks": tmp_path / "schedule-checked.json",
        "state": lm.main.STATE_PATH,
        "schedule": lm.main.SCHEDULE_PATH,
        "stack images": tmp_path / "stack-previous-images.json",
        "rotation times": tmp_path / "secret_rotations.json",
        "alert routing": tmp_path / "alertmanager.yml",
    }
    monkeypatch.setattr(keys, "KEYS_FILE", str(files["keys"]))
    monkeypatch.setattr(alerts, "ALERT_HISTORY_PATH", files["alerts"])
    monkeypatch.setattr(alerts, "_loaded", True)
    monkeypatch.setattr(stack, "PREVIOUS_IMAGES_PATH", str(files["stack images"]))
    monkeypatch.setattr(rotation_times, "PATH", files["rotation times"])
    files["alert routing"].write_text("route: {}\n")        # it is only ever replaced
    return files


def _write(lm, paths, which):
    from api import alerts, keys, operations, rotation_times, schedule_missed, stack
    path = paths[which]
    {
        "keys": lambda: keys._save_keys({}),
        "assistant": lambda: lm.main.assistant_api._write_store({"configs": {}}, path),
        "alerts": lambda: alerts._save(),
        "custom loadouts": lambda: lm.main.custom_loadouts._save_specs({}, path),
        "schedule marks": lambda: schedule_missed._write(path, (1, {})),
        "state": lambda: lm.main.save_state(),
        "schedule": lambda: lm.main.save_schedule([]),
        "stack images": lambda: stack._write_previous({}),
        "rotation times": lambda: rotation_times._write({}),
        "alert routing": lambda: operations._write_atomic(str(path), "route: {}\n"),
    }[which]()


FILES = ["keys", "assistant", "alerts", "custom loadouts", "schedule marks", "state",
         "schedule", "stack images", "rotation times", "alert routing"]


def _spy(monkeypatch):
    calls, fsync, replace = [], os.fsync, os.replace

    def spy_fsync(fd):
        calls.append(("fsync", os.fstat(fd).st_ino))
        fsync(fd)

    def spy_replace(src, dst):
        calls.append(("replace", os.stat(src).st_ino))
        replace(src, dst)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)
    return calls


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot open a directory to sync it")
@pytest.mark.parametrize("which", FILES)
def test_the_file_is_on_disk_before_and_after_the_rename(lm, paths, monkeypatch, which):
    calls = _spy(monkeypatch)
    _write(lm, paths, which)
    new = paths[which].stat().st_ino
    assert calls == [("fsync", new), ("replace", new),
                     ("fsync", paths[which].parent.stat().st_ino)]


def _no_space(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("step", ["fsync", "replace"])
@pytest.mark.parametrize("tmp", [None, "named"])
def test_a_failed_write_leaves_the_old_file_and_no_temp_file(monkeypatch, tmp_path, step, tmp):
    from api import state_files
    path = tmp_path / "store.json"
    path.write_text("old")
    monkeypatch.setattr(os, step, _no_space)
    with pytest.raises(OSError, match="No space left"):
        state_files.replace_durably(path, "new", tmp and tmp_path / "store.tmp")
    assert path.read_text() == "old"
    assert os.listdir(tmp_path) == ["store.json"]


def test_a_directory_that_cannot_be_synced_does_not_fail_the_write(monkeypatch, tmp_path):
    from api import state_files
    fsync = os.fsync

    def files_only(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "Invalid argument")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", files_only)
    state_files.replace_durably(tmp_path / "store.json", "new")
    assert (tmp_path / "store.json").read_text() == "new"


@pytest.fixture
def umask():
    old = os.umask(0o022)
    yield
    os.umask(old)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("which, mode", [
    ("keys", 0o600), ("assistant", 0o600), ("alerts", 0o644), ("custom loadouts", 0o644),
    ("schedule marks", 0o644), ("state", 0o644), ("schedule", 0o644),
    ("stack images", 0o600), ("rotation times", 0o600), ("alert routing", 0o640),
])
def test_each_file_keeps_its_mode(lm, paths, umask, which, mode):
    if which == "alert routing":
        paths[which].chmod(mode)
    _write(lm, paths, which)
    assert stat.S_IMODE(paths[which].stat().st_mode) == mode


@pytest.mark.parametrize("which", FILES[:-1])       # alert routing needs the file
def test_a_link_is_replaced_and_its_target_left_alone(lm, paths, symlinks, tmp_path, which):
    target = tmp_path / "elsewhere"
    target.write_text("{}")
    paths[which].unlink(missing_ok=True)
    paths[which].symlink_to(target)
    _write(lm, paths, which)
    assert not paths[which].is_symlink()
    assert target.read_text() == "{}"


def test_the_backup_of_the_custom_loadouts_is_the_file_replaced(lm, paths):
    path = paths["custom loadouts"]
    path.write_text("loadouts: {}  # before\n")
    _write(lm, paths, "custom loadouts")
    assert path.with_suffix(".yaml.bak").read_text() == "loadouts: {}  # before\n"


# ── an empty file ────────────────────────────────────────────────────────────

def _read(lm, which):
    from api import alerts, keys
    if which == "keys":
        with keys._STORE_LOCK:
            return keys._open_store()
    if which == "assistant":
        return lm.main.assistant_api.load_store()["active"]
    if which == "alerts":
        return alerts._read_file()
    if which == "custom loadouts":
        return lm.main.custom_loadouts.load_specs()
    if which == "state":
        lm.main.load_state()
        return lm.main.state["active_profile"]
    lm.main.load_schedule()
    return lm.main.schedule


@pytest.mark.parametrize("which, logger, nothing", [
    ("keys", "api.keys", {}),
    ("assistant", "api.assistant", "default"),
    ("alerts", "api.alerts", ([], False)),
    ("custom loadouts", "api.custom_loadouts", {}),
    ("state", "main", None),
    ("schedule", "main", []),
])
def test_an_empty_file_is_logged_and_read_as_before(lm, paths, caplog, which, logger, nothing):
    def warnings():
        return [r.getMessage() for r in caplog.records
                if r.name == logger and r.levelno >= logging.WARNING
                and "is empty" in r.getMessage()]

    with caplog.at_level(logging.WARNING, logger=logger):
        assert _read(lm, which) == nothing          # no file yet
        assert warnings() == []
        paths[which].write_bytes(b"")
        assert _read(lm, which) == nothing
    (line,) = warnings()
    assert str(paths[which]) in line


def test_a_custom_loadouts_file_with_only_comments_is_not_empty(lm, paths, caplog):
    paths["custom loadouts"].write_text("# none yet\n")
    with caplog.at_level(logging.WARNING, logger="api.custom_loadouts"):
        assert lm.main.custom_loadouts.load_specs() == {}
    assert not caplog.records


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "nk_made-up"}, {"X-API-Key": ""}])
def test_an_empty_key_file_does_not_open_access(lm, paths, monkeypatch, headers):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    paths["keys"].write_bytes(b"")
    assert lm.client.get("/api/keys", headers=headers).status_code == 401
