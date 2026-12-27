"""
GET /api/services names the active loadout that includes each service
(``managed_by_loadout``, #705). The Tools card shows it as text; it locks
nothing. None when the active loadout does not include the service, when no
loadout is active, while a switch runs, and when the loadouts cannot be read:
the list answers in every case.
"""

from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401


def _owners(body):
    return {n: s["managed_by_loadout"] for n, s in body.items() if s["managed_by_loadout"]}


def test_the_active_loadout_names_the_services_it_includes(lm, svc):
    lm.state.update(active_profile="inference-4gpu", switching=False)
    svc.install(FakeContainer("searxng", "running"))
    body = svc.api.client.get("/api/services").json()

    # whisper-stt is the compose service whisper in profiles.yaml.
    assert _owners(body) == {n: "inference-4gpu" for n in ("vllm-4gpu", "vllm-embed", "whisper-stt")}
    assert body["searxng"]["managed_by_loadout"] is None
    assert body["vllm-pair-a"]["managed_by_loadout"] is None


def test_a_service_outside_the_active_loadout_is_null(lm, svc):
    lm.state.update(active_profile="training-lora-text", switching=False)
    svc.install()
    body = svc.api.client.get("/api/services").json()
    assert body["vllm-4gpu"]["managed_by_loadout"] is None
    assert body["axolotl"]["managed_by_loadout"] == "training-lora-text"


def test_no_active_loadout_is_null_everywhere(lm, svc):
    lm.state.update(active_profile=None, switching=False)
    svc.install()
    body = svc.api.client.get("/api/services").json()
    assert body and all(s["managed_by_loadout"] is None for s in body.values())


def test_null_everywhere_while_a_switch_runs(lm, svc):
    lm.state.update(active_profile="inference-4gpu", switching=True)
    svc.install()
    body = svc.api.client.get("/api/services").json()
    assert all(s["managed_by_loadout"] is None for s in body.values())


def test_an_active_loadout_no_longer_in_the_profiles_is_null(lm, svc):
    lm.state.update(active_profile="deleted-custom", switching=False)
    svc.install()
    body = svc.api.client.get("/api/services").json()
    assert all(s["managed_by_loadout"] is None for s in body.values())


def test_the_list_answers_with_null_when_the_loadouts_cannot_be_read(lm, svc, monkeypatch):
    def broken():
        raise OSError("profiles.yaml unreadable")
    monkeypatch.setattr(svc.mod._loadout_main(), "load_profiles", broken)
    lm.state.update(active_profile="inference-4gpu", switching=False)
    svc.install()
    r = svc.api.client.get("/api/services")
    assert r.status_code == 200
    assert all(s["managed_by_loadout"] is None for s in r.json().values())


def test_the_list_answers_with_null_without_the_loadout_state(lm, svc, monkeypatch):
    monkeypatch.setattr(svc.mod, "_loadout_main", lambda: None)
    svc.install()
    r = svc.api.client.get("/api/services")
    assert r.status_code == 200
    assert all(s["managed_by_loadout"] is None for s in r.json().values())


def test_the_list_answers_with_null_when_the_loadout_state_is_broken(lm, svc, monkeypatch):
    class Broken(dict):        # the fixture's teardown still update()s it
        def get(self, key, default=None):
            raise RuntimeError("state unreadable")
    monkeypatch.setattr(svc.mod._loadout_main(), "state", Broken(svc.mod._loadout_main().state))
    svc.install()
    r = svc.api.client.get("/api/services")
    assert r.status_code == 200
    assert all(s["managed_by_loadout"] is None for s in r.json().values())
