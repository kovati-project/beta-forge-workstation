"""
GET /api/services says what the Tools page's Restart needs: the container name
(POST /api/operations/restart-service resolves it unambiguously; whisper-stt and
piper-tts are not compose or container names) and whether it is a GPU service
(refused there), so a Restart is offered only where it can work.
"""

from api import runtime
from config import OPT_IN_SERVICES, SERVICE_MAP

from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401


def test_every_service_has_its_container_name(lm, svc):
    svc.install(FakeContainer("searxng", "running"))
    body = svc.api.client.get("/api/services").json()

    # every service, except an opt-in one that was never set up (#276)
    assert {n: s["container"] for n, s in body.items()} == {
        n: c for n, c in SERVICE_MAP.items() if n not in OPT_IN_SERVICES}
    assert body["whisper-stt"]["container"] == "whisper"
    assert body["piper-tts"]["container"] == "piper"


def test_the_container_name_is_what_restart_service_finds(lm, svc):
    """Each name sent back resolves to that very container, never to another
    service with the same compose name (postgres in storage and in auth)."""
    svc.install()
    body = svc.api.client.get("/api/services").json()
    for name, s in body.items():
        entry = runtime.find_service(s["container"])
        if entry is not None:            # a service of a compose file not in this checkout
            assert entry["container"] == s["container"], name


def test_gpu_services_are_marked(lm, svc):
    svc.install()
    body = svc.api.client.get("/api/services").json()

    for name in ("vllm-4gpu", "vllm-embed", "whisper-stt", "comfyui"):
        assert body[name]["gpu"] is True, name
    for name in ("searxng", "qdrant", "piper-tts", "open-webui"):
        assert body[name]["gpu"] is False, name


def test_a_custom_loadout_gpu_assignment_marks_the_service(lm, svc, monkeypatch):
    real = svc.mod._loadout_main().load_profiles

    def with_custom():
        profiles = real()
        profiles["my-searx"] = {"services": ["searxng"], "gpu_assignment": {"searxng": [2]}}
        return profiles
    monkeypatch.setattr(svc.mod._loadout_main(), "load_profiles", with_custom)
    svc.install()
    assert svc.api.client.get("/api/services").json()["searxng"]["gpu"] is True


def test_the_list_answers_when_the_loadouts_cannot_be_read(lm, svc, monkeypatch):
    def broken():
        raise OSError("profiles.yaml unreadable")
    monkeypatch.setattr(svc.mod._loadout_main(), "load_profiles", broken)
    svc.install()
    r = svc.api.client.get("/api/services")
    assert r.status_code == 200
    assert r.json()["vllm-4gpu"]["gpu"] is True        # config.GPU_ASSIGNMENT still marks it
    assert r.json()["searxng"]["gpu"] is False


def test_databases_are_marked_as_restart_service_treats_them(lm, svc):
    """The same rule as restart-service (db_gate.is_database on the compose file
    and service), so the Tools page can say a restart will not recreate it."""
    from api import db_gate
    svc.install()
    body = svc.api.client.get("/api/services").json()
    for name in ("postgres", "authentik-postgres", "dify-db", "qdrant"):
        assert body[name]["database"] is True, name
    for name in ("searxng", "minio", "redis", "dify-redis", "open-webui"):
        assert body[name]["database"] is False, name
    for name, s in body.items():
        entry = runtime.find_service(s["container"])
        if entry is not None:
            assert s["database"] == db_gate.is_database(entry["compose_file"], entry["name"]), name
