"""Databases and `up` from the API (#233, follow-up to #507).

Every `up` here runs with --no-deps (compose_deps.py), so compose waits for
nothing. This gives the API the rules scripts/lib/databases.sh gives update.sh and
start-all.sh: a database container is never recreated, a database or Redis gets its
healthcheck before what depends on it is applied, and what depends on an unhealthy
one is left as it is. So is what depends on a Redis that still has another password
than docker/.env (held_back): it would be given one its Redis refuses. The shell
library is not in the loadout-manager image, so the rules are repeated here; tests
keep the two lists in step.

One difference: nothing here starts a stopped database (the stack update leaves
stopped services stopped), so a stopped one counts as unhealthy at once.
"""

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import AbstractSet, Callable, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

import yaml

from . import secrets as secrets_api  # _run, ENV_FILE
from . import service_locks
from . import yaml_load
from .envfile import compose_value, escape_line, reference_line
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

# The defaults of databases.sh; compose.loadout.yml repeats them.
DEFAULT_WAIT_TIMEOUT = 180
DEFAULT_STABLE_INTERVAL = 5
# The largest values taken; databases.sh has the same. The wait holds the stack
# lock, so it must end: an hour covers a long crash recovery, and the interval is how
# long a start time has to hold, for which 5 minutes is already far more than needed.
MAX_WAIT_TIMEOUT = 3600
MAX_STABLE_INTERVAL = 300
# seconds between two looks at what is waited for; databases.sh has the same
POLL_INTERVAL = 2
# seconds of waiting between two "still waiting" progress lines
PROGRESS_INTERVAL = 15

# Containers that hold a database with data on disk: {container: (compose file,
# compose service)}. They are never recreated (#233, owner decision): the stack
# update pulls their image and reports when one is behind, and "restart" restarts
# the existing container. Recreating one is a deliberate act after a backup.
# Not listed, so still applied: the redis containers (session cache and job queue)
# and MinIO (object store, pinned and built locally).
# scripts/lib/databases.sh keeps the same list for update.sh and start-all.sh.
REPORT_ONLY: Dict[str, Tuple[str, str]] = {
    "postgres": ("compose.storage.yml", "postgres"),          # Langfuse, Dify, n8n roles/DBs
    "authentik-postgres": ("compose.auth.yml", "postgres"),
    "dify-db": ("compose.agentic.yml", "dify-db"),
    "qdrant": ("compose.storage.yml", "qdrant"),              # storage format upgrades are one-way
}

# Applied and recreated like any service, but waited for like a database.
# databases.sh: WAIT_ONLY_SERVICES.
WAIT_ONLY = {("compose.auth.yml", "redis"), ("compose.agentic.yml", "dify-redis")}

# The docker/.env key behind each Redis of WAIT_ONLY. Both containers get it as
# REDISCLI_AUTH (compose.auth.yml, compose.agentic.yml).
REDIS_PASSWORD_KEYS = {"authentik-redis": "AUTHENTIK_REDIS_PASSWORD",
                       "dify-redis": "DIFY_REDIS_PASSWORD"}

STATE_FORMAT = ("{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} "
                "{{.State.Running}} {{.State.Restarting}} {{.State.StartedAt}}")

# what `docker inspect` says of a container that does not exist
_NO_CONTAINER = re.compile(r"no such (object|container)", re.IGNORECASE)

# What how_to_recreate goes by for each status of a container. A restart loop
# counts as running; a status not listed is one that cannot be told.
_STATUS_FORMAT = "{{.State.Status}}"
_HINT_STATES = {"running": "running", "restarting": "running", "exited": "stopped",
                "created": "stopped", "dead": "stopped", "paused": "is paused",
                "removing": "is being removed"}
_UNCHECKED = "could not be checked"
# Actions of this API (the names they claim with, service_locks.py) under which a
# container not seen running may be running when they end: a start or restart
# brings it up; the others replace it (stop, remove, create), so that it is found
# stopped or not at all while they go on.
_UNSETTLED = ("a start", "a restart", "an automatic restart",
              "a stack update", "a rollback", "a recreate after a settings change")

_sleep = asyncio.sleep


def is_database(compose_file: str, service: str) -> bool:
    return (compose_file, service) in REPORT_ONLY.values()


def _services(compose_dir: Path, compose_file: str) -> Dict:
    """The services of a compose file; {} for one that cannot be read."""
    try:
        doc = yaml_load.load(Path(compose_dir) / compose_file) or {}
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError) as e:
        # An OSError by type only. A YamlParseError has nothing of the content (yaml_load).
        warn_occasionally(logger, "Cannot read %s (%s): what its services depend on is not "
                          "checked", compose_file,
                          type(e).__name__ if isinstance(e, OSError) else str(e))
        return {}
    services = doc.get("services") if isinstance(doc, dict) else None
    if not isinstance(services, dict):
        return {}
    odd = sorted(str(n) for n, s in services.items() if not isinstance(s, (dict, type(None))))
    if odd:
        warn_occasionally(logger, "%s: %s not a mapping: what it depends on is not checked",
                          compose_file, ", ".join(odd))
    return {n: s for n, s in services.items() if isinstance(s, dict)}


def dependencies(compose_dir: Path, compose_file: str, service: str) -> List[str]:
    """The containers of the databases and Redis that ``service`` depends on,
    directly or through another service. [] for a file that cannot be read."""
    services = _services(compose_dir, compose_file)
    seen, todo, found = set(), [service], []
    while todo:
        # depends_on is a mapping or a list; iterating either gives the names
        for dep in (services.get(todo.pop()) or {}).get("depends_on") or []:
            if dep in seen:
                continue
            seen.add(dep)
            todo.append(dep)
            if is_database(compose_file, dep) or (compose_file, dep) in WAIT_ONLY:
                found.append((services.get(dep) or {}).get("container_name") or dep)
    return sorted(found)


def _seconds(name: str, default: int, minimum: int, maximum: int) -> int:
    """db_wait_seconds of databases.sh: one to four ASCII digits, with ASCII blanks
    around them or not. Unset or blank is the default; so is anything else, with a
    warning. Both sides check the cases in scripts/tests/db-wait-settings.cases."""
    raw = os.environ.get(name, "")
    if re.fullmatch(r"\s*", raw, re.ASCII):
        return default
    number = re.fullmatch(r"\s*([0-9]{1,4})\s*", raw, re.ASCII)
    value = int(number.group(1)) if number else None
    if value is None or not minimum <= value <= maximum:
        # the name only: the value may be anything, a mispasted secret included
        logger.warning("%s is not a whole number from %d to %d; using %d",
                       name, minimum, maximum, default)
        return default
    return value


async def wait_healthy(containers: List[str],
                       report: Optional[Callable[[str], None]] = None,
                       at_least: int = 0, steady: int = 0, misses: int = 0,
                       no_answer: Optional[Set[str]] = None) -> List[bool]:
    """wait_db_healthy of databases.sh: whether each of ``containers`` got healthy.
    All are looked at in turn, every POLL_INTERVAL seconds, against one deadline of
    DB_WAIT_TIMEOUT seconds of pauses, none of which passes it. A container without
    a healthcheck has to be running, not restarting and have kept one start time for
    DB_STABLE_INTERVAL seconds (for DB_WAIT_TIMEOUT when that is shorter); how long
    the interval is does not change how often it is looked at. One that is absent,
    unreadable or not running is given up at once.

    ``report`` gets one progress line naming all that are still waited for: before
    the first pause, then every PROGRESS_INTERVAL seconds or so, and when one of
    them is waited for no longer. Nothing when no pause is needed, so a healthy
    healthcheck is silent, while a container without one gets the first line, as it
    takes two looks.

    ``at_least``, ``steady`` and ``misses`` are for the look at what a rollback has
    just recreated; the wait for a database passes none. The deadline is no
    shorter than ``at_least`` ("check once", 0, would always fail a new container),
    one without a healthcheck keeps its start time for ``steady`` seconds or
    longer, and up to ``misses`` failed inspects in a row are looked past.

    Each inspect gets secrets.QUERY_TIMEOUT, not the COMMAND_TIMEOUT of a recreate,
    and one that times out is a failed one: the wait for a database (no
    ``misses``) gives that one up, so what needs it is held back and nothing is
    changed, and after a rollback's recreate it is one of the ``misses``, so one
    slow answer does not count the container as down. ``no_answer`` collects the
    containers given up on because that last inspect timed out: whether they are
    healthy is not known, which is not the same as not healthy."""
    if not containers:
        return []
    limit = max(at_least, _seconds("DB_WAIT_TIMEOUT", DEFAULT_WAIT_TIMEOUT, 0, MAX_WAIT_TIMEOUT))
    need = min(limit, max(steady, _seconds("DB_STABLE_INTERVAL", DEFAULT_STABLE_INTERVAL,
                                           1, MAX_STABLE_INTERVAL)))
    waited, next_line, reported = 0, 0, []
    pending, healthy = list(containers), set()
    missed: Dict[str, int] = {}     # container -> failed inspects in a row
    # container -> (its start time, when that was first looked at)
    seen: Dict[str, Tuple[str, int]] = {}
    while True:
        looks = await asyncio.gather(*(
            secrets_api._run(["docker", "inspect", "--format", STATE_FORMAT, c],
                             timeout=secrets_api.QUERY_TIMEOUT)
            for c in pending))
        still = []
        for container, (rc, out) in zip(pending, looks):
            fields = out.split()
            if rc == 124:
                logger.warning("docker inspect %s timed out after %ss%s", container,
                               secrets_api.QUERY_TIMEOUT,
                               "" if missed.get(container, 0) < misses else "; giving up on it")
            if rc != 0 or len(fields) != 4:
                missed[container] = missed.get(container, 0) + 1
                if missed[container] <= misses:
                    still.append(container)
                elif rc == 124 and no_answer is not None:
                    no_answer.add(container)
                continue
            missed.pop(container, None)
            health, running, restarting, started = fields
            # a stopped container keeps the health it had, so this is checked first
            if running != "true":
                continue
            if health == "healthy":
                healthy.add(container)
                continue
            if health == "none":
                if restarting != "false":
                    seen.pop(container, None)
                elif container not in seen or seen[container][0] != started:
                    seen[container] = (started, waited)
                elif waited - seen[container][1] >= need:
                    healthy.add(container)
                    continue
            still.append(container)
        pending = still
        if not pending or waited >= limit:
            return [c in healthy for c in containers]
        if report is not None and (waited >= next_line or pending != reported):
            report(" ".join(
                f"Still waiting for {c} to be healthy ({waited} s of up to {limit} s)…"
                if waited else f"Waiting for {c} to be healthy (up to {limit} s)…"
                for c in pending))
            next_line, reported = waited + PROGRESS_INTERVAL, pending
        pause = min(POLL_INTERVAL, limit - waited)
        await _sleep(pause)
        waited += pause


async def _old_password(container: str) -> Optional[bool]:
    """Whether the Redis ``container`` was created with another password than
    docker/.env has now, say after a recreate that failed in an earlier operation.
    False also for what is not a Redis. None when that cannot be told (no
    container, a failed inspect, no REDISCLI_AUTH, or a value in docker/.env that
    only compose can resolve). The output of the inspect holds the password: it is
    never logged."""
    key = REDIS_PASSWORD_KEYS.get(container)
    if key is None:
        return False
    env_file = secrets_api.ENV_FILE
    try:
        # compose's value, not read_env()'s: that one misses a later `KEY: value`, say
        want = compose_value(env_file, key)
        if not want or reference_line(env_file, key) or escape_line(env_file, key):
            return None
    except (OSError, UnicodeError):
        return None
    rc, out = await secrets_api._run(
        ["docker", "inspect", "--format", "{{json .Config.Env}}", container],
        timeout=secrets_api.QUERY_TIMEOUT)
    if rc != 0:
        return None
    try:
        env = dict(item.partition("=")[::2] for item in json.loads(out))
    except (ValueError, TypeError, AttributeError):
        return None
    return env["REDISCLI_AUTH"] != want if "REDISCLI_AUTH" in env else None


async def has_old_password(container: str) -> bool:
    """True when the Redis ``container`` is known to have another password than
    docker/.env (_old_password)."""
    return await _old_password(container) is True


def _password_consumers(compose_dir: Path, compose_file: str, redis: str) -> List[str]:
    """The services given the password of the Redis container ``redis``, in the order
    of the compose file (a server before its workers). Each keeps the one it was
    created with, so a new password reaches it only when it is recreated."""
    key = REDIS_PASSWORD_KEYS.get(redis)
    if key is None:
        return []
    reference = re.compile(rf"\$\{{?{key}\b")
    return [name for name, definition in _services(compose_dir, compose_file).items()
            if container_of(compose_dir, compose_file, name) != redis
            and reference.search(str(definition))]


def _services_of(compose_dir: Path, compose_file: str, containers: List[str],
                 among: AbstractSet[Tuple[str, str]]) -> List[str]:
    """The compose services of ``among`` ((file, service)) whose containers are
    in ``containers``."""
    return [s for f, s in sorted(among)
            if f == compose_file and container_of(compose_dir, f, s) in containers]


def _redis_services(compose_dir: Path, compose_file: str, containers: List[str]) -> List[str]:
    """The compose services of the Redis among ``containers``."""
    return _services_of(compose_dir, compose_file, containers, WAIT_ONLY)


def _needed_redis(compose_dir: Path, compose_file: str, service: str,
                  first: List[str]) -> List[str]:
    """The compose services of every Redis ``service`` cannot do without: those
    it depends on, whatever password they have, ``first``, and itself if it is one."""
    return _redis_services(compose_dir, compose_file,
                           [*dependencies(compose_dir, compose_file, service), *first,
                            container_of(compose_dir, compose_file, service)])


def _readers(compose_dir: Path, compose_file: str, redis: str, service: str) -> List[str]:
    """The services that need the Redis service ``redis``: those given its
    password, and ``service``, which is held back for it."""
    container = container_of(compose_dir, compose_file, redis)
    found = _password_consumers(compose_dir, compose_file, container)
    return [s for s in dict.fromkeys([*found, service]) if s != redis]


def _compose_command(compose_file: str, *args: str) -> str:
    """A compose command for the operator, run in the repository directory."""
    return f"docker compose --env-file docker/.env -f docker/{compose_file} {' '.join(args)}"


def _remedy(compose_file: str, service: str, state: str, unsure: bool = False) -> str:
    """What gets the database or Redis ``service`` going, for the ``state`` it was
    seen in (_state_for_hint), in words that follow its container name. One that
    was seen up has not got healthy, and is restarted, not started.

    A database is never recreated (REPORT_ONLY): where `up` is needed it has
    --no-recreate, and its password is in its data, which `start` keeps. A Redis
    has the password it was created with. ``unsure``: that one could not be
    compared with docker/.env, so `up -d`, which applies a changed one, comes
    before `start`, `unpause` or `restart`, which would keep it. It comes first
    too where the state is not known."""
    from . import stack  # stack imports this module

    database = is_database(compose_file, service)
    if database:
        up = _compose_command(compose_file, "up", "-d",
                              *secrets_api.deps_flag(compose_file, service),
                              "--no-recreate", service)
    else:
        up = stack.recreate_command(compose_file, service)
    start, restart, unpause = (_compose_command(compose_file, verb, service)
                               for verb in ("start", "restart", "unpause"))
    uncompared = "the password it was created with could not be compared with docker/.env"
    if state == "running":
        check = "check its logs; unless it is still starting or recovering,"
        if unsure:
            return (f"is up but not healthy, and {uncompared}: {check} `{up}` applies a changed "
                    f"one, and if it is still not healthy after that, `{restart}`")
        return f"is up but not healthy: {check} restart it with `{restart}`"
    if state == "stopped":
        if unsure:
            return f"is stopped, and {uncompared}: `{up}` starts it with the one there"
        return f"is stopped, start it with `{start}`"
    if state == "absent":
        return f"has no container, `{up}` creates and starts it"
    if state == "is paused":
        if unsure:
            return (f"is paused, and {uncompared}: `{up}` applies a changed one; if it is "
                    f"still paused after that, `{unpause}`")
        return f"is paused, set it going with `{unpause}`"
    if state == "is being removed":
        return (f"is being removed: try again once that has finished; if it has no container "
                f"then, `{up}` creates and starts it")
    leaves = ("without recreating one that exists" if database
              else "and leaves one that runs as it should")
    return (f"{state}: `{up}` starts or creates it, {leaves}; "
            f"if it is paused after that, `{unpause}`")


async def _state_for_hint(container: str, own: bool) -> str:
    """What a command for ``container`` has to go by: "running", "stopped",
    "absent" or, where neither command is right for sure, why not. An action of
    this API still going on counts, as what it stops is stopped and what it brings
    up or replaces may not be back yet. ``own``: the claim on it is the caller's,
    for the action that is being held back, so it does not count."""
    action = None if own else service_locks.current(container)   # before anything is awaited
    rc, out = await secrets_api._run(
        ["docker", "container", "inspect", "-f", _STATUS_FORMAT, container],
        timeout=secrets_api.QUERY_TIMEOUT)
    if rc == 0:
        state = _HINT_STATES.get(out.strip(), _UNCHECKED)
    else:
        # A failed inspect that is not "no such container" (timeout, daemon
        # error) tells nothing: the service stays in the hint.
        state = "absent" if _NO_CONTAINER.search(out) else _UNCHECKED
    if action == "a stop" and state != "absent":
        return "stopped"
    if action in _UNSETTLED and state != "running":
        return f"had {action} in progress"
    return state


class RedisFirst(List[str]):
    """The Redis containers to recreate before a service. ``states``: what each
    compose service how_to_recreate may name is now (_state_for_hint). ``unsure``:
    the Redis services whose password could not be compared with docker/.env.
    ``said``: the Redis services Held.why already gives the command for."""
    states: Mapping[str, str] = {}
    unsure: AbstractSet[str] = frozenset()
    said: AbstractSet[str] = frozenset()


async def with_states(compose_dir: Path, compose_file: str, service: str,
                      first: List[str], claimed: bool = True) -> RedisFirst:
    """``first`` as a RedisFirst, with the states looked up for a held back
    ``service``. ``claimed``: the caller holds the claim on it (service_locks.py),
    and with it on what it claimed in the same go (a lockstep companion), for the
    action that is being held back. False when another action holds the service."""
    result = RedisFirst(first)
    needed = _needed_redis(compose_dir, compose_file, service, first)
    names = [*needed,
             *(s for redis in needed
               for s in _readers(compose_dir, compose_file, redis, service)),
             service]
    held = container_of(compose_dir, compose_file, service)
    states = {}
    for name in dict.fromkeys(names):
        container = container_of(compose_dir, compose_file, name)
        own = claimed and (container == held or service_locks.same_claim(held, container))
        states[name] = await _state_for_hint(container, own)
    result.states = states
    result.unsure = {redis for redis in needed if states[redis] != "absent"
                     and await _old_password(container_of(compose_dir, compose_file, redis))
                     is None}
    return result


class Held(NamedTuple):
    """Why a service must not be applied now (held_back)."""
    why: str                # the rest of a sentence that starts with what was not done
    first: List[str]        # the Redis containers to recreate before the service
    unhealthy: List[str]    # the other containers that did not get healthy
    # the containers Docker did not answer about (no `docker inspect` within
    # QUERY_TIMEOUT): not known to be unhealthy, and nothing more was asked
    no_answer: Tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        """The same in a few words."""
        parts = []
        if self.first:
            parts.append(f"{' and '.join(self.first)} not recreated with the password of docker/.env")
        if self.unhealthy:
            parts.append(f"{' and '.join(self.unhealthy)} not healthy")
        if self.no_answer:
            parts.append(f"Docker did not answer about {' and '.join(self.no_answer)}")
        return ", ".join(parts)


async def held_back(compose_dir: Path, compose_file: str, service: str,
                    report: Optional[Callable[[str], None]] = None,
                    unhealthy: Optional[Set[str]] = None,
                    not_recreated: AbstractSet[str] = frozenset()) -> Optional[Held]:
    """None when ``service`` may be applied. Else it must not be: a database or
    Redis it depends on did not get healthy, or a Redis still has another password
    than docker/.env. ``report``: see wait_healthy.

    For an operation on several services: ``unhealthy`` collects what did not get
    healthy, so it is not waited for again, and ``not_recreated`` are the
    containers the operation failed to recreate, or left out.

    When Docker did not answer about one of them (Held.no_answer), that is the
    reason given, not "not running and healthy", and Docker is asked nothing more:
    no password is compared and no state is looked up for the hint, as each would
    only wait for the same timeout. Such a one is not added to ``unhealthy``."""
    containers = dependencies(compose_dir, compose_file, service)
    unhealthy = set() if unhealthy is None else unhealthy
    check = [c for c in containers if c not in unhealthy and c not in not_recreated]
    silent: Set[str] = set()
    healthy = await wait_healthy(check, report, no_answer=silent)
    unhealthy.update(c for c, ok in zip(check, healthy) if not ok and c not in silent)
    if silent:
        return _not_answered(containers, unhealthy, not_recreated, silent)
    # The passwords after the waits: what is compared is what the `up` will meet.
    reasons, first, blocked = [], [], []
    for c in containers:
        # A healthy Redis that was not recreated still has the old password.
        if c in not_recreated:
            reasons.append(f"because {c}, which it depends on, was not recreated")
        elif await has_old_password(c):
            reasons.append(f"because {c}, which it depends on, still has another password "
                           f"than docker/.env")
        else:
            if c in unhealthy:
                blocked.append(c)
            continue
        first.append(c)
    if blocked:
        reasons.append(why_held(blocked))
    if not reasons:
        return None
    looked = await with_states(compose_dir, compose_file, service, first)
    why, said = ", and ".join(reasons), set()
    # "check the logs" alone does not say how to get one going
    gated = WAIT_ONLY | set(REPORT_ONLY.values())
    for name in _services_of(compose_dir, compose_file, blocked, gated):
        container = container_of(compose_dir, compose_file, name)
        state = looked.states.get(name) or await _state_for_hint(container, own=False)
        why += f"; {container} {_remedy(compose_file, name, state, name in looked.unsure)}"
        said.add(name)
    looked.said = said
    return Held(why, looked, blocked)


def how_to_recreate(compose_dir: Path, compose_file: str, service: str, first: List[str],
                    then: Optional[str] = None) -> str:
    """What the operator does about a held back ``service``, in words that follow
    "once that is fixed, "; ``first`` are the Redis containers that must be
    recreated before it (else it would get a password its Redis does not have).
    Every other service given such a password is named too, as it still has the
    old one. ``then`` is what to do after those, when that is not to recreate the
    service itself.

    It goes by what each container was when ``first`` was looked at
    (RedisFirst.states), so that the `up` commands start no service that is stopped
    and create none: `up -d` for what runs, `up --no-start` for what is stopped,
    nothing for what has no container. Where that cannot be told, or the
    container is paused, both commands are given to choose from. Each command is in
    backticks, so that none is copied with the text after it.

    A Redis is not a service to leave alone while what reads it is deployed: every
    one needed (``service`` itself too) that has no container gets `up -d`, and
    for one the commands may leave not running, the command that gets it running
    is given, whether or not it is in ``first``."""
    from . import stack  # stack imports this module

    redis = _redis_services(compose_dir, compose_file, first)
    given = [s for c in first for s in _password_consumers(compose_dir, compose_file, c)]
    if then:
        given = [s for s in given if s != service]
    elif service not in given:      # it only depends on one that has the password
        given.append(service)
    states = getattr(first, "states", {})
    needed = _needed_redis(compose_dir, compose_file, service, first)
    # the needed Redis that something deployed, or about to be started, reads
    wanted = [r for r in needed
              if then or any(states.get(c, _UNCHECKED) != "absent"
                             for c in _readers(compose_dir, compose_file, r, service))]
    missing = [r for r in wanted if states.get(r) == "absent"]
    lead = [r for r in needed if r in redis or r in missing]     # the steps that come first
    steps, named, open_choice = [], {}, False   # steps: (text, is it a bare command)
    for s in dict.fromkeys([*lead, *given]):
        container = container_of(compose_dir, compose_file, s)
        state = states.get(s, _UNCHECKED)
        if state == "absent" and s not in missing:
            continue
        up = stack.recreate_command(compose_file, s)
        no_start = _compose_command(compose_file, "up", "--no-start", "--no-deps",
                                    "--force-recreate", s)
        if state == "is being removed":
            open_choice = True
            then_up = f"; if it has no container then, `{up}`" if s in wanted else ""
            steps.append((f"({container} is being removed: try again once that has "
                          f"finished{then_up})", False))
        elif state == "running" or s in missing:
            steps.append((up, True))
        elif state == "stopped":
            steps.append((no_start, True))
        else:
            open_choice = True
            # a needed Redis left stopped has to be started afterwards
            start = _compose_command(compose_file, "start", s)
            if state == "is paused":
                instead = (f"`{no_start}` and then `{start}`" if s in wanted
                           else f"`{no_start}` to leave it stopped")
                choice = (f"run `{up}` to have it running again, which helps only if compose "
                          f"recreates the container, or {instead}")
            elif s in wanted:
                choice = (f"run `{up}` for it if it is running, paused or has no container, "
                          f"`{no_start}` and then `{start}` if it is stopped")
            else:
                choice = (f"run `{up}` for it if it is running, `{no_start}` if it is "
                          f"stopped, neither if it has no container")
            steps.append((f"({container} {state}: {choice})", False))
        named[s] = container if s in lead else s

    nothing = (f"nothing needs to be recreated: {then}" if then
               else f"nothing needs to be run: {service} has no container")
    before = " and ".join(named[s] for s in lead if s in named)
    after = [named[s] for s in given if s in named and s not in lead]
    after = " and ".join([", ".join(after[:-1]), after[-1]] if len(after) > 1 else after)
    if not then:
        what = f"{before} first and only then {after}" if before and after else before or after
    elif before and after:
        what = f"{before} first, then {after}, and only then {then}"
    else:
        what = f"{before or after} first and only then {then}"
    how = "on the host" + (", in this order" if len(steps) > 1 else "")
    if then:            # ``then`` itself is not done on the host
        what += ";"
    # one command line only if every step is known: it must not skip over one
    if open_choice:
        commands = ", then ".join(f"`{text}`" if bare else text for text, bare in steps)
    else:
        commands = f"`{' && '.join(text for text, _ in steps)}`"
    hint = (f"recreate {what} {how} (a stopped service stays stopped): {commands}"
            if steps else nothing)
    return hint + _redis_notes(compose_dir, compose_file, first, needed, wanted, missing,
                               states, named, then)


def _redis_notes(compose_dir: Path, compose_file: str, first: List[str], needed: List[str],
                 wanted: List[str], missing: List[str], states: Mapping[str, str],
                 named: Mapping[str, str], then: Optional[str]) -> str:
    """What how_to_recreate adds after its commands about each needed Redis that
    they may leave not running: after them, as a Redis started before is taken
    down by `--no-start`. ``named``: the services the commands are for."""
    said = getattr(first, "said", frozenset())
    unsure = getattr(first, "unsure", frozenset())
    refused = f"you cannot {then}" if then else "a start or restart of them is refused"
    after = "after that, " if named else ""
    notes = ""
    for redis in needed:
        if (redis not in named and redis not in wanted) or redis in said:
            continue
        name = container_of(compose_dir, compose_file, redis)
        state = states.get(redis, _UNCHECKED)
        down = f"its consumers cannot work and {refused}"
        unpause = _compose_command(compose_file, "unpause", redis)
        if redis in missing:
            notes += f"; {name} has no container: its `up -d` creates and starts it"
        elif redis not in named and redis in unsure and state in ("stopped", "is paused"):
            # no step recreates it: `start` and `unpause` would keep its password
            notes += (f"; {after}get {name} running, as it {_remedy(compose_file, redis, state, True)}. "
                      f"Until it runs, {down}")
        elif state == "stopped":
            start = _compose_command(compose_file, "start", redis)
            notes += f"; {after}start {name} (`{start}`): until it runs, {down}"
        elif state == "is paused":
            still = " if it is still paused" if redis in named else ""
            notes += f"; {after}unpause {name} (`{unpause}`){still}: until it runs, {down}"
        elif state in ("running", "absent"):
            continue
        elif redis in named:        # the commands for it are in its step
            notes += f"; {name} has to be running: while it is stopped, {down}"
            if state != "is being removed":
                notes += f"; if it is still paused after that, unpause it with `{unpause}`"
        else:
            notes += f"; {name} {_remedy(compose_file, redis, state)}. Until it runs, {down}"
    return notes


def _not_answered(containers: List[str], unhealthy: AbstractSet[str],
                  not_recreated: AbstractSet[str], silent: AbstractSet[str]) -> Held:
    """held_back's answer once Docker did not answer about ``silent``: what is known
    without asking it anything more."""
    no_answer = [c for c in containers if c in silent]
    first = [c for c in containers if c in not_recreated]
    blocked = [c for c in containers if c in unhealthy and c not in not_recreated]
    reasons = [f"because {c}, which it depends on, was not recreated" for c in first]
    if blocked:
        reasons.append(why_held(blocked))
    reasons.append(why_not_answered(no_answer))
    logger.warning("held back: Docker did not answer about %s", " and ".join(no_answer))
    return Held(", and ".join(reasons), RedisFirst(first), blocked, tuple(no_answer))


def why_not_answered(containers: List[str]) -> str:
    """The rest of a sentence that starts with what was not done, when Docker did
    not answer whether ``containers`` are running and healthy."""
    return (f"because Docker did not answer `docker inspect` about {' and '.join(containers)}, "
            f"which it depends on, within {secrets_api.QUERY_TIMEOUT}s, so whether "
            f"{'it is' if len(containers) == 1 else 'they are'} running and healthy is not known")


def why_held(containers: List[str]) -> str:
    """The rest of a sentence that starts with what was not done."""
    checks = " ; ".join(f"docker logs {c}" for c in containers)
    return (f"because it depends on {' and '.join(containers)}, not running and healthy "
            f"(check: {checks})")


def container_of(compose_dir: Path, compose_file: str, service: str) -> str:
    """The container name of ``service``, as dependencies() names it."""
    definition = _services(compose_dir, compose_file).get(service) or {}
    return definition.get("container_name") or service
