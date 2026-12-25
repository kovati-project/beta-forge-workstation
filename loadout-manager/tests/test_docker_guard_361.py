"""
#361: no test may reach the real docker CLI.

A CI runner has a Docker daemon; a test that got past the fakes once pulled
images until the runner's disk was full (#348's branch). conftest.py refuses
every docker command at subprocess.Popen for the whole session and fails the
test that tried. These tests pin both halves: the refusal, and that the
harness still routes main's and api/*'s docker calls to the fakes, so the
guard is a backstop and not the thing tests depend on.

The dependency pins of the same issue are checked at the end: the image's
Python matches CI's, and the locks are exact pins only. #374 added hashes to
the locks, the dev lock, the uv pin and CI's drift check; their tests follow.
"""

import asyncio
import re
import subprocess
import sys
from pathlib import Path

import pytest

import conftest

LM_DIR = Path(__file__).resolve().parents[1]
REPO = LM_DIR.parent


@pytest.fixture
def refused():
    """The calls the guard refused during this test; taken so the test itself
    does not fail in the guard's teardown."""
    conftest.REAL_DOCKER_CALLS.clear()
    yield conftest.REAL_DOCKER_CALLS
    conftest.REAL_DOCKER_CALLS.clear()


# ── the guard ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [
    ["docker", "version"],
    ["docker", "compose", "-f", "compose.inference.yml", "up", "-d"],
    ["/usr/bin/docker", "ps"],
    ["docker-compose", "up"],
])
def test_subprocess_run_of_docker_is_refused_and_recorded(refused, argv):
    with pytest.raises(FileNotFoundError, match="blocked in tests"):
        subprocess.run(argv, capture_output=True)
    assert refused == [argv]


def test_shell_string_and_check_output_are_refused(refused):
    with pytest.raises(FileNotFoundError):
        subprocess.run("docker system df", shell=True)
    with pytest.raises(FileNotFoundError):
        subprocess.check_output(["docker", "info"])
    assert refused == [["docker system df"], ["docker", "info"]]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="asyncio's Windows transport subclasses Popen at import; CI (Linux) covers it")
@pytest.mark.anyio
async def test_asyncio_subprocess_of_docker_is_refused(refused):
    with pytest.raises(FileNotFoundError):
        await asyncio.create_subprocess_exec("docker", "compose", "pull")
    assert refused == [["docker", "compose", "pull"]]


def test_other_programs_still_run(refused):
    out = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip() == "ok"
    assert refused == []


def test_a_refused_call_fails_the_test(refused):
    """What the autouse fixture runs at teardown."""
    with pytest.raises(FileNotFoundError):
        subprocess.run(["docker", "pull", "busybox"])
    with pytest.raises(pytest.fail.Exception, match="docker pull busybox"):
        conftest.check_no_real_docker()
    conftest.check_no_real_docker()          # taken: a second check passes


# ── the fakes are still what the harness uses ────────────────────────────────

def test_lm_routes_main_compose_calls_to_fake_docker(lm, refused):
    assert isinstance(lm.main.subprocess.run, conftest.FakeDocker)
    assert subprocess.run is lm.docker                    # patched on the module itself
    lm.make_active("inference-pair-b")
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.docker.starts and lm.docker.downs           # recorded, not executed
    assert refused == []


@pytest.mark.anyio
async def test_lm_turns_an_async_docker_command_into_a_failing_stand_in(lm, refused):
    proc = await asyncio.create_subprocess_exec(
        "docker", "compose", "pull", stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    await proc.communicate()
    assert proc.returncode == 1                           # "no docker in tests"
    assert refused == []


@pytest.mark.anyio
async def test_api_records_async_docker_commands_without_running_them(api, refused):
    proc = await asyncio.create_subprocess_exec("docker", "compose", "up", "-d")
    await proc.wait()
    assert api.exec.calls == [["docker", "compose", "up", "-d"]]
    assert refused == []


# ── dependency pins (#361) ───────────────────────────────────────────────────

def _image_python():
    m = re.search(r"^FROM python:(\d+\.\d+)", (LM_DIR / "Dockerfile").read_text(encoding="utf-8"), re.M)
    assert m, "loadout-manager/Dockerfile no longer starts FROM python:X.Y"
    return m.group(1)


@pytest.mark.parametrize("workflow", ["tests.yml", "caddy.yml"])
def test_ci_tests_on_the_python_the_image_runs(workflow):
    text = (REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    versions = set(re.findall(r'python-version:\s*"(\d+\.\d+)"', text))
    if workflow == "tests.yml":
        # The pytest job; fp8-convert is a host script test with its own torch wheel.
        job = text.split("  pytest:", 1)[1].split("\n  scripts:", 1)[0]
        versions = set(re.findall(r'python-version:\s*"(\d+\.\d+)"', job))
    assert versions == {_image_python()}


LOCKS = ["requirements.txt", "requirements-dev.txt"]


def _lock_entries(name):
    """{package: (requirement line without hashes, [sha256 hashes])} of a lock.

    Continuation lines (a trailing backslash) are joined first, so each entry is
    `name==version [; marker] --hash=sha256:... --hash=...`.
    """
    text = (LM_DIR / name).read_text(encoding="utf-8").replace("\\\n", " ")
    entries = {}
    for line in text.splitlines():
        spec = line.split("#", 1)[0].strip()
        if not spec:
            continue
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})\b", spec)
        req = re.sub(r"\s*--hash=\S+", "", spec).strip()
        pkg = re.split(r"[\[<>=!~;\s]", req, maxsplit=1)[0].lower().replace("_", "-")
        assert pkg not in entries, f"{name}: {pkg} is listed twice"
        entries[pkg] = (req, hashes)
    return entries


@pytest.mark.parametrize("lock", LOCKS)
def test_lock_is_exact_pins_only(lock):
    loose = []
    for req, _ in _lock_entries(lock).values():
        name_version = req.split(";", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9._\-\[\],]+==[A-Za-z0-9.+!\-]+", name_version):
            loose.append(req)
    assert loose == [], f"regenerate {lock} with loadout-manager/lock.sh"


@pytest.mark.parametrize("lock", LOCKS + ["requirements-uv.txt"])
def test_every_pin_has_a_hash(lock):
    # pip's --require-hashes mode refuses the whole install if one entry has none.
    entries = _lock_entries(lock)
    assert entries
    assert [pkg for pkg, (_, hashes) in entries.items() if not hashes] == []


@pytest.mark.parametrize("lock", LOCKS)
def test_lock_is_generated_by_lock_sh(lock):
    # uv's header names the --custom-compile-command; a lock made any other way
    # (or by hand) does not have it, and CI's drift check would fail on it anyway.
    head = (LM_DIR / lock).read_text(encoding="utf-8").splitlines()[:2]
    assert head == ["# This file was autogenerated by uv via the following command:", "#    ./lock.sh"]


@pytest.mark.parametrize("source, lock", [("requirements.in", "requirements.txt"),
                                          ("requirements-dev.in", "requirements-dev.txt")])
def test_every_direct_dependency_is_in_the_lock(source, lock):
    def names(path):
        out = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            spec = line.split("#", 1)[0].strip()
            if spec and not spec.startswith("-"):
                out.add(re.split(r"[\[<>=!~;\s]", spec, maxsplit=1)[0].lower().replace("_", "-"))
        return out
    missing = names(LM_DIR / source) - set(_lock_entries(lock))
    assert missing == set(), f"{lock} is out of date with {source}; run loadout-manager/lock.sh"


def test_dev_lock_pins_what_the_image_installs():
    # CI tests the versions and files the image runs: every runtime pin, marker and
    # hash is in the dev lock unchanged (lock.sh constrains it to requirements.txt).
    runtime, dev = _lock_entries("requirements.txt"), _lock_entries("requirements-dev.txt")
    assert {pkg: dev.get(pkg) for pkg in runtime} == runtime
    assert "pytest" in dev and "pytest" not in runtime


def test_requirements_dev_in_builds_on_the_runtime_dependencies():
    lines = [l.strip() for l in (LM_DIR / "requirements-dev.in").read_text(encoding="utf-8").splitlines()]
    assert "-r requirements.in" in lines


def test_lock_sh_pins_uv_and_the_resolution_date():
    script = (LM_DIR / "lock.sh").read_text(encoding="utf-8")
    assert re.search(r"^EXCLUDE_NEWER=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", script, re.M)
    for flag in ("--generate-hashes", "--universal", "--upgrade", "--exclude-newer",
                 '--python-version {}'.format(_image_python()), "--custom-compile-command ./lock.sh"):
        assert flag in script, flag
    assert "requirements-uv.txt" in script
    (req, hashes), = _lock_entries("requirements-uv.txt").values()
    assert re.fullmatch(r"uv==\d+\.\d+\.\d+", req) and hashes


def test_image_installs_the_lock_with_require_hashes():
    dockerfile = (LM_DIR / "Dockerfile").read_text(encoding="utf-8")
    installs = [l for l in dockerfile.splitlines() if "pip install" in l]
    assert installs and all("--require-hashes -r requirements.txt" in l for l in installs), installs


def test_ci_checks_lock_drift_and_installs_with_require_hashes():
    text = (REPO / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    job = text.split("  pytest:", 1)[1].split("\n  image:", 1)[0]
    installs = [l.strip() for l in job.splitlines() if "pip install" in l]
    assert installs == ["pip install --require-hashes -r requirements-uv.txt",
                        "- run: pip install --require-hashes -r loadout-manager/requirements-dev.txt"]
    drift = job.index("./lock.sh")
    assert drift < job.index("git diff --exit-code -- requirements.txt requirements-dev.txt")
    assert drift < job.index("python -m pytest")
    # The image job builds the Dockerfile, so a lock without the hash of a wheel
    # the image picks fails the build.
    assert "docker build" in text.split("\n  image:", 1)[1].split("\n  scripts:", 1)[0]
