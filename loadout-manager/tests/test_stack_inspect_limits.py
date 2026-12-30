"""
The `docker inspect` (and `docker ps -a`) calls of api/stack.py itself, with a hung
or a slow Docker, and an update that stops asking Docker after its first timeout
(follow-up to #1028, which did the `docker compose ps` calls and db_gate).

Each read gets secrets.QUERY_TIMEOUT, not the COMMAND_TIMEOUT of a recreate. What a
timeout means is decided per call, and never reads as success: before anything
changed the answer says nothing was changed, after the recreate it says "NOT
verified" or "not confirmed", never "broken". A Docker that is slow but answers
within the limit still gets the whole update or rollback done.

An update stops asking Docker after its first read timed out, as a rotation does
since #1019: the services after it are "not applied", the databases "not checked",
and the update ends with errors, never "Update complete".

Docker is faked (FakeExec) and the limits shrunk, as in test_stack_read_limits.py.
"""

import pytest

from test_stack_read_limits import (  # noqa: F401  (stack and limits are fixtures)
    COMMAND, QUERY, SLOW, _delay, _ps_of, _state_of, _timed, limits,
)
from test_stack_rollback import (  # noqa: F401
    AK_REF, NEW, OLD, REF, _ak_fake, _ak_records, _ak_rollback_ready, _auth_ups, _go_bad_at,
    _healthy_rollback, _is, _key, _labels, _post_update, _record, _rollback, _stored,
    _tag_was_newer, stack,
)

NO_ANSWER = f"Docker did not answer `docker inspect` within {QUERY}s"


def _inspect(fragment, target=None, after_up=None):
    """`docker inspect --format <...fragment...> [target]`; with ``after_up`` (the
    api), only once a `docker compose up` has run."""
    def which(a):
        return (a[:2] == ["docker", "inspect"] and fragment in a[-2]
                and (target is None or a[-1] == target)
                and (after_up is None or any("up" in c for c in after_up.exec.calls)))
    return which


def _image_inspect(target):
    return lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == target


def _all_ps(a):
    return a[:2] == ["docker", "compose"] and "ps" in a


def _reads(api):
    """The read-only docker calls made: inspect, image inspect, ps, compose ps."""
    return [c for c in api.exec.calls
            if c[:2] in (["docker", "inspect"], ["docker", "ps"])
            or c[:3] == ["docker", "image", "inspect"] or _all_ps(c)]


def _ups(api):
    return [c for c in api.exec.calls if "up" in c]


def _message(r):
    return r.json()["detail"]["message"]


def _reads_after(api, which):
    calls = api.exec.calls
    first = next(i for i, c in enumerate(calls) if which(c))
    reads = _reads(api)
    return [c for c in calls[first + 1:] if c in reads]


# ── update: stops asking after the first timeout ─────────────────────────────

def test_update_stops_asking_docker_after_the_first_timeout(limits, monkeypatch):
    limits.exec.on(_all_ps, lines=["c0ffee"])       # every service runs
    _delay(limits, monkeypatch, _all_ps)            # and Docker never answers
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    # one read, one wait: not one per service
    (ps,) = _reads(limits)
    first = ps[-1]
    assert not _ups(limits)
    names = [n for n in limits.stack.UPDATE_FILES if not limits.stack._is_gpu_service(n)
             and (limits.stack.UPDATE_FILES[n], limits.stack._compose_service(n))
             not in set(limits.stack.REPORT_ONLY.values())]
    for name in names:
        if name == first:
            continue
        (line,) = [l for l in lines if l.startswith(f"ERROR: {name}: ")]
        assert line == (f"ERROR: {name}: not applied, Docker did not answer about {first} before, "
                        f"so it was not asked about {name}. Its container was left as it is; the "
                        f"new image is pulled, so run the update again once Docker answers.")
    for container in limits.stack.REPORT_ONLY:
        (note,) = [l for l in lines if l.startswith(f"Note: {container} ")]
        assert "whether it is current was not checked" in note
    # Caddy is not announced, as it is not applied
    assert not [l for l in lines if l.startswith("Applying caddy")]
    assert "Update complete" not in lines
    assert lines[-1].startswith("Update finished with 2 error(s): ")
    assert "not applied or checked, Docker did not answer before: " in lines[-1]
    assert "caddy" in lines[-1] and "postgres" in lines[-1]


def test_update_with_every_ps_slow_applies_every_service(limits, monkeypatch):
    limits.exec.on(_all_ps, lines=["c0ffee"])
    _delay(limits, monkeypatch, _all_ps, SLOW)
    lines = _post_update(limits)
    assert lines[-1] == "Update complete"
    assert not [l for l in lines if "did not answer" in l]
    assert any(c[-1] == "caddy" for c in _ups(limits))


# ── update: the image a service runs, before its `up` (_running_image) ───────

def _grafana_runs(api):
    api.exec.on(_ps_of("grafana"), lines=["c0ffee"])
    api.exec.on(_inspect("{{.Image}}", "c0ffee"), lines=[f"{OLD} {REF}"])


def test_update_that_cannot_read_the_running_image_does_not_apply(limits, monkeypatch):
    _grafana_runs(limits)
    hung = _inspect("{{.Image}}", "c0ffee")
    _delay(limits, monkeypatch, hung)
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    # nothing changed: without it the update could not be rolled back
    assert not _ups(limits)
    (line,) = [l for l in lines if l.startswith("ERROR: grafana")]
    assert line.startswith(f"ERROR: grafana: not applied, {NO_ANSWER} about the image its "
                           f"container runs")
    assert "run the update again once Docker answers" in line
    assert _reads_after(limits, hung) == []
    assert lines[-1].startswith("Update finished with 2 error(s): grafana: not applied, Docker "
                                "did not answer")


def test_update_with_a_slow_running_image_read_applies(limits, monkeypatch):
    _grafana_runs(limits)
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "c0ffee"), SLOW)
    limits.exec.on(_image_inspect(REF), lines=[NEW])
    lines = _post_update(limits)
    assert "✓ grafana is up to date" in lines
    assert _stored(limits)[_key()]["image_id"] == OLD
    assert lines[-1] == "Update complete"


# ── update: did the image change, after its `up` (_remember_previous) ────────

OLDER = "sha256:" + "c" * 64      # the record from before the update


def test_update_that_cannot_tell_whether_the_image_changed_keeps_a_not_confirmed_record(
        limits, monkeypatch):
    _grafana_runs(limits)
    _record(limits, image_id=OLDER)     # an older record
    _delay(limits, monkeypatch, _image_inspect(REF))
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    assert len([c for c in _ups(limits) if c[-1] == "grafana"]) == 1
    i = lines.index("✓ grafana is up to date")
    assert lines[i + 1] == (
        f"Note: grafana: Docker did not answer `docker image inspect` within {QUERY}s, so "
        f"whether the update changed its image is not known. The image it ran before, "
        f"{OLD[:19]} ({REF}), is kept as its rollback record, marked not confirmed: a rollback "
        f"first checks which image it runs, and does not go back to one it still runs.")
    # the image it ran before, not confirmed, with the older record beside it: kept
    # as it was it could skip an image, as confirmed it could "roll back" onto this one
    rec = _stored(limits)[_key()]
    assert (rec["image_id"], rec["image_ref"], rec["not_confirmed"]) == (OLD, REF, True)
    assert (rec["older"]["image_id"], rec["older"]["image_ref"]) == (OLDER, REF)
    assert "not_confirmed" not in rec["older"]
    assert _reads_after(limits, _image_inspect(REF)) == []
    assert "Update complete" not in lines
    assert lines[-1].startswith("Update finished with 2 error(s): grafana: applied, but Docker "
                                "did not answer whether its image changed")


def test_update_that_cannot_tell_without_an_older_record_keeps_the_previous_image(
        limits, monkeypatch):
    _grafana_runs(limits)
    _delay(limits, monkeypatch, _image_inspect(REF))
    _post_update(limits)
    rec = _stored(limits)[_key()]
    assert (rec["image_id"], rec["not_confirmed"]) == (OLD, True)
    assert "older" not in rec


def test_a_second_unsure_update_keeps_the_record_that_still_holds(limits, monkeypatch):
    """Not confirmed twice over: the older record is the one that held before."""
    _grafana_runs(limits)       # runs OLD, as before the first unsure update
    _not_confirmed(limits, older=OLDER)
    _delay(limits, monkeypatch, _image_inspect(REF))
    _post_update(limits)
    rec = _stored(limits)[_key()]
    # it still ran OLD, so the first update did not change it: OLDER still held
    assert (rec["image_id"], rec["not_confirmed"], rec["older"]["image_id"]) == (OLD, True, OLDER)


def test_an_unsure_update_drops_a_damaged_older_record(limits, monkeypatch, caplog):
    import json
    _grafana_runs(limits)
    limits.record_path.parent.mkdir(parents=True, exist_ok=True)
    limits.record_path.write_text(json.dumps({_key(): {"image_id": 5, "image_ref": REF}}))
    _delay(limits, monkeypatch, _image_inspect(REF))
    _post_update(limits)
    rec = _stored(limits)[_key()]
    assert (rec["image_id"], rec["image_ref"], rec["not_confirmed"]) == (OLD, REF, True)
    assert "older" not in rec
    limits.stack._checked_record(rec)        # what was written reads back undamaged
    assert "dropping the damaged rollback record of " + _key() in caplog.text


def test_a_rollback_onto_the_image_it_runs_is_refused_not_rolled_back(limits, monkeypatch):
    """A rollback to OLD that was not confirmed leaves record OLD (confirmed) and OLD
    running; an update that then cannot tell whether it changed the image must not
    keep OLD as "older", or the next rollback recreates OLD from OLD and answers
    "rolled back" (review of #1043)."""
    _record(limits)                          # confirmed record OLD, and it runs OLD
    _grafana_runs(limits)
    _delay(limits, monkeypatch, _image_inspect(REF), times=1)
    _post_update(limits)
    rec = _stored(limits)[_key()]
    assert (rec["image_id"], rec["not_confirmed"]) == (OLD, True)
    assert "older" not in rec
    limits.exec.calls.clear()                # the rollback's calls only
    _runs_before_the_tag(limits, OLD)        # the update did not change it
    _healthy_rollback(limits)
    r = _rollback(limits)
    assert r.status_code == 409, r.text
    assert _message(r) == (
        f"grafana was not rolled back: it still runs {OLD[:19]} ({REF}), the image it ran "
        f"before its last update, so that update did not change its image, and no earlier "
        f"image is recorded to roll back to. Nothing was changed.")
    _nothing_changed(limits)


def test_update_with_a_slow_image_read_records_the_previous_image(limits, monkeypatch):
    _grafana_runs(limits)
    limits.exec.on(_image_inspect(REF), lines=[NEW])
    _delay(limits, monkeypatch, _image_inspect(REF), SLOW)
    lines = _post_update(limits)
    assert _stored(limits)[_key()]["image_id"] == OLD
    assert lines[-1] == "Update complete"


def test_the_authentik_worker_is_not_asked_about_once_docker_did_not_answer(limits, monkeypatch):
    _ak_fake(limits)
    _delay(limits, monkeypatch, _image_inspect(AK_REF))
    lines = _post_update(limits)
    assert "✓ authentik is up to date" in lines
    assert "authentik-worker" not in [c[-1] for c in _auth_ups(limits)]
    assert ("Skipped authentik-worker: Docker did not answer about authentik, so "
            "authentik-worker, which must run the same image, was not asked about either. Run "
            "the update again once Docker answers.") in lines
    assert not _ps_of("authentik-worker")(limits.exec.calls[-1])
    assert not [c for c in limits.exec.calls if _ps_of("authentik-worker")(c)]
    assert "Update complete" not in lines


# ── update: waiting for a database before the `up` (db_gate.held_back) ──────

def test_update_held_back_by_a_hung_database_asks_nothing_more(limits, monkeypatch):
    limits.exec.on(_ps_of("langfuse"), lines=["c0ffee"])
    _delay(limits, monkeypatch, _state_of(limits, "postgres"))
    lines = _post_update(limits)
    # no password compared, no state looked up for a hint, no other service asked
    after = _reads_after(limits, _state_of(limits, "postgres"))
    assert after == [], after
    assert not limits.exec.find("container", "inspect")
    (line,) = [l for l in lines if l.startswith("ERROR: langfuse")]
    assert "Docker did not answer `docker inspect` about postgres" in line
    assert "not running and healthy" not in line


# ── update: the databases it only reports on (_report_only_note) ─────────────

def test_a_database_docker_does_not_answer_about_is_not_checked(limits, monkeypatch):
    hung = _inspect("{{.Image}}", "postgres")
    _delay(limits, monkeypatch, hung)
    lines, took = _timed(lambda: _post_update(limits))
    assert took < COMMAND, f"the update waited {took:.1f}s"
    (note,) = [l for l in lines if l.startswith("Note: postgres ")]
    assert note == (f"Note: postgres holds a database, so it is not recreated here, and {NO_ANSWER} "
                    f"about it, so whether it is current was not checked. Run the update again "
                    f"once Docker answers.")
    for container in set(limits.stack.REPORT_ONLY) - {"postgres"}:
        (other,) = [l for l in lines if l.startswith(f"Note: {container} ")]
        assert "Docker did not answer about postgres before" in other
    assert _reads_after(limits, hung) == []
    assert any(l.startswith("ERROR: caddy: not applied, Docker did not answer about postgres")
               for l in lines)
    assert not [c for c in _ups(limits) if c[-1] == "caddy"]
    assert lines[-1].startswith("Update finished with 2 error(s): postgres: not checked, "
                                "Docker did not answer")


def test_a_slow_database_read_is_waited_for(limits, monkeypatch):
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "postgres"), SLOW)
    lines = _post_update(limits)
    assert not [l for l in lines if "did not answer" in l]
    assert lines[-1] == "Update complete"


def _postgres_definition_changed(api):
    api.exec.on(_inspect("{{.Image}}", "postgres"), lines=[f"{OLD} postgres:16-alpine"])
    api.exec.on(_image_inspect("postgres:16-alpine"), lines=[OLD])
    api.exec.on(lambda a: "--hash" in a and a[-1] == "postgres"
                and a[a.index("-f") + 1].endswith("compose.storage.yml"), lines=["postgres h2"])
    api.exec.on(_inspect("config-hash", "postgres"), lines=["h1"])
    api.exec.on(_inspect("com.docker.compose.version", "postgres"), lines=["2.20.0"])
    api.exec.on(lambda a: a[-2:] == ["version", "--short"], lines=["2.30.0"])


@pytest.mark.parametrize("which", ["config-hash", "com.docker.compose.version"])
def test_a_database_read_after_it_is_known_to_be_behind(limits, monkeypatch, which):
    _postgres_definition_changed(limits)
    hung = _inspect(which, "postgres")
    _delay(limits, monkeypatch, hung)
    lines = _post_update(limits)
    if which == "config-hash":
        (note,) = [l for l in lines if l.startswith("Note: postgres ")]
        assert "whether it is current was not checked" in note
    else:
        # what was found before stays: only the Compose version sentence is missing
        (note,) = [l for l in lines if l.startswith("Manual update needed: postgres ")]
        assert "its definition changed" in note and "created by Docker Compose" not in note
    assert _reads_after(limits, hung) == []
    assert lines[-1].startswith("Update finished with 2 error(s): postgres: not checked")


def test_a_slow_compose_version_read_is_waited_for(limits, monkeypatch):
    _postgres_definition_changed(limits)
    _delay(limits, monkeypatch, _inspect("com.docker.compose.version", "postgres"), SLOW)
    lines = _post_update(limits)
    (note,) = [l for l in lines if l.startswith("Manual update needed: postgres ")]
    assert "created by Docker Compose 2.20.0" in note
    assert lines[-1] == "Update complete"


# ── rollback: before the tag moves, nothing is changed ───────────────────────

def _unchanged(api, r, took):
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 503, r.text
    assert "Nothing was changed; try again once Docker answers." in _message(r)
    assert not api.exec.find("tag") and not _ups(api)
    assert _key() in _stored(api)


BEFORE_THE_TAG = {
    # the label check: never skipped as for an absent container
    "labels": (_inspect("com.docker.compose.project", "grafana"),
               f"{NO_ANSWER} about grafana, so it is not known whether that container is "
               f"service grafana of this compose project"),
    # not "removed or pruned"
    "previous image": (_image_inspect(OLD),
                       f"Docker did not answer `docker image inspect` within {QUERY}s about the "
                       f"previous image {OLD[:19]}, so it is not known whether it is still on "
                       f"this host"),
    "reference": (_image_inspect(REF),
                  f"Docker did not answer `docker image inspect` within {QUERY}s about {REF}, so "
                  f"what it points at now could not be read"),
    "container id": (_inspect("{{.Id}}", "grafana"),
                     f"{NO_ANSWER} about grafana, so what a failed recreate would change could "
                     f"not be told"),
}


@pytest.mark.parametrize("read", BEFORE_THE_TAG)
def test_rollback_read_that_times_out_before_the_tag_changes_nothing(limits, monkeypatch, read):
    which, why = BEFORE_THE_TAG[read]
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, which)
    r, took = _timed(lambda: _rollback(limits))
    _unchanged(limits, r, took)
    assert _message(r).startswith(f"grafana was not rolled back: {why}")
    assert "no longer on this host" not in _message(r)


@pytest.mark.parametrize("read", BEFORE_THE_TAG)
def test_rollback_read_that_is_slow_before_the_tag_is_waited_for(limits, monkeypatch, read):
    which, _why = BEFORE_THE_TAG[read]
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, which, SLOW)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["verified"] is True


def test_rollback_held_back_by_a_hung_database_says_docker_did_not_answer(limits, monkeypatch):
    _record(limits, service="langfuse", ref="langfuse/langfuse:2")
    _delay(limits, monkeypatch, _state_of(limits, "postgres"))
    r, took = _timed(lambda: _rollback(limits, "langfuse"))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 503, r.text
    message = _message(r)
    assert message.startswith("langfuse was not rolled back, because Docker did not answer "
                              "`docker inspect` about postgres")
    assert "not running and healthy" not in message
    assert message.endswith("Nothing was changed; try again once Docker answers.")
    assert not limits.exec.find("tag") and not _ups(limits)


def test_rollback_with_a_slow_database_inspect_goes_ahead(limits, monkeypatch):
    _record(limits, service="langfuse", ref="langfuse/langfuse:2")
    _delay(limits, monkeypatch, _state_of(limits, "postgres"), SLOW)
    r = _rollback(limits, "langfuse")
    # past the wait: on to the label check (this fake host has no labels: a 409)
    assert r.status_code == 409 and "refusing to recreate it" in _message(r), r.text
    assert limits.exec.find("inspect", "langfuse")


# ── rollback: after the recreate, never success and never "broken" ───────────

def test_rollback_that_cannot_read_the_recreated_image_is_not_verified(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _tag_was_newer(limits)
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "grafana", after_up=limits))
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 502, r.text
    assert _message(r).startswith(f"grafana is running after the recreate, but {NO_ANSWER} "
                                  f"about its image, so the rollback is NOT verified.")
    # the tag stays on the previous image, which the container was made from
    assert limits.exec.find("tag") == [["docker", "tag", OLD, REF]]
    assert _key() in _stored(limits)


def test_rollback_with_a_slow_recreated_image_read_is_rolled_back(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "grafana", after_up=limits), SLOW)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["verified"] is True


def test_a_hung_running_check_is_not_followed_by_more_reads(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    hung = lambda a: _ps_of("grafana")(a) and any("up" in c for c in limits.exec.calls)  # noqa: E731
    _delay(limits, monkeypatch, hung)
    r = _rollback(limits)
    assert r.status_code == 502 and "NOT verified" in _message(r)
    assert _reads_after(limits, hung) == []


@pytest.mark.parametrize("seconds, status", [(None, 502), (SLOW, 200)], ids=["hung", "slow"])
def test_the_running_check_without_compose(limits, monkeypatch, seconds, status):
    # docker/.env went bad during the `up`: `docker inspect` says whether it runs
    _record(limits)
    _go_bad_at(limits, _is("up"))
    limits.exec.on(lambda a: "{{.State.Running}}" in a, lines=["true"])
    _tag_was_newer(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, lambda a: "{{.State.Running}}" in a, seconds)
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == status, r.text
    if status == 502:
        assert "docker did not confirm that it runs on the previous image, so the rollback is " \
               "NOT verified" in _message(r)
        assert limits.exec.find("tag") == [["docker", "tag", OLD, REF]]
        assert _key() in _stored(limits)


@pytest.mark.parametrize("seconds", [None, SLOW], ids=["hung", "slow"])
def test_the_worker_image_after_the_recreate(limits, monkeypatch, seconds):
    _ak_records(limits)
    _ak_rollback_ready(limits)
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "authentik-worker", after_up=limits), seconds)
    r = _rollback(limits, "authentik")
    if seconds is None:
        assert r.status_code == 502, r.text
        assert _message(r) == (
            f"authentik is rolled back, but authentik-worker (which must run the same image) was "
            f"recreated and {NO_ANSWER} about its image, so whether the two run the same image is "
            f"not known; run the rollback again.")
        assert len(_stored(limits)) == 2
    else:
        assert r.status_code == 200, r.text
        assert r.json()["also_rolled_back"] == ["authentik-worker"]


def test_a_hung_healthcheck_read_is_not_confirmed_without_waiting(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    hung = _inspect("Config.Healthcheck", "grafana")
    _delay(limits, monkeypatch, hung)
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "not confirmed" and body["verified"] is False
    assert body["message"].startswith("Docker did not answer about grafana, so the rollback is "
                                      "not confirmed yet.")
    assert _reads_after(limits, hung) == []
    assert _key() in _stored(limits)


def test_a_slow_healthcheck_read_is_waited_for(limits, monkeypatch):
    _record(limits)
    _healthy_rollback(limits)
    _delay(limits, monkeypatch, _inspect("Config.Healthcheck", "grafana"), SLOW)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["verified"] is True


@pytest.mark.parametrize("seconds", [None, SLOW], ids=["hung", "slow"])
def test_how_a_container_that_did_not_pass_stands(limits, monkeypatch, seconds):
    # never healthy in the wait; then _not_passed's own inspect
    from api import db_gate
    _record(limits)
    _healthy_rollback(limits)
    limits.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-2] == db_gate.STATE_FORMAT,
                   lines=["starting true false t1"])
    limits.exec.on(_inspect("RestartCount", "grafana"), lines=["0 starting true false t1"])
    _delay(limits, monkeypatch, _inspect("RestartCount", "grafana"), seconds)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "not confirmed" and body["verified"] is False
    if seconds is None:
        # "unknown", not "failed", and not asked whether it is there
        assert body["message"].startswith("Docker did not answer about grafana")
        assert not limits.exec.find("ps", "-a")
    else:
        assert body["message"].startswith("grafana is still starting")
    assert _key() in _stored(limits)


@pytest.mark.parametrize("seconds", [None, SLOW], ids=["hung", "slow"])
def test_what_a_failed_recreate_did(limits, monkeypatch, seconds):
    _record(limits)
    _healthy_rollback(limits)
    _tag_was_newer(limits)
    limits.exec.on(_is("up"), rc=1, lines=["Error: cannot start"])
    _delay(limits, monkeypatch, _inspect("{{.Id}}", "grafana", after_up=limits), seconds)
    r, took = _timed(lambda: _rollback(limits))
    assert took < COMMAND, f"the rollback waited {took:.1f}s"
    assert r.status_code == 502, r.text
    if seconds is None:
        # not known whether it was made from the previous image: the tag stays
        assert "Docker did not say which image grafana has now, so grafana/grafana:11.0 " \
               "stays on it" in _message(r)
        assert limits.exec.find("tag") == [["docker", "tag", OLD, REF]]
        assert not limits.exec.find("ps", "-a")
    else:
        # it answered: no container, so the tag is put back
        assert "There is no grafana container now." in _message(r)
        assert limits.exec.find("tag") == [["docker", "tag", OLD, REF], ["docker", "tag", NEW, REF]]


# ── db_gate.held_back directly ───────────────────────────────────────────────

def test_held_back_by_a_hung_database_gives_the_true_reason(limits, monkeypatch):
    import asyncio
    from api import db_gate
    _delay(limits, monkeypatch, _state_of(limits, "postgres"))
    unhealthy = set()
    held = asyncio.run(db_gate.held_back(limits.secrets.COMPOSE_DIR, "compose.storage.yml",
                                         "langfuse", unhealthy=unhealthy))
    assert held.no_answer == ("postgres",)
    assert held.why == db_gate.why_not_answered(["postgres"])
    assert held.summary == "Docker did not answer about postgres"
    # not counted as unhealthy, which would say "not running and healthy" later
    assert unhealthy == set() and held.unhealthy == []
    assert [c[-1] for c in limits.exec.calls] == ["postgres"]


# ── rollback with a not-confirmed record (follow-up to #1034) ────────────────

def _not_confirmed(api, image_id=OLD, older=None):
    """The record an update leaves when it could not tell whether it changed the image."""
    import json
    rec = {"image_id": image_id, "image_ref": REF, "not_confirmed": True,
           "recorded_at": "2026-12-29T00:00:00"}
    if older:
        rec["older"] = {"image_id": older, "image_ref": REF, "recorded_at": "2026-11-28T00:00:00"}
    api.record_path.parent.mkdir(parents=True, exist_ok=True)
    api.record_path.write_text(json.dumps({_key(): rec}))


def _runs_before_the_tag(api, image_id):
    """What grafana runs until the rollback moves the tag (after it: _healthy_rollback)."""
    api.exec.on(lambda a: (_inspect("{{.Image}}", "grafana")(a)
                           and not api.exec.find("docker", "tag")),
                lines=[f"{image_id} {REF}"])


def _nothing_changed(api):
    assert not api.exec.find("docker", "tag") and not _ups(api)


def test_rollback_of_an_update_that_changed_the_image_goes_to_the_recorded_one(limits):
    _not_confirmed(limits, older=OLDER)
    _runs_before_the_tag(limits, NEW)        # the update did change it
    _healthy_rollback(limits)                # and afterwards it runs OLD
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rolled back" and r.json()["image_id"] == OLD
    assert ["docker", "tag", OLD, REF] in limits.exec.calls
    assert ["docker", "tag", OLDER, REF] not in limits.exec.calls


def test_rollback_of_an_update_that_did_not_change_the_image_goes_to_the_older_one(limits):
    _not_confirmed(limits, older=OLDER)
    _runs_before_the_tag(limits, OLD)        # still on the image it ran before
    _healthy_rollback(limits, image_id=OLDER)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert r.json()["image_id"] == OLDER
    tags = limits.exec.find("docker", "tag")
    assert tags[0] == ["docker", "tag", OLDER, REF]
    assert ["docker", "tag", OLD, REF] not in tags


def test_the_resolved_record_is_stored_as_confirmed_before_the_tag_moves(limits):
    """A rollback that is not confirmed keeps the record; run again, the service is
    then on the image it names, which must not read as "the update did not change
    it" and take it one image further back."""
    _not_confirmed(limits, older=OLDER)
    _runs_before_the_tag(limits, NEW)
    _healthy_rollback(limits)
    limits.exec.on(lambda a: a[:3] == ["docker", "compose", "--ansi"] and "up" in a, rc=1)
    r = _rollback(limits)
    assert r.status_code == 502, r.text
    rec = _stored(limits)[_key()]
    assert rec["image_id"] == OLD and "not_confirmed" not in rec and "older" not in rec


def test_rollback_with_nothing_earlier_than_the_image_it_still_runs_is_refused(limits):
    _not_confirmed(limits)                   # no older record
    _runs_before_the_tag(limits, OLD)
    _healthy_rollback(limits)
    r = _rollback(limits)
    assert r.status_code == 409, r.text
    assert _message(r) == (
        f"grafana was not rolled back: it still runs {OLD[:19]} ({REF}), the image it ran "
        f"before its last update, so that update did not change its image, and no earlier "
        f"image is recorded to roll back to. Nothing was changed.")
    _nothing_changed(limits)
    assert _stored(limits)[_key()]["not_confirmed"] is True


def test_rollback_to_an_older_record_pinned_by_digest_is_refused(limits):
    import json
    pinned = f"grafana/grafana@{OLDER}"
    _not_confirmed(limits, older=OLDER)
    data = _stored(limits)
    data[_key()]["older"]["image_ref"] = pinned
    limits.record_path.write_text(json.dumps(data))
    _runs_before_the_tag(limits, OLD)        # resolves to the pinned older record
    _healthy_rollback(limits)
    r = _rollback(limits)
    assert r.status_code == 409, r.text
    assert _message(r).startswith(f"grafana is pinned by digest ({pinned}), which cannot be "
                                  f"re-tagged.")
    _nothing_changed(limits)
    assert _stored(limits) == data           # not confirmed onto the pinned record


def test_rollback_whose_record_cannot_be_confirmed_changes_nothing(limits, monkeypatch):
    _not_confirmed(limits, older=OLDER)
    before = _stored(limits)
    _runs_before_the_tag(limits, NEW)
    _healthy_rollback(limits)

    def cannot_write(_data):
        raise OSError("read-only file system")
    monkeypatch.setattr(limits.stack, "_write_previous", cannot_write)
    r = _rollback(limits)
    assert r.status_code == 500, r.text
    assert _message(r) == (
        "grafana was not rolled back: its rollback record could not be confirmed; see the "
        "loadout-manager log. Nothing was changed.")
    _nothing_changed(limits)
    assert not limits.exec.find("docker", "image", "inspect")   # stopped before the image checks
    assert _stored(limits) == before


def test_rollback_that_cannot_read_the_running_image_is_refused_with_the_facts(limits):
    _not_confirmed(limits, older=OLDER)
    _labels(limits)
    limits.exec.on(_inspect("{{.Image}}", "grafana"), rc=1, lines=["No such object"])
    r = _rollback(limits)
    assert r.status_code == 409, r.text
    detail = _message(r)
    assert detail.startswith(
        f"grafana was not rolled back: the last update of grafana did not say whether it "
        f"changed its image, so its rollback record ({OLD[:19]}, {REF}, the image it ran before "
        f"that update) is not confirmed, and the image its container runs could not be read")
    assert "Nothing was changed." in detail
    _nothing_changed(limits)


def test_rollback_that_docker_does_not_answer_about_the_running_image_changes_nothing(
        limits, monkeypatch):
    _not_confirmed(limits, older=OLDER)
    _labels(limits)
    _delay(limits, monkeypatch, _inspect("{{.Image}}", "grafana"))
    r, took = _timed(lambda: _rollback(limits))
    _unchanged(limits, r, took)
    assert _message(r).startswith(
        f"grafana was not rolled back: {NO_ANSWER} about the image grafana runs, so the last "
        f"update of grafana did not say whether it changed its image")


def test_a_confirmed_record_is_not_checked_against_the_running_image(limits):
    _record(limits)
    _runs_before_the_tag(limits, OLD)        # would read as "not changed" if checked
    _healthy_rollback(limits)
    r = _rollback(limits)
    assert r.status_code == 200, r.text
    assert ["docker", "tag", OLD, REF] in limits.exec.calls


@pytest.mark.parametrize("runs, older, offered", [
    (NEW, OLDER, OLD), (OLD, OLDER, OLDER), (OLD, None, None)])
def test_images_list_offers_the_record_that_holds(limits, monkeypatch, runs, older, offered):
    from types import SimpleNamespace
    _not_confirmed(limits, older=older)
    c = SimpleNamespace(name="grafana", attrs={"Config": {"Image": REF}, "Image": runs})
    monkeypatch.setattr(limits.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda all=False: [c])))
    (img,) = limits.client.get("/api/stack/images").json()["images"]
    assert img["previous_digest"] == offered


@pytest.mark.parametrize("rec", [
    {"image_id": OLD, "image_ref": REF, "not_confirmed": "yes"},
    {"image_id": OLD, "image_ref": REF, "not_confirmed": True, "older": "x"},
    {"image_id": OLD, "image_ref": REF, "not_confirmed": True,
     "older": {"image_id": OLDER, "image_ref": REF, "not_confirmed": True}},
])
def test_a_damaged_not_confirmed_record_is_a_damaged_record(limits, rec):
    with pytest.raises(ValueError):
        limits.stack._checked_record(rec)


def test_an_unsure_update_that_cannot_read_the_record_file_says_do_not_roll_back(limits, monkeypatch):
    _grafana_runs(limits)
    limits.record_path.parent.mkdir(parents=True, exist_ok=True)
    limits.record_path.write_text("[]")         # not an object: the records cannot be read
    _delay(limits, monkeypatch, _image_inspect(REF))
    lines = _post_update(limits)
    i = lines.index("✓ grafana is up to date")
    assert lines[i + 1].startswith(f"Note: grafana: Docker did not answer `docker image inspect` "
                                   f"within {QUERY}s")
    assert lines[i + 1].endswith(f"{OLD[:19]} ({REF}): do not roll it back.")
    assert limits.record_path.read_text() == "[]"
    assert lines[-1].startswith("Update finished with 2 error(s): grafana: applied, but Docker "
                                "did not answer whether its image changed")


def test_a_container_whose_state_comes_back_short_is_looked_for_not_a_500(limits):
    """Fewer fields than asked for: then whether it is there tells how it stands."""
    from api import db_gate
    _record(limits)
    _healthy_rollback(limits)       # `docker ps -a` does not list grafana: it is gone
    limits.exec.on(lambda a: a[:2] == ["docker", "inspect"] and a[-2] == db_gate.STATE_FORMAT,
                   lines=["starting true false t1"])
    limits.exec.on(_inspect("RestartCount", "grafana"), lines=["0 starting"])
    r = _rollback(limits)
    assert r.status_code == 502, r.text
    assert _message(r).startswith("grafana did not stay running and healthy after being recreated")
    assert limits.exec.find("ps", "-a")
