"""Docker stack management API endpoints."""

import asyncio
import contextlib
import json
import logging
import os
import re
from datetime import datetime
from typing import Annotated, AsyncIterator, Callable, Dict, List, Optional, Tuple
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
import docker
import yaml

try:
    from config import (COMPOSE_FILES, COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT, SERVICE_MAP,
                        SERVICE_PROFILES, NOT_STACK_UPDATED)
except ImportError:
    from ..config import (COMPOSE_FILES, COMPOSE_SERVICE_NAME, GPU_ASSIGNMENT, SERVICE_MAP,
                          SERVICE_PROFILES, NOT_STACK_UPDATED)

from . import db_gate
from . import errors
from . import service_locks
from . import state_files
from . import yaml_load
from . import optional_services  # DISABLED_SERVICES
from . import progress
from . import runtime
from . import secrets as secrets_api  # compose invocation (_compose) and COMPOSE_DIR
from .env_number import env_number
from .envfile import EnvPendingError, EnvUncheckedError, EnvUnreadableError
from .jobs import MAX_DESCRIBE_LINES, Job, launch
from .db_gate import REPORT_ONLY  # the database containers, never recreated (#233)

logger = logging.getLogger(__name__)
router = APIRouter()

# None: the shared client. Tests put a fake here.
docker_client = None


def get_client():
    """The Docker client, connected now if it is not yet. Raises DockerException
    while Docker does not answer. Blocking."""
    return docker_client if docker_client is not None else runtime.shared_client()


# The image each service ran before its last update that changed it, for rollback:
# {service: {"image_id", "image_ref", "recorded_at"}}. /data/loadout-manager is the
# volume compose.loadout.yml persists. A record with "not_confirmed" is the image a
# service ran before an update that could not tell whether it changed the image
# (_record_not_confirmed); "older", when there is one, is the record from before
# that update. Which one holds is told by the image it runs (_rollback_target).
PREVIOUS_IMAGES_PATH = os.getenv(
    "STACK_PREVIOUS_IMAGES_PATH", "/data/loadout-manager/stack-previous-images.json")

# One lock for everything that recreates stack services (update and rollback), so
# a rollback cannot interleave with an update that is re-applying the same service.
_stack_lock = asyncio.Lock()

# The last image update (POST /stack/update), kept in this process only: a restart
# of loadout-manager ends a running one and forgets it, whatever it had done.
_job: Optional[Job] = None
_job_task: Optional["asyncio.Task"] = None
# Compose prints lines for every layer it pulls; the pulls come first, so what an
# update drops is the start of them. Its errors are repeated in its last line.
MAX_JOB_LINES = 2000
# On the streams of an update: which run it is (the job's "started").
JOB_HEADER = "X-Job-Started"
# Seconds a pull of the update may print nothing at all before it is stopped: nothing
# else ends a stalled one, and it holds the stack lock and keeps switches out. Not a
# limit on the whole pull. Compose without a terminal may be silent while one large
# layer downloads: an hour is a 9 GB layer at 20 Mbit/s, and is what the setup
# wizard allows for a whole stack's pull.
PULL_IDLE_TIMEOUT_S = env_number("KOVATI_UPDATE_PULL_IDLE_TIMEOUT", 3600, minimum=1,
                                 maximum=1_000_000, integer=True)
# Not envfile.ENV_UNREADABLE: images may have been pulled and services recreated by
# the time a running update finds the file bad.
UPDATE_ENV_UNREADABLE = (
    "docker/.env cannot be read, so the update stopped: nothing further is pulled or applied. "
    "Fix the file on the host (permissions; it must be UTF-8 text), then try again.")


def _key(compose_file: str, service: str) -> str:
    """Identity of a service in the rollback records: the compose file and the
    compose service name in it. The service name alone is NOT unique:
    ``postgres`` is the shared storage database in compose.storage.yml and
    Authentik's own database (container ``authentik-postgres``) in
    compose.auth.yml, and ``redis`` likewise."""
    return f"{compose_file}:{service}"


def _load_previous() -> Dict[str, Dict]:
    """The recorded previous images; {} when there are none yet. A file that exists
    but cannot be parsed raises, so rollback says so instead of "nothing recorded"."""
    try:
        with open(PREVIOUS_IMAGES_PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except RecursionError:
        raise ValueError(f"{PREVIOUS_IMAGES_PATH} is nested too deeply")
    if not isinstance(data, dict):
        raise ValueError(f"{PREVIOUS_IMAGES_PATH} is not a JSON object")
    return data


def _checked_record(rec) -> Optional[Dict]:
    """An entry of the previous-images file, to roll back to or show; None when a
    field is absent or empty, so nothing is recorded. ValueError when it is damaged:
    not an object, or a field that is not a string an answer can carry, or a
    not-confirmed record whose flag or older record is not one."""
    fields = ("image_id", "image_ref")
    if not isinstance(rec, dict) or not all(state_files.is_text(rec.get(f, "")) for f in fields):
        raise ValueError("an entry of the recorded previous images is damaged")
    if not isinstance(rec.get("not_confirmed", False), bool):
        raise ValueError("an entry of the recorded previous images is damaged")
    if "older" in rec:
        older = _checked_record(rec["older"])
        if older is None or older.get("not_confirmed"):
            raise ValueError("an entry of the recorded previous images is damaged")
    return rec if all(rec.get(f) for f in fields) else None


def _rollback_target(rec: Dict, running_id: str) -> Optional[Dict]:
    """The record a rollback goes to, for a checked record ``rec`` of a service
    whose container runs ``running_id`` now; None when there is nothing to roll
    back to. A confirmed record is itself. A not-confirmed one names the image the
    service ran before an update that did not say whether it changed the image:
    when it runs another image now, that update changed it and the record is
    right; when it still runs that one, it did not, and the record from before it
    ("older"), if any, still holds."""
    if not rec.get("not_confirmed"):
        return rec
    if running_id != rec["image_id"]:
        return {f: rec[f] for f in ("image_id", "image_ref", "recorded_at") if f in rec}
    return rec.get("older")


def _write_previous(data: Dict[str, Dict]) -> None:
    """Atomic: write a temp file in the same directory, then rename over the old one."""
    directory = os.path.dirname(PREVIOUS_IMAGES_PATH) or "."
    os.makedirs(directory, exist_ok=True)
    state_files.replace_durably(PREVIOUS_IMAGES_PATH, json.dumps(data, indent=2, sort_keys=True),
                                prefix=".stack-previous-", suffix=".tmp")


def _record_previous(service: str, image_id: str, image_ref: str) -> None:
    # read-modify-write with no await in between, so it cannot interleave with another one
    data = _load_previous()
    data[service] = {"image_id": image_id, "image_ref": image_ref,
                     "recorded_at": datetime.now().isoformat()}
    _write_previous(data)


def _record_not_confirmed(service: str, image_id: str, image_ref: str) -> None:
    """Record the image ``service`` ran before an update that could not tell whether
    it changed the image: marked not confirmed, with the record from before that
    update (resolved against ``image_id``, which it ran then) as "older". A
    damaged older record is dropped, and so is one that names ``image_id`` itself:
    a rollback to it would recreate the service from the image it runs and report
    "rolled back". No await, as for _record_previous."""
    data = _load_previous()
    try:
        older = _checked_record(data.get(service, {}))
    except ValueError:
        logger.warning("dropping the damaged rollback record of %s", service)
        older = None
    if older is not None:
        older = _rollback_target(older, image_id)
    if older is not None and older["image_id"] == image_id:
        older = None
    rec = {"image_id": image_id, "image_ref": image_ref, "not_confirmed": True,
           "recorded_at": datetime.now().isoformat()}
    if older is not None:
        rec["older"] = {f: older[f] for f in ("image_id", "image_ref", "recorded_at") if f in older}
    data[service] = rec
    _write_previous(data)


def _clear_previous(service: str) -> None:
    data = _load_previous()
    if data.pop(service, None) is not None:
        _write_previous(data)


def _image_list() -> List[Dict]:
    """Blocking body of GET /stack/images (docker SDK + the previous-image file)."""
    try:
        previous = _load_previous()
    except (OSError, ValueError) as e:
        logger.warning("Listing images without rollback targets, the recorded previous "
                       "images cannot be read: %s", e)
        previous = {}
    images = []
    catalog_error = None    # logged once, not for every container
    for container in get_client().containers.list(all=True):
        # The reference the container was started with (e.g. v0.23.0), not
        # tags[0], which is arbitrary when one image id carries many tags (#135)
        ref = container.attrs.get("Config", {}).get("Image") or "unknown"
        # The image id from the container's own inspect data: container.image
        # is one more API call per container, and raises ImageNotFound (a 500
        # for the whole list) once the image has been pruned (#274).
        image_id = container.attrs.get("Image")

        rec = None
        companions = []
        try:
            entry = runtime.find_service(container.name)
            if entry and _rollback_offered(entry):
                try:
                    rec = _checked_record(previous.get(_key(entry["compose_file"], entry["name"]), {}))
                except ValueError:
                    rec = None      # damaged: POST /stack/rollback says so
                if rec:
                    # a not-confirmed record: the image it runs tells which one holds
                    rec = _rollback_target(rec, image_id)
                if rec and "@" in rec["image_ref"]:
                    rec = None      # pinned by digest: cannot be re-tagged
                if rec:
                    owner = _update_name(entry["compose_file"], entry["name"])
                    for comp in LOCKSTEP.get(owner, []):
                        comp_entry = runtime.find_service(comp)
                        companions.append(comp_entry["container"] if comp_entry else comp)
        except Exception as e:      # the list is still worth showing without it
            catalog_error = e
        row = {
            "service": container.name,
            "image": ref,
            "digest": image_id,
            "previous_digest": (rec or {}).get("image_id"),
        }
        if companions:
            row["rolls_back_with"] = companions
        images.append(row)
    # docker lists the newest container first, so a recreate would move its row
    images.sort(key=lambda image: image["service"])
    if catalog_error is not None:
        logger.warning("Listed images without rollback targets, the compose files cannot be read",
                       exc_info=catalog_error)
    return images


@router.get("/stack/images")
async def list_stack_images() -> Dict:
    """List every container, by name, with the image it was started from.

    One entry per container, also where several share an image. previous_digest
    is null when there is nothing to roll the container back to on its own: no
    record, one pinned by digest, or a database, a GPU/loadout service, a service
    the update does not apply, or a LOCKSTEP companion (rolled back with its owner).
    rolls_back_with, only where there is one, names the containers a rollback of
    this one also recreates, those of them that are running then.

    503 when Docker cannot be queried, as GET /api/services (never 200 with no
    images, which reads as "nothing is deployed")."""
    try:
        # One inspect per container: off the event loop (#274).
        return {"images": await asyncio.to_thread(_image_list)}
    except (docker.errors.DockerException, OSError) as e:   # requests errors are OSErrors
        logger.warning("Listing images: Docker unavailable: %s", e)
        raise errors.unavailable(errors.DOCKER_UNAVAILABLE)
    except Exception:
        logger.exception("Listing images failed")
        raise HTTPException(status_code=500, detail="Could not list images; see the loadout-manager log")


def _compose_service(name: str) -> str:
    """The compose service key for a UI service name. SERVICE_MAP maps to the
    container name, which differs from the compose service for Authentik's redis
    (container ``authentik-redis``, service ``redis``)."""
    return COMPOSE_SERVICE_NAME.get(name, SERVICE_MAP.get(name, name))


# What POST /api/stack/update pulls and applies, and can roll back:
# {UI name: compose file}. Not every listed service (config.NOT_STACK_UPDATED).
UPDATE_FILES = {n: f for n, f in COMPOSE_FILES.items() if n not in NOT_STACK_UPDATED}


def _update_name(compose_file: str, svc: str) -> Optional[str]:
    """The name the update flow knows this (compose file, compose service) by,
    None if it does not apply it itself."""
    return next((n for n, f in UPDATE_FILES.items()
                 if f == compose_file and _compose_service(n) == svc), None)


def _loadout_owned(ui_name: str, entry: Dict) -> bool:
    return bool(_is_gpu_service(ui_name) or entry["profiles"] or runtime.is_gpu_service(entry))


def _rollback_offered(entry: Dict) -> bool:
    """False for a service POST /stack/rollback refuses whatever is recorded."""
    compose_file, svc = entry["compose_file"], entry["name"]
    if (compose_file, svc) in REPORT_ONLY.values():
        return False
    ui_name = _update_name(compose_file, svc)     # None for a LOCKSTEP companion too
    return ui_name is not None and not _loadout_owned(ui_name, entry)


def _is_gpu_service(name: str) -> bool:
    """GPU or profile-gated services are owned by the loadout (profiles.yaml):
    which of them runs, and with what GPU split, is decided by the active
    loadout. A bare `compose up` would start them regardless and can contend for
    VRAM with the active one, so the update never `up`s them."""
    return name in GPU_ASSIGNMENT or name in SERVICE_PROFILES


class _NotSilent:
    """A child's output for secrets.output_lines: read() raises asyncio.TimeoutError
    once nothing at all, not even part of a line, has come for ``idle`` seconds."""

    def __init__(self, stream, idle: Optional[float]):
        self.stream, self.idle = stream, idle

    async def read(self, n: int) -> bytes:
        return await asyncio.wait_for(self.stream.read(n), self.idle)


async def _stream_cmd(argv: List[str], result: Dict,
                      idle: Optional[float] = None) -> AsyncIterator[str]:
    """Run argv, yield its output lines as they arrive, put the exit code in
    result["rc"]. After ``idle`` seconds without output it is stopped, with rc 124
    and the reason in result["why"]. If the consumer is cancelled or closed mid-run
    (the manager stopping), the process is stopped too. Close it (aclosing) so that
    happens before the stack lock is released: a pull still running moves image
    tags."""
    try:
        proc = await secrets_api.start_process(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env=secrets_api.compose_env())
    except (EnvUnreadableError, EnvUncheckedError):
        raise   # both OSErrors; the caller says which file, not "could not run docker compose"
    except OSError as e:
        logger.error("cannot run %s: %s", " ".join(argv), e)
        result["rc"] = 127
        yield "Could not run docker compose; see the loadout-manager log"
        return
    try:
        async for line in secrets_api.output_lines(_NotSilent(proc.stdout, idle)):
            text = line.decode("utf-8", errors="ignore").strip()
            if text:
                # compose can quote docker/.env in an error (#480)
                yield secrets_api.redact_log(text)
        result["rc"] = await asyncio.wait_for(proc.wait(), idle)
    except asyncio.TimeoutError:
        await secrets_api.stop_process(proc)    # the compose plugin too
        result["rc"], result["why"] = 124, f"no output for {idle}s, so it was stopped"
        logger.error("%s: %s", " ".join(argv), result["why"])
    finally:
        if proc.returncode is None:
            await secrets_api.stop_process(proc)


class _NotAnswering(secrets_api.DockerNotAnswering):
    """A read-only docker call of an update or rollback (_ask) did not answer within
    secrets.QUERY_TIMEOUT. ``why`` says so; ``note``, when set, is a stream line with
    what was learned before it (_report_only_note, _remember_previous)."""

    def __init__(self, command: str):
        super().__init__(command)
        self.why = f"Docker did not answer `{command}` within {secrets_api.QUERY_TIMEOUT}s"
        self.note: Optional[str] = None


class _NoAnswer(str):
    """The error text of an apply that ended because Docker did not answer a read:
    the update then asks Docker nothing more (_update_lines)."""


async def _ask(argv: List[str]) -> Tuple[int, str]:
    """A read-only docker call (inspect, ps) with secrets.QUERY_TIMEOUT, read now,
    not the COMMAND_TIMEOUT of a recreate. _NotAnswering when it times out: each
    caller says what that means for it, which is never "fine" nor "broken"."""
    rc, out = await secrets_api._run(argv, timeout=secrets_api.QUERY_TIMEOUT)
    if rc == 124:
        command = " ".join(argv[:3] if argv[1] == "image" else argv[:2])
        logger.warning("%s %s timed out after %ss", command, argv[-1], secrets_api.QUERY_TIMEOUT)
        raise _NotAnswering(command)
    return rc, out


async def _running_image(container: str) -> Optional[Tuple[str, str]]:
    """(image id, image reference) of a container, or None if docker cannot say.
    _NotAnswering when it does not answer."""
    rc, out = await _ask(
        ["docker", "inspect", "--format", "{{.Image}} {{.Config.Image}}", container])
    parts = out.split()
    if rc != 0 or len(parts) != 2:
        return None
    return parts[0], parts[1]


async def _remember_previous(key: str, name: str, before: Optional[Tuple[str, str]]) -> Optional[str]:
    """After a service was applied, keep the image it ran before as the rollback
    target, unless the update did not change the image (then the older record, if
    any, still describes the real previous image). Returns a note for the stream
    when the rollback target could not be recorded. _NotAnswering, with its note,
    when docker does not say what the reference points at now: neither keeping nor
    replacing the record is known to be right, so the image it ran before is
    recorded as not confirmed, with the older record kept beside it, and a
    rollback first tells by the image it runs which one holds (_rollback_target)."""
    if before is None:
        return f"Note: {name}: could not read its previous image, so it cannot be rolled back"
    image_id, image_ref = before
    try:
        rc, out = await _ask(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref])
    except _NotAnswering as e:
        # Kept as it was, an older record could take a rollback past the image it ran
        # before; replaced as confirmed, a rollback could "succeed" onto the image it
        # runs now. Not confirmed, the rollback checks first.
        try:
            _record_not_confirmed(key, image_id, image_ref)
            record = (f"The image it ran before, {image_id[:19]} ({image_ref}), is kept as its "
                      f"rollback record, marked not confirmed: a rollback first checks which "
                      f"image it runs, and does not go back to one it still runs")
        except (OSError, ValueError) as err:
            logger.error("could not record the rollback record of %s: %s", name, err)
            record = (f"Its rollback record could not be updated (see the loadout-manager log) "
                      f"and may name an older image than the one it ran before, "
                      f"{image_id[:19]} ({image_ref}): do not roll it back")
        e.note = (f"Note: {name}: {e.why}, so whether the update changed its image is not "
                  f"known. {record}.")
        raise
    if rc == 0 and out.strip() == image_id:
        return None  # same image: nothing to roll back to
    try:
        _record_previous(key, image_id, image_ref)
    except (OSError, ValueError) as e:
        # the text names the record file (#409): log it
        logger.error("could not record the previous image of %s: %s", name, e)
        return (f"Note: {name}: could not record its previous image, so it cannot be rolled "
                f"back; see the loadout-manager log")
    return None


# Edge services are applied after everything else. SELF_CUTTING ones also break
# the connection the update stream is delivered on, so they go last; the page
# then follows the job again (GET /stack/update/job/stream).
APPLY_LAST = ("authentik", "caddy")
SELF_CUTTING = {"caddy"}
_DETACHED: set = set()   # strong refs so detached apply tasks are not garbage collected


# Services that must run the SAME image as another service of the same compose
# file: {update-managed UI name: [compose service names]}. They are recreated right
# after it (only when running, and not at all if its apply failed) and rolled back
# together with it, never on their own. Authentik's worker is the same image as its
# server; a server and worker on different versions can disagree about the schema
# and about the task protocol.
LOCKSTEP: Dict[str, List[str]] = {"authentik": ["authentik-worker"]}

# Start of a stream line about a database the operator has to recreate by hand; the
# UI (ManualUpdates.jsx) lists these lines separately.
MANUAL_PREFIX = "Manual update needed: "


def _lockstep_owner(compose_file: str, svc: str) -> Optional[str]:
    """The update-managed UI name a lock-step companion belongs to, else None."""
    return next((owner for owner, comps in LOCKSTEP.items()
                 if svc in comps and UPDATE_FILES.get(owner) == compose_file), None)


def _apply_rank(name: str) -> int:
    return 1 + APPLY_LAST.index(name) if name in APPLY_LAST else 0


async def _apply_service(name: str, compose_file: str,
                         report: Optional[Callable[[str], None]] = None,
                         changing: Optional[asyncio.Event] = None):
    """Recreate one service if its image changed (only if it is running, and only
    once the databases and Redis it depends on allow it: db_gate.held_back, which
    gives ``report`` its progress lines while it waits), then its LOCKSTEP
    companions the same way, unless it failed. All of them are claimed together first:
    if another action is running on any, none is applied, so they are not split
    across two images. The claims are held from the "is it running" check to the
    end, so a stop cannot slip in and be undone by `up`. ``changing`` is set just
    before the first `up`; from then on this must not be cancelled.
    Returns (stream lines, error text or None); with ``report``, the service's
    own lines go to it ahead of the companion's."""
    companions = LOCKSTEP.get(name, [])
    containers = [SERVICE_MAP.get(n, n) for n in (name, *companions)]
    busy = next((c for c in containers if service_locks.current(c)), None)
    if busy:
        where, why = "it", "busy"
        if busy != containers[0]:
            where, why = f"{busy}, which must run the same image", f"{busy} busy"
        lines = [f"ERROR: {name}: not applied, {service_locks.current(busy)} is in progress on "
                 f"{where}. Run the update again when it has finished."]
        lines += [_skipped_companion(c, name) for c in companions]
        return lines, f"{name}: held back, {why}"
    with service_locks.held("a stack update", *containers):
        lines, err = await _apply_claimed(name, compose_file, report, changing)
        for companion in companions:
            if isinstance(err, _NoAnswer):
                lines.append(f"Skipped {companion}: Docker did not answer about {name}, so "
                             f"{companion}, which must run the same image, was not asked about "
                             f"either. Run the update again once Docker answers.")
                continue
            if err:
                # the server did not come up on the new image: moving the
                # companion alone would split them across two versions
                lines.append(_skipped_companion(companion, name))
                continue
            if report:
                for line in lines:
                    report(line)
                lines = []
            more, err = await _apply_claimed(companion, compose_file, report, changing)
            lines += more
    return lines, err


def _skipped_companion(companion: str, name: str) -> str:
    return f"Skipped {companion}: {name} was not applied, and both must run the same image"


async def _apply_claimed(name: str, compose_file: str,
                         report: Optional[Callable[[str], None]] = None,
                         changing: Optional[asyncio.Event] = None):
    """One service of _apply_service, with it claimed. The error is a _NoAnswer when
    a read timed out (secrets.QUERY_TIMEOUT): before the `up` nothing was changed,
    after it the service is applied but its rollback record is not known to be right."""
    svc = _compose_service(name)
    rc, out = await secrets_api._run(
        secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc],
        timeout=secrets_api.QUERY_TIMEOUT)
    if rc == 124:
        logger.error("stack update: %s not applied, docker compose ps timed out after %ss",
                     name, secrets_api.QUERY_TIMEOUT)
        return ([f"ERROR: {name}: not applied, Docker did not answer `docker compose ps` within "
                 f"{secrets_api.QUERY_TIMEOUT}s. Its container was left as it is; the new image "
                 f"is pulled, so run the update again once Docker answers."],
                _NoAnswer(f"{name}: not applied, Docker did not answer"))
    if rc != 0:
        return ([f"ERROR: {name}: could not check whether it is running: {secrets_api.redact(out)[-300:]}"],
                f"{name}: could not check whether it is running")
    if not out:
        return [], None  # stopped: left stopped, it starts on the new image
    held = await db_gate.held_back(secrets_api.COMPOSE_DIR, compose_file, svc, report)
    if held and held.no_answer:
        logger.error("stack update: %s not applied, %s", name, held.summary)
        return ([f"ERROR: {name}: not applied, {held.why}. Its container was left as it is; the "
                 f"new image is pulled, so run the update again once Docker answers."],
                _NoAnswer(f"{name}: held back, {held.summary}"))
    if held:
        todo = "Run the update again once that is fixed."
        if held.first:
            hint = db_gate.how_to_recreate(secrets_api.COMPOSE_DIR, compose_file, svc, held.first)
            todo = f"Once that is fixed, {hint}; then run the update again."
        return ([f"ERROR: {name}: not applied, {held.why}. {todo}"],
                f"{name}: held back, {held.summary}")
    try:
        before = await _running_image(out.splitlines()[0])
    except _NotAnswering as e:
        # without it the update could not be rolled back: nothing is changed yet
        logger.error("stack update: %s not applied, %s", name, e.why)
        return ([f"ERROR: {name}: not applied, {e.why} about the image its container runs, "
                 f"which a rollback would need. Its container was left as it is; the new image "
                 f"is pulled, so run the update again once Docker answers."],
                _NoAnswer(f"{name}: not applied, Docker did not answer"))
    if changing is not None:
        changing.set()      # no await between this and the `up`
    rc, out = await secrets_api._run(
        secrets_api._compose(compose_file) + ["up", "-d", *secrets_api.deps_flag(compose_file, svc), svc],
        env=secrets_api.active_profile_env())
    if rc != 0:
        return ([f"ERROR: {name}: up -d failed (exit {rc}): {secrets_api.redact(out)[-300:]}"],
                f"{name}: up failed (exit {rc})")
    lines = [f"✓ {name} is up to date"]
    try:
        note = await _remember_previous(_key(compose_file, svc), name, before)
    except _NotAnswering as e:
        return lines + [e.note], _NoAnswer(f"{name}: applied, but Docker did not answer whether "
                                           f"its image changed")
    if note:
        lines.append(note)
    return lines, None


async def _apply_reporting(name: str, compose_file: str, result: Dict,
                           changing: Optional[asyncio.Event] = None) -> AsyncIterator[str]:
    """_apply_service, yielding its progress lines while it runs; what it returns
    goes to result["msgs"] and result["err"]. The apply is a task of its own. When
    this is cancelled or closed (the manager stopping; a client that goes away does
    neither) it ends only while nothing has been changed (``changing`` not set,
    e.g. during a database wait). After that it runs to its end with its claims,
    and _release_stack_lock keeps the stack lock until then. Close this (aclosing)
    so that happens before the lock is released."""
    changing = changing or asyncio.Event()
    lines: asyncio.Queue = asyncio.Queue()
    task = asyncio.ensure_future(_apply_service(name, compose_file, lines.put_nowait, changing))
    _DETACHED.add(task)
    task.add_done_callback(_DETACHED.discard)
    task.add_done_callback(lambda _: lines.put_nowait(None))
    try:
        while (line := await lines.get()) is not None:
            yield line
        result["msgs"], result["err"] = task.result()
    finally:
        if not task.done():
            if changing.is_set():
                logger.warning("stack update cancelled while %s was being applied; "
                               "the apply continues detached", name)
                task.add_done_callback(lambda t: _log_detached(name, t))
            else:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


def _log_detached(name: str, task: "asyncio.Task") -> None:
    """How an apply ended that the cancelled update can no longer report."""
    if task.cancelled():
        return
    if task.exception() is not None:
        # the type only: the text can quote compose or docker/.env
        logger.error("applying %s failed after the update was cancelled: %s",
                     name, type(task.exception()).__name__)
        return
    msgs, err = task.result()
    if err:
        logger.error("stack update, cancelled: %s: %s", err, secrets_api.log_tail("\n".join(msgs)))
    else:
        logger.info("stack update, cancelled: %s was applied", name)


async def _configured_image(compose_file: str, svc: str) -> Optional[str]:
    """The image reference the compose file asks for now, None if compose cannot say.
    Not `config --images <svc>`: it also prints the images of the services svc depends
    on, in no fixed order (qdrant's init container runs postgres)."""
    rc, out = await secrets_api._run(secrets_api._compose(compose_file) + ["config", svc])
    if rc != 0:
        logger.warning("compose config %s failed (exit %s): %s", svc, rc, secrets_api.log_tail(out))
        return None
    # Compose's own YAML layout, read by line: warnings are merged into the output, so
    # it does not parse as YAML.
    in_services = in_svc = False
    for line in out.splitlines():
        if line == "services:":
            in_services = True
        elif in_services and re.match(r"  \S", line):
            in_svc = line == f"  {svc}:"
        elif in_svc and line.startswith("    image: "):
            return line.split(": ", 1)[1].strip().strip("\"'") or None
    return None


async def _definition_changed(container: str, compose_file: str, svc: str) -> Optional[bool]:
    """Whether the compose definition of a service (ports, environment, volumes,
    image reference, ...) differs from the one its container was created with:
    `config --hash` against the container's config-hash label. None when either
    cannot be read; _NotAnswering when docker does not answer about the container.
    (`config --hash` reads the compose files only, so it keeps the default limit.)"""
    rc, out = await secrets_api._run(secrets_api._compose(compose_file) + ["config", "--hash", svc])
    if rc != 0:
        logger.warning("compose config --hash %s failed (exit %s): %s", svc, rc, secrets_api.log_tail(out))
        return None
    # "<service> <hash>"; warnings are merged into the output
    want = next((parts[1] for parts in (line.split() for line in out.splitlines())
                 if len(parts) == 2 and parts[0] == svc), None)
    rc, out = await _ask(
        ["docker", "inspect", "--format", '{{index .Config.Labels "com.docker.compose.config-hash"}}',
         container])
    have = out.strip()
    if want is None or rc != 0 or not have or " " in have:
        return None
    return have != want


def recreate_command(compose_file: str, svc: str) -> str:
    """What the operator runs on the host, in the repository directory, to recreate
    a database. Without --no-deps for one that waits for an init container (qdrant, #68)."""
    up_args = " ".join(["up", "-d", *secrets_api.deps_flag(compose_file, svc), svc])
    return f"docker compose --env-file docker/.env -f docker/{compose_file} {up_args}"


def stop_then_recreate(container: str, compose_file: str, svc: str) -> str:
    """recreate_command for a database, as printed to the operator: stopped first with
    60 s (stop_grace_period of each, #643), which a container made before it lacks."""
    return f"docker stop -t 60 {container} && {recreate_command(compose_file, svc)}"


def recovery_hint(container: str) -> str:
    """What to say with stop_then_recreate: the stop may work and the recreate not. Put
    before the command where both share a line, so that the command still ends it.
    databases.sh: recovery_hint."""
    return (f"If the recreate fails after the stop, the database stays down: "
            f"`docker start {container}` brings the old container back. If compose had already "
            f"created the new container, this starts that one: check `docker logs {container}`. "
            f"If it was the old one, the container has not been recreated yet: fix the error and run the "
            f"command again. If there is no such container, it was removed (its data is kept "
            f"outside it), or `docker ps -a` shows it under a name like `<hash>_{container}`: fix "
            f"the error, then run the `docker compose` part of the command again, in the "
            f"repository directory.")


# The superuser of each PostgreSQL container (POSTGRES_USER in its compose file).
_POSTGRES_USERS = {"postgres": "admin", "authentik-postgres": "authentik", "dify-db": "dify"}


def _database_rollback_steps(container: str, compose_file: str, svc: str) -> str:
    """Why a database is not rolled back here, and how to do it by hand. A copy of the
    data goes in before the recreate, a PostgreSQL dump after it (into the running, empty
    database). Until the recreate the container still runs the newer version."""
    user = _POSTGRES_USERS.get(container)
    if user is None:
        why = "Qdrant storage upgrades are one-way"
        restore = "then put the copy of its data in place of the current files and run the command."
        risks = "upgrade the restored data one-way, or find it incomplete if the restore failed"
        again = ""
    else:
        why = "PostgreSQL does not start on the data of a newer major version"
        # Only this one runs an init script on empty data, and as a user that cannot
        # read it at its mode 600: init would fail halfway.
        readable = ("`chmod 644 configs/postgres/init.sql` in the repository directory (600 again "
                    "once the database is ready), " if container == "postgres" else "")
        # 127.0.0.1: the server that runs during init listens on the socket only.
        restore = (f"then use one of these, never both. A copy of the data directory: put it in place "
                   f"of the current files and run the command. A dump: move all files out of the data "
                   f"directory, {readable}run the command, wait until `docker exec {container} "
                   f"pg_isready -h 127.0.0.1 -U {user}` says it accepts connections, check and load "
                   f"the dump with the commands in the MANIFEST.txt of its backup run, and only then "
                   f"start what uses the database (if a service then rejects its password, see "
                   f"Databases in docs/runbooks/restore-new-machine.md).")
        risks = ("upgrade the restored data one-way, find it incomplete if the restore failed, or "
                 "fill an empty data directory in its own format")
        again = " A dump that failed to load needs an empty database again."
    return (f"{container} holds a database, so it is not rolled back here: an older image on "
            f"newer data is a downgrade, which can fail or damage the data ({why}). By hand, on the "
            f"host: if you may need an old backup run, copy it out of the backup folder first, as a "
            f"backup deletes runs older than 30 days. Back up (bash scripts/backup.sh volumes), read "
            f"the release notes and set the older version in docker/{compose_file} or docker/.env. If "
            f"the newer version did not upgrade the data, run the command at the end. If it did, "
            f"restore data written by the older version: stop what uses the database, then the "
            f"database itself (`docker stop -t 60 {container}`), {restore} If a step fails after the "
            f"stop, the database stays down. Once you have changed the data, do not `docker start "
            f"{container}` until the command has recreated it: the old container runs the newer "
            f"version, which may {risks}. Fix the error and repeat the step that failed before you go "
            f"on.{again} Only if that step was the command and the container is already gone, run just "
            f"its `docker compose` part, in the repository directory. The command: "
            f"{stop_then_recreate(container, compose_file, svc)}")


async def _container_absent(container: str) -> bool:
    """True only when docker lists its containers and this one is not among them.
    _NotAnswering when it does not answer."""
    rc, out = await _ask(["docker", "ps", "-a", "--format", "{{.Names}}"])
    return rc == 0 and container not in out.split()


async def _compose_version_note(container: str) -> str:
    """A sentence for a "definition changed" line when the container was created by
    another Compose version than the one hashing the definition here, else "".
    The image installs its own compose plugin, and two versions can hash the same
    file differently (#379). _NotAnswering when docker does not answer about the
    container (`compose version` asks no daemon)."""
    rc, made = await _ask(
        ["docker", "inspect", "--format", '{{index .Config.Labels "com.docker.compose.version"}}',
         container])
    rc_here, here = await secrets_api._run(["docker", "compose", "version", "--short"])
    made, here = made.strip().lstrip("v"), here.strip().lstrip("v")
    if rc != 0 or rc_here != 0 or not all(v[:1].isdigit() and " " not in v for v in (made, here)):
        return ""
    if made == here:
        return ""
    return (f" It was created by Docker Compose {made} and is checked here with {here}; if the "
            f"notice stays after a recreate, the version difference is the cause.")


async def _report_only_note(container: str, compose_file: str, svc: str) -> Optional[str]:
    """A line for the stream when a report-only container is behind: it does not run
    the image the compose file resolves to now, or its definition changed, or docker
    cannot tell. None when it is current or not present. _NotAnswering when docker
    does not answer a read (secrets.QUERY_TIMEOUT); its note is the line, if what was
    read before already called for one."""
    command = stop_then_recreate(container, compose_file, svc)
    recovery = recovery_hint(container)
    running = await _running_image(container)
    if running is None:
        if await _container_absent(container):
            return None
        logger.warning("could not inspect the database container %s", container)
        return (f"Note: {container} holds a database, so it was not recreated, and docker could not "
                f"inspect it, so whether it is current is unknown. {recovery} If it needs applying, after a "
                f"backup (bash scripts/backup.sh volumes): {command}")
    image_id, running_ref = running
    image_ref = await _configured_image(compose_file, svc) or running_ref
    rc, out = await _ask(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref])
    latest = out.strip()
    image_known = rc == 0 and latest.startswith("sha256:")
    image_changed = image_known and latest != image_id
    definition_changed = await _definition_changed(container, compose_file, svc)
    reasons = []
    if definition_changed:
        reasons.append("its definition changed (ports, environment, volumes or other settings)")
    if image_changed:
        reasons.append(f"it does not run the image just pulled for {image_ref}")
    if not reasons:
        if definition_changed is None or not image_known:
            return (f"Note: {container} holds a database, so it was not recreated, and whether it is "
                    f"current could not be checked. {recovery} To apply after a backup "
                    f"(bash scripts/backup.sh volumes): {command}")
        return None
    changed = ""
    if image_ref != running_ref:
        changed = (f" The image reference changed from {running_ref}; read its upgrade notes first, "
                   f"a new major version can need more than a recreate.")

    def manual(changed: str) -> str:
        return (f"{MANUAL_PREFIX}{container} holds a database, so it was not recreated: "
                f"{' and '.join(reasons)}.{changed} {recovery} On the host, in the repository directory, back up "
                f"first: bash scripts/backup.sh volumes ; then recreate it (its clients lose the "
                f"connection for a moment): {command}")
    if definition_changed:
        try:
            changed += await _compose_version_note(container)
        except _NotAnswering as e:
            e.note = manual(changed)    # only the Compose version note is missing
            raise
    return manual(changed)


async def _update_lines(errors: List[str]) -> AsyncIterator[str]:
    """The update's steps: yields its output lines and adds what failed to
    ``errors``. Once Docker did not answer a read (secrets.QUERY_TIMEOUT), it is
    asked nothing more, as a secret rotation does (#1019): each service after that
    is "not applied", each database "not checked", and both count as errors."""
    pulled: List[str] = []
    silent: Optional[str] = None    # what Docker did not answer about
    not_asked: List[str] = []
    try:
        for compose_file in sorted(set(UPDATE_FILES.values())):
            if not (secrets_api.COMPOSE_DIR / compose_file).exists():
                logger.error("stack update: %s not found in %s",
                             compose_file, secrets_api.COMPOSE_DIR)
                errors.append(f"{compose_file}: not found")
                yield f"ERROR: {compose_file} not found; see the loadout-manager log"
                continue
            yield f"Pulling images from {compose_file}..."
            result: Dict = {}
            # --ignore-buildable: locally built images (minio) have nothing to pull
            argv = secrets_api._compose(compose_file) + ["pull", "--ignore-buildable"]
            async with contextlib.aclosing(
                    _stream_cmd(argv, result, PULL_IDLE_TIMEOUT_S)) as output:
                async for line in output:
                    yield line
            if result.get("rc") != 0:
                why = result.get("why") or f"exit {result.get('rc')}"
                errors.append(f"{compose_file}: pull failed ({why})")
                yield f"ERROR: pull failed for {compose_file} ({why}); not applying it"
                continue
            pulled.append(compose_file)
            yield f"✓ Pulled images from {compose_file}"

        skipped = [n for n, f in UPDATE_FILES.items() if f in pulled and _is_gpu_service(n)]
        if skipped:
            yield ("Skipped GPU/loadout services (the loadout brings them up; stop the current "
                   "loadout and activate it again to run them on the new images): "
                   + ", ".join(sorted(skipped)))

        databases = set(REPORT_ONLY.values())
        todo = [(n, f) for n, f in UPDATE_FILES.items()
                if f in pulled and not _is_gpu_service(n) and (f, _compose_service(n)) not in databases]
        todo.sort(key=lambda nf: (_apply_rank(nf[0]), nf[1], nf[0]))
        # The database notes go out before Caddy cuts the stream, but not sooner:
        # their commands stop a database that the other services are waiting for.
        before_cut = sum(n not in SELF_CUTTING for n, _f in todo)
        for name, compose_file in [*todo[:before_cut], (None, None), *todo[before_cut:]]:
            if name is None:
                for container, (db_file, svc) in REPORT_ONLY.items():
                    if db_file not in pulled:
                        continue
                    if silent:
                        not_asked.append(container)
                        yield (f"Note: {container} holds a database, so it is not recreated here, and "
                               f"Docker did not answer about {silent} before, so whether it is current "
                               f"was not checked. Run the update again once Docker answers.")
                        continue
                    try:
                        note = await _report_only_note(container, db_file, svc)
                    except _NotAnswering as e:
                        silent = container
                        errors.append(f"{container}: not checked, Docker did not answer")
                        yield e.note or (f"Note: {container} holds a database, so it is not recreated "
                                         f"here, and {e.why} about it, so whether it is current was "
                                         f"not checked. Run the update again once Docker answers.")
                        continue
                    if note:
                        yield note
                continue
            if silent:
                not_asked.append(name)
                yield (f"ERROR: {name}: not applied, Docker did not answer about {silent} before, "
                       f"so it was not asked about {name}. Its container was left as it is; the new "
                       f"image is pulled, so run the update again once Docker answers.")
                for companion in LOCKSTEP.get(name, []):
                    yield _skipped_companion(companion, name)
                continue
            changing = asyncio.Event()
            if name in SELF_CUTTING:
                # Recreating Caddy drops the very connection this stream
                # travels over (the UI reaches the API through Caddy), so
                # never cancel its apply, and say so before it happens.
                yield (f"Applying {name} last: this connection may drop while it restarts; "
                       f"the update continues on the server.")
                changing.set()
            result: Dict = {}
            async with contextlib.aclosing(
                    _apply_reporting(name, compose_file, result, changing)) as progress:
                async for line in progress:
                    yield line
            for m in result["msgs"]:
                yield m
            if result["err"]:
                errors.append(result["err"])
            if isinstance(result["err"], _NoAnswer):
                silent = name
        if not_asked:
            logger.error("stack update: not asked about, as Docker did not answer before: %s",
                         ", ".join(not_asked))
            errors.append(f"not applied or checked, Docker did not answer before: {', '.join(not_asked)}")
    except EnvPendingError as e:
        # a host write failed while this ran: nothing further is pulled or applied
        logger.error("stack update stopped: %s", e)
        errors.append("docker/.env has an unfinished write")
        yield f"ERROR: {e}"
    except (EnvUnreadableError, EnvUncheckedError) as e:
        logger.error("stack update stopped: %s", e)
        errors.append("docker/.env cannot be read")
        yield f"ERROR: {UPDATE_ENV_UNREADABLE}"
    except Exception:
        logger.exception("stack update failed")
        errors.append("the update stopped unexpectedly")
        yield "ERROR: the update stopped unexpectedly; see the loadout-manager log"


async def _run_update(job: Job) -> None:
    """The job of POST /stack/update (jobs.launch ends it on anything raised past
    _update_lines). Its last line says how it went."""
    errors: List[str] = []
    try:
        async with contextlib.aclosing(_update_lines(errors)) as output:
            async for line in output:
                job.add(line)
    except asyncio.CancelledError:
        logger.warning("stack update interrupted: loadout-manager is stopping")
        raise
    if errors:
        job.finish("fail", f"Update finished with {len(errors)} error(s): " + "; ".join(errors))
    else:
        job.finish("success", "Update complete")


@router.post("/stack/update")
async def update_all_services():
    """Pull the latest images, then apply them, and stream the output (SSE).

    1. `docker compose pull` for every stack, with the same compose dir,
       --env-file and --project-directory the rest of the API uses.
    2. For each service that is RUNNING and is not a GPU/profile service,
       `up -d --no-deps <service>`: compose recreates it only if its image
       changed. Authentik and then Caddy are applied last, because recreating
       Caddy drops this stream. Stopped services are left stopped.
       Authentik's worker (LOCKSTEP) is recreated right after the server so both run
       the same image. Database containers (REPORT_ONLY) are never recreated by
       the update, only reported when their image or definition is behind, just
       before Caddy so that the report still arrives. A
       service whose database or Redis is not running and healthy (after up to
       DB_WAIT_TIMEOUT seconds, with progress lines while it waits), or whose Redis
       still has another password than docker/.env, is left as it is and named as
       an error. GPU and profile services are
       skipped with a message: the loadout brings them up, so stop the current
       loadout and activate it again to move them onto the new images.

    The run is a job of its own (api/jobs.py), not part of the request: a client
    that goes away stops its stream only. The update goes on to the end, stays
    busy until then, and GET /stack/update/job[/stream] shows it. It is kept in
    memory: a restart of loadout-manager ends it and nothing remembers it.

    409 while an update or rollback runs. The response is a stream, so it is
    HTTP 200 once it starts; the last line says whether anything failed ("Update
    finished with N error(s)"). Refused during a profile switch or a secret
    rotation with a stream of that one line, and no job.
    """
    global _job, _job_task
    try:
        await asyncio.to_thread(get_client)
    except (docker.errors.DockerException, OSError) as e:
        logger.warning("Stack update: Docker unavailable: %s", e)
        raise HTTPException(status_code=503, detail="Docker not available")
    if _stack_lock.locked():
        raise errors.busy("A stack update or rollback is already running; try again when it finishes")
    secrets_api.refuse_if_env_pending()     # nothing pulled either, as in update.sh
    secrets_api.refuse_if_env_unreadable()

    # Not locked and nothing awaited since the check: acquire() returns at once.
    await _stack_lock.acquire()
    # Keep profile switches and secret rotations out while containers are recreated
    # (and be kept out by one): both change the stacks being updated.
    hold = secrets_api.outside_switch("a stack update")
    try:
        hold.__enter__()
    except HTTPException as e:
        _stack_lock.release()
        # the UI reads these lines as busy (ui/src/utils/apiErrors.js)
        refusal = "ERROR: " + e.detail["message"].replace("; retry ", "; try again ")
        return StreamingResponse(iter([f"data: {refusal}\n\n"]), media_type="text/event-stream")

    released = False

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            _release_stack_lock(lambda: hold.__exit__(None, None, None))

    job = Job(max_lines=MAX_JOB_LINES)
    try:
        _job_task = launch(job, _run_update, on_exit=release)
    except BaseException:
        release()
        raise
    # A task cancelled before its first step never reaches on_exit.
    _job_task.add_done_callback(lambda _: release())
    _job = job
    return _follow(job)


def _follow(job: Job) -> StreamingResponse:
    return StreamingResponse(job.follow(), media_type="text/event-stream",
                             headers={JOB_HEADER: job.started})


@router.get("/stack/update/job")
async def get_update_job(n: Annotated[int, Query(ge=0, le=MAX_DESCRIBE_LINES)] = 200) -> Dict:
    """The last image update started since loadout-manager started: status, result
    and the last ``n`` log lines (0..MAX_DESCRIBE_LINES, else 422; 0: none).
    ``{"job": null}`` when there is none, also after a restart during a run."""
    return {"job": _job.describe(n) if _job else None}


@router.get("/stack/update/job/stream")
async def follow_update_job():
    """The last update's output (SSE) from the first line still kept, live while it
    runs. 404 when there is none."""
    if _job is None:
        raise HTTPException(status_code=404, detail="No image update has been started")
    return _follow(_job)


@contextlib.asynccontextmanager
async def _rollback_hold(label: str, containers: List[str]):
    """The update/rollback lock, then the hold that keeps profile switches and secret
    rotations out (409 while one runs), then the services it recreates (409 while one is busy):
    the order in api/service_locks.py."""
    async with _stack_lock:
        with secrets_api.outside_switch(label):
            with service_locks.held("a rollback", *containers):
                yield


def _release_stack_lock(also=None) -> None:
    """Release the update/rollback lock (and run `also`, which releases the
    switch hold), but not while an apply that outlives a cancelled update is still
    running (at most one, see _apply_reporting): it releases when that ends."""
    def release(_t=None):
        _stack_lock.release()
        if also is not None:
            also()
    pending = [t for t in _DETACHED if not t.done()]
    if pending:
        pending[-1].add_done_callback(release)
    else:
        release()


def _compose_project(compose_file: str) -> Optional[str]:
    """The compose project name a file declares (``name:``), None if it has none."""
    try:
        data = yaml_load.load(secrets_api.COMPOSE_DIR / compose_file) or {}
    except (OSError, yaml.YAMLError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    return str(name) if name else None


def _newer_image_command(compose_file: str, svc: str, containers: List[str]) -> str:
    """What brings one service (and the companions recreated with it) back to the
    newer image after a rollback left its reference on the previous one. Not
    POST /stack/update: that pulls, but leaves a stopped service's container as it
    is, and does not pull an image that is built on this host."""
    try:
        built = "build" in yaml_load.load(secrets_api.COMPOSE_DIR / compose_file)["services"][svc]
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        built = False
    compose = f"docker compose --env-file docker/.env -f docker/{compose_file}"
    up = " ".join(["up", "-d", *secrets_api.deps_flag(compose_file, svc), svc, *containers])
    return f"{compose} {'build' if built else 'pull'} {svc} && {compose} {up}"


_LABELS_FORMAT = ('{{index .Config.Labels "com.docker.compose.project"}}|'
                  '{{index .Config.Labels "com.docker.compose.service"}}')


# The look at what a rollback recreated (db_gate.wait_healthy). It holds the stack
# lock and keeps switches out, so the healthcheck cannot extend it without end;
# the longest one shipped here (dify-api) adds up to 650 s.
ROLLBACK_MAX_WAIT = 900
ROLLBACK_STEADY_SECONDS = 30    # for a container without a healthcheck
ROLLBACK_MISSES = 3             # failed `docker inspect`s in a row


async def _health_verdict_seconds(container: str) -> int:
    """How long the container's own healthcheck can take to call it healthy or
    unhealthy: start period + retries x (interval + timeout), with docker's
    defaults for what it does not set. 0 without one, or when docker cannot say;
    _NotAnswering when it does not answer."""
    rc, out = await _ask(
        ["docker", "inspect", "--format", "{{json .Config.Healthcheck}}", container])
    try:
        check = json.loads(out) if rc == 0 else None
    except ValueError:
        check = None
    if not isinstance(check, dict):
        return 0
    second = 10 ** 9    # docker says nanoseconds
    each = (check.get("Interval") or 30 * second) + (check.get("Timeout") or 30 * second)
    return ((check.get("StartPeriod") or 0) + (check.get("Retries") or 3) * each) // second


async def _not_passed(container: str) -> str:
    """How a container that did not pass that look stands now: "failed", "starting"
    (nothing wrong seen, but not healthy yet), "up", or "unknown" when docker
    cannot say, or does not answer: then it is not asked whether the container
    is there."""
    try:
        rc, out = await _ask(
            ["docker", "inspect", "--format", "{{.RestartCount}} " + db_gate.STATE_FORMAT, container])
        fields = out.split()
        if rc != 0 or len(fields) != 5:
            return "failed" if await _container_absent(container) else "unknown"
    except _NotAnswering:
        return "unknown"
    restarts, health, running, restarting, _started = fields
    if running != "true" or restarting != "false" or restarts != "0" or health == "unhealthy":
        return "failed"
    return "up" if health == "healthy" else "starting"


async def _container_id(container: str) -> Optional[str]:
    """None when docker has no such container; _NotAnswering when it does not answer."""
    rc, out = await _ask(["docker", "inspect", "--format", "{{.Id}}", container])
    return out.strip() or None if rc == 0 else None


@router.post("/stack/rollback/{service}")
async def rollback_service(service: str, request: Request = None) -> Dict:
    """Put a service back on the image it ran before the last update that changed it.

    ``service`` is what the UI lists: a container name (or a compose service
    name). It is resolved to ONE compose file and service, and the rollback acts
    on exactly that container and compose project: the records are keyed by
    ``<compose file>:<compose service>``, because service names repeat across
    files (``postgres`` is the shared database in compose.storage.yml and
    Authentik's own, container ``authentik-postgres``, in compose.auth.yml).

    /api/stack/update records the image (id and compose image reference) a
    service ran before it changed. Rollback tags the recorded id back onto the
    reference, recreates the service from it (`up -d --no-deps --force-recreate`;
    nothing is pulled) and then VERIFIES that the container is running that image
    id and stays up: healthy or, without a healthcheck, one start time for 30
    seconds (DB_STABLE_INTERVAL when that is longer). It waits DB_WAIT_TIMEOUT
    seconds and at least 180, up to 900 when the container's healthcheck can take
    that long. If the new container is on a different image (the image reference
    changed since the update, for example a pin edited in docker/.env), the
    response is an error and the tag is put back as it was. If the new container
    is not running, does not stay up, or its image cannot be read back, the
    response is an error too but the reference stays on the previous image, which
    the container was created from: putting it back would move the service to the
    newer image at its next `up`. The message then gives the command for that.
    When nothing is wrong but it is not healthy at the end of the wait, or docker
    stops answering, the answer is a 200 with status "not confirmed", verified
    false and a message; the record stays. After a failed recreate the tag is put
    back unless that attempt made the service's container from the previous image.

    404 unknown service, or not updated by /api/stack/update, or no previous
    image recorded; 500 when looking the service up in the compose files raises
    (a file that cannot be opened or is not valid YAML is skipped instead, so its
    services are a 404) or the record of previous images cannot be read;
    409 while a database or Redis the service depends on is not
    healthy, or that Redis still has another password than docker/.env, or while
    another action runs on the service, for database containers
    (REPORT_ONLY: an older image on newer data is a downgrade), for GPU/loadout
    services (the loadout owns them), for
    references pinned by digest, when the recorded image is no longer on this
    host (pruned), when the named container belongs to a different compose
    project or service than resolved, and while an update is running; 502 when
    docker or compose fails or the outcome does not verify; 503 while docker/.env
    cannot be read (if that starts after the tag moved, before the recreate, the
    tag is put back and the message says where the reference points), and when
    Docker does not answer a read (secrets.QUERY_TIMEOUT) before the tag moves:
    then nothing was changed.

    A record marked not confirmed (an update that could not tell whether it
    changed the image: _remember_previous) is checked against the image the
    container runs before anything changes: running another image, the record is
    right; still running the recorded one, that update did not change it, and the
    record from before it is used, or the answer is a 409 when there is none. A
    409 too when the running image cannot be read, and a 503 when Docker does not
    answer. The record used is then stored as confirmed.

    With ``Accept: text/event-stream``, a wait for a database is streamed as
    progress lines, then the outcome (api/progress.py).
    """
    return await progress.respond(request, lambda report: _rollback(service, report))


def _find_service(name: str) -> Optional[Dict]:
    """runtime.find_service: None when no compose file it could read has ``name``
    (it skips one that cannot be opened or is not valid YAML). A lookup that
    raises is a 500, so that it does not read as "not found"."""
    try:
        return runtime.find_service(name)   # a container name wins over a service name
    except Exception:
        logger.exception("Looking up %r in the compose files failed", name)
        raise HTTPException(status_code=500,
                            detail="Could not read the compose files; see the loadout-manager log")


async def _rollback(service: str, report: Optional[progress.Report]) -> Dict:
    """Body of POST /stack/rollback/{service}."""
    entry = _find_service(service)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Service {service} not found")
    compose_file, svc, container = entry["compose_file"], entry["name"], entry["container"]
    secrets_api.refuse_if_env_pending()
    secrets_api.refuse_if_env_unreadable()
    if (compose_file, svc) in REPORT_ONLY.values():
        raise HTTPException(status_code=409, detail=_database_rollback_steps(container, compose_file, svc))
    owner = _lockstep_owner(compose_file, svc)
    if owner is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{container} must run the same image as {SERVICE_MAP.get(owner, owner)}, so it is "
                   f"rolled back together with it: POST /api/stack/rollback/{SERVICE_MAP.get(owner, owner)}")
    ui_name = _update_name(compose_file, svc)
    if ui_name is None:
        raise HTTPException(
            status_code=404,
            detail=f"{container} ({compose_file}, service {svc}) is not updated by "
                   f"POST /api/stack/update, so it has no previous image to roll back to")
    if _loadout_owned(ui_name, entry):
        raise HTTPException(
            status_code=409,
            detail=f"{container} is a GPU/loadout service; the active loadout owns it. Roll back its "
                   f"image on the host, then stop the loadout and activate it again")
    key = _key(compose_file, svc)
    # companions that must follow this service onto the previous image (the worker of
    # a server): (compose service, container)
    companions: List[Tuple[str, str]] = []
    for comp in LOCKSTEP.get(ui_name, []):
        comp_entry = _find_service(comp)    # before anything is changed
        companions.append((comp, comp_entry["container"] if comp_entry else comp))

    try:
        rec = _checked_record(_load_previous().get(key, {}))
    except (OSError, ValueError) as e:
        logger.error("Cannot read the recorded previous images: %s", e)
        raise HTTPException(status_code=500, detail="Cannot read the recorded previous images; see the loadout-manager log")
    if rec is None:
        raise HTTPException(
            status_code=404,
            detail=f"No previous image is recorded for {container} ({key}): POST /api/stack/update "
                   f"has not replaced its image since recording was added")
    image_id, image_ref = rec["image_id"], rec["image_ref"]

    def refuse_if_pinned(ref: str) -> None:
        if "@" in ref:
            raise HTTPException(
                status_code=409,
                detail=f"{container} is pinned by digest ({ref}), which cannot be re-tagged. "
                       f"Roll it back by editing the pin in docker/.env or the compose file and "
                       f"recreating it on the host")

    refuse_if_pinned(image_ref)

    if _stack_lock.locked():
        raise errors.busy("A stack update or rollback is already running; try again when it finishes")
    async with _rollback_hold(f"a stack rollback of {container}",
                              [container] + [c for _, c in companions]):
        # first, so a refusal leaves the tag and the containers as they are
        held = await progress.wait_for_databases(
            secrets_api.COMPOSE_DIR, compose_file, svc, report,
            f"What {container} depends on is healthy; rolling it back…")
        if held:
            detail = f"{container} was not rolled back, {held.why}"
            if held.first:
                hint = db_gate.how_to_recreate(secrets_api.COMPOSE_DIR, compose_file, svc,
                                               held.first, then="roll back again")
                detail += f". Once that is fixed, {hint}"
            if held.no_answer:
                # Docker not answering is no conflict with the service's state
                raise HTTPException(status_code=503, detail=f"{detail}. Nothing was changed; try "
                                                            f"again once Docker answers.")
            raise HTTPException(status_code=409, detail=detail)

        def not_answered(e: _NotAnswering, about: str, so: str) -> HTTPException:
            """Before the tag moves: nothing was changed."""
            logger.error("rollback of %s stopped: %s about %s", container, e.why, about)
            return HTTPException(
                status_code=503,
                detail=f"{container} was not rolled back: {e.why} about {about}, so {so}. Nothing "
                       f"was changed; try again once Docker answers.")

        # The container that carries this name must be this compose service in this
        # project; never act on a look-alike. (Absent container: nothing to check.)
        for c_svc, c_container in [(svc, container)] + companions:
            try:
                rc, out = await _ask(["docker", "inspect", "--format", _LABELS_FORMAT, c_container])
            except _NotAnswering as e:
                # not skipped as an absent one would be: never act on a look-alike
                raise not_answered(e, c_container, f"it is not known whether that container is "
                                                   f"service {c_svc} of this compose project")
            if rc == 0:
                project, _, labelled_svc = out.strip().partition("|")
                expected_project = _compose_project(compose_file)
                if labelled_svc != c_svc or (expected_project and project != expected_project):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Container {c_container} is service {labelled_svc or '?'} of compose project "
                               f"{project or '?'}, not {c_svc} of {expected_project or compose_file}; "
                               f"refusing to recreate it")

        # Recreating a stopped service starts it: not one the host opted out of
        # (DISABLED_SERVICES). A running one is still updated, so it can roll back.
        try:
            optional_services.refuse_if_opted_out(secrets_api.ENV_FILE, svc)
        except HTTPException:
            rc, out = await secrets_api._run(
                secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc],
                timeout=secrets_api.QUERY_TIMEOUT)
            if rc != 0 or not out:
                raise

        if rec.get("not_confirmed"):
            # The update that made this record did not say whether it changed the
            # image: what the container runs now tells which record holds. Never
            # guessed: a rollback onto the image it runs, or past the one it ran
            # before, would be reported as done.
            unsure = (f"the last update of {container} did not say whether it changed its "
                      f"image, so its rollback record ({image_id[:19]}, {image_ref}, the image "
                      f"it ran before that update) is not confirmed")
            try:
                running = await _running_image(container)
            except _NotAnswering as e:
                raise not_answered(e, f"the image {container} runs", f"{unsure}, and which "
                                   f"image to roll back to could not be told")
            if running is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"{container} was not rolled back: {unsure}, and the image its "
                           f"container runs could not be read, so whether rolling back would "
                           f"go back to the image it ran before or stay on the one it runs is "
                           f"not known. Nothing was changed. Check on the host with `docker "
                           f"inspect --format '{{{{.Image}}}}' {container}`: if it still runs "
                           f"{image_id[:19]}, that update did not change its image.")
            target = _rollback_target(rec, running[0])
            if target is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"{container} was not rolled back: it still runs {image_id[:19]} "
                           f"({image_ref}), the image it ran before its last update, so that "
                           f"update did not change its image, and no earlier image is "
                           f"recorded to roll back to. Nothing was changed.")
            refuse_if_pinned(target["image_ref"])
            # confirmed from now on, so that a rollback run again (it is then on that
            # image) does not take it for "not changed" and go further back
            try:
                data = _load_previous()
                data[key] = target
                _write_previous(data)
            except (OSError, ValueError) as e:
                logger.error("rollback of %s stopped: could not confirm its record: %s", key, e)
                raise HTTPException(
                    status_code=500,
                    detail=f"{container} was not rolled back: its rollback record could not be "
                           f"confirmed; see the loadout-manager log. Nothing was changed.")
            logger.info("rollback of %s: running %s, so the not-confirmed record resolves to %s",
                        key, running[0][:19], target["image_id"][:19])
            image_id, image_ref = target["image_id"], target["image_ref"]

        try:
            rc, out = await _ask(["docker", "image", "inspect", "--format", "{{.Id}}", image_id])
        except _NotAnswering as e:
            # not "removed or pruned": that is not known
            raise not_answered(e, f"the previous image {image_id[:19]}",
                               "it is not known whether it is still on this host")
        if rc != 0:
            raise HTTPException(
                status_code=409,
                detail=f"The previous image of {container} ({image_id[:19]}) is no longer on this host "
                       f"(removed or pruned), so it cannot be restored: {secrets_api.redact(out)[-200:]}")
        # What the reference points at now, to put it back if the rollback fails.
        try:
            rc, out = await _ask(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref])
        except _NotAnswering as e:
            raise not_answered(e, image_ref, "what it points at now could not be read, to put it "
                                             "back if the rollback fails")
        tag_was = out.strip() if rc == 0 and out.strip().startswith("sha256:") else None

        async def restore_tag() -> str:
            if tag_was == image_id:
                return f" {image_ref} still points at the previous image, as it did before."
            if tag_was is None:
                return (f" {image_ref} stays on the previous image: what it pointed at before could "
                        f"not be read.")
            rc_, out_ = await secrets_api._run(["docker", "tag", tag_was, image_ref])
            if rc_ != 0:
                logger.error("docker tag %s (restore) failed (exit %s): %s", image_ref, rc_,
                             secrets_api.log_tail(out_))
            return (f" {image_ref} was pointed back at the image it had before."
                    if rc_ == 0 else f" Could not point {image_ref} back (exit {rc_}).")

        # A stopped companion stays stopped (it starts on the re-tagged image). A
        # crash-looping one is not stopped.
        follow: List[Tuple[str, str]] = []
        for c_svc, c_container in companions:
            rc, out = await secrets_api._run(
                secrets_api._compose(compose_file)
                + ["ps", "-q", "--status", "running", "--status", "restarting", c_svc],
                timeout=secrets_api.QUERY_TIMEOUT)
            if rc != 0:
                # Not taken for stopped: that would roll back the server alone, onto
                # another image than its companion. Nothing has changed yet.
                logger.error("rollback of %s stopped: docker compose ps %s failed (exit %s): %s",
                             container, c_svc, rc, secrets_api.log_tail(out))
                why = (f"Docker did not answer `docker compose ps` within "
                       f"{secrets_api.QUERY_TIMEOUT}s" if rc == 124
                       else f"docker compose ps failed (exit {rc})")
                raise HTTPException(
                    status_code=503 if rc == 124 else 502,
                    detail=f"{container} was not rolled back: {why} about {c_container}, which "
                           f"must run the same image, so it is not known whether it has to "
                           f"follow. Nothing was changed; try again once Docker answers.")
            if out:
                follow.append((c_svc, c_container))

        # the containers as they are, to tell what a failed `up` changed; read
        # before the tag moves, so a Docker that does not answer changes nothing
        before: Dict[str, Optional[str]] = {}
        for name in [container] + [c for _s, c in follow]:
            try:
                before[name] = await _container_id(name)
            except _NotAnswering as e:
                raise not_answered(e, name, "what a failed recreate would change could not be told")

        # before the tag moves; asked again as the database wait can take minutes
        secrets_api.refuse_if_env_pending()
        secrets_api.refuse_if_env_unreadable()
        rc, out = await secrets_api._run(["docker", "tag", image_id, image_ref])
        if rc != 0:
            logger.error("docker tag %s failed (exit %s): %s", image_ref, rc, secrets_api.log_tail(out))
            raise HTTPException(status_code=502,
                                detail=f"docker tag {image_ref} failed (exit {rc}); see the loadout-manager log")

        def newer_image() -> str:
            command = _newer_image_command(compose_file, svc, [c for c, _ in follow])
            return f"to get the newer one back, on the host, in the repository directory: {command}"

        async def recreated(name: str) -> str:
            """What this attempt's `up` did to ``name``: made it from the "previous"
            image or an "other" one, "kept" the container, left it "gone", or
            "unknown" when docker cannot say or does not answer."""
            try:
                now = await _container_id(name)
                if now is None:
                    return "gone" if await _container_absent(name) else "unknown"
                if now == before[name]:
                    return "kept"
                made_from = await _running_image(name)
            except _NotAnswering:
                return "unknown"
            if made_from is None:
                return "unknown"
            return "previous" if made_from[0] == image_id else "other"

        async def after_failed_up() -> str:
            """`up` can fail after it has replaced a container (which then does not
            start, say). The tag stays on the previous image only if this attempt
            made the service's container from it: one that was there before must
            not be moved by a tag left behind."""
            server = await recreated(container)
            if server in ("previous", "unknown"):
                state = (f"{container} was already recreated from the previous image"
                         if server == "previous"
                         else f"Docker did not say which image {container} has now")
                return (f" {state}, so {image_ref} stays on it. Run the rollback again once the "
                        f"cause is fixed. Instead, {newer_image()}")
            notes = f" There is no {container} container now." if server == "gone" else ""
            for _s, name in follow:
                made = await recreated(name)
                if made == "previous":
                    notes += (f" {name} was recreated from the previous image and {container} was "
                              f"not: run the rollback again once the cause is fixed.")
                elif made == "unknown":
                    notes += f" Docker did not say which image {name} has now."
            return notes + await restore_tag()

        try:
            rc, out = await secrets_api._run(
                secrets_api._compose(compose_file)
                + ["up", "-d", *secrets_api.deps_flag(compose_file, svc), "--force-recreate", svc]
                + [c for c, _ in follow],
                env=secrets_api.active_profile_env())
        except (EnvPendingError, EnvUnreadableError) as e:
            # docker/.env changed since the check above, and nothing was started
            note = await restore_tag()
            if isinstance(e, EnvPendingError):
                raise
            logger.error("rollback recreate of %s not started: %s", container, e)
            # not ENV_UNREADABLE: the tag moved, and putting it back can fail
            raise errors.unavailable(
                f"docker/.env cannot be read, so {container} was not recreated.{note} Fix the file "
                f"on the host (permissions; it must be UTF-8 text), then try again.")
        if rc != 0:
            logger.error("rollback recreate of %s failed (exit %s): %s", container, rc,
                         secrets_api.log_tail(out))
            raise HTTPException(
                status_code=502,
                detail=f"{image_ref} was re-tagged but recreating {container} failed (exit {rc}); "
                       f"see the loadout-manager log." + await after_failed_up())
        try:
            # a timeout (QUERY_TIMEOUT) leaves the rollback "NOT verified", the tag on it
            rc, out = await secrets_api._run(
                secrets_api._compose(compose_file) + ["ps", "-q", "--status", "running", svc],
                timeout=secrets_api.QUERY_TIMEOUT)
            is_running = rc == 0 and bool(out)
        except EnvUnreadableError as e:
            # bad since the `up`: the container is recreated, and docker answers without the file
            logger.warning("rollback of %s is checked without compose: %s", container, e)
            rc, out = await secrets_api._run(
                ["docker", "inspect", "--format", "{{.State.Running}}", container],
                timeout=secrets_api.QUERY_TIMEOUT)
            is_running = rc == 0 and out.strip() == "true"
        # Verify the outcome: the new container must be on the rolled-back image.
        # `docker inspect` answers for a stopped one too. Not asked once Docker did
        # not answer whether it runs: that is "NOT verified" either way.
        created, unread = None, "its image could not be read back"
        if rc != 124:
            try:
                created = await _running_image(container)
            except _NotAnswering as e:
                unread = f"{e.why} about its image"
        if created is not None and created[0] != image_id:
            state = "but runs" if is_running else "and is not running, with" if rc == 0 else "with"
            raise HTTPException(
                status_code=502,
                detail=f"Rollback failed: {container} was recreated {state} image {created[0][:19]} "
                       f"({created[1]}), not the previous image {image_id[:19]} ({image_ref}). "
                       f"The image reference compose uses no longer matches the recorded one "
                       f"(was a pin changed in docker/.env?)." + await restore_tag())
        if not is_running or created is None:
            # the tag stays (see the docstring of rollback_service)
            if is_running:
                problem = (f"{container} is running after the recreate, but {unread}, so the "
                           f"rollback is NOT verified.")
            elif rc != 0 or created is None:
                unknown = "that it runs" if created else "that it runs on the previous image"
                problem = (f"{container} was recreated, but docker did not confirm {unknown}, so the rollback is NOT verified; see the loadout-manager log.")
                logger.error("rollback of %s not verified: running check exit %s, image %s", container, rc,
                             "unreadable" if created is None else "read")
            else:
                problem = (f"{container} was recreated from the previous image but is not running; "
                           f"see its logs (GET /api/operations/logs?service={container}).")
            raise HTTPException(
                status_code=502,
                detail=f"{problem} {image_ref} now points at the previous image; {newer_image()}")
        for c_svc, c_container in follow:
            try:
                c_running, c_unread = await _running_image(c_container), "could not be read back"
            except _NotAnswering as e:
                c_running, c_unread = None, f"{e.why} about its image"
            if c_running is None or c_running[0] != image_id:
                # the server is back on the previous image, so the tag stays; retrying
                # re-runs the whole rollback (the record is kept for that)
                raise HTTPException(
                    status_code=502,
                    detail=f"{container} is rolled back, but {c_container} (which must run the same image) "
                           f"was recreated and "
                           + (f"{c_unread}, so whether the two run the same image is not known"
                              if c_running is None
                              else f"runs {c_running[0][:19]}, not {image_id[:19]}. The two now differ")
                           + "; run the rollback again.")
        # Running right after `up` proves little: a crash loop is "running" between
        # its restarts. So each gets the look a database gets before an `up`, for
        # as long as its own healthcheck may need.
        watched = [container] + [c for _s, c in follow]
        try:
            health_needs = max([await _health_verdict_seconds(c) for c in watched])
        except _NotAnswering as e:
            # recreated and on the previous image, but how it stands is not known:
            # "not confirmed", not success and not "did not stay up"
            logger.warning("rollback of %s: %s about the healthchecks; not waiting", container, e.why)
            stands = {name: "unknown" for name in watched}
        else:
            passed = await db_gate.wait_healthy(
                watched, report,
                at_least=max(db_gate.DEFAULT_WAIT_TIMEOUT, min(health_needs, ROLLBACK_MAX_WAIT)),
                steady=ROLLBACK_STEADY_SECONDS, misses=ROLLBACK_MISSES)
            stands = {name: await _not_passed(name)
                      for name, ok in zip(watched, passed) if not ok}
        # In every outcome but success the record stays, and the tag on the previous
        # image, which the containers were made from.
        down = [name for name, how in stands.items() if how == "failed"]
        if down:
            logger.error("rollback of %s failed: %s did not stay up", container, " and ".join(down))
            raise HTTPException(
                status_code=502,
                detail=f"{' and '.join(down)} did not stay running and healthy after being recreated "
                       f"from the previous image, so the rollback did not succeed; see the logs "
                       f"(GET /api/operations/logs?service={down[0]}). {image_ref} now points at the "
                       f"previous image; {newer_image()}")
        starting = [name for name, how in stands.items() if how == "starting"]
        unknown = [name for name, how in stands.items() if how == "unknown"]
        if not starting + unknown:
            for c_svc, _c in companions:
                try:
                    _clear_previous(_key(compose_file, c_svc))
                except (OSError, ValueError) as e:
                    logger.warning("rolled back %s but could not clear the record of %s: %s",
                                   key, c_svc, e)
            try:
                _clear_previous(key)
            except (OSError, ValueError) as e:
                logger.warning("rolled back %s but could not clear its record: %s", key, e)

    result = {"status": "rolled back", "service": container, "compose_file": compose_file,
              "compose_service": svc, "image": image_ref, "image_id": image_id, "verified": True}
    if follow:
        result["also_rolled_back"] = [c for _s, c in follow]
    if starting + unknown:
        why = []
        if starting:
            why.append(f"{' and '.join(starting)} {'is' if len(starting) == 1 else 'are'} still "
                       f"starting on the previous image")
        if unknown:
            why.append(f"Docker did not answer about {' and '.join(unknown)}")
        logger.warning("rollback of %s not confirmed: %s", container, "; ".join(why))
        # not an error answer: nothing is known to have failed
        result.update(
            status="not confirmed", verified=False,
            message=f"{'; '.join(why)}, so the rollback is not confirmed yet. Look at it before "
                    f"rolling back again, which recreates it and starts the wait anew: GET "
                    f"/api/operations/logs?service={(starting + unknown)[0]}. {image_ref} now "
                    f"points at the previous image; {newer_image()}")
    return result
