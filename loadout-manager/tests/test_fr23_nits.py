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


@pytest.mark.parametrize("name", ["../admin", "a/b", "a?x=1", "a" * 65, "sp ace", "%2e%2e", "",
                                  ".", "..", "...", "a/../b", "a#b", "a%2fb", "a\\b", "a\nb"])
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


@pytest.mark.parametrize("name", ["a.b", "my.docs", "v1.2.3", ".hidden", "a..b", "docs_v1-a.x"])
def test_vector_search_accepts_dotted_collection_names(lm, monkeypatch, name):
    """#221: Qdrant allows dots in collection names."""
    seen = []
    vectors = _mock_qdrant(monkeypatch, lambda request: seen.append(str(request.url))
                           or httpx.Response(200, json={"result": []}))
    resp = lm.client.post("/api/vectors/search", params={"collection": name}, json=[0.1, 0.2])
    assert resp.status_code == 200
    assert seen == [f"{vectors.QDRANT_URL}/collections/{name}/points/search"]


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
    assert r.status_code == 409 and "switch" in r.json()["detail"]["message"]
    assert r.json()["detail"]["code"] == "busy"
    assert seeded.env_file.read_text() == before
    assert _alters(seeded) == [] and seeded.exec.find("up") == []


def test_env_write_failure_rolls_the_role_back(seeded, monkeypatch, caplog):
    import logging
    def boom(*a, **k):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(seeded.secrets, "set_env_values", boom)
    before = seeded.env_file.read_text()
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    # fixed words in the response, the OS reason in the log (#356)
    assert r.status_code == 502 and r.json()["detail"]["message"] == seeded.secrets.ROTATION_ROLLED_BACK
    assert "Read-only file system" in caplog.text
    assert seeded.env_file.read_text() == before
    statements = _alters(seeded)
    assert len(statements) == 2
    assert "'langfuse-db-old'" in statements[-1]          # old password put back
    assert seeded.exec.find("up") == []


# ── rotation and switching exclude each other, both ways ────────────────────

def test_switch_is_refused_while_a_rotation_runs(seeded, lm):
    """The rotation holds the slot for its whole run; a switch/stop/schedule
    claim made mid-rotation (while docker is being driven) is refused."""
    seen = {}

    def during_alter(argv):
        seen["claim"] = lm.main._claim_switch()
        seen["rotating"] = lm.state["rotating"]
        seen["activate"] = seeded.client.post("/activate/idle")

    seeded.exec.on(lambda a: "psql" in a, effect=during_alter)
    r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 200
    assert seen["claim"] is False and seen["rotating"] is True
    assert seen["activate"].status_code == 409
    assert "rotation" in seen["activate"].json()["detail"]["message"]
    assert seen["activate"].json()["detail"]["code"] == "busy"
    assert lm.state["rotating"] is False and lm.state["switching"] is False


def test_stop_is_refused_while_a_rotation_runs(seeded, lm):
    seen = {}
    seeded.exec.on(lambda a: "psql" in a,
                   effect=lambda a: seen.setdefault("stop", seeded.client.post("/stop")))
    assert seeded.client.post("/api/secrets/rotate-all").status_code == 200
    assert seen["stop"].status_code == 409
    assert seen["stop"].json()["detail"]["code"] == "busy"


def test_a_second_rotation_is_refused_not_queued(seeded, lm):
    seen = {}
    seeded.exec.on(lambda a: "psql" in a,
                   effect=lambda a: seen.setdefault(
                       "second", seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")))
    assert seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate").status_code == 200
    assert seen["second"].status_code == 409
    assert "already in progress" in seen["second"].json()["detail"]["message"]
    assert seen["second"].json()["detail"]["code"] == "busy"


def test_rotation_releases_the_slot_after_a_failure(seeded, lm):
    seeded.exec.on(lambda a: "psql" in a, rc=1, lines=["boom"])
    r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 502
    assert lm.state["rotating"] is False
    assert lm.main._claim_switch() is True
    lm.state["switching"] = False


def test_failed_restore_after_env_write_failure_is_reported(seeded, monkeypatch):
    """ALTER ROLE back to the old password also fails: the error says so."""
    def boom(*a, **k):
        raise OSError("no space left on device")
    monkeypatch.setattr(seeded.secrets, "set_env_values", boom)
    calls = {"n": 0}

    def fail_restore(argv):
        calls["n"] += 1
    # the forward ALTER succeeds; the restore ALTER fails
    seeded.exec.rules.insert(0, lambda argv: (1, ["restore refused"])
                             if "psql" in argv and calls["n"] >= 1 else None)
    seeded.exec.on(lambda a: "psql" in a, effect=fail_restore)
    r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 502
    # the response says so in fixed words; the role name is in the log (#356)
    assert r.json()["detail"]["message"] == seeded.secrets.ROTATION_NOT_ROLLED_BACK


def test_set_env_values_puts_the_file_back_when_the_write_fails(tmp_path, monkeypatch):
    from api import envfile
    path = tmp_path / ".env"
    path.write_text("A=1\nB=2\n")
    real_open = open
    state = {"first": True}

    def flaky_open(p, mode="r", *a, **k):
        f = real_open(p, mode, *a, **k)
        if str(p) == str(path) and mode == "r+" and state["first"]:
            state["first"] = False
            real_write = f.write

            class W:
                def __getattr__(self, n):
                    return getattr(f, n)

                def __enter__(self):
                    return self

                def __exit__(self, *e):
                    f.close()

                def write(self, data):
                    real_write(data[:3])          # damaged, then the disk "fills"
                    raise OSError("no space left on device")
            return W()
        return f

    monkeypatch.setattr("builtins.open", flaky_open)
    with pytest.raises(OSError):
        envfile.set_env_values(path, {"A": "changed"})
    monkeypatch.undo()
    assert path.read_text() == "A=1\nB=2\n"


# ── vector collection delete (UI-1) ─────────────────────────────────────────

def test_delete_collection_calls_qdrant(lm, monkeypatch):
    seen = []
    vectors = _mock_qdrant(monkeypatch, lambda request: seen.append((request.method, str(request.url)))
                           or httpx.Response(200, json={"result": True, "status": "ok"}))
    resp = lm.client.delete("/api/vectors/collections/docs_v1-a")
    assert resp.status_code == 200
    assert resp.json() == {"status": "deleted", "collection": "docs_v1-a"}
    assert seen == [("DELETE", f"{vectors.QDRANT_URL}/collections/docs_v1-a")]


@pytest.mark.parametrize("name", ["..", ".", "...", "a b", "a/b", "a%2fb", "a?x", "a#b", "a" * 65])
def test_delete_collection_rejects_bad_names_without_calling_qdrant(lm, monkeypatch, name):
    """Called directly: an HTTP client normalises "/collections/.." away before the
    route sees it, so the route's own check is what is under test."""
    import asyncio
    from fastapi import HTTPException
    seen = []
    vectors = _mock_qdrant(monkeypatch, lambda request: seen.append(request) or httpx.Response(200, json={"result": True}))
    with pytest.raises(HTTPException) as e:
        asyncio.run(vectors.delete_collection(name))
    assert e.value.status_code == 400
    assert seen == []


@pytest.mark.parametrize("path", ["/api/vectors/collections/..", "/api/vectors/collections/a%2fb",
                                  "/api/vectors/collections/a b"])
def test_delete_collection_over_http_never_reaches_qdrant_for_odd_paths(lm, monkeypatch, path):
    seen = []
    _mock_qdrant(monkeypatch, lambda request: seen.append(request) or httpx.Response(200, json={"result": True}))
    assert lm.client.delete(path).status_code != 200
    assert seen == []


def test_delete_collection_that_does_not_exist_is_404(lm, monkeypatch):
    replies = [httpx.Response(200, json={"result": False, "status": "ok"}),
               httpx.Response(404, json={"status": {"error": "x"}})]
    _mock_qdrant(monkeypatch, lambda request: replies.pop(0))
    assert lm.client.delete("/api/vectors/collections/nope").status_code == 404
    assert lm.client.delete("/api/vectors/collections/nope").status_code == 404


def test_delete_collection_reports_qdrant_failures(lm, monkeypatch):
    def handler(request):
        if request.url.path.endswith("/down"):
            raise httpx.ConnectError("refused")
        return httpx.Response(500, text="boom")
    _mock_qdrant(monkeypatch, handler)
    r = lm.client.delete("/api/vectors/collections/docs")
    assert r.status_code == 502 and "500" in r.json()["detail"]["message"]
    r = lm.client.delete("/api/vectors/collections/down")
    assert r.status_code == 503 and "Qdrant unavailable" in r.json()["detail"]["message"]


def test_delete_collection_is_admin_only_when_enforcement_is_on(lm):
    from api import access
    assert access.requires_admin("DELETE", "/api/vectors/collections/docs")
    assert not access.requires_admin("GET", "/api/vectors/collections")
    assert not access.requires_admin("POST", "/api/vectors/search")
