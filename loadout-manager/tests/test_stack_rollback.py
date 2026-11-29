"""
POST /api/stack/rollback/{service} (#176).

It used to answer "rolling back" and do nothing. /api/stack/update now records the
image a service ran before it was changed, and rollback tags that image id back
onto the compose image reference and recreates the service.

docker and docker compose are FakeExec (no real command runs). These prove which
commands are built, in which order, and that every return code is checked; they
cannot prove that a live docker accepts them (see the PR for the host check).
"""

import json
import re
from pathlib import Path

import pytest

DOCKER = Path(__file__).resolve().parents[2] / "docker"

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
REF = "grafana/grafana:11.0"


@pytest.fixture
def stack(api, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    monkeypatch.setattr(stack_mod, "PREVIOUS_IMAGES_PATH",
                        str(api.tmp / "data" / "loadout-manager" / "previous.json"))
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text("X=1\n")
    api.stack = stack_mod
    api.record_path = Path(stack_mod.PREVIOUS_IMAGES_PATH)
    return api


def _record(api, service="grafana", image_id=OLD, ref=REF):
    api.record_path.parent.mkdir(parents=True, exist_ok=True)
    api.record_path.write_text(json.dumps(
        {service: {"image_id": image_id, "image_ref": ref, "recorded_at": "2026-11-28T00:00:00"}}))


def _rollback(api, service="grafana"):
    return api.client.post(f"/api/stack/rollback/{service}")


def _is(*words):
    return lambda a: all(w in a for w in words)


def _post_update(api):
    r = api.client.post("/api/stack/update")
    return re.findall(r"^data: (.*)$", r.text, re.M)


def _stored(api):
    return json.loads(api.record_path.read_text())


# ── rollback ─────────────────────────────────────────────────────────────────

def test_rollback_tags_the_previous_image_then_recreates_without_pulling(stack):
    _record(stack)
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    r = _rollback(stack)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "rolled back", "service": "grafana", "image": REF, "image_id": OLD}
    calls = stack.exec.calls
    assert ["docker", "image", "inspect", "--format", "{{.Id}}", OLD] in calls
    assert ["docker", "tag", OLD, REF] in calls
    (up,) = [c for c in calls if "up" in c]
    assert up[:3] == ["docker", "compose", "--ansi"]
    assert up[-5:] == ["up", "-d", "--no-deps", "--force-recreate", "grafana"]
    assert up[up.index("--project-directory") + 1] == "/srv/beta-workstation/docker"
    assert not stack.exec.find("pull")
    assert calls.index(["docker", "tag", OLD, REF]) < calls.index(up)


def test_rollback_clears_the_record_it_used(stack):
    _record(stack)
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    _rollback(stack)
    assert _stored(stack) == {}
    assert _rollback(stack).status_code == 404   # nothing left to roll back to


def test_rollback_accepts_the_container_name(stack):
    _record(stack)
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    assert _rollback(stack, "grafana").status_code == 200


def test_unknown_service_is_404(stack):
    r = _rollback(stack, "no-such-service")
    assert r.status_code == 404
    assert stack.exec.calls == []


def test_no_recorded_image_is_404_and_runs_nothing(stack):
    r = _rollback(stack)
    assert r.status_code == 404
    assert "No previous image" in r.json()["detail"]
    assert stack.exec.calls == []


@pytest.mark.parametrize("name", ["vllm-4gpu", "vllm-embed", "comfyui", "axolotl"])
def test_gpu_and_loadout_services_are_refused_with_409(stack, name):
    _record(stack, service=name)
    r = _rollback(stack, name)
    assert r.status_code == 409
    assert "loadout" in r.json()["detail"]
    assert stack.exec.calls == []


def test_gpu_service_by_device_ids_is_refused(stack, monkeypatch):
    """The runtime rule (profiles.yaml gpu_assignment / compose device_ids) applies too,
    not only stack's own list."""
    _record(stack)
    monkeypatch.setattr(stack.stack.runtime, "is_gpu_service", lambda entry: True)
    assert _rollback(stack).status_code == 409
    assert stack.exec.calls == []


def test_loadout_manager_is_not_a_stack_service(stack):
    """It is not updated by /api/stack/update (it cannot recreate itself), so it has
    no previous image to go back to."""
    assert _rollback(stack, "loadout-manager").status_code == 404
    assert stack.exec.calls == []


def test_previous_image_gone_from_the_host_is_409_and_nothing_is_changed(stack):
    _record(stack)
    stack.exec.on(_is("image", "inspect"), rc=1, lines=["Error: No such image"])
    r = _rollback(stack)
    assert r.status_code == 409
    assert "no longer on this host" in r.json()["detail"]
    assert not stack.exec.find("tag")
    assert not [c for c in stack.exec.calls if "up" in c]
    assert "grafana" in _stored(stack)


def test_failed_tag_is_502_and_does_not_recreate(stack):
    _record(stack)
    stack.exec.on(_is("tag"), rc=1, lines=["tag failed"])
    r = _rollback(stack)
    assert r.status_code == 502
    assert "tag failed" in r.json()["detail"]
    assert not [c for c in stack.exec.calls if "up" in c]
    assert "grafana" in _stored(stack)


def test_failed_recreate_is_502_and_keeps_the_record(stack):
    _record(stack)
    stack.exec.on(_is("up"), rc=1, lines=["Error: cannot start"])
    r = _rollback(stack)
    assert r.status_code == 502
    assert "recreating grafana failed" in r.json()["detail"]
    assert "cannot start" in r.json()["detail"]
    assert "grafana" in _stored(stack)


def test_service_not_running_afterwards_is_502(stack):
    _record(stack)   # `ps` answers with no container
    r = _rollback(stack)
    assert r.status_code == 502
    assert "not running" in r.json()["detail"]
    assert "grafana" in _stored(stack)


def test_failed_status_check_is_502(stack):
    _record(stack)
    stack.exec.on(_is("ps"), rc=1, lines=["no such service"])
    assert _rollback(stack).status_code == 502


def test_unreadable_record_file_is_500_not_404(stack):
    stack.record_path.parent.mkdir(parents=True)
    stack.record_path.write_text("{not json")
    assert _rollback(stack).status_code == 500
    assert stack.exec.calls == []


# ── recording at update time ─────────────────────────────────────────────────

def _fake_images(api, before=OLD, after=NEW, ref=REF):
    """`docker inspect <container>` says the container runs `before`; the tag then
    points at `after` (what the pull fetched)."""
    api.exec.on(_is("ps"), lines=["c0ffee"])
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"], lines=[f"{before} {ref}"])
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"], lines=[after])


def test_update_records_the_image_a_changed_service_ran_before(stack):
    _fake_images(stack)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    rec = _stored(stack)["grafana"]
    assert rec["image_id"] == OLD and rec["image_ref"] == REF and rec["recorded_at"]
    # read before the service was recreated
    calls = stack.exec.calls
    inspect_i = next(i for i, c in enumerate(calls) if c[:2] == ["docker", "inspect"])
    up_i = next(i for i, c in enumerate(calls) if c[-2:] == ["--no-deps", "grafana"])
    assert inspect_i < up_i


def test_update_that_changed_nothing_keeps_the_older_record(stack):
    _record(stack, image_id="sha256:" + "c" * 64)
    _fake_images(stack, before=NEW, after=NEW)
    _post_update(stack)
    assert _stored(stack)["grafana"]["image_id"] == "sha256:" + "c" * 64


def test_update_overwrites_the_record_when_the_image_changed_again(stack):
    _record(stack, image_id="sha256:" + "c" * 64)
    _fake_images(stack)
    _post_update(stack)
    assert _stored(stack)["grafana"]["image_id"] == OLD


def test_update_does_not_record_a_failed_up(stack):
    _fake_images(stack)
    stack.exec.on(lambda a: "up" in a and a[-1] == "grafana", rc=1, lines=["boom"])
    lines = _post_update(stack)
    assert lines[-1].startswith("Update finished with")
    assert not stack.record_path.exists() or "grafana" not in _stored(stack)


def test_update_says_when_the_previous_image_could_not_be_read(stack):
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"], rc=1, lines=["no such container"])
    lines = _post_update(stack)
    assert any(l.startswith("Note: grafana: could not read its previous image") for l in lines)
    assert lines[-1] == "Update complete"      # the update itself is not failed by this
    assert not stack.record_path.exists()


def test_update_then_rollback_round_trip(stack):
    _fake_images(stack)
    _post_update(stack)
    stack.exec.calls.clear()
    assert _rollback(stack).status_code == 200
    assert ["docker", "tag", OLD, REF] in stack.exec.calls


def test_record_is_written_atomically(stack, monkeypatch):
    """A failure while writing leaves the old file intact and no temp files behind."""
    _record(stack)
    before = stack.record_path.read_text()
    import os as _os
    monkeypatch.setattr(stack.stack.os, "replace",
                        lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        stack.stack._record_previous("langfuse", OLD, "x:1")
    assert stack.record_path.read_text() == before
    assert [p.name for p in stack.record_path.parent.iterdir()] == [stack.record_path.name]


def test_images_list_reports_the_previous_digest(stack, monkeypatch):
    from types import SimpleNamespace
    _record(stack)
    # #165: the listing reads the started reference from attrs["Config"]["Image"]
    c = SimpleNamespace(name="grafana", image=SimpleNamespace(id=NEW, tags=[REF]),
                        attrs={"Config": {"Image": REF}})
    monkeypatch.setattr(stack.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False: [c])))
    (img,) = stack.client.get("/api/stack/images").json()["images"]
    assert img["previous_digest"] == OLD
    assert img["image"] == REF and img["digest"] == NEW
