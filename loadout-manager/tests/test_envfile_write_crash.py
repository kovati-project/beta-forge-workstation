"""set_env_values keeps docker/.env recoverable: written in place (it is a
single-file bind mount), with a copy of the new content kept until it is there,
so a reader, or a restart after the process died, sees the old file, the new one,
or a pending copy. All values are fake."""

import errno
import logging
import os
import stat
from pathlib import Path

import pytest
import yaml

# `api` reads host paths when it is imported: only after conftest.py has redirected them.

REPO = Path(__file__).resolve().parents[2]

OLD = "# keep me\nA=fake-old\nPADDING=fake-padding-fake-padding\n\nB=2\n"
NEW = "# keep me\nA=fake\nPADDING=fake-padding-fake-padding\n\nB=2\n"       # shorter
LONG = OLD.replace("fake-old", "fake-new-and-longer-than-before")

not_root = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                              reason="needs file permissions that bind")


class Killed(BaseException):
    """The process dying: nothing that handles errors runs for it."""


@pytest.fixture
def envfile(main_module):
    from api import envfile
    return envfile


def _docker(tmp_path, content=OLD, pending_dir=True) -> Path:
    """docker/ as in the checkout, with the .env in it."""
    docker = tmp_path / "docker"
    docker.mkdir(exist_ok=True)
    if pending_dir:
        (docker / "env-pending").mkdir(exist_ok=True)
    path = docker / ".env"
    path.write_text(content)
    path.chmod(0o600)
    return path


def _files(path: Path):
    return sorted(p.relative_to(path.parent).as_posix()
                  for p in path.parent.rglob("*") if p.is_file())


def _recoverable(envfile, path: Path, new: str):
    """What has to hold at any moment: the old file, the new one, or a pending
    copy that has all of the new one."""
    if path.read_bytes() in (OLD.encode(), new.encode()):
        return
    pending = envfile.pending_copies(path)
    assert pending, f"{path.read_bytes()!r} and nothing says so"
    assert (path.parent.parent / pending[-1].name).read_bytes() == new.encode()


def _on_env(envfile, monkeypatch, path: Path, name: str, hook):
    """Call ``hook(real, fd, *args)`` instead of os.<name> on docker/.env itself."""
    real, inode = getattr(os, name), path.stat().st_ino

    def patched(fd, *args):
        if os.fstat(fd).st_ino == inode:
            return hook(real, fd, *args)
        return real(fd, *args)

    monkeypatch.setattr(envfile.os, name, patched)


@pytest.mark.parametrize("new", [NEW, LONG], ids=["shorter", "longer"])
@pytest.mark.parametrize("pending_dir", [True, False], ids=["env-pending", "beside"])
def test_a_reader_never_sees_part_of_a_write_that_is_not_marked(
        envfile, tmp_path, monkeypatch, new, pending_dir):
    path = _docker(tmp_path, pending_dir=pending_dir)
    value = new.split("A=")[1].split("\n")[0]
    seen = []

    def look():
        seen.append(path.read_bytes())
        _recoverable(envfile, path, new)

    def write(real, fd, data):
        look()
        written = real(fd, data[:3])        # a few bytes at a time
        look()
        return written

    def around(real, fd, *args):
        look()
        real(fd, *args)
        look()

    _on_env(envfile, monkeypatch, path, "write", write)
    for name in ("ftruncate", "fsync"):
        _on_env(envfile, monkeypatch, path, name, around)
    envfile.set_env_values(path, {"A": value})

    assert any(s not in (OLD.encode(), new.encode()) for s in seen)     # it was looked at mid-way
    assert b"" not in seen                                              # never emptied first
    assert path.read_text() == new
    assert _files(path) == [".env"]


@pytest.mark.parametrize("at", ["write", "ftruncate", "fsync"])
@pytest.mark.parametrize("pending_dir", [True, False], ids=["env-pending", "beside"])
def test_a_write_cut_off_is_reported_as_pending(envfile, tmp_path, monkeypatch, at, pending_dir):
    path = _docker(tmp_path, pending_dir=pending_dir)

    def die(real, fd, *args):
        if at == "write":
            real(fd, args[0][:12])
        raise Killed

    _on_env(envfile, monkeypatch, path, at, die)
    with pytest.raises(Killed):
        envfile.set_env_values(path, {"A": "fake"})
    monkeypatch.undo()

    _recoverable(envfile, path, NEW)
    if at == "fsync":                       # all of it was written: nothing to do
        assert path.read_text() == NEW and envfile.pending_copies(path) == []
        return
    [copy] = envfile.pending_copies(path)
    where = "env-pending/" if pending_dir else ""
    assert copy.name.startswith(f"docker/{where}.env.bak-write-")
    kept = tmp_path / copy.name
    assert kept.read_text() == NEW and stat.S_IMODE(kept.stat().st_mode) == 0o600
    with pytest.raises(envfile.EnvPendingError) as refused:
        envfile.set_env_values(path, {"A": "fake-later"})
    assert "fake" not in str(refused.value)


@pytest.mark.parametrize("call", ["write", "fsync", "replace"])
def test_dying_while_the_copy_is_made_leaves_the_file_alone(envfile, tmp_path, monkeypatch, call):
    path = _docker(tmp_path)

    def die(*args):
        raise Killed

    monkeypatch.setattr(envfile.os, call, die)
    with pytest.raises(Killed):
        envfile.set_env_values(path, {"A": "fake"})
    monkeypatch.undo()
    assert path.read_text() == OLD and _files(path) == [".env"]


def test_a_copy_left_by_a_finished_write_is_removed_by_the_next(envfile, tmp_path, monkeypatch):
    """Killed between the write and removing the copy: it equals the file, so it
    is not pending, and must not turn pending once the file changes again."""
    path = _docker(tmp_path)

    def die(copy):
        raise Killed

    monkeypatch.setattr(envfile, "_drop_copy", die)
    with pytest.raises(Killed):
        envfile.set_env_values(path, {"A": "fake"})
    monkeypatch.undo()
    assert len(_files(path)) == 2 and envfile.pending_copies(path) == []

    envfile.set_env_values(path, {"A": "fake-old"})
    assert path.read_text() == OLD and _files(path) == [".env"]


def test_a_full_disk_before_the_write_changes_nothing(envfile, tmp_path, monkeypatch):
    path = _docker(tmp_path)

    def full(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(envfile.os, "write", full)
    with pytest.raises(OSError):
        envfile.set_env_values(path, {"A": "fake"})
    monkeypatch.undo()
    assert path.read_text() == OLD and _files(path) == [".env"]


def test_the_copy_stays_when_the_file_cannot_be_put_back(envfile, tmp_path, monkeypatch):
    path = _docker(tmp_path)
    calls = []

    def failing(real, fd, data):
        if not calls:
            calls.append(real(fd, b"XXX"))
        raise OSError(errno.EIO, "Input/output error")

    _on_env(envfile, monkeypatch, path, "write", failing)
    with pytest.raises(OSError):
        envfile.set_env_values(path, {"A": "fake"})
    monkeypatch.undo()
    _recoverable(envfile, path, NEW)
    assert len(envfile.pending_copies(path)) == 1


@not_root
@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_mode_owner_and_inode_stay(envfile, tmp_path, monkeypatch, mode):
    path = _docker(tmp_path)
    path.chmod(mode)
    before = path.stat()
    copies, owners = [], []
    real_chown = os.chown
    monkeypatch.setattr(envfile.os, "chown",
                        lambda p, uid, gid: (owners.append((uid, gid)), real_chown(p, uid, gid)))

    def look(real, fd, data):
        copies.extend(stat.S_IMODE(p.stat().st_mode)
                      for p in (path.parent / "env-pending").iterdir())
        return real(fd, data)

    _on_env(envfile, monkeypatch, path, "write", look)
    envfile.set_env_values(path, {"A": "fake"})
    after = path.stat()
    assert (after.st_ino, stat.S_IMODE(after.st_mode), after.st_uid, after.st_gid) == (
        before.st_ino, mode, before.st_uid, before.st_gid)
    assert copies == [0o600]                    # never wider than the owner
    assert owners == [(before.st_uid, before.st_gid)]     # so the operator can restore from it


@not_root
def test_a_new_file_is_for_its_owner_only(envfile, tmp_path):
    path = _docker(tmp_path)
    path.unlink()
    old_umask = os.umask(0o022)
    try:
        envfile.set_env_values(path, {"A": "fake"})
    finally:
        os.umask(old_umask)
    assert path.read_text() == "A=fake\n" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _files(path) == [".env"]


def test_a_new_file_is_complete_or_not_there(envfile, tmp_path, monkeypatch):
    path = _docker(tmp_path)
    path.unlink()

    def die(*args):
        raise Killed

    monkeypatch.setattr(envfile.os, "fsync", die)
    with pytest.raises(Killed):
        envfile.set_env_values(path, {"A": "fake"})
    assert not path.exists()


@not_root
def test_in_the_container_the_copy_goes_to_env_pending(envfile, tmp_path, monkeypatch):
    """/compose is read-only there; docker/.env and docker/env-pending are not."""
    path = _docker(tmp_path)

    def die(real, fd, data):
        real(fd, data[:12])
        raise Killed

    _on_env(envfile, monkeypatch, path, "write", die)
    path.parent.chmod(0o500)
    try:
        with pytest.raises(Killed):
            envfile.set_env_values(path, {"A": "fake"})
        [copy] = envfile.pending_copies(path)
    finally:
        path.parent.chmod(0o700)
    assert copy.name.startswith("docker/env-pending/")


@pytest.mark.parametrize("code", [errno.EROFS, errno.EACCES])
def test_without_a_place_for_a_copy_the_write_goes_on_and_says_so(
        envfile, tmp_path, monkeypatch, caplog, code):
    """A container created before compose.loadout.yml mounted env-pending: the
    whole of /compose is read-only, the .env mount is not."""
    path = _docker(tmp_path)

    def read_only(**kwargs):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(envfile.tempfile, "mkstemp", read_only)
    with caplog.at_level(logging.WARNING, logger="api.envfile"):
        envfile.set_env_values(path, {"A": "fake"})
    assert path.read_text() == NEW and _files(path) == [".env"]
    assert "recreate loadout-manager" in caplog.text and "fake" not in caplog.text


def test_restore_keeps_a_copy_while_it_writes(envfile, tmp_path, monkeypatch):
    path = _docker(tmp_path, content=NEW)

    def die(real, fd, data):
        real(fd, data[:12])
        raise Killed

    _on_env(envfile, monkeypatch, path, "write", die)
    with pytest.raises(Killed):
        envfile.restore(path, OLD)
    monkeypatch.undo()
    [copy] = envfile.pending_copies(path)
    assert (tmp_path / copy.name).read_text() == OLD


def test_compose_mounts_the_directory_for_the_copies(envfile):
    """Without it the container has nowhere to put one (/compose is read-only)."""
    compose = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    volumes = compose["services"]["loadout-manager"]["volumes"]
    [mount] = [v for v in volumes if isinstance(v, dict)
               and v["target"] == f"/compose/{envfile.PENDING_DIR}"]
    assert mount["source"] == f"./{envfile.PENDING_DIR}" and not mount.get("read_only")
    assert mount["bind"] == {"create_host_path": False}     # not created by docker, as root
    assert (REPO / "docker" / envfile.PENDING_DIR / ".gitkeep").is_file()
    assert f"/{envfile.PENDING_DIR}'" in (REPO / "scripts" / "lib" / "env-file.sh").read_text()
