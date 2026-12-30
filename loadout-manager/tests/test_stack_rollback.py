"""
POST /api/stack/rollback/{service} (#176).

It used to answer "rolling back" and do nothing. /api/stack/update now records the
image a service ran before it was changed, and rollback tags that image id back
onto the compose image reference and recreates the service.

docker and docker compose are FakeExec (no real command runs). These prove which
commands are built, in which order, and that every return code is checked; they
cannot prove that a live docker accepts them (see the PR for the host check).
"""

import asyncio
import json
import re
from pathlib import Path

import pytest
import yaml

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

    async def no_pause(_seconds):
        pass
    monkeypatch.setattr(stack_mod.db_gate, "_sleep", no_pause)
    api.env_file.write_text("X=1\n")
    api.stack = stack_mod
    api.record_path = Path(stack_mod.PREVIOUS_IMAGES_PATH)
    return api


def _key(service="grafana"):
    """Record key: ``<compose file>:<compose service>`` of an update-managed service."""
    from api.stack import _compose_service
    from config import COMPOSE_FILES
    return f"{COMPOSE_FILES[service]}:{_compose_service(service)}"


def _record(api, service="grafana", image_id=OLD, ref=REF, key=None):
    api.record_path.parent.mkdir(parents=True, exist_ok=True)
    api.record_path.write_text(json.dumps(
        {key or _key(service): {"image_id": image_id, "image_ref": ref,
                                "recorded_at": "2026-11-28T00:00:00"}}))


def _labels(api, container="grafana", project="ai-monitoring", service="grafana", rc=0):
    """What `docker inspect` reports as the compose labels of the container."""
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "com.docker.compose" in " ".join(a),
                rc=rc, lines=[f"{project}|{service}"])


def _runs(api, image_id=OLD, ref=REF):
    """What `docker inspect` reports as the running container's image id and reference."""
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a),
                lines=[f"{image_id} {ref}"])


def _healthy_rollback(api, **kw):
    """Everything a successful rollback of grafana needs the fake host to say."""
    _labels(api)
    api.exec.on(_is("ps"), lines=["c0ffee"])
    _runs(api, **kw)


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
    _healthy_rollback(stack)
    r = _rollback(stack)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "rolled back", "service": "grafana",
                        "compose_file": "compose.monitoring.yml", "compose_service": "grafana",
                        "image": REF, "image_id": OLD, "verified": True}
    calls = stack.exec.calls
    assert ["docker", "image", "inspect", "--format", "{{.Id}}", OLD] in calls
    assert ["docker", "tag", OLD, REF] in calls
    (up,) = [c for c in calls if "up" in c]
    assert up[:3] == ["docker", "compose", "--ansi"]
    assert up[-5:] == ["up", "-d", "--no-deps", "--force-recreate", "grafana"]
    assert up[up.index("--project-directory") + 1] == "/srv/beta-workstation/docker"
    assert up[up.index("-f") + 1].endswith("compose.monitoring.yml")
    assert not stack.exec.find("pull")
    assert calls.index(["docker", "tag", OLD, REF]) < calls.index(up)


def test_rollback_clears_the_record_it_used(stack):
    _record(stack)
    _healthy_rollback(stack)
    _rollback(stack)
    assert _stored(stack) == {}
    assert _rollback(stack).status_code == 404   # nothing left to roll back to


def test_rollback_accepts_the_container_name(stack):
    _record(stack)
    _healthy_rollback(stack)
    assert _rollback(stack, "grafana").status_code == 200


def test_unknown_service_is_404(stack):
    r = _rollback(stack, "no-such-service")
    assert r.status_code == 404
    assert stack.exec.calls == []


def test_no_recorded_image_is_404_and_runs_nothing(stack):
    r = _rollback(stack)
    assert r.status_code == 404
    assert "No previous image" in r.json()["detail"]["message"]
    assert stack.exec.calls == []


@pytest.mark.parametrize("name", ["vllm-4gpu", "vllm-embed", "comfyui", "axolotl"])
def test_gpu_and_loadout_services_are_refused_with_409(stack, name):
    _record(stack, service=name)
    r = _rollback(stack, name)
    assert r.status_code == 409
    assert "then stop the loadout and activate it again" in r.json()["detail"]["message"]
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
    _labels(stack)
    stack.exec.on(_is("image", "inspect"), rc=1, lines=["Error: No such image"])
    r = _rollback(stack)
    assert r.status_code == 409
    assert "no longer on this host" in r.json()["detail"]["message"]
    assert not stack.exec.find("tag")
    assert not [c for c in stack.exec.calls if "up" in c]
    assert _key() in _stored(stack)


def test_failed_tag_is_502_and_does_not_recreate(stack):
    _record(stack)
    _labels(stack)
    stack.exec.on(_is("tag"), rc=1, lines=["tag failed"])
    r = _rollback(stack)
    assert r.status_code == 502
    assert "docker tag" in r.json()["detail"]["message"] and "tag failed" not in r.json()["detail"]["message"]
    assert not [c for c in stack.exec.calls if "up" in c]
    assert _key() in _stored(stack)


def test_failed_recreate_is_502_keeps_the_record_and_puts_the_tag_back(stack):
    _record(stack)
    _labels(stack)
    # the reference pointed at NEW before the rollback moved it
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == REF, lines=[NEW])
    stack.exec.on(_is("up"), rc=1, lines=["Error: cannot start"])
    r = _rollback(stack)
    assert r.status_code == 502
    assert "recreating grafana failed" in r.json()["detail"]["message"]
    assert "cannot start" not in r.json()["detail"]["message"]
    assert _key() in _stored(stack)
    tags = stack.exec.find("tag")
    assert tags == [["docker", "tag", OLD, REF], ["docker", "tag", NEW, REF]]
    assert "pointed back" in r.json()["detail"]["message"]


def _tag_was_newer(api, ref=REF):
    """Before the rollback moved it, the reference pointed at NEW."""
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == ref, lines=[NEW])


def _newer_command(service, verb="pull", compose_file="compose.monitoring.yml", up=None):
    compose = f"docker compose --env-file docker/.env -f docker/{compose_file}"
    return f"{compose} {verb} {service} && {compose} up -d {up or '--no-deps ' + service}"


def _assert_left_on_previous(api, response, command, ref=REF):
    """The reference stays on the previous image, and the message says so and ends
    with what brings the newer one back."""
    assert response.status_code == 502
    message = response.json()["detail"]["message"]
    assert f"{ref} now points at the previous image" in message
    assert message.endswith(f"in the repository directory: {command}")
    assert api.exec.find("tag") == [["docker", "tag", OLD, ref]]
    return message


def test_service_not_running_afterwards_is_502_and_says_where_the_tag_is(stack):
    _record(stack)
    _labels(stack)      # `ps` answers with no container
    _tag_was_newer(stack)
    _runs(stack)        # the stopped container was created from the previous image
    message = _assert_left_on_previous(stack, _rollback(stack), _newer_command("grafana"))
    assert "not running" in message
    assert _key() in _stored(stack)


@pytest.mark.parametrize("ps_rc,readable", [(0, False), (1, False), (1, True)])
def test_what_docker_did_not_confirm_is_not_claimed(stack, ps_rc, readable):
    """The container is gone, or docker stopped answering after the recreate."""
    _record(stack)
    _labels(stack)
    _tag_was_newer(stack)
    stack.exec.on(_is("ps"), rc=ps_rc)
    if readable:
        _runs(stack)
    else:
        stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a), rc=1)
    message = _assert_left_on_previous(stack, _rollback(stack), _newer_command("grafana"))
    assert "NOT verified" in message
    assert "from the previous image" not in message and "not running" not in message
    assert _key() in _stored(stack)


def test_a_stopped_container_on_a_different_image_puts_the_tag_back(stack):
    """A pin edited since the update, and the other image does not start."""
    _record(stack)
    _labels(stack)      # `ps` answers with no container
    _tag_was_newer(stack)
    _runs(stack, image_id=NEW, ref="grafana/grafana:12.0")
    r = _rollback(stack)
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert "Rollback failed" in message and "is not running" in message and "pin" in message
    assert "from the previous image" not in message and "pointed back" in message
    assert stack.exec.find("tag")[-1] == ["docker", "tag", NEW, REF]
    assert _key() in _stored(stack)


def test_a_different_image_is_not_called_stopped_when_the_status_is_unknown(stack):
    _record(stack)
    _labels(stack)
    _tag_was_newer(stack)
    stack.exec.on(_is("ps"), rc=1)
    _runs(stack, image_id=NEW, ref="grafana/grafana:12.0")
    message = _rollback(stack).json()["detail"]["message"]
    assert "Rollback failed" in message and "pointed back" in message
    assert "not running" not in message


@pytest.mark.parametrize("service,project,compose_file,ref,verb,up", [
    # built on this host: an update pulls nothing for it
    ("minio", "ai-storage", "compose.storage.yml", "kovati/minio:1", "build", "minio"),
    ("caddy", "ai-caddy", "compose.caddy.yml", "caddy:2.11.9-alpine", "pull", "caddy"),
])
def test_the_command_for_the_newer_image_follows_the_compose_file(
        stack, service, project, compose_file, ref, verb, up):
    _record(stack, key=_key(service), ref=ref)
    _labels(stack, container=service, project=project, service=service)
    _tag_was_newer(stack, ref)
    _assert_left_on_previous(stack, _rollback(stack, service),
                             _newer_command(service, verb, compose_file, up), ref)


def test_failed_status_check_is_502(stack):
    _record(stack)
    _labels(stack)
    stack.exec.on(_is("ps"), rc=1, lines=["no such service"])
    assert _rollback(stack).status_code == 502


def test_container_on_a_different_image_is_a_failed_rollback_not_success(stack):
    """compose resolved the image reference to something else (a pin edited in
    docker/.env since the update): the container runs the OTHER image. The response
    must say so, keep the record and put the tag back."""
    _record(stack)
    _healthy_rollback(stack, image_id=NEW, ref="grafana/grafana:12.0")
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == REF, lines=[NEW])
    r = _rollback(stack)
    assert r.status_code == 502
    detail = r.json()["detail"]["message"]
    assert "Rollback failed" in detail and "grafana/grafana:12.0" in detail and "pin" in detail
    assert _key() in _stored(stack)
    assert ["docker", "tag", NEW, REF] in stack.exec.calls


def test_unreadable_running_image_is_not_reported_as_rolled_back(stack):
    _record(stack)
    _labels(stack)
    _tag_was_newer(stack)
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a),
                  rc=1, lines=["no such container"])
    message = _assert_left_on_previous(stack, _rollback(stack), _newer_command("grafana"))
    assert "NOT verified" in message
    assert _key() in _stored(stack)


def test_digest_pinned_reference_is_refused_before_anything_changes(stack):
    _record(stack, ref="grafana/grafana@sha256:" + "d" * 64)
    r = _rollback(stack)
    assert r.status_code == 409 and "pinned by digest" in r.json()["detail"]["message"]
    assert stack.exec.calls == []


def test_unreadable_record_file_is_500_not_404(stack):
    stack.record_path.parent.mkdir(parents=True)
    stack.record_path.write_text("{not json")
    assert _rollback(stack).status_code == 500
    assert stack.exec.calls == []


def test_rollback_and_update_do_not_overlap(stack):
    _record(stack)
    stack.stack._stack_lock._locked = True      # an update (or rollback) is running
    try:
        r = _rollback(stack)
        assert r.status_code == 409 and "already running" in r.json()["detail"]["message"]
        assert r.json()["detail"]["code"] == "busy"
        assert stack.exec.calls == []
        assert stack.client.post("/api/stack/update").status_code == 409
    finally:
        stack.stack._stack_lock._locked = False


def test_update_releases_the_lock_when_it_finishes(stack):
    _post_update(stack)
    assert not stack.stack._stack_lock.locked()


# ── name collisions: one service name, two compose projects ──────────────────

def test_authentik_postgres_is_never_the_shared_storage_postgres(stack):
    """`postgres` is the compose service name of BOTH the shared database
    (compose.storage.yml, container `postgres`) and Authentik's own database
    (compose.auth.yml, container `authentik-postgres`). Clicking the Authentik row
    must not re-tag or recreate the shared one."""
    # a record exists for the shared database only (the update flow manages that one)
    _record(stack, service="postgres", image_id=OLD, ref="postgres:16")
    assert _key("postgres") == "compose.storage.yml:postgres"
    r = _rollback(stack, "authentik-postgres")
    assert r.status_code == 409
    assert "authentik-postgres" in r.json()["detail"]["message"] and "compose.auth.yml" in r.json()["detail"]["message"]
    assert stack.exec.calls == []          # nothing was tagged, nothing recreated
    assert _key("postgres") in _stored(stack)


def test_authentik_postgres_by_service_name_does_not_reach_the_shared_one(stack):
    """The ambiguous bare name `postgres` resolves to the shared database
    (`postgres` is also that container's name), not to Authentik's."""
    r = _rollback(stack, "postgres")
    assert r.status_code == 409 and "compose.storage.yml" in r.json()["detail"]["message"]
    assert "compose.auth.yml" not in r.json()["detail"]["message"]


def test_redis_resolves_to_authentiks_redis_and_its_own_record(stack):
    _record(stack, service="redis", image_id=OLD, ref="redis:7")
    _labels(stack, project="ai-auth-stack", service="redis")
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    _runs(stack, ref="redis:7")
    r = _rollback(stack, "authentik-redis")
    assert r.status_code == 200, r.text
    (up,) = [c for c in stack.exec.calls if "up" in c]
    assert up[up.index("-f") + 1].endswith("compose.auth.yml") and up[-1] == "redis"
    assert r.json()["service"] == "authentik-redis"


def test_a_container_that_is_not_the_resolved_compose_service_is_refused(stack):
    """The container carrying the name belongs to another compose project (for
    example a hand-run look-alike): refuse before touching anything."""
    _record(stack)
    _labels(stack, project="ai-auth-stack")   # NOT ai-monitoring
    r = _rollback(stack)
    assert r.status_code == 409 and "refusing" in r.json()["detail"]["message"]
    assert not stack.exec.find("tag") and not [c for c in stack.exec.calls if "up" in c]


def test_a_container_without_compose_labels_is_refused(stack):
    _record(stack)
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "com.docker.compose" in " ".join(a),
                  lines=["|"])
    assert _rollback(stack).status_code == 409
    assert not stack.exec.find("tag")


# ── recording at update time ─────────────────────────────────────────────────

def _fake_images(api, before=OLD, after=NEW, ref=REF):
    """`docker inspect <container>` says the container runs `before`; the tag then
    points at `after` (what the pull fetched)."""
    api.exec.on(_is("ps"), lines=["c0ffee"])
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "State.Health" not in a[-2],
                lines=[f"{before} {ref}"])
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"], lines=[after])


def test_update_records_the_image_a_changed_service_ran_before(stack):
    _fake_images(stack)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    rec = _stored(stack)[_key()]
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
    assert _stored(stack)[_key()]["image_id"] == "sha256:" + "c" * 64


def test_update_overwrites_the_record_when_the_image_changed_again(stack):
    _record(stack, image_id="sha256:" + "c" * 64)
    _fake_images(stack)
    _post_update(stack)
    assert _stored(stack)[_key()]["image_id"] == OLD


def test_update_does_not_record_a_failed_up(stack):
    _fake_images(stack)
    stack.exec.on(lambda a: "up" in a and a[-1] == "grafana", rc=1, lines=["boom"])
    lines = _post_update(stack)
    assert lines[-1].startswith("Update finished with")
    assert not stack.record_path.exists() or _key() not in _stored(stack)


def test_update_says_when_the_previous_image_could_not_be_read(stack):
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "State.Health" not in a[-2],
                  rc=1, lines=["no such container"])
    lines = _post_update(stack)
    assert any(l.startswith("Note: grafana: could not read its previous image") for l in lines)
    assert lines[-1] == "Update complete"      # the update itself is not failed by this
    assert not stack.record_path.exists()


def test_update_then_rollback_round_trip(stack):
    _fake_images(stack)
    _post_update(stack)
    stack.exec.calls.clear()
    stack.exec.rules.clear()
    _healthy_rollback(stack)
    assert _rollback(stack).status_code == 200
    assert ["docker", "tag", OLD, REF] in stack.exec.calls


def test_record_is_written_atomically(stack, monkeypatch):
    """A failure while writing leaves the old file intact and no temp files behind."""
    _record(stack)
    before = stack.record_path.read_text()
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


def _list_images(api, monkeypatch, *names, ref=REF):
    """GET /stack/images with these containers, all of one image, listed in this order."""
    from types import SimpleNamespace
    containers = [SimpleNamespace(name=n, attrs={"Config": {"Image": ref}, "Image": NEW})
                  for n in names]
    monkeypatch.setattr(api.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False: containers)))
    r = api.client.get("/api/stack/images")
    assert r.status_code == 200, r.text
    return {i["service"]: i["previous_digest"] for i in r.json()["images"]}


@pytest.mark.parametrize("order", [("authentik", "authentik-worker"),
                                   ("authentik-worker", "authentik")])
def test_images_list_has_the_server_and_the_worker_and_offers_rollback_on_the_server(
        stack, monkeypatch, order):
    """Both run one image and both have a record; only the server can be rolled back."""
    _ak_records(stack)
    assert _list_images(stack, monkeypatch, *order, ref=AK_REF) == \
        {"authentik": OLD, "authentik-worker": None}


def test_images_list_names_what_is_rolled_back_with_the_server(stack, monkeypatch):
    from types import SimpleNamespace
    _ak_records(stack)
    containers = [SimpleNamespace(name=n, attrs={"Config": {"Image": AK_REF}, "Image": NEW})
                  for n in ("authentik", "authentik-worker")]
    monkeypatch.setattr(stack.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False: containers)))
    images = stack.client.get("/api/stack/images").json()["images"]
    assert {i["service"]: i.get("rolls_back_with") for i in images} == \
        {"authentik": ["authentik-worker"], "authentik-worker": None}


@pytest.mark.parametrize("container,key", [
    ("searxng", "compose.webui.yml:searxng"),          # not applied by the update
    ("vllm-embed", "compose.inference.yml:vllm-embed"),  # loadout-owned
    ("authentik-worker", "compose.auth.yml:authentik-worker"),
    ("postgres", "compose.storage.yml:postgres"),
])
def test_images_list_offers_no_rollback_that_is_always_refused(stack, monkeypatch, container, key):
    _record(stack, key=key)
    assert _list_images(stack, monkeypatch, container) == {container: None}
    assert _rollback(stack, container).status_code in (404, 409)
    assert stack.exec.calls == []


def test_images_list_offers_no_rollback_to_a_reference_pinned_by_digest(stack, monkeypatch):
    """It cannot be re-tagged, so the rollback always answers 409."""
    _record(stack, ref="grafana/grafana@sha256:" + "a" * 64)
    assert _list_images(stack, monkeypatch, "grafana") == {"grafana": None}
    assert _rollback(stack).status_code == 409


def test_every_update_managed_service_is_a_compose_service_of_its_file(stack):
    """The update flow runs `compose -f <file> ps/up <service>`: that name must be
    a service key in that file. (SERVICE_MAP maps redis to its container name,
    authentik-redis, which is not a compose service.)"""
    import yaml
    from config import COMPOSE_FILES
    for name, f in COMPOSE_FILES.items():
        services = yaml.safe_load((DOCKER / f).read_text())["services"]
        assert stack.stack._compose_service(name) in services, f"{name} -> {f}"


def test_update_applies_authentiks_redis_by_its_compose_service_name(stack):
    stack.exec.on(lambda a: "ps" in a and a[-1] in ("redis", "authentik-redis"), lines=["c0ffee"])
    _post_update(stack)
    ups = [c for c in stack.exec.calls if "up" in c and c[c.index("-f") + 1].endswith("compose.auth.yml")]
    assert any(c[-1] == "redis" for c in ups) and not any(c[-1] == "authentik-redis" for c in ups)


def test_lock_is_held_until_a_detached_caddy_apply_finishes(stack, monkeypatch):
    """The client drops when Caddy is recreated; the apply continues detached and a
    rollback must still be refused until it is done."""
    import asyncio
    gate = {}

    async def fake_apply(name, compose_file, report=None, changing=None):
        if name == "caddy":
            await gate["ev"].wait()
        return ([f"✓ {name} is up to date"], None)

    async def drive():
        gate["ev"] = asyncio.Event()
        monkeypatch.setattr(stack.stack, "_apply_service", fake_apply)
        resp = await stack.stack.update_all_services()
        seen = []

        async def consume():
            async for chunk in resp.body_iterator:
                seen.append(chunk)

        t = asyncio.ensure_future(consume())
        for _ in range(300):
            await asyncio.sleep(0)
            if any("Applying caddy last" in c for c in seen):
                break
        await asyncio.sleep(0)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        held_while_detached = stack.stack._stack_lock.locked()
        gate["ev"].set()
        await asyncio.sleep(0.05)
        return held_while_detached, stack.stack._stack_lock.locked()

    during, after = asyncio.run(drive())
    assert during is True and after is False


# ── Authentik: the worker follows the server ─────────────────────────────────

AK_REF = "beryju/authentik:2025.2.4"


def _auth_ups(api):
    return [c for c in api.exec.calls
            if "up" in c and c[c.index("-f") + 1].endswith("compose.auth.yml")]


def _ak_fake(api, worker_running=True, ref=AK_REF, before=OLD, after=NEW):
    """Authentik server and worker run `before`; the pulled tag is `after`."""
    def ps(a):
        return "ps" in a and a[-1] in ("authentik", "authentik-worker", "caddy") \
            and (worker_running or a[-1] != "authentik-worker")
    api.exec.on(ps, lines=["c0ffee"])     # `ps -q` prints a container id, which is what gets inspected
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-1] == "c0ffee", lines=[f"{before} {ref}"])
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == ref, lines=[after])


def test_update_recreates_the_authentik_worker_right_after_the_server(stack):
    _ak_fake(stack)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    ups = [c[-1] for c in _auth_ups(stack)]
    assert "authentik" in ups and "authentik-worker" in ups
    assert ups.index("authentik-worker") == ups.index("authentik") + 1
    assert "✓ authentik-worker is up to date" in lines
    # --no-deps: the worker's apply never touches postgres or redis
    assert all("--no-deps" in c for c in _auth_ups(stack))
    # still before Caddy, which cuts the connection
    calls = stack.exec.calls
    worker_up = next(i for i, c in enumerate(calls) if c[-2:] == ["--no-deps", "authentik-worker"])
    # caddy is brought up without --no-deps, so its init container runs first (#68)
    caddy_up = next(i for i, c in enumerate(calls) if c[-3:] == ["up", "-d", "caddy"])
    assert worker_up < caddy_up


def test_update_records_the_previous_image_of_both_authentik_services(stack):
    _ak_fake(stack)
    _post_update(stack)
    rec = _stored(stack)
    assert rec["compose.auth.yml:authentik"]["image_id"] == OLD
    assert rec["compose.auth.yml:authentik-worker"]["image_id"] == OLD


def test_update_leaves_a_stopped_authentik_worker_stopped(stack):
    _ak_fake(stack, worker_running=False)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    assert "authentik" in [c[-1] for c in _auth_ups(stack)]
    assert "authentik-worker" not in [c[-1] for c in _auth_ups(stack)]


def test_failed_authentik_server_apply_does_not_move_the_worker_alone(stack):
    _ak_fake(stack)
    stack.exec.on(lambda a: "up" in a and a[-1] == "authentik", rc=1, lines=["boom"])
    lines = _post_update(stack)
    assert lines[-1].startswith("Update finished with 1 error(s)")
    assert "authentik-worker" not in [c[-1] for c in _auth_ups(stack)]
    assert any(l.startswith("Skipped authentik-worker") for l in lines)


def test_failed_worker_apply_is_an_error_of_the_update(stack):
    _ak_fake(stack)
    stack.exec.on(lambda a: "up" in a and a[-1] == "authentik-worker", rc=1, lines=["boom"])
    lines = _post_update(stack)
    assert lines[-1].startswith("Update finished with 1 error(s)")
    assert "authentik-worker: up failed" in lines[-1]


def test_update_never_recreates_authentik_postgres_and_says_when_it_is_behind(stack):
    def pg(a):
        return a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a) and a[-1] == "authentik-postgres"
    stack.exec.on(pg, lines=[f"{OLD} postgres:15-alpine"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == "postgres:15-alpine",
                  lines=[NEW])
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"       # a note, not an error
    # no compose command ever names the authentik postgres service
    assert not [c for c in _auth_ups(stack) if c[-1] == "postgres"]
    (note,) = [l for l in lines if l.startswith("Manual update needed: authentik-postgres")]
    assert "compose.auth.yml up -d --no-deps postgres" in note


def test_database_notes_come_after_every_apply_but_before_caddy_cuts_the_stream(stack, monkeypatch):
    applied = []

    async def fake_apply(name, compose_file, report=None, changing=None):
        applied.append(name)
        return [f"applied {name}"], None

    async def fake_note(container, compose_file, svc):
        return f"Manual update needed: {container}"

    monkeypatch.setattr(stack.stack, "_apply_service", fake_apply)
    monkeypatch.setattr(stack.stack, "_report_only_note", fake_note)
    lines = _post_update(stack)
    notes = [f"Manual update needed: {c}" for c in stack.stack.REPORT_ONLY]
    cut = next(i for i, l in enumerate(lines) if l.startswith("Applying caddy last"))
    assert lines[cut - len(notes):cut] == notes and len(notes) > 1
    assert applied[-1] == "caddy" and len(applied) > 2
    assert lines[cut:][1:] == ["applied caddy", "Update complete"]
    assert not [l for l in lines[:cut - len(notes)] if l.startswith("Manual")]


def test_database_notes_are_sent_when_caddy_is_not_updated(stack):
    stack.exec.on(lambda a: "pull" in a and any(x.endswith("compose.caddy.yml") for x in a), rc=1)
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-1] == "authentik-postgres",
                  lines=[f"{OLD} postgres:15-alpine"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == "postgres:15-alpine",
                  lines=[NEW])
    lines = _post_update(stack)
    assert not [l for l in lines if l.startswith("Applying caddy")]
    assert len([l for l in lines if l.startswith("Manual update needed: authentik-postgres")]) == 1


def test_authentik_postgres_that_is_current_is_not_reported(stack):
    stack.exec.on(lambda a: "--hash" in a and a[-1] == "postgres", lines=["postgres h1"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "config-hash" in a[-2], lines=["h1"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-1] == "authentik-postgres",
                  lines=[f"{NEW} postgres:15-alpine"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == "postgres:15-alpine",
                  lines=[NEW])
    assert not [l for l in _post_update(stack) if "authentik-postgres" in l]


# ── databases are report-only (#233) ─────────────────────────────────────────

DATABASES = {
    "postgres": ("compose.storage.yml", "postgres", "postgres:16-alpine"),
    "authentik-postgres": ("compose.auth.yml", "postgres", "postgres:15-alpine"),
    "dify-db": ("compose.agentic.yml", "dify-db", "postgres:15-alpine"),
    "qdrant": ("compose.storage.yml", "qdrant", "qdrant/qdrant:v1.20.2"),
}


def _db_fake(api, latest=NEW, configured=None, want_hash="h1", have_hash="h1"):
    """Every service is running; every database container runs OLD; `latest` is what
    the pulled reference points at."""
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    api.exec.rules.append(lambda a: (0, ['time="x" level=warning msg="unset"', f"{a[-1]} {want_hash}"])
                          if "--hash" in a else None)
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "config-hash" in a[-2], lines=[have_hash])
    for container, (_f, svc, ref) in DATABASES.items():
        api.exec.on(lambda a, c=container: a[:2] == ["docker", "inspect"] and a[-1] == c
                    and "State.Health" not in a[-2], lines=[f"{OLD} {ref}"])
        api.exec.on(lambda a, f=_f, s=svc: a[-2:] == ["config", s]
                    and a[a.index("-f") + 1].endswith(f),
                    lines=['time="x" level=warning msg="unset"', "name: x", "services:",
                           # compose prints the services it depends on too, before or after
                           "  a-init-permissions:", "    image: img-of-init",
                           f"  {svc}:", f"    image: {(configured or {}).get(container, ref)}",
                           "  z-init-permissions:", "    image: img-of-init",
                           "networks:", "  default:", "    name: x"])
        api.exec.on(lambda a, r=ref: a[:3] == ["docker", "image", "inspect"] and a[-1] == r, lines=[latest])


# Services that only wait for a one-shot <svc>-init-permissions (#68): `up` runs
# without --no-deps for them, so compose runs the init first.
INIT_BACKED = {"caddy", "minio", "qdrant", "mcp-browser", "mcp-fetch"}   # the last two: their relay and egress proxy


def _deps(svc):
    return "" if svc in INIT_BACKED else "--no-deps "


def test_report_only_covers_exactly_these_databases(stack):
    assert stack.stack.REPORT_ONLY == {c: (f, s) for c, (f, s, _r) in DATABASES.items()}


def test_update_never_recreates_a_database_and_reports_each_one_behind(stack):
    _db_fake(stack)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    ups = [(Path(c[c.index("-f") + 1]).name, c[-1]) for c in stack.exec.calls if "up" in c]
    # every up keeps --no-deps but those of the init-backed services (#68)
    assert ups and all("--no-deps" in c for c in stack.exec.calls
                       if "up" in c and c[-1] not in INIT_BACKED)
    for container, (compose_file, svc, ref) in DATABASES.items():
        assert (compose_file, svc) not in ups
        assert f"✓ {container} is up to date" not in lines
        (note,) = [l for l in lines if l.startswith(f"Manual update needed: {container} ")]
        assert ref in note and "bash scripts/backup.sh volumes" in note
        assert note.endswith(f"docker compose --env-file docker/.env -f docker/{compose_file} "
                             f"up -d {_deps(svc)}{svc}")
    # the redis containers are not databases in this sense and are still applied
    assert ("compose.auth.yml", "redis") in ups


@pytest.mark.parametrize("container", sorted(DATABASES))
def test_a_printed_database_recreate_stops_it_cleanly_first(stack, container):
    """A recreate alone gives a container made before #643 only 10 s to stop."""
    compose_file, svc, _ref = DATABASES[container]
    _db_fake(stack)
    (note,) = [l for l in _post_update(stack)
               if l.startswith(f"Manual update needed: {container} ")]
    r = _rollback(stack, container)
    assert r.status_code == 409
    command = (f"docker stop -t 60 {container} && docker compose --env-file docker/.env "
               f"-f docker/{compose_file} up -d {_deps(svc)}{svc}")
    assert note.endswith(command)
    assert r.json()["detail"]["message"].endswith(command)
    # the update line says how to get the database back if only the stop works
    said = note[:-len(command)]
    assert f"`docker start {container}` brings the old container back" in said
    assert "If there is no such container, it was removed" in said
    # after a restore the old container, with the newer version, must not be started
    said = r.json()["detail"]["message"][:-len(command)]
    assert f"do not `docker start {container}` until the command has recreated it" in said
    assert "repeat the step that failed before you go on" in said
    # `docker stop` fails when there is no container any more; a failed restore still comes first
    assert ("Only if that step was the command and the container is already gone, "
            "run just its `docker compose` part") in said
    assert "brings the old container back" not in said
    assert not [c for c in stack.exec.calls if "stop" in c]     # printed, not run


def test_current_databases_are_not_reported(stack):
    _db_fake(stack, latest=OLD)
    assert not [l for l in _post_update(stack) if l.startswith("Manual update needed")]


def test_a_changed_image_pin_of_a_database_is_reported(stack):
    """The running container's own tag is unchanged; the compose file asks for another."""
    _db_fake(stack, latest=OLD, configured={"qdrant": "qdrant/qdrant:v1.21.0"})
    stack.exec.rules.insert(0, lambda a: (0, [NEW]) if a[:3] == ["docker", "image", "inspect"]
                            and a[-1] == "qdrant/qdrant:v1.21.0" else None)
    (note,) = [l for l in _post_update(stack) if l.startswith("Manual update needed")]
    assert "qdrant/qdrant:v1.21.0" in note and "changed from qdrant/qdrant:v1.20.2" in note


def test_a_changed_definition_of_a_database_is_reported_with_the_same_image(stack):
    _db_fake(stack, latest=OLD, want_hash="h2")
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    for container, (compose_file, svc, _ref) in DATABASES.items():
        (note,) = [l for l in lines if l.startswith(f"Manual update needed: {container} ")]
        assert "definition changed" in note and "does not run" not in note
        assert "bash scripts/backup.sh volumes" in note
        assert note.endswith(f"-f docker/{compose_file} up -d {_deps(svc)}{svc}")
    assert not [c for c in stack.exec.calls if "up" in c and c[-1] in ("postgres", "qdrant", "dify-db")]


def test_an_unreadable_definition_hash_is_said_not_hidden(stack):
    _db_fake(stack, latest=OLD, have_hash="")
    lines = _post_update(stack)
    for container in DATABASES:
        assert [l for l in lines if l.startswith(f"Note: {container} ") and "could not be checked" in l]


def test_an_uninspectable_image_of_a_database_is_said_not_hidden(stack):
    _db_fake(stack, latest=OLD)
    stack.exec.rules.insert(0, lambda a: (1, ["No such image"])
                            if a[:3] == ["docker", "image", "inspect"] else None)
    lines = _post_update(stack)
    for container in DATABASES:
        assert [l for l in lines if l.startswith(f"Note: {container} ") and "could not be checked" in l]


@pytest.mark.parametrize("container", sorted(DATABASES))
def test_a_database_is_never_rolled_back_even_with_an_old_record(stack, container):
    compose_file, svc, ref = DATABASES[container]
    _record(stack, key=f"{compose_file}:{svc}", ref=ref)
    r = _rollback(stack, container)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]["message"]
    assert "holds a database" in detail and "bash scripts/backup.sh volumes" in detail
    assert f"-f docker/{compose_file} up -d {_deps(svc)}{svc}" in detail
    assert stack.exec.calls == []
    assert f"{compose_file}:{svc}" in _stored(stack)


@pytest.mark.parametrize("container", sorted(DATABASES))
def test_a_database_rollback_says_when_to_restore(stack, container):
    """A copy of the data goes in before the recreate; a PostgreSQL dump needs the
    recreated, empty database, so it goes in after it. Qdrant has no dump."""
    said = _rollback(stack, container).json()["detail"]["message"]
    # the backup may delete the run that is to be restored
    assert said.index("copy it out of the backup folder first") < said.index("scripts/backup.sh volumes")
    copy = said.index("in place of the current files and run the command")
    assert said.index("stop what uses the database") < said.index(f"(`docker stop -t 60 {container}`)") < copy
    if container == "qdrant":
        assert "dump" not in said and "PostgreSQL" not in said
        return
    assert "Qdrant" not in said and "never both" in said
    compose_file, svc, _ref = DATABASES[container]
    spec = yaml.safe_load((DOCKER / compose_file).read_text())["services"][svc]
    (user,) = [e.split("=")[1] for e in spec["environment"] if e.startswith("POSTGRES_USER=")]
    steps = ["A dump:", "move all files out of the data directory", "run the command, wait until",
             f"`docker exec {container} pg_isready -h 127.0.0.1 -U {user}`", "load the dump",
             "only then start what uses"]
    dump = said[said.index("A dump:"):]
    assert [dump.index(x) for x in steps] == sorted(dump.index(x) for x in steps)
    assert "fill an empty data directory" in dump and "needs an empty database again" in dump
    assert "MANIFEST.txt" in dump and ("600 again" in dump) == (container == "postgres")
    assert "## 8. Databases" in (DOCKER.parent / re.search(r"docs/[\w/-]+\.md", dump).group()).read_text()
    # an init script is run on empty data, by a user its mode 600 keeps out
    init = [v for v in spec["volumes"] if "/docker-entrypoint-initdb.d" in str(v)]
    assert ("chmod 644 configs/postgres/init.sql" in dump.split("run the command, wait")[0]) == bool(init)


def test_update_sh_keeps_the_same_database_list(stack):
    # update.sh and start-all.sh both take the list from scripts/lib/databases.sh
    text = (DOCKER.parent / "scripts" / "lib" / "databases.sh").read_text()
    listed = re.search(r'^DB_SERVICES="([^"]*)"', text, re.M).group(1).replace("\\\n", " ").split()
    assert set(listed) == {f"{f}:{s}" for f, s in stack.stack.REPORT_ONLY.values()}


def test_update_sh_knows_every_container_name_that_differs_from_its_service(stack):
    text = (DOCKER.parent / "scripts" / "lib" / "databases.sh").read_text()
    for path in DOCKER.glob("compose.*.yml"):
        for svc, spec in yaml.safe_load(path.read_text())["services"].items():
            name = spec.get("container_name", svc)
            if name != svc:
                assert re.search(rf"{re.escape(path.name)}:{svc}\)\s+echo {name} ;;", text), (path.name, svc)


def _ak_labels(api):
    def rule(a):
        if a[:2] == ["docker", "inspect"] and "com.docker.compose" in " ".join(a):
            return 0, [f"ai-auth-stack|{a[-1]}"]
    api.exec.rules.append(rule)


def _ak_rollback_ready(api, worker_running=True, worker_image=OLD):
    _ak_labels(api)
    api.exec.on(lambda a: "ps" in a and a[-1] in ("authentik", "authentik-worker")
                and (worker_running or a[-1] != "authentik-worker"), lines=["c0ffee"])
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a)
                and a[-1] == "authentik", lines=[f"{OLD} {AK_REF}"])
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a)
                and a[-1] == "authentik-worker", lines=[f"{worker_image} {AK_REF}"])


def _ak_records(api):
    api.record_path.parent.mkdir(parents=True, exist_ok=True)
    api.record_path.write_text(json.dumps({
        "compose.auth.yml:authentik": {"image_id": OLD, "image_ref": AK_REF, "recorded_at": "x"},
        "compose.auth.yml:authentik-worker": {"image_id": OLD, "image_ref": AK_REF, "recorded_at": "x"},
    }))


def test_rollback_of_authentik_recreates_the_worker_in_the_same_command(stack):
    _ak_records(stack)
    _ak_rollback_ready(stack)
    r = _rollback(stack, "authentik")
    assert r.status_code == 200, r.text
    assert r.json()["also_rolled_back"] == ["authentik-worker"]
    (up,) = [c for c in stack.exec.calls if "up" in c]
    assert up[-6:] == ["up", "-d", "--no-deps", "--force-recreate", "authentik", "authentik-worker"]
    assert not stack.exec.find("pull")
    assert ["docker", "tag", OLD, AK_REF] in stack.exec.calls
    assert _stored(stack) == {}     # both records are used up


def test_the_command_for_authentik_covers_the_worker_that_was_recreated_with_it(stack):
    _ak_records(stack)
    _ak_labels(stack)
    _tag_was_newer(stack, AK_REF)
    stack.exec.on(lambda a: "ps" in a and a[-1] == "authentik-worker", lines=["c0ffee"])
    _assert_left_on_previous(
        stack, _rollback(stack, "authentik"),
        _newer_command("authentik", compose_file="compose.auth.yml",
                       up="--no-deps authentik authentik-worker"), AK_REF)


def test_rollback_of_authentik_leaves_a_stopped_worker_stopped(stack):
    _ak_records(stack)
    _ak_rollback_ready(stack, worker_running=False)
    r = _rollback(stack, "authentik")
    assert r.status_code == 200, r.text
    assert "also_rolled_back" not in r.json()
    (up,) = [c for c in stack.exec.calls if "up" in c]
    assert up[-1] == "authentik"


def test_the_worker_cannot_be_rolled_back_on_its_own(stack):
    _ak_records(stack)
    for name in ("authentik-worker",):
        r = _rollback(stack, name)
        assert r.status_code == 409
        assert "rollback/authentik" in r.json()["detail"]["message"]
    assert stack.exec.calls == []
    assert len(_stored(stack)) == 2


def test_a_worker_that_ends_on_another_image_is_a_502_and_keeps_the_record(stack):
    _ak_records(stack)
    _ak_rollback_ready(stack, worker_image=NEW)
    r = _rollback(stack, "authentik")
    assert r.status_code == 502
    assert "authentik-worker" in r.json()["detail"]["message"] and "differ" in r.json()["detail"]["message"]
    assert "compose.auth.yml:authentik" in _stored(stack)


def test_a_look_alike_worker_container_blocks_the_whole_rollback(stack):
    _ak_records(stack)
    def rule(a):
        if a[:2] == ["docker", "inspect"] and "com.docker.compose" in " ".join(a):
            return 0, ["some-other-project|authentik-worker" if a[-1] == "authentik-worker"
                       else "ai-auth-stack|authentik"]
    stack.exec.rules.append(rule)
    r = _rollback(stack, "authentik")
    assert r.status_code == 409 and "refusing" in r.json()["detail"]["message"]
    assert not stack.exec.find("tag") and not [c for c in stack.exec.calls if "up" in c]


def test_authentik_postgres_is_refused_like_the_other_databases(stack):
    r = _rollback(stack, "authentik-postgres")
    assert r.status_code == 409 and "holds a database" in r.json()["detail"]["message"]
    assert stack.exec.calls == []


# ── #68: init-backed services (caddy, minio) on update ───────────────────────

def test_update_brings_caddy_and_minio_up_with_their_init_containers(stack):
    """Both run as non-root users on files their <svc>-init-permissions hands them, so
    the update's `up` for them has no --no-deps (compose runs the init first); every
    other service keeps it."""
    stack.exec.on(lambda a: "ps" in a and a[-1] in ("caddy", "minio", "grafana"), lines=["c0ffee"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-1] == "c0ffee", lines=[f"{OLD} {REF}"])
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    ups = {c[-1]: c for c in stack.exec.calls if "up" in c}
    for svc, compose_file in (("caddy", "compose.caddy.yml"), ("minio", "compose.storage.yml")):
        assert ups[svc][-3:] == ["up", "-d", svc] and "--no-deps" not in ups[svc]
        assert ups[svc][ups[svc].index("-f") + 1].endswith(compose_file)
    assert ups["grafana"][-3:] == ["-d", "--no-deps", "grafana"]
    assert not [c for c in ups if c.endswith("-init-permissions")]


def test_rollback_of_caddy_recreates_it_with_its_init(stack):
    _record(stack, key=_key("caddy"), ref="caddy:2.11.9-alpine")
    _labels(stack, container="caddy", project="ai-caddy", service="caddy")
    _healthy_rollback(stack)
    r = _rollback(stack, "caddy")
    assert r.status_code == 200, r.text
    (up,) = [c for c in stack.exec.calls if "up" in c]
    assert up[-4:] == ["up", "-d", "--force-recreate", "caddy"] and "--no-deps" not in up


# ── a rollback succeeded only if what it recreated stays up ──────────────────

def _looks(api, container, look, restarts=0):
    """What the n-th look at whether ``container`` stays up finds, as
    "<health> <running> <restarting> <start time>"; None for an inspect that fails.
    ``restarts`` is its RestartCount."""
    seen = []

    def rule(argv):
        if argv[:2] == ["docker", "inspect"] and "State.Health" in argv[-2] and argv[-1] == container:
            seen.append(argv)
            found = look(len(seen) - 1)
            if found is None:
                return 1, ["Error: cannot connect"]
            return 0, [(f"{restarts} " if "RestartCount" in argv[-2] else "") + found]
    api.exec.rules.append(rule)
    return seen


def _healthcheck(api, container, **config):
    """The container's own healthcheck; times in seconds here, nanoseconds in docker."""
    value = {"Test": ["CMD", "true"],
             **{k: v if k == "Retries" else v * 10**9 for k, v in config.items()}}
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "Config.Healthcheck" in a[-2]
                and a[-1] == container, lines=[json.dumps(value)])


def _healthy_after(looks):
    return lambda n: "healthy true false t1" if n >= looks else "starting true false t1"


def _started_anew_every(looks):
    return lambda n: f"none true false t{n // looks}"


# (what the looks find, the RestartCount); `ps` sees each running right after the `up`
NOT_STAYING_UP = {
    "restarting between tries": (lambda n: f"none true {'true' if n % 2 else 'false'} t{n // 2}", 7),
    "a new start at every look": (_started_anew_every(1), 7),
    "restarting with a healthcheck": (lambda n: "starting true true t1", 0),
    "starting again after restarts": (lambda n: "starting true false t1", 2),
    "unhealthy": (lambda n: "unhealthy true false t1", 0),
    "stopped for good": (lambda n: "none false false t1", 0),
}


@pytest.mark.parametrize("look,restarts", list(NOT_STAYING_UP.values()), ids=list(NOT_STAYING_UP))
def test_a_container_that_does_not_stay_up_is_a_failed_rollback(stack, look, restarts):
    _record(stack)
    _healthy_rollback(stack)
    _tag_was_newer(stack)
    _looks(stack, "grafana", look, restarts)
    message = _assert_left_on_previous(stack, _rollback(stack), _newer_command("grafana"))
    assert "grafana did not stay running and healthy" in message
    assert "the rollback did not succeed" in message
    assert _key() in _stored(stack)


@pytest.mark.parametrize("found,said", [
    ("starting true false t1", "grafana is still starting"),
    (None, "Docker did not answer about grafana"),
], ids=["still starting", "docker does not answer"])
def test_a_container_that_is_not_confirmed_yet_is_not_a_failed_rollback(stack, found, said):
    _record(stack)
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["grafana"])     # before the rule for `ps`
    _healthy_rollback(stack)
    _tag_was_newer(stack)
    _looks(stack, "grafana", lambda n: found)
    r = _rollback(stack)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "not confirmed" and body["verified"] is False
    assert body["service"] == "grafana" and said in body["message"]
    assert "Look at it before rolling back again" in body["message"]
    assert f"{REF} now points at the previous image" in body["message"]
    assert body["message"].endswith(_newer_command("grafana"))
    assert _key() in _stored(stack)
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF]]


def test_a_failed_worker_fails_the_rollback_although_the_server_is_only_starting(stack):
    _ak_records(stack)
    _ak_rollback_ready(stack)
    _looks(stack, "authentik", lambda n: "starting true false t1")
    _looks(stack, "authentik-worker", _started_anew_every(1), 7)
    r = _rollback(stack, "authentik")
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert message.startswith("authentik-worker did not stay running and healthy")
    assert message.endswith("up -d --no-deps authentik authentik-worker")
    assert len(_stored(stack)) == 2


def test_a_healthcheck_with_a_long_start_period_is_waited_for(stack):
    """open-webui has one of 300 s: a wait of 180 s called its good rollback failed,
    and rolling back again started the wait anew."""
    _record(stack)
    _healthy_rollback(stack)
    _healthcheck(stack, "grafana", Interval=30, Timeout=10, StartPeriod=300, Retries=3)
    _looks(stack, "grafana", _healthy_after(150))     # 300 s of 2 s pauses
    r = _rollback(stack)
    assert r.status_code == 200 and r.json()["status"] == "rolled back", r.text
    assert _stored(stack) == {}


@pytest.mark.parametrize("healthcheck,setting,waited", [
    ({"Interval": 30, "Timeout": 10, "StartPeriod": 300, "Retries": 3}, None, 420),
    ({"Retries": 10}, None, 600),                       # docker's 30 s interval and timeout
    ({"StartPeriod": 5000}, None, 900),
    ({"Interval": 5, "Timeout": 5}, None, 180),
    ({"Retries": 10}, "1200", 1200),
    (None, None, 180),
], ids=["sum", "docker defaults", "upper bound", "floor", "longer setting", "none"])
def test_how_long_a_rollback_waits(stack, monkeypatch, healthcheck, setting, waited):
    if setting:
        monkeypatch.setenv("DB_WAIT_TIMEOUT", setting)
    _record(stack)
    _healthy_rollback(stack)
    if healthcheck:
        _healthcheck(stack, "grafana", **healthcheck)
    _looks(stack, "grafana", _healthy_after(1))
    r = stack.client.post("/api/stack/rollback/grafana", headers={"Accept": "text/event-stream"})
    assert f"data: Waiting for grafana to be healthy (up to {waited} s)…" in r.text
    assert '"status": "rolled back"' in r.text.split("event: result")[1]


@pytest.mark.parametrize("look", [
    lambda n: "none true false t1",
    _healthy_after(4),
], ids=["keeps its start time", "gets healthy"])
def test_a_rollback_is_reported_once_the_container_has_stayed_up(stack, look):
    _record(stack)
    _healthy_rollback(stack)
    seen = _looks(stack, "grafana", look)
    r = _rollback(stack)
    assert r.status_code == 200, r.text
    assert len(seen) > 1
    assert _stored(stack) == {}


def test_a_service_without_a_healthcheck_has_to_run_for_half_a_minute(stack):
    _record(stack)
    _healthy_rollback(stack)
    seen = _looks(stack, "grafana", lambda n: "none true false t1")
    assert _rollback(stack).status_code == 200
    assert len(seen) == 16      # a look every 2 s, from 0 to 30


@pytest.mark.parametrize("every,setting", [(10, None), (40, "100")],
                         ids=["every 20 s", "DB_STABLE_INTERVAL longer"])
def test_one_that_keeps_restarting_sooner_is_a_failed_rollback(stack, monkeypatch, every, setting):
    if setting:
        monkeypatch.setenv("DB_STABLE_INTERVAL", setting)
    _record(stack)
    _healthy_rollback(stack)
    _looks(stack, "grafana", _started_anew_every(every), 3)
    assert _rollback(stack).status_code == 502


@pytest.mark.parametrize("setting", ["0", "10"])
def test_a_short_database_wait_does_not_fail_a_rollback_that_is_still_starting(
        stack, monkeypatch, setting):
    """DB_WAIT_TIMEOUT=0 means "check once" for a database; a container just created
    cannot pass that."""
    monkeypatch.setenv("DB_WAIT_TIMEOUT", setting)
    _record(stack)
    _healthy_rollback(stack)
    _looks(stack, "grafana", _healthy_after(20))
    assert _rollback(stack).json()["status"] == "rolled back"


@pytest.mark.parametrize("missed", [
    lambda n: n in (1, 2, 3),
    lambda n: n % 4 != 0,
], ids=["three in a row", "three in a row, again and again"])
def test_a_few_failed_inspects_do_not_end_the_check(stack, missed):
    _record(stack)
    _healthy_rollback(stack)
    _looks(stack, "grafana", lambda n: None if missed(n) else _healthy_after(20)(n))
    assert _rollback(stack).json()["status"] == "rolled back"


def test_an_inspect_that_keeps_failing_ends_the_check(stack):
    _record(stack)
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["grafana"])     # before the rule for `ps`
    _healthy_rollback(stack)
    seen = _looks(stack, "grafana", lambda n: None)
    assert _rollback(stack).json()["status"] == "not confirmed"
    assert len(seen) == 5       # four looks, and the one that words the answer


def test_a_database_is_still_given_up_at_the_first_failed_inspect(stack):
    from api import db_gate
    seen = _looks(stack, "postgres", lambda n: None if n == 0 else "healthy true false t1")
    assert asyncio.run(db_gate.wait_healthy(["postgres"])) == [False]
    assert len(seen) == 1


def test_the_check_after_a_rollback_is_shown_to_a_client_that_streams(stack):
    _record(stack)
    _healthy_rollback(stack)
    _looks(stack, "grafana", lambda n: "starting true false t1")
    r = stack.client.post("/api/stack/rollback/grafana", headers={"Accept": "text/event-stream"})
    assert "data: Still waiting for grafana to be healthy (16 s of up to 180 s)…" in r.text
    result = json.loads(r.text.split("event: result\ndata: ")[1])
    assert result["status"] == 200 and result["body"]["status"] == "not confirmed"


def test_a_worker_that_is_crash_looping_is_rolled_back_with_its_server(stack):
    """The usual state after a bad update; it was taken for stopped and left alone."""
    _ak_records(stack)
    stack.exec.on(lambda a: "ps" in a and a[-1] == "authentik-worker" and "restarting" in a,
                  lines=["c0ffee"])
    _ak_rollback_ready(stack, worker_running=False)
    r = _rollback(stack, "authentik")
    assert r.status_code == 200, r.text
    assert r.json()["also_rolled_back"] == ["authentik-worker"]


def test_a_worker_that_does_not_stay_up_fails_the_rollback_of_its_server(stack):
    _ak_records(stack)
    _ak_rollback_ready(stack)
    _looks(stack, "authentik-worker", _started_anew_every(1), 7)
    r = _rollback(stack, "authentik")
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert message.startswith("authentik-worker did not stay running and healthy")
    assert message.endswith("up -d --no-deps authentik authentik-worker")
    assert len(_stored(stack)) == 2


# ── after a failed recreate the tag follows what was recreated ───────────────

def _failed_up(api):
    api.exec.on(_is("up"), rc=1, lines=["Error: port is already allocated"])


def _ids(api, container, before, after):
    """The container's id before the `up` and after it; None: there is none to read."""
    left = [before, after]

    def rule(argv):
        if argv[:2] == ["docker", "inspect"] and argv[-2] == "{{.Id}}" and argv[-1] == container:
            found = left.pop(0) if len(left) > 1 else left[0]
            return (0, [found]) if found else (1, ["Error: No such object"])
    api.exec.rules.append(rule)


def _failed_rollback_of_grafana(stack, before="c1", after="c2"):
    _record(stack)
    _labels(stack)
    _tag_was_newer(stack)
    _failed_up(stack)
    _ids(stack, "grafana", before, after)


def _image_unreadable(api):
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in " ".join(a), rc=1)


def test_a_recreated_container_that_did_not_start_keeps_the_tag_on_the_previous_image(stack):
    """`up` creates the new container before it starts it: a failed start leaves one
    made from the previous image, so the tag stays with it."""
    _failed_rollback_of_grafana(stack)
    _runs(stack)
    r = _rollback(stack)
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert "grafana was already recreated from the previous image" in message
    assert f"{REF} stays on it" in message and "pointed back" not in message
    assert message.endswith(_newer_command("grafana"))
    assert "allocated" not in message
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF]]
    assert _key() in _stored(stack)


@pytest.mark.parametrize("after,image", [("c1", NEW), ("c1", OLD), ("c2", NEW)],
                         ids=["not recreated", "was on the previous image before",
                              "recreated from another image"])
def test_the_tag_is_put_back_unless_this_attempt_used_the_previous_image(stack, after, image):
    _failed_rollback_of_grafana(stack, after=after)
    _runs(stack, image_id=image)
    message = _rollback(stack).json()["detail"]["message"]
    assert "pointed back" in message and "recreated from the previous image" not in message
    assert "There is no grafana container" not in message
    assert stack.exec.find("tag")[-1] == ["docker", "tag", NEW, REF]


def test_a_container_that_is_gone_after_a_failed_recreate_is_said_to_be_gone(stack):
    _failed_rollback_of_grafana(stack, after=None)
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["prometheus"])
    message = _rollback(stack).json()["detail"]["message"]
    assert "There is no grafana container now" in message and "pointed back" in message
    assert stack.exec.find("tag")[-1] == ["docker", "tag", NEW, REF]


@pytest.mark.parametrize("after", [None, "c2"], ids=["no id", "no image"])
def test_a_tag_is_not_moved_when_docker_cannot_say_what_the_container_was_made_from(stack, after):
    _failed_rollback_of_grafana(stack, after=after)
    _image_unreadable(stack)
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["grafana"])
    message = _rollback(stack).json()["detail"]["message"]
    assert "Docker did not say which image grafana has now" in message
    assert f"{REF} stays on" in message and "pointed back" not in message
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF]]


def _failed_rollback_of_authentik(stack, server, worker):
    """``server`` and ``worker``: (id before the `up`, id after it, image)."""
    _ak_records(stack)
    _ak_labels(stack)
    _tag_was_newer(stack, AK_REF)
    _failed_up(stack)
    stack.exec.on(lambda a: "ps" in a and a[-1] == "authentik-worker", lines=["c0ffee"])
    for container, (before, after, image) in (("authentik", server), ("authentik-worker", worker)):
        _ids(stack, container, before, after)
        stack.exec.on(lambda a, c=container: a[:2] == ["docker", "inspect"]
                      and "{{.Image}}" in " ".join(a) and a[-1] == c, lines=[f"{image} {AK_REF}"])
    return _rollback(stack, "authentik").json()["detail"]["message"]


def test_a_worker_already_on_the_previous_image_does_not_hold_the_tag_there(stack):
    """The server runs the newer image: a tag left on the old one would downgrade
    it at the next `up`."""
    message = _failed_rollback_of_authentik(stack, ("s1", "s1", NEW), ("w1", "w1", OLD))
    assert "pointed back" in message and "authentik-worker was recreated" not in message
    assert stack.exec.find("tag")[-1] == ["docker", "tag", NEW, AK_REF]


def test_the_tag_goes_by_the_server_and_a_worker_recreated_alone_is_named(stack):
    message = _failed_rollback_of_authentik(stack, ("s1", "s1", NEW), ("w1", "w2", OLD))
    assert "authentik-worker was recreated from the previous image and authentik was not" in message
    assert "pointed back" in message
    assert stack.exec.find("tag")[-1] == ["docker", "tag", NEW, AK_REF]


def test_a_recreated_server_keeps_the_tag_and_the_command_covers_the_worker(stack):
    message = _failed_rollback_of_authentik(stack, ("s1", "s2", OLD), ("w1", "w1", NEW))
    assert "authentik was already recreated from the previous image" in message
    assert message.endswith("up -d --no-deps authentik authentik-worker")
    assert stack.exec.find("tag") == [["docker", "tag", OLD, AK_REF]]


@pytest.mark.parametrize("before,said", [
    ([OLD], "still points at the previous image"),
    ([], "what it pointed at before could not be read"),
], ids=["was there already", "unreadable"])
def test_a_tag_that_cannot_be_put_back_is_said_to_be_on_the_previous_image(stack, before, said):
    """A rollback on another image than the previous one, with no newer image to
    point the reference back at."""
    _record(stack)
    _healthy_rollback(stack, image_id=NEW, ref="grafana/grafana:12.0")
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == REF,
                  rc=0 if before else 1, lines=before)
    message = _rollback(stack).json()["detail"]["message"]
    assert "Rollback failed" in message and said in message and REF in message
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF]]


@pytest.mark.parametrize("entry", ['"x"', "7", "[1]", "null"])
def test_a_record_that_is_not_an_object_is_reported_and_kept(stack, entry):
    text = f'{{"{_key()}": {entry}}}'
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text(text)
    r = _rollback(stack)
    assert r.status_code == 500
    assert r.json()["detail"]["message"] == (
        "Cannot read the recorded previous images; see the loadout-manager log")
    assert stack.record_path.read_text() == text


def test_a_records_file_nested_too_deeply_is_reported_and_kept(stack):
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text("[" * 100_000)
    r = _rollback(stack)
    assert r.status_code == 500
    assert "Cannot read the recorded previous images" in r.json()["detail"]["message"]
    assert stack.record_path.read_text() == "[" * 100_000


@pytest.mark.parametrize("entry", ["x", 7, [1]])
def test_the_image_list_survives_a_record_that_is_not_an_object(stack, monkeypatch, entry):
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text(json.dumps({_key(): entry}))
    assert _list_images(stack, monkeypatch, "grafana") == {"grafana": None}


# An object with a field that is not a string an answer can carry: every version
# wrote both as strings.
_BAD_FIELDS = [{"image_id": OLD, "image_ref": 7}, {"image_id": OLD, "image_ref": "\ud800"},
               {"image_id": "\ud800", "image_ref": REF}, {"image_id": 7, "image_ref": REF},
               {"image_id": [OLD], "image_ref": REF}, {"image_id": {"a": 1}, "image_ref": REF},
               {"image_id": None, "image_ref": REF}]
# Without one of the two there is nothing to roll back to.
_LACKING = [{"image_id": OLD}, {"image_id": OLD, "image_ref": ""}, {"image_ref": REF}]


@pytest.mark.parametrize("entry", _BAD_FIELDS)
def test_a_record_with_a_wrong_field_is_reported_and_runs_nothing(stack, entry):
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text(json.dumps({_key(): entry}))
    r = _rollback(stack)
    assert r.status_code == 500
    assert r.json()["detail"]["message"] == (
        "Cannot read the recorded previous images; see the loadout-manager log")
    assert stack.exec.calls == []
    assert _stored(stack) == {_key(): entry}


@pytest.mark.parametrize("entry", _BAD_FIELDS + _LACKING)
def test_the_image_list_offers_no_rollback_to_an_unusable_record(stack, monkeypatch, entry):
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text(json.dumps({_key(): entry}))
    assert _list_images(stack, monkeypatch, "grafana") == {"grafana": None}


# ── docker/.env goes bad while a rollback runs ───────────────────────────────

UNCHANGED = ("docker/.env cannot be read, so nothing was changed. Fix the file on the host "
             "(permissions; it must be UTF-8 text), then try again.")


def _go_bad_at(api, predicate, rc=0, lines=()):
    """A byte that is not UTF-8 appears in docker/.env when ``predicate``'s command runs."""
    api.exec.on(predicate, rc=rc, lines=lines,
                effect=lambda _: api.env_file.write_bytes(b"# \xff\n"))


def _is_tag(image_id):
    return lambda a: a[:3] == ["docker", "tag", image_id]


def _ups(api):
    return [c for c in api.exec.calls if "up" in c]


def test_a_file_gone_bad_during_the_checks_moves_no_tag(stack):
    _record(stack)
    _go_bad_at(stack, lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == REF,
               lines=[NEW])
    _healthy_rollback(stack)
    r = _rollback(stack)
    assert r.status_code == 503 and r.json() == {"detail": {"message": UNCHANGED}}, r.text
    assert not stack.exec.find("tag") and not _ups(stack)


def test_a_file_gone_bad_at_the_look_at_the_worker_moves_no_tag(stack):
    _ak_records(stack)
    _go_bad_at(stack, lambda a: "ps" in a and a[-1] == "authentik-worker", lines=["c0ffee"])
    _ak_rollback_ready(stack)
    r = _rollback(stack, "authentik")
    assert r.status_code == 503 and not stack.exec.find("tag") and not _ups(stack), r.text


@pytest.mark.parametrize("restore_rc, said", [
    (0, f"{REF} was pointed back at the image it had before."),
    (1, f"Could not point {REF} back (exit 1)."),
])
def test_a_file_gone_bad_after_the_tag_moved_puts_it_back(stack, restore_rc, said):
    _record(stack)
    _go_bad_at(stack, _is_tag(OLD))
    stack.exec.on(_is_tag(NEW), rc=restore_rc)
    _tag_was_newer(stack)
    _healthy_rollback(stack)
    r = _rollback(stack)
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("docker/.env cannot be read, so grafana was not recreated.")
    assert said in message and "nothing was changed" not in message
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF], ["docker", "tag", NEW, REF]]
    assert not _ups(stack) and _stored(stack)


@pytest.mark.parametrize("state, status", [("true", 200), ("false", 502)])
def test_a_file_gone_bad_during_the_recreate_does_not_hide_what_was_done(stack, state, status):
    _record(stack)
    _go_bad_at(stack, _is("up"))
    stack.exec.on(lambda a: "{{.State.Running}}" in a, lines=[state])
    _tag_was_newer(stack)
    _healthy_rollback(stack)
    r = _rollback(stack)
    assert r.status_code == status, r.text
    assert ["docker", "inspect", "--format", "{{.State.Running}}", "grafana"] in stack.exec.calls
    assert stack.exec.find("tag") == [["docker", "tag", OLD, REF]]     # it was recreated from it
    if status == 200:
        assert r.json()["status"] == "rolled back" and r.json()["verified"] is True
        assert _stored(stack) == {}
    else:
        message = r.json()["detail"]["message"]
        assert "is not running" in message and f"{REF} now points at the previous" in message
        assert _stored(stack)


@pytest.mark.parametrize("fault", ["not UTF-8", "directory"])
def test_a_streamed_rollback_that_waited_answers_503_for_the_file(stack, monkeypatch, fault):
    """Not the 500 of an unexpected error: the worker's `ps` or the check before the tag."""
    from api import envfile

    def cannot_look(path):
        raise PermissionError(13, "denied")

    async def held_back(compose_dir, compose_file, service, report=None, **kw):
        report("waiting for the database")
        if fault == "directory":
            monkeypatch.setattr(envfile, "pending_copies", cannot_look)
        else:
            stack.env_file.write_bytes(b"# \xff\n")

    monkeypatch.setattr(stack.stack.db_gate, "held_back", held_back)
    _ak_records(stack)
    _ak_rollback_ready(stack)
    r = stack.client.post("/api/stack/rollback/authentik", headers={"Accept": "text/event-stream"})
    result = json.loads(r.text.split("event: result\ndata: ")[1])
    assert result == {"status": 503, "detail": {"message": envfile.ENV_UNCHECKED
                                                if fault == "directory" else UNCHANGED}}
    assert not stack.exec.find("tag") and not _ups(stack)
