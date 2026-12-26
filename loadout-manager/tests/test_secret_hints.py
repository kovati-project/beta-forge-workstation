"""
What the 424 of a start says to do about a secret that docker/.env lacks
(api/services.py _secrets_hint). Over an existing docker/.env the full
init-secrets.sh offers to replace every secret, so no key may send there.

The script is run for real, on a copy under tmp_path.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from config import MANAGED_SECRETS, SECRETS_REQUIRED

# Import `api` only after conftest has stubbed NVML and Docker, whichever test
# of this file runs first in a worker.
pytestmark = pytest.mark.usefixtures("main_module")

REPO = Path(__file__).resolve().parents[2]
KEYS = sorted({key for keys in SECRETS_REQUIRED.values() for key in keys})
# `bash scripts/init-secrets.sh`, with the flag it is given, if any
COMMAND = re.compile(r"init-secrets\.sh(?: (--[a-z-]+))?")
FULL_RUN = "Run: bash scripts/init-secrets.sh"


@pytest.fixture
def hint(monkeypatch, tmp_path):
    """_secrets_hint over a docker/.env that exists, empty; ``hint.env`` is it."""
    from api import services
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setattr(services, "_ENV_FILE", env)

    def of(*keys):
        return services._secrets_hint(list(keys))

    of.env = env
    return of


@pytest.fixture
def tree(tmp_path):
    if not shutil.which("openssl") or not shutil.which("bash"):
        pytest.skip("needs bash and openssl")
    root = tmp_path / "tree"
    (root / "scripts" / "lib").mkdir(parents=True)
    (root / "docker").mkdir()
    shutil.copy(REPO / "scripts" / "init-secrets.sh", root / "scripts")
    for lib in ("env-file.sh", "workstation-host.sh"):
        shutil.copy(REPO / "scripts" / "lib" / lib, root / "scripts" / "lib")
    return root


def _init_secrets(tree, *args):
    return subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), *args],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("key", KEYS)
def test_over_an_existing_docker_env_no_key_sends_to_the_full_run(hint, key):
    message = hint(key)
    assert key in message
    assert all(COMMAND.findall(message)), message      # every command named has a flag


@pytest.mark.parametrize("service", sorted(SECRETS_REQUIRED))
def test_nor_does_a_service_that_lacks_all_of_its_keys(hint, service):
    message = hint(*SECRETS_REQUIRED[service])
    assert all(key in message for key in SECRETS_REQUIRED[service])
    assert all(COMMAND.findall(message)), message


@pytest.mark.parametrize("key", KEYS)
def test_without_docker_env_the_full_run_is_the_advice(hint, key):
    hint.env.unlink()
    assert hint(key) == FULL_RUN
    assert hint(*KEYS) == FULL_RUN


def test_the_script_accepts_every_flag_a_hint_names(hint, tree):
    flags = {flag for key in KEYS for flag in COMMAND.findall(hint(key))}
    assert {"--ensure-langfuse-salt", "--ensure-jupyter-token"} <= flags
    # --help stops the script once the arguments before it were taken
    assert _init_secrets(tree, "--no-such-flag", "--help").returncode == 2
    for flag in sorted(flags):
        r = _init_secrets(tree, flag, "--help")
        assert r.returncode == 0, f"{flag}: {r.stderr}"
    assert not (tree / "docker" / ".env").exists()


@pytest.mark.parametrize("key", KEYS)
def test_an_ensure_flag_adds_its_key_and_changes_nothing_else(hint, tree, key):
    flags = [f for f in COMMAND.findall(hint(key)) if f.startswith("--ensure-")]
    if not flags:
        return              # added by hand
    env = tree / "docker" / ".env"
    others = "".join(f"{k}=kept-{i}\n" for i, k in enumerate(KEYS) if k != key)
    env.write_text(others)
    r = _init_secrets(tree, *flags)
    assert r.returncode == 0, r.stderr
    text = env.read_text()
    assert text.startswith(others)
    assert re.fullmatch(rf"{key}=[0-9a-f]+\n", text[len(others):])


# Read only when the service creates its admin account: a new value is harmless,
# but it is not the login of a service that was set up before.
_LOGIN = ["GF_ADMIN_PASSWORD", "LABEL_STUDIO_PASSWORD"]
# A value the service's data was set up with: any other, typed in by hand, does
# not get in. From config: a database role, or a reason not to rotate.
_KEPT = sorted({k for k in KEYS
                if MANAGED_SECRETS.get(k, {}).get("db_roles")
                or MANAGED_SECRETS.get(k, {}).get("rotate")}
               - {"LANGFUSE_SALT", *_LOGIN})


@pytest.mark.parametrize("key", KEYS)
def test_a_key_the_data_keeps_is_not_presented_as_free_to_choose(hint, key):
    assert (f"do not make up a new value for {key}:" in hint(key)) == (key in _KEPT)
    assert (f"a new value for {key} lets it start but does not change its login"
            in hint(key)) == (key in _LOGIN)


def test_the_role_sync_is_offered_only_for_a_role_it_sets(hint):
    rows = (REPO / "scripts" / "lib" / "db-roles.sh").read_text(encoding="utf-8")
    rows = re.search(r'DB_ROLE_ROWS="([^"]+)"', rows).group(1)
    synced = {line.split()[3] for line in rows.splitlines()}
    offered = {key for key in KEYS if "--sync-db-role-passwords" in hint(key)}
    assert offered == synced & set(KEYS) == {"LANGFUSE_DB_PASSWORD"}
