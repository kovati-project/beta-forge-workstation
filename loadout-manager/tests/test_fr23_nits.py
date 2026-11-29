"""
FR-23 input validation and rotation safety (issue #136).

* /api/vectors/search only accepts safe Qdrant collection names.
* Secret rotation refuses while a profile switch is running, and puts the
  database role back if docker/.env cannot be written after ALTER ROLE.

Same harness as test_secrets_api.py / test_service_urls.py. What this can NOT
prove: that real psql/compose/Qdrant behave as the fakes do.
"""

import httpx
import pytest

from conftest import ENV_SAMPLE


def _alters(api):
    return [proc.input for argv, proc in api.exec.procs if "psql" in argv]


@pytest.fixture
def seeded(api):
    api.env_file.write_text(ENV_SAMPLE)
    # Every database container exists and is running.
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


# ── vectors ─────────────────────────────────────────────────────────────────

def _mock_qdrant(monkeypatch, handler):
    from api import vectors
    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=transport, **k))
    return vectors


@pytest.mark.parametrize("name", ["../admin", "a/b", "a?x=1", "a" * 65, "sp ace", "%2e%2e", ""])
def test_vector_search_rejects_bad_collection_names(lm, monkeypatch, name):
    seen = []
    _mock_qdrant(monkeypatch, lambda request: seen.append(request) or httpx.Response(200, json={}))
    resp = lm.client.post("/api/vectors/search", params={"collection": name}, json=[0.1, 0.2])
    assert resp.status_code == 400
    assert seen == []


def test_vector_search_accepts_a_normal_collection_name(lm, monkeypatch):
    seen = []
    vectors = _mock_qdrant(monkeypatch, lambda request: seen.append(str(request.url))
                           or httpx.Response(200, json={"result": []}))
    resp = lm.client.post("/api/vectors/search", params={"collection": "docs_v1-a"}, json=[0.1, 0.2])
    assert resp.status_code == 200
    assert seen == [f"{vectors.QDRANT_URL}/collections/docs_v1-a/points/search"]


# ── secrets ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/secrets/MINIO_ROOT_PASSWORD/rotate",
                                  "/api/secrets/rotate-all"])
def test_rotation_refused_while_switching(seeded, lm, path):
    before = seeded.env_file.read_text()
    lm.state["switching"] = True
    try:
        r = seeded.client.post(path)
    finally:
        lm.state["switching"] = False
    assert r.status_code == 409 and "switch" in r.json()["detail"]
    assert seeded.env_file.read_text() == before
    assert _alters(seeded) == [] and seeded.exec.find("up") == []


def test_env_write_failure_rolls_the_role_back(seeded, monkeypatch):
    def boom(*a, **k):
        raise OSError("read-only file system")
    monkeypatch.setattr(seeded.secrets, "set_env_values", boom)
    before = seeded.env_file.read_text()
    r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 502 and "read-only" in r.json()["detail"]
    assert seeded.env_file.read_text() == before
    statements = _alters(seeded)
    assert len(statements) == 2
    assert "'langfuse-db-old'" in statements[-1]          # old password put back
    assert seeded.exec.find("up") == []
