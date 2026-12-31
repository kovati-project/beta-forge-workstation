"""Temporary files left by an interrupted save are cleaned up (api/leftovers.py);
nothing else is touched."""

import asyncio
import logging
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

LM_DIR = Path(__file__).resolve().parents[1]
SCRIPTS = LM_DIR.parent / "scripts" / "lib"
SETTINGS = "LOADOUT_REQUIRE_AUTH=false\nOTHER=fake-value\n"


@pytest.fixture
def box(main_module, monkeypatch, tmp_path):
    """Every folder that is looked into, under tmp_path, and a clock to move."""
    from api import keys, leftovers, operations, rotation_times, setup, stack
    from api import secrets as secrets_api

    docker, data = tmp_path / "docker", tmp_path / "data"
    for folder in (docker / "env-pending", data / "alertmanager", data / "wireguard"):
        folder.mkdir(parents=True)
    env = docker / ".env"
    env.write_text(SETTINGS)
    monkeypatch.setattr(secrets_api, "ENV_FILE", env)
    monkeypatch.setattr(keys, "KEYS_FILE", str(data / "api_keys.json"))
    monkeypatch.setattr(rotation_times, "PATH", data / "secret_rotations.json")
    monkeypatch.setattr(stack, "PREVIOUS_IMAGES_PATH", str(data / "stack-previous-images.json"))
    monkeypatch.setattr(operations, "ALERTMANAGER_CONFIG", str(data / "alertmanager" / "alertmanager.yml"))
    monkeypatch.setattr(setup, "WIREGUARD_DIR", data / "wireguard")
    clock = [1000.0]
    monkeypatch.setattr(leftovers, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(leftovers, "_seen", {})
    monkeypatch.setattr(leftovers, "_refused", set())

    def later(seconds=leftovers.STALE_SECONDS):
        clock[0] += seconds
        leftovers.sweep()

    def files():
        return sorted(p.relative_to(tmp_path).as_posix()
                      for p in tmp_path.rglob("*") if p.is_symlink() or p.is_file())

    return SimpleNamespace(leftovers=leftovers, docker=docker, data=data, env=env, later=later,
                           files=files, keys=keys, rotation_times=rotation_times, stack=stack,
                           operations=operations, setup=setup)


def _write(path, text="left"):
    path.write_text(text)
    return path


class _Killed(BaseException):
    pass


def _interrupted(monkeypatch, save, step="replace"):
    """Run ``save`` and end it where its temporary file would get its name, with
    none of its own tidying up, as a killed process leaves it."""
    def die(*_a, **_k):
        raise _Killed

    with monkeypatch.context() as m:
        m.setattr(os, step, die)
        m.setattr(os, "unlink", lambda *_a, **_k: None)
        with pytest.raises(_Killed):
            save()


def _writers(box):
    """name -> (a save of the manager, the step it is stopped at)"""
    from api import envfile
    config = _write(box.data / "alertmanager" / "alertmanager.yml", "route: {}\n")
    return {
        "docker/.env": (lambda: envfile.set_env_values(box.env, {"OTHER": "new"}), "replace"),
        "api_keys.json": (lambda: box.keys._save_keys({}), "replace"),
        "secret_rotations.json": (lambda: box.rotation_times._write({}), "replace"),
        "stack-previous-images.json": (lambda: box.stack._write_previous({}), "replace"),
        "alertmanager.yml": (lambda: box.operations._write_atomic(str(config), "route: {}\n"), "replace"),
        "private.key": (lambda: box.setup._write_private_key(
            box.data / "wireguard" / "private.key", "fake-key"), "link"),
    }


def test_what_each_interrupted_save_leaves_is_removed(box, monkeypatch):
    writers = _writers(box)
    before = box.files()
    for name, (save, step) in writers.items():
        there = set(box.files())
        _interrupted(monkeypatch, save, step)
        assert len(set(box.files()) - there) == 1, name
    assert box.env.read_text() == SETTINGS

    box.later(0)
    box.later(box.leftovers.STALE_SECONDS - 1)
    assert len(box.files()) == len(before) + len(writers)     # not yet
    box.later(1)
    assert box.files() == before


@pytest.mark.parametrize("writer", ["manager", "host script"])
def test_after_a_kill_9_in_a_save(box, writer):
    if writer == "manager":
        command = [sys.executable, "-c",
                   "import os, sys; sys.path.insert(0, sys.argv[1])\n"
                   "from pathlib import Path\nfrom api.envfile import set_env_values\n"
                   "os.replace = lambda *a: os.kill(os.getpid(), 9)\n"
                   "set_env_values(Path(sys.argv[2]), {'OTHER': 'new'})", str(LM_DIR), str(box.env)]
    else:
        command = ["bash", "-c", 'source "$1"; mv() { kill -9 $$; }; env_file_write "$2" "A=1"',
                   "_", str(SCRIPTS / "env-file.sh"), str(box.env)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == -signal.SIGKILL, done.stderr
    left = [f for f in box.files() if ".bak-new-" in f]
    assert len(left) == 1, box.files()

    box.later(0)
    box.later()
    assert box.files() == ["docker/.env"] and box.env.read_text() == SETTINGS


def test_the_temporary_file_of_the_n8n_key_script_is_one(box):
    template = 'mktemp "$env_file.bak-n8n-XXXXXX"'
    assert template in (SCRIPTS / "n8n-key.sh").read_text()
    made = subprocess.run(["bash", "-c", f"env_file=$1; {template}", "_", str(box.env)],
                          capture_output=True, text=True, check=True).stdout.strip()
    box.later(0)
    box.later()
    assert not os.path.exists(made)


# Every name the manager, the scripts and the runbooks keep a file under, and near
# misses of the temporary names.
KEPT = [
    "docker/.env",
    "docker/.env.example",
    "docker/.env.bak-write-Ab3dE9",             # equal to docker/.env: its writers see to it
    "docker/env-pending/.env.bak-write-a1b2c3d4",
    "docker/.env.bak-kept-Ab3dE9",
    "docker/env-pending/.env.bak-kept-a1b2c3d4",
    "docker/.env.bak-host",
    "docker/.env.bak-20261201-101112",
    "docker/.env.bak-20261201-101112-4242",
    "docker/.env.bak-20261201-101112-write-Ab3dE9",
    "docker/.env.bak-damaged-20261201-101112",
    "docker/.env.bak-before-restore-20261201-101112",
    "docker/.env.bak-encoding-20261201-101112",
    "docker/.env.bak-converted",
    "docker/.env.bak-new-",
    "docker/.env.bak-new-abc",
    "docker/.env.bak-new-Ab3dE9.bak",
    "docker/.env.bak-new-my-notes",
    "docker/.env.bak-n8n-20261201",
    "docker/x.env.bak-new-Ab3dE9",
    "docker/sedAb3dE9",
    "docker/env-pending/.gitkeep",
    "docker/env-pending/.env.bak-new-Ab3dE9",   # no writer puts mktemp's or n8n's there
    "docker/env-pending/.env.bak-n8n-Ab3dE9",
    "data/api_keys.json",
    "data/api_keys.json.damaged",
    "data/.api_keys.notes",
    "data/.api_keys.a1b2c3d4.json",
    "data/custom-profiles.yaml.bak",
    "data/custom-profiles.yaml.tmp",            # the next save takes it over
    "data/state.json.tmp",
    "data/assistant.json.v1.bak",
    "data/.secret-rotations-a1b2c3d4",
    "data/alertmanager/alertmanager.yml",
    "data/wireguard/private.key",
    "data/.env.bak-new-a1b2c3d4",               # a name of another folder
    "docker/.api_keys.a1b2c3d4",
]


def test_nothing_that_is_kept_is_removed(box):
    for name in KEPT:
        _write(box.env.parent.parent / name,
               SETTINGS if name == "docker/.env" or ".bak-write-" in name else "kept")
    box.later(0)
    box.later()
    assert box.files() == sorted(KEPT)


def _unfinished_beside(box):
    _write(box.docker / ".env.bak-write-Ab3dE9", "OTHER=not-yet\n")


def _unfinished_in_pending(box):
    _write(box.docker / "env-pending" / ".env.bak-write-a1b2c3d4", "OTHER=not-yet\n")


@pytest.mark.parametrize("trouble", [
    _unfinished_beside, _unfinished_in_pending,
    lambda box: box.env.unlink(),
    lambda box: box.env.write_text(""),
], ids=["unfinished write", "the manager's unfinished write", "no docker/.env", "empty docker/.env"])
def test_nothing_beside_docker_env_is_removed_while_it_is_not_settled(box, trouble):
    beside = _write(box.docker / ".env.bak-new-Ab3dE9")
    pending = _write(box.docker / "env-pending" / ".env.bak-new-a1b2c3d4")
    data = _write(box.data / ".api_keys.a1b2c3d4")
    trouble(box)
    box.later(0)
    box.later()
    assert beside.exists() and pending.exists() and not data.exists()

    # once it is resolved they are looked at afresh
    box.env.write_text(SETTINGS)
    for copy in box.docker.rglob(".env.bak-write-*"):
        copy.unlink()
    box.later(0)
    assert beside.exists() and pending.exists()
    box.later()
    assert not beside.exists() and not pending.exists()


@pytest.mark.parametrize("mtime", [0, 4_000_000_000], ids=["long ago", "far ahead"])
def test_the_date_of_a_file_plays_no_part(box, mtime):
    left = _write(box.docker / "env-pending" / ".env.bak-new-a1b2c3d4")
    os.utime(left, (mtime, mtime))
    box.later(0)
    box.later(box.leftovers.STALE_SECONDS - 1)
    assert left.exists()
    box.later(1)
    assert not left.exists()


def test_a_file_that_changes_is_not_removed(box):
    live = _write(box.docker / "env-pending" / ".env.bak-new-a1b2c3d4", "a")
    box.later(0)
    for text in ("ab", "abc"):
        live.write_text(text)
        box.later()
        assert live.exists()
    box.later()
    assert not live.exists()


def test_only_regular_files_and_no_links(box, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = _write(outside / "target")
    elsewhere = _write(outside / ".env.bak-new-a1b2c3d4")
    (box.docker / ".env.bak-new-Ab3dE9").symlink_to(target)
    (box.docker / ".env.bak-new-Cd4eF0").symlink_to("nowhere")
    (box.docker / ".env.bak-new-Ef5gH1").mkdir()
    (box.docker / "env-pending").rmdir()
    (box.docker / "env-pending").symlink_to(outside)
    before = box.files()
    box.later(0)
    box.later()
    assert box.files() == before and target.exists() and elsewhere.exists()
    assert (box.docker / ".env.bak-new-Ef5gH1").is_dir()


def test_a_file_that_cannot_be_removed_is_said_once(box, monkeypatch, caplog):
    stuck = _write(box.docker / ".env.bak-new-Ab3dE9", "content-marker-7d1")
    other = _write(box.data / ".api_keys.a1b2c3d4")
    real = os.unlink

    def unlink(path, *a, **kw):
        if str(path) == str(stuck):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **kw)

    monkeypatch.setattr(os, "unlink", unlink)
    with caplog.at_level(logging.WARNING):
        box.later(0)
        for _ in range(3):
            box.later()
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == [f"Cannot remove a temporary file left by an interrupted save: "
                        f"{stuck} (PermissionError)"]
    assert "content-marker" not in caplog.text
    assert stuck.exists() and not other.exists()


def test_a_folder_that_cannot_be_listed_does_not_stop_the_others(box, monkeypatch, caplog):
    kept = _write(box.data / ".api_keys.a1b2c3d4")
    gone = _write(box.docker / ".env.bak-new-Ab3dE9")
    real = os.listdir

    def listdir(path="."):
        if str(path) == str(box.data):
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    with caplog.at_level(logging.WARNING):
        box.later(0)
        box.later()
    assert kept.exists() and not gone.exists()
    assert "Cannot look for temporary files" in caplog.text


def test_it_runs_beside_the_start_and_goes_on_after_a_failure(main_module, monkeypatch, caplog):
    from api import leftovers

    passes = []

    def sweep():
        passes.append(1)
        raise OSError("content-marker-7d1")

    monkeypatch.setattr(leftovers, "sweep", sweep)
    monkeypatch.setattr(leftovers, "STALE_SECONDS", -0.99)    # the pause: 10 ms
    handlers = {f.__name__: f for f in (*main_module.app.router.on_startup,
                                        *main_module.app.router.on_shutdown)}

    async def run():
        await handlers["_start_leftover_cleanup"]()
        assert passes == []         # the start did not wait for it
        for _ in range(200):
            if len(passes) > 1:
                break
            await asyncio.sleep(0.01)
        await handlers["_stop_leftover_cleanup"]()
        assert leftovers._task.cancelled()

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    assert len(passes) > 1
    assert "OSError" in caplog.text and "content-marker" not in caplog.text


def test_what_is_there_at_the_start_is_gone_at_the_next_look(box, monkeypatch):
    """The loop itself, with its pauses passing on the same clock."""
    left = _write(box.docker / "env-pending" / ".env.bak-new-a1b2c3d4")
    leftovers, clock = box.leftovers, box.leftovers.time
    there_after_pause = []
    now = [clock.monotonic()]
    monkeypatch.setattr(leftovers, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def pause(seconds):
        there_after_pause.append(left.exists())
        if len(there_after_pause) > 1:
            raise asyncio.CancelledError
        now[0] += seconds - 0.001           # a timer may fire a hair early

    monkeypatch.setattr(leftovers, "asyncio", SimpleNamespace(
        sleep=pause, to_thread=asyncio.to_thread))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(leftovers._run())
    assert there_after_pause == [True, False]
