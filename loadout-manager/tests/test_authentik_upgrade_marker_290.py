"""
#290: while scripts/upgrade-authentik.sh has an unfinished step
(AUTHENTIK_UPGRADE_IN_PROGRESS=<release> in docker/.env), nothing in the API may
start or recreate the Authentik server or worker:

  POST /api/services/authentik/start            409
  POST /api/operations/restart-service          409 for authentik / authentik-worker
  POST /api/secrets/<key>/rotate                409 when a consumer is authentik(-worker)
  POST /api/secrets/rotate-all                  skips those keys, rotates the rest

Update stack and Stack rollback are covered in test_stack_rollback.py. The shell
side (update.sh, start-all.sh, deploy-phase13.sh) uses the same key, in
scripts/lib/authentik-upgrade.sh.

Docker and every subprocess are fakes; this proves which calls are (not) made,
not how a live compose behaves.
"""

import pytest

from conftest import ENV_SAMPLE
from test_no_fabricated_data import dk  # noqa: F401  (dk is a fixture)
from test_service_gates_and_storage_delete import FakeContainer, svc, start  # noqa: F401

MARKER = "AUTHENTIK_UPGRADE_IN_PROGRESS=2025.8.6\n"
AK_KEYS = ("AUTHENTIK_PG_PASSWORD", "AUTHENTIK_REDIS_PASSWORD")


def _refusal(r):
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "Authentik upgrade to 2025.8.6 did not finish" in detail
    assert "AUTHENTIK_UPGRADE_IN_PROGRESS=2025.8.6" in detail
    assert "--clear-marker" in detail


def test_the_key_matches_the_shell_helper():
    from pathlib import Path
    from api import authentik_upgrade
    lib = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "authentik-upgrade.sh"
    assert f"AUTHENTIK_UPGRADE_KEY={authentik_upgrade.KEY}\n" in lib.read_text(encoding="utf-8")


def test_marker_reads_the_last_value_and_ignores_an_empty_one(tmp_path):
    from api import authentik_upgrade
    env = tmp_path / ".env"
    assert authentik_upgrade.marker(env) is None                     # no file
    env.write_text("A=1\nAUTHENTIK_UPGRADE_IN_PROGRESS=\n")
    assert authentik_upgrade.marker(env) is None
    env.write_text('AUTHENTIK_UPGRADE_IN_PROGRESS=2025.6.4\nAUTHENTIK_UPGRADE_IN_PROGRESS="2025.8.6"\n')
    assert authentik_upgrade.marker(env) == "2025.8.6"
    env.write_text("# AUTHENTIK_UPGRADE_IN_PROGRESS=2025.8.6\n")       # commented out
    assert authentik_upgrade.marker(env) is None


# ── /api/services/{name}/start ───────────────────────────────────────────────

def test_start_authentik_is_409_while_the_marker_is_set(svc):
    c = FakeContainer("authentik", status="exited")
    svc.install(c)
    with open(svc.mod._ENV_FILE, "a") as f:
        f.write(MARKER)
    _refusal(start(svc.api, "authentik"))
    assert c.started == 0
    assert svc.api.exec.calls == []


def test_start_authentiks_redis_is_unaffected_by_the_marker(svc):
    # the upgrade needs postgres and redis up; only the server and worker are refused
    c = FakeContainer("authentik-redis", status="exited")
    svc.install(c)
    with open(svc.mod._ENV_FILE, "a") as f:
        f.write(MARKER)
    r = start(svc.api, "redis")
    assert r.status_code == 200, r.text
    assert c.started == 1


def test_start_authentik_works_without_the_marker(svc):
    c = FakeContainer("authentik", status="exited")
    svc.install(c)
    with open(svc.mod._ENV_FILE, "a") as f:
        f.write("AUTHENTIK_UPGRADE_IN_PROGRESS=\n")
    r = start(svc.api, "authentik")
    assert r.status_code == 200, r.text
    assert c.started == 1


# ── /api/operations/restart-service ──────────────────────────────────────────

def _recreates(api):
    return [c for c in api.exec.calls if "up" in c and "--force-recreate" in c]


@pytest.mark.parametrize("name", ["authentik", "authentik-worker"])
def test_restart_authentik_is_409_while_the_marker_is_set(dk, name):
    dk.host.add(name, "running")
    dk.env_file.write_text(MARKER)
    _refusal(dk.client.post("/api/operations/restart-service", json={"service": name}))
    assert _recreates(dk) == []


def test_restart_authentiks_own_postgres_is_unaffected_by_the_marker(dk):
    # the upgrade needs postgres and redis up; only the server and worker are refused
    dk.host.add("authentik-postgres", "running")
    dk.env_file.write_text(MARKER)
    r = dk.client.post("/api/operations/restart-service", json={"service": "authentik-postgres"})
    assert r.status_code == 200, r.text
    assert len(_recreates(dk)) == 1


def test_restart_authentik_works_without_the_marker(dk):
    dk.host.add("authentik", "running")
    dk.env_file.write_text("AUTHENTIK_TAG=2025.8.6\n")
    r = dk.client.post("/api/operations/restart-service", json={"service": "authentik"})
    assert r.status_code == 200, r.text
    (cmd,) = _recreates(dk)
    assert cmd[cmd.index("-f") + 1].endswith("compose.auth.yml") and cmd[-1] == "authentik"


# ── /api/secrets rotation ────────────────────────────────────────────────────

@pytest.fixture
def seeded_ak(api):
    api.env_file.write_text(ENV_SAMPLE + "".join(f"{k}=old-{k.lower()}\n" for k in AK_KEYS))
    # every database container exists and is running
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


@pytest.mark.parametrize("key", AK_KEYS)
def test_rotating_an_authentik_secret_is_409_while_the_marker_is_set(seeded_ak, key):
    with open(seeded_ak.env_file, "a") as f:
        f.write(MARKER)
    before = seeded_ak.env_file.read_text()
    _refusal(seeded_ak.client.post(f"/api/secrets/{key}/rotate"))
    assert seeded_ak.env_file.read_text() == before          # nothing changed
    assert seeded_ak.exec.calls == []                         # no psql, no compose
    # the refusal released nothing it had not claimed: the next rotation is not 409
    r = seeded_ak.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 200, r.text


def test_rotating_an_authentik_secret_works_without_the_marker(seeded_ak):
    r = seeded_ak.client.post("/api/secrets/AUTHENTIK_REDIS_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    assert "old-authentik_redis_password" not in seeded_ak.env_file.read_text()


def test_rotate_all_skips_authentik_secrets_while_the_marker_is_set(seeded_ak):
    with open(seeded_ak.env_file, "a") as f:
        f.write(MARKER)
    body = seeded_ak.client.post("/api/secrets/rotate-all").json()
    after = seeded_ak.env_file.read_text()
    for k in AK_KEYS:
        assert f"{k}=old-{k.lower()}\n" in after, k
        assert k not in body["rotated"]
    reasons = {s["key"]: s["reason"] for s in body["skipped"]}
    for k in AK_KEYS:
        assert "Authentik upgrade to 2025.8.6 did not finish" in reasons[k]
    assert "MINIO_ROOT_PASSWORD" in body["rotated"]
    assert not any("authentik" in c and "--force-recreate" in c for c in seeded_ak.exec.calls)
