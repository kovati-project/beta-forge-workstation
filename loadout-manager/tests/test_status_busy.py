"""GET /status says what else a restart of the manager would cut off (api/restart_busy.py):
``busy``, which the deploy scripts and start-all.sh wait for, and ``restart_stops``,
which they only mention. Each kind of work is run through its own route, /status is
read in the middle of it and again after it."""

import asyncio
import threading

import pytest
from test_cancel_safe_apply import only_running
from test_no_fabricated_data import dk  # noqa: F401  (fixture)
from test_secrets_api import _running
from test_stack_rollback import _healthy_rollback, _record, stack  # noqa: F401  (fixture)
from test_stack_update_job import Gate, ended, http, start  # noqa: F401  (http: fixture)


def status(client):
    r = client.get("/status")
    assert r.status_code == 200, r.text
    return {k: r.json()[k] for k in ("busy", "restart_stops")}


def busy(text):
    return {"busy": text, "restart_stops": None}


IDLE = busy(None)


def during(api, client, word):
    """Collects what /status says while a command with ``word`` in it runs."""
    seen = []
    api.exec.on(lambda a: word in a, effect=lambda a: seen.append(status(client)))
    return seen


def test_nothing_running(api):
    assert status(api.client) == IDLE


@pytest.mark.parametrize("url", ["/api/secrets/WEBUI_SECRET_KEY/rotate", "/api/secrets/rotate-all"])
def test_a_secret_rotation(api, url):
    api.env_file.write_text("WEBUI_SECRET_KEY=webui-old\n")
    _running(api, "open-webui")
    seen = during(api, api.client, "up")
    r = api.client.post(url)
    assert r.status_code == 200, r.text
    assert seen == [busy("a secret rotation")]
    assert status(api.client) == IDLE


def test_a_config_update_is_named_without_its_key(api):
    api.env_file.write_text("X=1\n")
    _running(api, "open-webui")
    seen = []
    api.exec.on(lambda a: "ps" in a, effect=lambda a: seen.append(status(api.client)))
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-value"})
    assert r.status_code == 200, r.text
    assert seen and all(s == busy("a config update") for s in seen), seen
    assert status(api.client) == IDLE


def test_an_operations_restart_is_named_without_its_service(dk):  # noqa: F811
    dk.env_file.write_text("X=1\n")
    dk.host.add("grafana", "running")
    seen = during(dk, dk.client, "up")
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 200, r.text
    assert seen == [busy("a service restart")]
    assert status(dk.client) == IDLE


def test_a_rollback(stack):  # noqa: F811
    _record(stack)
    _healthy_rollback(stack)
    seen = during(stack, stack.client, "up")
    r = stack.client.post("/api/stack/rollback/grafana")
    assert r.status_code == 200, r.text
    assert seen == [busy("a rollback")]
    assert status(stack.client) == IDLE


@pytest.mark.anyio
async def test_an_image_update(stack, lm, monkeypatch, http):  # noqa: F811
    monkeypatch.setattr(stack.stack, "_job", None)
    monkeypatch.setattr(stack.stack, "_job_task", None)
    only_running(stack, "n8n")
    gate = Gate(stack, monkeypatch, "n8n")
    request, leave, _ = await start(lm)
    await asyncio.wait_for(gate.reached.wait(), 5)
    leave.set()                     # the job goes on without its client
    await asyncio.wait_for(request, 5)
    assert (await http.get("/status")).json()["busy"] == "an image update"
    gate.open.set()
    await ended(stack)
    assert (await http.get("/status")).json()["busy"] is None


def test_the_setup_wizards_image_pull(api):
    api.env_file.write_text("X=1\n")
    seen = during(api, api.client, "pull")
    r = api.client.post("/api/setup/provision")
    assert r.status_code == 200, r.text
    assert seen and all(s == busy("an image pull of the setup wizard") for s in seen), seen
    assert status(api.client) == IDLE


def test_a_backup_is_not_waited_for(api):
    """backup.sh runs in a container of its own, which a restart does not reach."""
    seen = during(api, api.client, "loadout-backup")
    r = api.client.post("/api/backup/run")
    assert r.status_code == 200, r.text
    assert seen == [IDLE]


@pytest.mark.parametrize("label, text", [
    ("a stack update", "an image update"),
    ("a stack rollback of litellm", "a rollback"),
    ("a config update (HUGGINGFACE_TOKEN)", "a config update"),
    ("restarting grafana", "a service restart"),
    ("a whisper restart", "a service restart"),
    ("starting whisper-stt", "a service start"),
    ("stopping vllm-huihui", "a service stop"),
    ("something new with secret-thing", "a change to a service"),
])
def test_only_fixed_texts_go_out(api, lm, label, text):
    assert lm.main._claim_maintenance(label)
    try:
        assert status(api.client) == busy(text)
    finally:
        lm.main._release_maintenance(label)
    assert status(api.client) == IDLE


@pytest.mark.parametrize("action, text", [
    ("a start", "a service start"), ("a stop", "a service stop"),
    ("a restart", "a service restart"),
])
def test_an_action_on_a_service_that_uses_no_gpu(api, action, text):
    from api import service_locks
    with service_locks.held(action, "n8n"):
        assert status(api.client) == busy(text)
    assert status(api.client) == IDLE


def test_several_at_once_each_named_once(api, lm):
    from api import service_locks
    labels = ["restarting grafana", "a config update (X)", "restarting n8n"]
    for label in labels:
        assert lm.main._claim_maintenance(label)
    try:
        with service_locks.held("a restart", "grafana"):
            assert status(api.client) == busy("a service restart (also a config update)")
    finally:
        for label in labels:
            lm.main._release_maintenance(label)


def test_a_model_download_is_named_and_not_waited_for(api, monkeypatch, tmp_path):
    from api import hf_download, models
    entered, release = threading.Event(), threading.Event()

    def fetch(*_args):
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(models, "VLLM_MODEL_DIR", tmp_path)
    monkeypatch.setattr(models, "_download_state", {})
    monkeypatch.setattr(hf_download, "list_files",
                        lambda *a, **k: [hf_download.RemoteFile(path="model.safetensors", size=1)])
    monkeypatch.setattr(hf_download, "fetch_file", fetch)
    r = api.client.post("/api/models/vllm/download",
                        json={"repo_id": "org/model", "local_name": "model"})
    assert r.status_code == 200, r.text
    try:
        assert entered.wait(5)
        assert status(api.client) == {"busy": None, "restart_stops": "a model download"}
        assert api.client.post("/api/models/vllm/download/cancel").status_code == 200
        assert status(api.client) == IDLE    # being cancelled: nothing to start again
    finally:
        release.set()
    for _ in range(500):
        if models._download_state["status"] not in ("running", "cancelling"):
            break
        threading.Event().wait(0.01)
    assert status(api.client) == IDLE
