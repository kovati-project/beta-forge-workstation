"""The steps of a loadout switch that need none of the manager's state: the
compose calls and their timeouts, taking the managed stacks down, what a failure
may say in last_error, and the refusal while a docker/.env write is unfinished.

do_switch, do_stop, the rollback and everything that reads or changes `state` are
in main.py, which calls these. Nothing here imports main.py.
"""

import asyncio
import logging
import os
import signal
import subprocess
from typing import Dict, List, Optional

from . import errors as api_errors
from . import secrets as secrets_api
from . import services as services_api
from . import yaml_load
from .envfile import EnvPendingError, EnvUncheckedError, EnvUnreadableError

try:
    import config
except ImportError:
    from .. import config

logger = logging.getLogger(__name__)

# Compose files are reached the same way api/secrets.py reaches them: the
# directory mounted at /compose (COMPOSE_DIR), with --project-directory set to
# the host path (HOST_COMPOSE_DIR) so relative bind mounts resolve on the host,
# and --env-file so ${VAR} substitution sees docker/.env. The old
# Path(__file__).parent.parent / "docker" resolved to /docker inside the
# container, so every teardown failed and every switch aborted.
MANAGED_COMPOSE_FILES = ["compose.inference.yml", "compose.training.yml", "compose.studio.yml"]


def _env_seconds(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning(f"Ignoring invalid {name}={raw!r}; using {default}")
        return default


# `up` no longer has to cover image downloads (do_switch pulls first), but a
# cold vLLM container can still take a while to be created and started.
UP_TIMEOUT_S = _env_seconds("LOADOUT_UP_TIMEOUT", 300)
DOWN_TIMEOUT_S = _env_seconds("LOADOUT_DOWN_TIMEOUT", 120)
PULL_TIMEOUT_S = _env_seconds("LOADOUT_PULL_TIMEOUT", 1800)


def _compose(compose_file: str) -> List[str]:
    """`docker compose ... -f <file>` for one managed stack (basename only)."""
    return secrets_api._compose(compose_file.split("/")[-1])


def _start_plan(profile_name: str, profile: Dict) -> List[tuple]:
    """[(compose_file, [services])] for a profile: one `up` per compose file.

    Each file declares its own project name (ai-inference, ai-studio, ...).
    Merging two files into one `up` put every container under the first file's
    project, so image-studio's vllm-pair-b ran as ai-studio and the per-file
    teardown never saw it. Starting each file on its own keeps containers in
    the project that stop_all_services() takes down.
    """
    files = [cf.split("/")[-1] for cf in profile.get("compose_files") or []]
    remaining = list(profile.get("services") or [])
    plan = []
    for cf in files:
        doc = yaml_load.load(secrets_api.COMPOSE_DIR / cf) or {}
        defined = set((doc.get("services") or {}).keys())
        mine = [s for s in remaining if s in defined]
        remaining = [s for s in remaining if s not in defined]
        if mine:
            plan.append((cf, mine))
    if remaining:
        raise ValueError(f"Profile '{profile_name}' lists services {remaining} that "
                         f"are not defined in {files}")
    return plan


def _run_in_group(cmd: List[str], *, timeout: Optional[float] = None,
                  capture_output: bool = False, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run for `docker compose`, in a session of its own. On timeout
    subprocess.run kills the `docker` CLI alone and leaves the compose plugin
    under it running: an `up` given up on could go on starting containers, also
    after the cleanup's `down`. Here the whole group is stopped before
    TimeoutExpired is raised.

    Only _run_blocking calls this; it asks the docker/.env gate first."""
    if capture_output:
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    with subprocess.Popen(cmd, start_new_session=True, **kwargs) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            # Unset returncode: not reaped, so the group id is still this
            # command's, also when the CLI exited and only the plugin is left.
            if proc.returncode is None:
                _stop_group(proc)
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _stop_group(proc) -> None:
    """secrets_api.stop_process for the Popen of _run_in_group: SIGTERM to the
    group, then SIGKILL."""
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        secrets_api._signal_group(proc, sig)
        try:
            # reads both pipes to their end: whoever held one is gone then
            proc.communicate(timeout=secrets_api.STOP_GRACE)
            return
        except subprocess.TimeoutExpired:
            pass
        except UnicodeDecodeError:  # cut inside a character; all of it was read
            return
    logger.warning("A command did not exit after SIGKILL")


async def _run_blocking(*args, **kwargs):
    """_run_in_group in a worker thread. docker compose calls take up to
    minutes; on the event loop they would stall /status, /health and /ws.
    Only for `docker compose`: its env= is filled in by secrets_api.compose_env.
    Raises EnvPendingError for a command start_process would refuse too.

    Cancelling the caller does not stop the command, on purpose: a switch gives
    up its slot as the cancellation goes up, and an `up` or `down` cut off half
    way would leave containers the recorded state says nothing about. Only the
    command's own timeout stops it."""
    secrets_api.refuse_if_env_pending(args[0])
    kwargs["env"] = secrets_api.compose_env(kwargs.get("env"))
    return await asyncio.to_thread(_run_in_group, *args, **kwargs)


LEGACY_WHISPER_PROJECT = "ai-voice"


def _remove_legacy_whisper() -> Optional[str]:
    """Remove a `whisper` container left by compose.voice.yml (project ai-voice),
    where whisper lived before #250: it sits outside every loadout, holds GPU
    memory and would clash with the loadout's own `whisper` (same container
    name). A whisper created from compose.inference.yml (project ai-inference)
    is left to the stack teardown. Returns an error description, or None.
    Blocking (docker SDK); call from a worker thread."""
    try:
        container = services_api._sdk_find(config.SERVICE_MAP["whisper-stt"])
        if container is None:
            return None
        labels = (getattr(container, "labels", None)
                  or (getattr(container, "attrs", None) or {}).get("Config", {}).get("Labels") or {})
        if labels.get("com.docker.compose.project") != LEGACY_WHISPER_PROJECT:
            return None
        container.remove(force=True)
        logger.info("Removed the legacy whisper container (project ai-voice); whisper now "
                    "starts with the loadouts that include it")
        return None
    except Exception as e:
        logger.error(f"Cannot remove the legacy whisper container: {e}")
        return f"legacy whisper container (ai-voice): {_error_kind(e)}"


# What last_error said about an unfinished docker/.env write, kept so that it can
# be superseded once the write is no longer pending.
_pending_said = set()


def _pending_text(e: EnvPendingError) -> str:
    """``e`` as last_error words it: it names docker/.env copies only."""
    text = str(e).rstrip(".")
    _pending_said.add(text)
    return text


def _error_kind(e: BaseException) -> str:
    """What last_error may say about an exception."""
    if isinstance(e, EnvPendingError):
        return _pending_text(e)
    if isinstance(e, EnvUnreadableError):     # fixed text, nothing from the file
        return str(e)
    return "timed out" if isinstance(e, subprocess.TimeoutExpired) else type(e).__name__


async def stop_all_services() -> List[str]:
    """Stop all managed Docker Compose stacks. Returns a description of each
    stack that could not be confirmed stopped (empty list = all stopped)."""
    failures = []
    for cf in MANAGED_COMPOSE_FILES:
        # --profile '*': services behind a compose profile (vllm-pair-b,
        # vllm-4gpu, axolotl, unsloth, invokeai) are invisible to a plain
        # `down` and kept running. --remove-orphans: containers left in this
        # project by an older merged-file `up`.
        try:
            result = await _run_blocking(
                _compose(cf) + ["--profile", "*", "down", "--remove-orphans"],
                capture_output=True,
                text=True,
                timeout=DOWN_TIMEOUT_S
            )
        except subprocess.TimeoutExpired:
            logger.warning(f"Timeout stopping {cf}")
            failures.append(f"{cf}: timed out")
            continue
        except Exception as e:
            logger.error(f"Error stopping {cf}: {e}")
            failures.append(f"{cf}: {_error_kind(e)}")
            continue
        if result.returncode != 0:
            logger.error(f"Stopping {cf} failed (exit {result.returncode}): "
                         f"{secrets_api.log_tail(result.stderr)}")
            failures.append(f"{cf}: exit {result.returncode}")
        else:
            logger.info(f"Stopped {cf}")
    legacy = await asyncio.to_thread(_remove_legacy_whisper)
    if legacy:
        failures.append(legacy)
    return failures


class _SwitchAborted(Exception):
    """The switch stopped; last_error gets the message as is."""


class _StartFailed(Exception):
    """Starting a profile failed. `running`: the cleanup failed too, so some of
    it may still be up."""

    def __init__(self, message: str, running: bool = False):
        super().__init__(message)
        self.running = running


def _env_pending_refusal(profile: Dict) -> Optional[EnvPendingError]:
    """Why ``profile`` may not be started while a write of docker/.env is
    unfinished, else None. One without services (idle) starts nothing: switching
    to it is a stop, which stays possible."""
    if not (profile.get("services") or []):
        return None
    try:
        secrets_api.refuse_if_env_pending()
    except EnvPendingError as e:
        return e
    return None


def _env_write_pending_state() -> Optional[Dict]:
    """For /status: the unfinished docker/.env write the UI warns about. None
    also when that cannot be told (logged): starting and applying are refused."""
    try:
        secrets_api.refuse_if_env_pending()
    except EnvPendingError as e:
        return api_errors.env_pending_state(e)
    except EnvUncheckedError:
        pass
    return None


def _env_write_unchecked() -> bool:
    """True when it cannot be told whether a write of docker/.env is unfinished."""
    try:
        secrets_api.refuse_if_env_pending()
    except EnvUncheckedError:
        return True
    except EnvPendingError:
        pass
    return False


def _abort_if_env_pending(profile_name: str, profile: Dict) -> None:
    try:
        pending = _env_pending_refusal(profile)
    except EnvUncheckedError as e:
        raise _SwitchAborted(f"Not switching to '{profile_name}': {e}")
    if pending:
        raise _SwitchAborted(f"Not switching to '{profile_name}': {_pending_text(pending)}")
