"""
POST /api/stack/update and /stack/rollback when something around them is off: a
record file that cannot be used, a pull that fails, docker answers with parts
missing.

docker and docker compose are FakeExec; nothing real runs.
"""

import json
from types import SimpleNamespace

import pytest

from test_stack_rollback import (  # noqa: F401  (stack is a fixture)
    DOCKER, NEW, OLD, REF, _fake_images, _is, _key, _labels, _post_update, _record, _rollback,
    _runs, _stored, _tag_was_newer, stack)


def _ups(api):
    return [c[-1] for c in api.exec.calls if "up" in c]


def _about(lines, container="postgres"):
    return [line for line in lines
            if line.startswith((f"Note: {container} ", f"Manual update needed: {container} "))]


@pytest.mark.parametrize("content", ["{not json", "[]"])
def test_an_unusable_record_file_is_kept_and_does_not_stop_the_update(stack, content):
    stack.record_path.parent.mkdir(parents=True)
    stack.record_path.write_text(content)
    _fake_images(stack)
    lines = _post_update(stack)
    assert lines[-1] == "Update complete"
    assert any("grafana" in line and "cannot be rolled back" in line for line in lines), lines
    assert stack.record_path.read_text() == content
    assert _rollback(stack).status_code == 500


def test_a_failed_pull_does_not_stop_the_other_stacks(stack):
    stack.exec.on(lambda a: "pull" in a and any(x.endswith("compose.agentic.yml") for x in a),
                  rc=18, lines=["toomanyrequests"])
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    lines = _post_update(stack)
    assert "grafana" in _ups(stack)        # compose.monitoring.yml, pulled after the failed one
    assert "n8n" not in _ups(stack)        # the failed file is not applied
    assert lines[-1].startswith("Update finished with 1 error(s): ")
    assert "compose.agentic.yml" in lines[-1]


def _database_runs(api, ref="postgres:16", running="sha256:aa", latest="sha256:aa"):
    api.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in a[-2]
                and a[-1] == "postgres", lines=[f"{running} {ref}"])
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == ref, lines=[latest])
    api.exec.on(lambda a: "config-hash" in " ".join(a) and a[-1] == "postgres", lines=["h1"])


def test_a_new_image_reference_of_a_database_is_found_among_the_other_settings(stack):
    """`compose config` lists a service's settings by name, so others come before
    its image."""
    _database_runs(stack)
    stack.exec.on(lambda a: "--hash" in a and a[-1] == "postgres", lines=["postgres h1"])
    stack.exec.on(lambda a: a[-2:] == ["config", "postgres"], lines=[
        "name: ai-storage", "services:", "  postgres:", "    container_name: postgres",
        "    environment:", "      POSTGRES_USER: admin", "    image: postgres:17",
        "    restart: unless-stopped"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == "postgres:17",
                  lines=["sha256:bb"])
    (note,) = _about(_post_update(stack))
    assert note.startswith("Manual update needed: ") and "postgres:17" in note


def test_a_definition_compose_does_not_hash_is_not_called_changed(stack):
    _database_runs(stack)
    stack.exec.on(lambda a: "--hash" in a and a[-1] == "postgres",
                  lines=["WARN[0000] a variable is not set"])
    (note,) = _about(_post_update(stack))
    assert note.startswith("Note: ") and "could not be checked" in note


def test_a_record_without_an_image_id_is_404_and_runs_nothing(stack):
    _record(stack)
    data = _stored(stack)
    del data[_key()]["image_id"]
    stack.record_path.write_text(json.dumps(data))
    assert _rollback(stack).status_code == 404
    assert stack.exec.calls == []


def test_a_rollback_of_a_disabled_service_docker_cannot_look_up_is_refused(stack):
    """Recreating a stopped service would start what the host opted out of."""
    stack.env_file.write_text("X=1\nDISABLED_SERVICES=grafana\n")
    _record(stack)
    _labels(stack)
    stack.exec.on(_is("ps"), rc=1, lines=["Cannot connect to the Docker daemon"])
    assert _rollback(stack).status_code == 409
    assert not stack.exec.find("tag") and not _ups(stack)


def test_a_companion_whose_image_cannot_be_read_back_fails_the_rollback(stack):
    ref = "ghcr.io/goauthentik/server:2025.2.4"
    _record(stack, service="authentik", ref=ref)
    for name in ("authentik", "authentik-worker"):
        stack.exec.on(lambda a, name=name: "com.docker.compose.project" in " ".join(a)
                      and a[-1] == name, lines=[f"ai-auth-stack|{name}"])
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "{{.Image}}" in a[-2]
                  and a[-1] == "authentik-worker", rc=1)
    _runs(stack, ref=ref)
    r = _rollback(stack, "authentik")
    assert r.status_code == 502, r.text
    assert "authentik-worker" in r.json()["detail"]["message"]
    assert _key("authentik") in _stored(stack)


def test_a_record_that_cannot_be_cleared_does_not_fail_a_done_rollback(stack):
    _record(stack)
    _labels(stack)
    stack.exec.on(_is("ps"), lines=["c0ffee"])
    _runs(stack)
    _tag_was_newer(stack)
    # the file is damaged after the rollback has read it
    stack.exec.on(_is("up"), effect=lambda _: stack.record_path.write_text("{not json"))
    r = _rollback(stack)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back"


def test_a_stopped_container_is_listed_with_the_running_ones(stack, monkeypatch):
    def container(name):
        return SimpleNamespace(name=name,
                               attrs={"Image": f"sha256:{name}", "Config": {"Image": f"{name}:1"}})

    def listing(all=False):
        return [container("grafana")] + ([container("n8n")] if all else [])

    monkeypatch.setattr(stack.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=listing)))
    r = stack.client.get("/api/stack/images")
    assert r.status_code == 200, r.text
    assert {row["service"] for row in r.json()["images"]} == {"grafana", "n8n"}


def test_a_record_file_that_cannot_be_opened_is_a_500_not_nothing_recorded(stack):
    """A record path that is not a file (an OSError other than not-found) is not "no record"."""
    stack.record_path.mkdir(parents=True)
    r = _rollback(stack)
    assert r.status_code == 500 and "Cannot read the recorded previous images" in r.text
    assert stack.exec.calls == []


def test_a_database_without_the_compose_hash_label_is_not_called_changed(stack):
    """`docker inspect` prints "<no value>" for a label the container does not have."""
    stack.exec.on(lambda a: "config-hash" in " ".join(a) and a[-1] == "postgres", lines=["<no value>"])
    _database_runs(stack)
    stack.exec.on(lambda a: "--hash" in a and a[-1] == "postgres", lines=["postgres h1"])
    (note,) = _about(_post_update(stack))
    assert note.startswith("Note: ") and "could not be checked" in note


def test_a_database_whose_pulled_image_id_is_not_read_is_not_called_behind(stack):
    _database_runs(stack, latest="")
    stack.exec.on(lambda a: "--hash" in a and a[-1] == "postgres", lines=["postgres h1"])
    (note,) = _about(_post_update(stack))
    assert note.startswith("Note: ") and "could not be checked" in note
