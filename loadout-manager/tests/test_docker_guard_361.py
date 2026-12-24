"""
#361: no test may reach the real docker CLI.

A CI runner has a Docker daemon; a test that got past the fakes once pulled
images until the runner's disk was full (#348's branch). conftest.py refuses
every docker command at subprocess.Popen for the whole session and fails the
test that tried. These tests pin both halves: the refusal, and that the
harness still routes main's and api/*'s docker calls to the fakes, so the
guard is a backstop and not the thing tests depend on.

The dependency pins of the same issue are checked at the end: the image's
Python matches CI's, and requirements.txt is exact pins only.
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


def test_requirements_txt_is_exact_pins_only():
    loose = []
    for line in (LM_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        spec = line.split("#", 1)[0].strip()
        if not spec:
            continue
        name_version = spec.split(";", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9._\-\[\],]+==[A-Za-z0-9.+!\-]+", name_version):
            loose.append(spec)
    assert loose == [], "regenerate requirements.txt from requirements.in (command at its top)"


def test_every_direct_dependency_is_in_the_lock():
    def names(path):
        out = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            spec = line.split("#", 1)[0].strip()
            if spec and not spec.startswith("-"):
                out.add(re.split(r"[\[<>=!~;\s]", spec, 1)[0].lower().replace("_", "-"))
        return out
    missing = names(LM_DIR / "requirements.in") - names(LM_DIR / "requirements.txt")
    assert missing == set(), "requirements.txt is out of date with requirements.in; regenerate it"
