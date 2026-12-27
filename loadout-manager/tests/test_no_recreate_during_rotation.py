"""The other direction of test_rotation_during_maintenance.py: an image update, a
rollback, a config update and an Operations restart are refused while a secret
rotation runs. A rotation's own recreate is not refused by that."""
import pytest
from test_no_fabricated_data import dk  # noqa: F401  (fixture)
from test_secrets_api import _running
from test_stack_rollback import _healthy_rollback, _record, stack  # noqa: F401  (fixture)

BUSY = {"message": "A secret rotation is in progress; retry when it finishes", "code": "busy"}
LINE = "data: ERROR: A secret rotation is in progress; try again when it finishes\n\n"


def _held_nothing(api, lm):
    assert lm.main._maintenance == []
    assert not [c for c in api.exec.calls if "up" in c or "restart" in c or "tag" in c]


def test_a_config_update(api, lm):
    api.env_file.write_text("X=1\n")
    lm.state["rotating"] = True
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-value"})
    assert (r.status_code, r.json()["detail"]) == (409, BUSY)
    assert api.env_file.read_text() == "X=1\n"
    _held_nothing(api, lm)

    lm.state["rotating"] = False
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-value"})
    assert r.status_code == 200, r.text


def test_an_image_update(stack, lm, monkeypatch):
    monkeypatch.setattr(stack.stack, "_job", None)
    monkeypatch.setattr(stack.stack, "_job_task", None)
    lm.state["rotating"] = True
    r = stack.client.post("/api/stack/update")
    assert r.text == LINE
    assert "x-job-started" not in r.headers
    assert stack.stack._job is None and not stack.stack._stack_lock.locked()
    _held_nothing(stack, lm)

    lm.state["rotating"] = False
    r = stack.client.post("/api/stack/update")
    assert "x-job-started" in r.headers and "rotation" not in r.text


def test_a_rollback(stack, lm):
    _record(stack)
    _healthy_rollback(stack)
    lm.state["rotating"] = True
    r = stack.client.post("/api/stack/rollback/grafana")
    assert (r.status_code, r.json()["detail"]) == (409, BUSY)
    assert not stack.stack._stack_lock.locked()
    _held_nothing(stack, lm)

    lm.state["rotating"] = False
    r = stack.client.post("/api/stack/rollback/grafana")
    assert r.status_code == 200, r.text


def test_an_operations_restart(dk, lm):  # noqa: F811
    dk.env_file.write_text("X=1\n")
    dk.host.add("grafana", "running")
    lm.state["rotating"] = True
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert (r.status_code, r.json()["detail"]) == (409, BUSY)
    _held_nothing(dk, lm)

    lm.state["rotating"] = False
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("url", ["/api/secrets/WEBUI_SECRET_KEY/rotate", "/api/secrets/rotate-all"])
def test_a_rotation_recreates_to_its_end_and_keeps_an_update_out(api, lm, url):
    api.env_file.write_text("WEBUI_SECRET_KEY=webui-old\n")
    _running(api, "open-webui")
    seen = []
    api.exec.on(lambda a: "up" in a, effect=lambda a: seen.append(
        api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-value"})))
    r = api.client.post(url)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rotated"
    assert [s["status"] for s in r.json()["services"]] == ["recreated"]
    assert [(s.status_code, s.json()["detail"]) for s in seen] == [(409, BUSY)]
    assert lm.state["rotating"] is False and lm.main._maintenance == []
