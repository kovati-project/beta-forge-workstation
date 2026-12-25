"""#408: what `docker compose` gets from the manager's own environment, and
rotating or saving a value that docker/.env holds more than once or in quotes.

docker/.env is a temp file; psql and docker compose go to FakeExec/FakeDocker.
The parsing cases were checked against `docker compose config` (v5.8.1); this
suite does not run compose.
"""

import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

# Import `api` only after conftest has stubbed NVML and Docker, whichever test
# of this file runs first in a worker.
pytestmark = pytest.mark.usefixtures("main_module")

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"

LINES = """# comment
A=plain
B="dq"
C='sq'
D="dq # not a comment" # but this is
E=unq # comment
F=unq#no-comment
G= #leading-hash-is-value
H=  padded  
I=""
export J=exported
  K = spaced
L="a\\"b\\$c"
M='a\\\\nb'
N=a$$b
O="unterminated
P=dup-first
P=dup-last
# Q=commented-out
"""
PARSED = {"A": "plain", "B": "dq", "C": "sq", "D": "dq # not a comment", "E": "unq",
          "F": "unq#no-comment", "G": "#leading-hash-is-value", "H": "padded", "I": "",
          "J": "exported", "K": "spaced", "L": 'a"b$c', "M": "a\\\\nb", "N": "a$b",
          "O": '"unterminated', "P": "dup-last"}


def test_read_env_takes_the_value_compose_would(tmp_path):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text(LINES)
    assert envfile.read_env(path) == PARSED


def test_set_env_values_replaces_every_line_of_a_key_and_nothing_else(tmp_path):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text("# K=example\nK=one\nOTHER=\"x\" # keep\n  export K = two\nKK=3\nK=three\n")
    envfile.set_env_values(path, {"K": "new"})
    assert path.read_text() == ("# K=example\nK=new\nOTHER=\"x\" # keep\n"
                                "  export K=new\nKK=3\nK=new\n")
    assert envfile.read_env(path)["K"] == "new"


# ── rotation ────────────────────────────────────────────────────────────────

DUPLICATED = ("# shared db\n"
              "LANGFUSE_DB_PASSWORD=stale\n"
              "OTHER=keep\n"
              'LANGFUSE_DB_PASSWORD="live-old" # set by hand\n')


@pytest.fixture
def seeded(api):
    api.env_file.write_text(DUPLICATED)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


def _alters(api):
    return [proc.input for argv, proc in api.exec.procs if "psql" in argv]


def _rotate(api):
    return api.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")


def test_rotating_a_duplicated_key_changes_the_line_compose_reads(seeded):
    from api import envfile
    assert _rotate(seeded).json()["status"] == "rotated"
    new = envfile.read_env(seeded.env_file)["LANGFUSE_DB_PASSWORD"]
    assert new not in ("stale", "live-old")
    assert f"'{new}'" in _alters(seeded)[-1]
    assert seeded.env_file.read_text() == (
        f"# shared db\nLANGFUSE_DB_PASSWORD={new}\nOTHER=keep\nLANGFUSE_DB_PASSWORD={new}\n")


def test_patch_config_on_a_duplicated_key_takes_effect(api):
    from api import envfile
    api.env_file.write_text("WANDB_API_KEY=a\nWANDB_API_KEY=b\n")
    assert api.client.patch("/api/config/WANDB_API_KEY", json={"value": "c"}).status_code == 200
    assert envfile.read_env(api.env_file) == {"WANDB_API_KEY": "c"}


def test_rollback_restores_the_password_without_its_quotes(seeded, monkeypatch):
    """The first role change works, the .env write fails: the role must get the
    password compose was handing out, not the text with quotes and comment."""
    def boom(*a, **k):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(seeded.secrets, "set_env_values", boom)
    r = _rotate(seeded)
    assert r.json()["detail"]["message"] == seeded.secrets.ROTATION_ROLLED_BACK
    assert "PASSWORD 'live-old';" in _alters(seeded)[-1]
    assert seeded.env_file.read_text() == DUPLICATED


def test_a_write_that_does_not_read_back_is_rolled_back(seeded, monkeypatch, caplog):
    """A writer that changes only the first line (the old behaviour) must not
    end in "rotated"."""
    def first_line_only(path, values):
        (key, value), = values.items()
        path.write_text(path.read_text().replace(f"{key}=stale", f"{key}={value}", 1))
    monkeypatch.setattr(seeded.secrets, "set_env_values", first_line_only)
    r = _rotate(seeded)
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == seeded.secrets.ROTATION_ROLLED_BACK
    assert "does not read back" in caplog.text
    assert seeded.env_file.read_text() == DUPLICATED
    assert "PASSWORD 'live-old';" in _alters(seeded)[-1]
    assert seeded.exec.find("up") == []


def test_a_damaged_file_that_cannot_be_put_back_is_reported(seeded, monkeypatch):
    def damage(path, values):
        path.write_text("LANGFUSE_DB_PASS")
    monkeypatch.setattr(seeded.secrets, "set_env_values", damage)
    monkeypatch.setattr(seeded.secrets, "restore", lambda path, content: False)
    r = _rotate(seeded)
    assert r.json()["detail"]["message"] == seeded.secrets.ROTATION_NOT_ROLLED_BACK
    assert seeded.exec.find("up") == []


def test_restore_puts_content_back_and_says_so(tmp_path):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text("broken and much longer than the original\n")
    assert envfile.restore(path, "A=1\n") is True
    assert path.read_text() == "A=1\n"
    assert envfile.restore(tmp_path / "gone", "A=1\n") is False


def test_quoted_tokens_are_used_without_the_quotes(api, monkeypatch):
    from api import mcp, models
    api.env_file.write_text('HUGGINGFACE_TOKEN="hf_x"\nMCP_AUTH_TOKEN=\'tok\'\n')
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(models, "ENV_FILE", api.env_file)
    monkeypatch.setattr(mcp, "ENV_FILE", api.env_file)
    assert models._hf_token() == "hf_x"
    assert mcp._auth_token("filesystem")[1] == "tok"


# ── the environment of `docker compose` subprocesses ────────────────────────

def _manager_environment():
    compose = yaml.safe_load((DOCKER / "compose.loadout.yml").read_text())
    return dict(item.split("=", 1) for item in compose["services"]["loadout-manager"]["environment"])


def test_the_manager_sets_no_private_value_under_a_name_other_compose_files_read():
    """`docker compose` runs inside the manager and inherits its environment,
    which outranks docker/.env. A key shared with another compose file may only
    pass the value through (K=${K...}); compose_environment then drops it when
    docker/.env has since changed."""
    env = _manager_environment()
    used = {}
    for path in DOCKER.glob("compose.*.yml"):
        if path.name == "compose.loadout.yml":
            continue
        text = "\n".join(l for l in path.read_text().splitlines() if not l.lstrip().startswith("#"))
        for name in re.findall(r"(?<!\$)\$\{?([A-Z_][A-Z0-9_]*)", text):
            used.setdefault(name, set()).add(path.name)
    assert "LANGFUSE_URL" in used and "WORKSTATION_HOST" in used  # the scan sees them
    private = {k: sorted(used[k]) for k, v in env.items() if k in used and not v.startswith("${%s" % k)}
    assert private == {}


@pytest.fixture
def stale(monkeypatch, tmp_path):
    """A manager container created before #408 and before WORKSTATION_HOST was
    edited in docker/.env."""
    monkeypatch.setenv("LANGFUSE_URL", "http://langfuse:3000")
    monkeypatch.setenv("WORKSTATION_HOST", "old.lan")


def test_compose_environment_drops_what_would_outrank_the_env_file(tmp_path, monkeypatch, stale):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text("WORKSTATION_HOST=new.lan\nPATH=/nowhere\nDOCKER_HOST=tcp://nowhere\n")
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    env = envfile.compose_environment(path)
    assert "LANGFUSE_URL" not in env and "WORKSTATION_HOST" not in env
    assert env["PATH"] == os.environ["PATH"] and env["DOCKER_HOST"] == os.environ["DOCKER_HOST"]


def test_compose_environment_keeps_values_the_file_does_not_contradict(tmp_path, monkeypatch):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text('WORKSTATION_HOST="same.lan"\n')
    monkeypatch.delenv("LANGFUSE_URL", raising=False)
    monkeypatch.setenv("WORKSTATION_HOST", "same.lan")
    assert envfile.compose_environment(path) is None
    assert envfile.compose_environment(tmp_path / "missing") is None


def _assert_clean(env, argv):
    assert env is not None, argv
    assert "LANGFUSE_URL" not in env and "WORKSTATION_HOST" not in env, argv


def _record_env(api, monkeypatch):
    """[(argv, env)] of every asyncio subprocess from here on."""
    import asyncio
    seen = []
    fake = asyncio.create_subprocess_exec

    async def record(program, *args, **kwargs):
        seen.append(([str(program), *map(str, args)], kwargs.get("env")))
        return await fake(program, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    return seen


@pytest.mark.parametrize("method,url,body", [
    ("post", "/api/secrets/LANGFUSE_DB_PASSWORD/rotate", None),
    ("post", "/api/secrets/rotate-all", None),
    ("patch", "/api/config/HUGGINGFACE_TOKEN", {"value": "hf"}),
    ("post", "/api/stack/update", None),
    ("post", "/api/services/langfuse/start", None),
    ("post", "/api/setup/provision", None),
    ("post", "/api/setup/validate", None),
])
def test_no_compose_call_of_the_api_inherits_the_private_values(
        api, monkeypatch, stale, method, url, body):
    from api import services, stack
    monkeypatch.setattr(stack, "docker_client", SimpleNamespace())
    # no containers on this host, so a service start goes through compose
    monkeypatch.setattr(services, "docker_client", SimpleNamespace(
        containers=SimpleNamespace(list=lambda all=False, filters=None: [])))
    monkeypatch.setattr(services, "_missing_secrets", lambda name: [])
    api.env_file.write_text(DUPLICATED + "WORKSTATION_HOST=new.lan\n")
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    seen = _record_env(api, monkeypatch)
    getattr(api.client, method)(url, **({"json": body} if body else {}))
    composes = [(a, e) for a, e in seen if a[:2] == ["docker", "compose"]]
    assert composes, f"{url} ran no compose command: {seen}"
    for argv, env in composes:
        _assert_clean(env, argv)


def test_switch_and_stop_do_not_pass_them_on_either(lm, monkeypatch, stale):
    env_file = lm.main.secrets_api.ENV_FILE
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("WORKSTATION_HOST=new.lan\n")
    lm.make_active("idle")
    r = lm.activate("inference-4gpu-large")
    assert r.status_code == 200, r.text
    assert lm.client.post("/stop").status_code == 200
    composes = [c for c in lm.docker.calls if c.cmd[:2] == ["docker", "compose"]]
    assert {c.verb for c in composes} >= {"down", "pull", "up"}
    for c in composes:
        _assert_clean(c.env, c.cmd)
    ups = [c for c in composes if c.verb == "up"]
    assert all(c.env["VLLM_PIPELINE_PARALLEL_SIZE"] for c in ups)  # the profile's still applies
