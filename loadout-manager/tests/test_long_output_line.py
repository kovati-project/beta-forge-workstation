"""
An over-long line in a command's output (asyncio refuses to read one over 64 KiB)
neither ends the job nor gets buffered whole, and cutting it shows no half secret.

Real /bin/sh processes stand in for `docker`; nothing talks to Docker.
"""

import asyncio
import shlex
import tracemalloc
from pathlib import Path

import pytest

pytestmark = pytest.mark.anyio

# Longer than the 64 KiB asyncio reads as one line.
LONG = "head -c 200000 /dev/zero | tr '\\0' x"
SECRET = "S3cret-" + "q" * 993          # 1000 characters


def _pull_of(api, monkeypatch, compose_file, tmp_path, output, rc=0):
    """The pull of ``compose_file`` runs a real shell that prints ``output`` (shell
    commands), writes the returned marker and exits ``rc``; every other command
    stays faked."""
    marker = tmp_path / "pull-ran-to-its-end"
    fake, real = api.exec, api.exec._real

    async def create(*argv, **kwargs):
        if "pull" in argv and any(str(a).endswith(compose_file) for a in argv):
            fake.calls.append([str(a) for a in argv])
            return await real("/bin/sh", "-c", f"{output}; : > {shlex.quote(str(marker))}; exit {rc}",
                              **kwargs)
        return await fake(*argv, **kwargs)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    return marker


def test_stack_update_goes_on_past_an_over_long_line(api, monkeypatch, tmp_path):
    from api import stack
    monkeypatch.setattr(stack, "docker_client", object())
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", Path(__file__).resolve().parents[2] / "docker")
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text("X=1\n")
    files = sorted(set(stack.UPDATE_FILES.values()))
    marker = _pull_of(api, monkeypatch, files[0], tmp_path,
                      f"{LONG}; echo; echo after-the-long-line")

    r = api.client.post("/api/stack/update")

    lines = [l.removeprefix("data: ") for l in r.text.split("\n\n") if l]
    cut = [l for l in lines if l.startswith(api.secrets.CUT_MARK)]
    assert cut == [api.secrets.CUT_MARK + "x" * api.secrets.LOG_CHARS], lines
    assert "after-the-long-line" in lines
    assert marker.exists()                                  # the pull was not stopped
    assert [l for l in lines if l.startswith("✓ Pulled")] == [
        f"✓ Pulled images from {f}" for f in files]
    assert lines[-1] == "Update complete"
    assert not stack._stack_lock.locked()


@pytest.mark.parametrize("rc", [0, 1])
async def test_setup_pull_goes_on_past_an_over_long_line(api, monkeypatch, tmp_path, rc):
    from api import setup
    from api.jobs import Job
    monkeypatch.setattr(setup, "_stack_files", lambda: ["compose.core.yml"])
    marker = _pull_of(api, monkeypatch, "compose.core.yml", tmp_path, LONG, rc)
    job = Job()

    await asyncio.wait_for(setup._provision(job), 30)

    assert marker.exists()                                  # the pull was not stopped
    if rc:      # what the user is told: the start of the line, marked
        shown = (api.secrets.CUT_MARK + "x" * 200)[:200]
        assert job.lines[1] == f"✗ compose.core.yml: {shown}"
    else:
        assert job.lines[1] == "✓ compose.core.yml" and job.status == "success"


def _backup_of(api, monkeypatch, tmp_path, output, rc=0):
    """backup.sh's helper container is a real shell that prints ``output`` (shell
    commands), writes the returned marker and exits ``rc``."""
    marker = tmp_path / "backup-ran-to-its-end"
    fake, real = api.exec, api.exec._real

    async def create(*argv, **kwargs):
        if any(str(a).endswith("scripts/backup.sh") for a in argv):
            fake.calls.append([str(a) for a in argv])
            return await real("/bin/sh", "-c", f"{output}; : > {shlex.quote(str(marker))}; exit {rc}",
                              **kwargs)
        return await fake(*argv, **kwargs)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    return marker


def _backup_run(api):
    r = api.client.post("/api/backup/run")
    assert r.status_code == 200
    lines = [l.removeprefix("data: ") for l in r.text.split("\n\n") if l]
    return lines, api.client.get("/api/backup/job").json()["job"]


def test_backup_run_shows_its_lines(api, monkeypatch, tmp_path):
    marker = _backup_of(api, monkeypatch, tmp_path, "echo one; echo; echo two")
    lines, job = _backup_run(api)
    assert lines[1:] == ["one", "two", "✓ Backup complete"]
    assert marker.exists() and job["status"] == "success" and job["rc"] == 0


def test_backup_run_goes_on_past_an_over_long_line(api, monkeypatch, tmp_path):
    marker = _backup_of(api, monkeypatch, tmp_path, f"{LONG}; echo; echo after-the-long-line")
    lines, job = _backup_run(api)
    assert lines[1:] == [api.secrets.CUT_MARK + "x" * api.secrets.LOG_CHARS,
                         "after-the-long-line", "✓ Backup complete"]
    assert marker.exists()                                  # the backup was not stopped
    assert job["status"] == "success" and job["rc"] == 0
    assert not api.backup._run_lock.locked()


def test_backup_failure_after_an_over_long_line_is_its_exit_code(api, monkeypatch, tmp_path):
    marker = _backup_of(api, monkeypatch, tmp_path, LONG, rc=3)
    lines, job = _backup_run(api)
    assert lines[1] == api.secrets.CUT_MARK + "x" * api.secrets.LOG_CHARS
    assert marker.exists() and job["rc"] == 3
    assert lines[-1].startswith("✗ Backup failed (exit 3)")


def test_backup_over_long_line_shows_no_secret(api, monkeypatch, tmp_path):
    api.env_file.write_text(f"ADMIN_PASSWORD={SECRET}\n")
    dots = "head -c {} /dev/zero | tr '\\0' ."
    _backup_of(api, monkeypatch, tmp_path, f"{dots.format(api.secrets.LOG_CHARS - 10)}; "
               f"printf %s {SECRET}; {dots.format(100_000)}; echo")
    lines, job = _backup_run(api)
    assert "S3cret" not in "\n".join(lines) and "S3cret" not in "\n".join(job["log"])
    assert lines[1].startswith(api.secrets.CUT_MARK) and lines[1].endswith("...***.......")


# ── secrets.output_lines ─────────────────────────────────────────────────────

class _Chunks:
    """A stream that hands out ``chunks``, one per read()."""

    def __init__(self, chunks):
        self._chunks = iter(chunks)

    async def read(self, n):
        chunk = next(self._chunks, b"")
        assert len(chunk) <= n
        return chunk


async def _lines(api, data: bytes, size: int = 4096):
    stream = _Chunks(data[i:i + size] for i in range(0, len(data), size))
    return [l async for l in api.secrets.output_lines(stream)]


@pytest.mark.parametrize("size", [1, 3, 64 * 1024])
async def test_lines_up_to_the_limit_come_through_as_they_are(api, size):
    longest = b"y" * api.secrets.LINE_BYTES
    data = b"one\n\ntwo \xff\r\n" + (longest if size > 1 else b"z") + b"\nlast"
    assert await _lines(api, data, size) == data.split(b"\n")
    assert await _lines(api, b"one\n", size) == [b"one"]
    assert await _lines(api, b"", size) == []


async def test_a_longer_line_is_cut_marked_and_followed_by_the_next(api):
    mark = api.secrets.CUT_MARK.encode()
    out = await _lines(api, b"a" * (api.secrets.LINE_BYTES + 1) + b"\nnext\n")
    assert out == [mark + b"a" * api.secrets.LOG_CHARS, b"next"]
    # one the process ended in the middle of
    assert await _lines(api, b"a" * 200_000) == [mark + b"a" * api.secrets.LOG_CHARS]
    # not UTF-8
    (out,) = await _lines(api, b"\xff" * 200_000)
    assert out.startswith(mark + "\ufffd".encode())


async def test_a_line_without_an_end_is_not_kept(api):
    chunk = b"x" * (64 * 1024)
    stream = _Chunks(chunk for _ in range(512))         # 32 MiB, no newline
    tracemalloc.start()
    try:
        out = [l async for l in api.secrets.output_lines(stream)]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(out) == 1 and peak < 4 * 1024 * 1024


async def test_the_cut_leaves_no_half_secret(api):
    api.env_file.write_text(f"ADMIN_PASSWORD={SECRET}\n")
    line = "." * (api.secrets.LOG_CHARS - 10) + SECRET + "." * 100_000
    (out,) = await _lines(api, line.encode())
    assert out.endswith(b"...***.......") and b"S3cret" not in out


async def test_blanked_secrets_do_not_pull_half_of_the_last_one_into_view(api):
    """Each blanked secret shortens the line, which would move the one that the
    64 KiB read cuts in two into the part that is shown."""
    api.env_file.write_text(f"ADMIN_PASSWORD={SECRET}\n")
    (out,) = await _lines(api, f"{SECRET} ".encode() * 100)
    assert b"S3cret" not in out and b"qqqq" not in out
    assert out.startswith(api.secrets.CUT_MARK.encode())
