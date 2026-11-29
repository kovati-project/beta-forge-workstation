"""#197: Langfuse's SALT comes from docker/.env (LANGFUSE_SALT) and has no default.

langfuse:2 needs a SALT and a default would be a published value for hashing API keys.
A required-variable form (`${LANGFUSE_SALT:?...}`) would make compose fail for the whole
storage file (shared postgres, minio, qdrant), so the interpolation is non-fatal and the
langfuse service's own command refuses to start without a salt. init-secrets.sh generates
the salt on a fresh install and can add it to an older docker/.env without rotating an
existing one (--ensure-langfuse-salt).
"""

import re
import stat
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE_TEXT = (REPO / "docker" / "compose.storage.yml").read_text(encoding="utf-8")
INIT = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")


def _langfuse():
    return yaml.safe_load(COMPOSE_TEXT)["services"]["langfuse"]


def test_interpolation_is_non_fatal_and_has_no_default_salt():
    env = [e for e in _langfuse()["environment"] if e.startswith("SALT=")]
    assert env == ["SALT=${LANGFUSE_SALT:-}"]
    # no required-variable form anywhere in the file: it would break the whole stack
    assert ":?" not in "\n".join(l for l in COMPOSE_TEXT.splitlines() if not l.strip().startswith("#"))


def _guard_script():
    cmd = _langfuse()["command"]
    assert cmd[:2] == ["sh", "-c"] and len(cmd) == 3
    return cmd[2].replace("$$", "$")          # compose turns $$ into $


def _run_guard(tmp_path, salt):
    """Run the service command in sh with a stub `node` on PATH."""
    node = tmp_path / "node"
    node.write_text('#!/bin/sh\necho "node $* salt=$SALT"\n')
    node.chmod(node.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    if salt is not None:
        env["SALT"] = salt
    return subprocess.run(["sh", "-c", _guard_script()], env=env, capture_output=True, text=True)


def test_service_refuses_to_start_without_a_salt(tmp_path):
    for salt in (None, ""):
        r = _run_guard(tmp_path, salt)
        assert r.returncode == 1, (salt, r.stdout, r.stderr)
        assert "node" not in r.stdout
        assert "init-secrets.sh --ensure-langfuse-salt" in r.stderr


def test_service_starts_the_images_server_with_a_salt(tmp_path):
    r = _run_guard(tmp_path, "abc123")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "node ./web/server.js --keepAliveTimeout 110000 salt=abc123"


def test_the_images_entrypoint_and_the_other_settings_are_untouched():
    svc = _langfuse()
    assert "entrypoint" not in svc                 # migrations in the image entrypoint still run
    assert any(e.startswith("NEXTAUTH_SECRET=") for e in svc["environment"])
    assert svc["image"].startswith("langfuse/langfuse:2")


def test_init_secrets_generates_it_and_has_an_ensure_mode():
    assert re.search(r"^LANGFUSE_SALT=\$\(gen64\)$", INIT, re.M)
    assert re.search(r"^LANGFUSE_SALT=\$\{LANGFUSE_SALT\}$", INIT, re.M)
    assert "--ensure-langfuse-salt" in INIT
    assert " LANGFUSE_SALT " in re.search(r'^GENERATED_KEYS="(.*)"$', INIT, re.M).group(1)


def test_ensure_never_replaces_an_existing_value():
    body = INIT.split("ensure_langfuse_salt() {", 1)[1].split("\n}\n", 1)[0]
    # the only write happens after the "already set" early return
    assert body.index("already set") < body.index("openssl rand")
    assert "return 0" in body.split("openssl rand")[0]
