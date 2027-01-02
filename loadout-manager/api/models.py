"""Model management API endpoints."""

import logging
import asyncio
import copy
import errno
import os
import re
import shutil
import stat
import threading
from threading import Event, Lock
from pathlib import Path, PurePosixPath
from typing import Annotated, Dict, List, Optional
import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

from . import hf_download
from . import limits
from . import services as services_api
from .activity import log_event
from .envfile import EnvUnreadableError, read_env
from .errors import unavailable
from .log_limit import warn_env_unreadable, warn_occasionally

try:
    from config import VLLM_URLS
except ImportError:
    from ..config import VLLM_URLS

router = APIRouter()

VLLM_MODEL_DIR = Path("/data/models/vllm")
# Roots scanned for models already on disk (custom, fine-tuned, copied in by hand).
# Compose mounts both into the loadout-manager only. The vLLM containers see
# VLLM_MODEL_DIR alone, as /models (compose.inference.yml; #84's mounts are held
# back until a planned window), so a registered model's absolute symlink does not
# resolve in them.
MODELS_ROOT = Path(os.getenv("LOADOUT_MODELS_ROOT", "/data/models"))
CHECKPOINTS_ROOT = Path(os.getenv("LOADOUT_CHECKPOINTS_ROOT", "/data/checkpoints"))
ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))
VLLM_SLOTS = {
    "pair-a": "current",
    "pair-b": "current-b",
    "4gpu": "large",
}
SLOT_TO_SERVICE = {
    "pair-a": "vllm-pair-a",
    "pair-b": "vllm-pair-b",
    "4gpu": "vllm-4gpu",
}

# Fixed texts for what cannot be read: the path and the OS error go to the log
# only (#364).
VLLM_DIR_UNREADABLE = ("The vLLM model folder cannot be read, so its models cannot be listed "
                       "or changed. Check the folder's permissions on the workstation; the "
                       "details are in the loadout-manager log")
MODEL_FOLDER_UNREADABLE = ("This model folder, or a folder above it, cannot be read. Check its "
                           "permissions on the workstation; the details are in the "
                           "loadout-manager log")
# Why an entry is left out of a model list (``skipped``), said after its name.
SKIP_LOOP = "is a link that leads to itself or round in a loop"
SKIP_BROKEN = "is a link to something that does not exist"
SKIP_UNREADABLE = "cannot be read; check its permissions on the workstation"

_download_state: dict = {}
# Guards _download_state (the worker thread updates it per chunk) and
# _download_cancel, the running download's cancel event.
_download_lock = Lock()
_download_cancel = Event()


@router.post("/models/load-lora")
async def load_lora() -> Dict:
    """Not implemented. This used to answer "loading" without loading anything (#124).

    No parameters are declared, so a client's request body never fails
    validation before it gets the real answer."""
    raise HTTPException(
        status_code=501,
        detail="Loading a LoRA at runtime is not supported: the vLLM services do not run with "
               "runtime LoRA loading enabled. Merge the adapter into a model, put the model "
               "in /data/models/vllm and activate it with POST /api/models/vllm/activate.")


HF_API = "https://huggingface.co/api/models"


def _hf_token(strict: bool = False) -> Optional[str]:
    """HF token from the environment, else HUGGINGFACE_TOKEN in docker/.env
    (the key the Settings page manages). None when neither is set, and when the
    file cannot be read; with ``strict`` that is EnvUnreadableError instead (a
    503 that says so), for a download that may need the token."""
    for key in ("HF_TOKEN", "HUGGINGFACE_TOKEN"):
        if os.getenv(key):
            return os.environ[key]
    try:
        return read_env(ENV_FILE).get("HUGGINGFACE_TOKEN") or None
    except (OSError, UnicodeError) as e:
        warn_env_unreadable(e)
        if strict:
            raise EnvUnreadableError() from None
        return None


# Most results one GET /api/models/hf/search asks the Hub for.
MAX_HF_SEARCH_RESULTS = 50


@router.get("/models/hf/search")
async def search_huggingface(q: Annotated[str, Query(max_length=limits.MAX_SEARCH_TEXT)] = "",
                             limit: Annotated[int, Query(ge=1, le=MAX_HF_SEARCH_RESULTS)] = 20,
                             task: Annotated[Optional[str], Query(max_length=limits.MAX_ID)] = None) -> Dict:
    """Search the Hugging Face Hub so a repo id does not have to be known up front.

    ``task`` is a pipeline tag (text-generation, automatic-speech-recognition, ...).
    ``limit`` is 1..MAX_HF_SEARCH_RESULTS, else 422 (it was clamped).
    Proxied through the backend rather than called from the browser: the host has
    outbound access and the UI may not, and the HF token stays server-side.
    """
    q = (q or "").strip()
    task = (task or "").strip() or None
    if not q and not task:
        raise HTTPException(status_code=400, detail="q or task is required")

    params = {"limit": limit, "sort": "downloads", "direction": -1}
    if q:
        params["search"] = q
    if task:
        params["filter"] = task
    headers = {}
    token = _hf_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(HF_API, params=params, headers=headers)
            r.raise_for_status()
            raw = r.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Hugging Face Hub timed out")
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        hint = " (check HF_TOKEN)" if code in (401, 403) else ""
        raise HTTPException(
            status_code=502,
            detail=f"Hugging Face Hub returned HTTP {code}{hint}")
    except Exception as e:
        logger.error("Hugging Face Hub request failed: %s: %s", type(e).__name__, e)
        raise HTTPException(status_code=502, detail="Hugging Face Hub unreachable")

    results = []
    for m in raw if isinstance(raw, list) else []:
        repo_id = m.get("id") or m.get("modelId")
        if not repo_id:
            continue
        tags = m.get("tags") or []
        results.append({
            "id": repo_id,
            "repo_id": repo_id,
            "downloads": m.get("downloads", 0),
            "likes": m.get("likes", 0),
            "pipeline_tag": m.get("pipeline_tag"),
            "tags": tags,
            "lastModified": m.get("lastModified"),
            # HF returns false, "auto" or "manual".
            "gated": bool(m.get("gated")),
            # GGUF-only repos are flagged so the UI can say vLLM will not serve them.
            "gguf": "gguf" in tags,
            # Suggested local name, so the download form can be prefilled.
            "suggested_name": repo_id.split("/")[-1].lower(),
        })
    return {"query": q, "task": task, "count": len(results), "results": results}


# ── models already on disk ────────────────────────────────────────────────────

# Under MODELS_ROOT: vllm is listed by /models/vllm/local; the others are caches
# or blob stores whose layout is not a model directory.
_SKIP_UNDER_MODELS = {"vllm", "hf-cache", "ollama"}
_SCAN_DEPTH = 4


def _warn_not_scanned(d: Path, error: OSError) -> None:
    """A directory the scan cannot read is left out of the list: say which.
    One that has just been removed is not a failure."""
    if not isinstance(error, FileNotFoundError):
        warn_occasionally(logger, "Model scan leaves out %s, it cannot be read (%s)",
                          d, type(error).__name__)


def _model_format(d: Path) -> Optional[str]:
    """'hf' (config.json; vLLM can serve it), 'adapter' (LoRA), 'gguf' or
    'safetensors'; None when the directory does not look like a model, or
    cannot be read (logged)."""
    try:
        return _format_of(d)
    except OSError as e:
        _warn_not_scanned(d, e)
        return None


def _format_of(d: Path) -> Optional[str]:
    """_model_format, raising OSError when ``d`` cannot be read."""
    names = [f.name for f in d.iterdir() if f.is_file()]
    if "config.json" in names:
        return "hf"
    if "adapter_config.json" in names:
        return "adapter"
    if any(n.endswith(".gguf") for n in names):
        return "gguf"
    if any(n.endswith(".safetensors") for n in names):
        return "safetensors"
    return None


def _dir_size_gb(d: Path) -> float:
    total = 0
    for f in d.rglob("*"):
        try:
            if f.is_file() and not f.is_symlink():
                total += f.stat().st_size
        except FileNotFoundError:
            pass    # removed or renamed while being sized (a running download)
        except OSError as e:
            warn_occasionally(logger, "The size of %s is incomplete, a file in it cannot be read (%s)",
                              d, type(e).__name__)
    return round(total / 1e9, 1)


def _shown_name(d: Path, root: Path) -> str:
    """``d`` as the root's last component and the path below it (models/extra):
    enough to find it, without the full path."""
    rel = d.relative_to(root).as_posix()
    return root.name if rel == "." else f"{root.name}/{rel}"


def discover_local_models(roots: List[Path], skipped: Optional[List[Dict]] = None) -> List[Dict]:
    """Model directories under ``roots``. A directory that qualifies is not
    descended into, so the checkpoint-N subdirs of a training run do not each
    show up next to the run. A directory that cannot be listed is logged and,
    when ``skipped`` is given, added to it as ``{"name", "reason"}``."""
    found = []

    def not_scanned(d: Path, root: Path, error: OSError) -> None:
        _warn_not_scanned(d, error)
        if skipped is not None and not isinstance(error, FileNotFoundError):
            skipped.append({"name": _shown_name(d, root), "reason": SKIP_UNREADABLE})

    def walk(d: Path, root: Path, depth: int):
        try:
            fmt = _format_of(d) if d != root else None
        except OSError as e:
            # Here too at the depth limit, where the folder is not listed below.
            not_scanned(d, root, e)
            return
        if fmt:
            found.append({
                "name": d.relative_to(root).as_posix().replace("/", "-"),
                "path": str(d),
                "root": str(root),
                "format": fmt,
                "size_gb": _dir_size_gb(d),
                "registerable": fmt == "hf",
            })
            return
        if depth >= _SCAN_DEPTH:
            return
        try:
            children = sorted(c for c in d.iterdir() if c.is_dir() and not c.is_symlink())
        except OSError as e:
            not_scanned(d, root, e)
            return
        for c in children:
            if c.name.startswith("."):
                continue
            if d == MODELS_ROOT and c.name in _SKIP_UNDER_MODELS:
                continue
            walk(c, root, depth + 1)

    for root in roots:
        try:
            if not root.is_dir():
                continue
        except OSError as e:        # a folder above it cannot be read
            not_scanned(root, root, e)
            continue
        walk(root, root, 0)
    return found


def _vllm_dir_unavailable(error: OSError) -> HTTPException:
    logger.warning("Cannot read the vLLM model folder %s (%s: %s)",
                   VLLM_MODEL_DIR, type(error).__name__, error)
    return unavailable(VLLM_DIR_UNREADABLE)


def _check_vllm_dir() -> None:
    """503 ``VLLM_DIR_UNREADABLE`` when VLLM_MODEL_DIR is there but cannot be
    listed (read permission) or its entries cannot be reached (search
    permission). A folder that does not exist passes: the routes say that."""
    try:
        next(VLLM_MODEL_DIR.iterdir(), None)
        os.lstat(VLLM_MODEL_DIR / VLLM_SLOTS["pair-a"])
    except FileNotFoundError:
        return
    except OSError as e:
        raise _vllm_dir_unavailable(e)


def _registered_targets() -> Dict[str, str]:
    """{target path: entry name} for models registered into VLLM_MODEL_DIR.
    An entry that cannot be followed (a loop, an unreadable folder on the way)
    is left out; GET /models/vllm/local lists it under ``skipped``."""
    _check_vllm_dir()
    out = {}
    if VLLM_MODEL_DIR.is_dir():
        skip = set(VLLM_SLOTS.values())
        for e in VLLM_MODEL_DIR.iterdir():
            try:
                if e.is_symlink() and e.name not in skip:
                    out[str(e.resolve())] = e.name
            except (OSError, RuntimeError) as error:   # RuntimeError: a loop (Python < 3.13)
                warn_occasionally(logger, "Cannot follow the vLLM model entry %s (%s)",
                                  e.name, type(error).__name__)
    return out


def _scan_local_models() -> Dict:
    registered = _registered_targets()
    skipped: List[Dict] = []
    models = discover_local_models([MODELS_ROOT, CHECKPOINTS_ROOT], skipped)
    for m in models:
        path = Path(m["path"]).resolve()
        m["registered_as"] = registered.get(str(path))
        unseen = m["registerable"] and not path.is_relative_to(VLLM_MODEL_DIR.resolve())
        m["warning"] = _not_mounted_message(path) if unseen else None
    return {"roots": [str(MODELS_ROOT), str(CHECKPOINTS_ROOT)], "models": models,
            "skipped": skipped}


@router.get("/models/local")
async def list_local_models() -> Dict:
    """Models already on disk under the models and checkpoints roots.

    Rescanned on every call, so models copied onto the host out of band show up
    without restarting anything. POST /models/local/register only links an
    HF-format one into VLLM_MODEL_DIR: the vLLM containers cannot load a model
    from outside that directory, so it has to be moved under it first.

    ``skipped`` lists folders that could not be read (``name``: the root's
    last component and the path below it, ``reason``: fixed text); the rest is
    listed. 503 ``VLLM_DIR_UNREADABLE`` when the vLLM model folder cannot be
    read, as which models are registered is then unknown.

    The scan sizes every model directory with an rglob, which on a large model
    store takes long enough to stall the event loop, so it runs in a thread.
    """
    return await asyncio.to_thread(_scan_local_models)


class RegisterRequest(BaseModel):
    path: str = Field(max_length=limits.MAX_PATH)
    name: str = Field(max_length=limits.MAX_FILE_NAME_BYTES)


def _valid_local_name(name: str) -> bool:
    # In bytes too: a longer name raises OSError from every Path call on it.
    return (bool(name.strip()) and "/" not in name and "\\" not in name
            and ".." not in name and not name.startswith(".")
            and len(name.encode("utf-8", "replace")) <= limits.MAX_FILE_NAME_BYTES)


_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def _valid_repo_id(repo_id: str) -> bool:
    """Hugging Face ``owner/name``: no leading slash, no ``..``, nothing else."""
    return bool(_REPO_ID_RE.fullmatch(repo_id)) and ".." not in repo_id


@router.post("/models/local/register")
async def register_local_model(req: RegisterRequest) -> Dict:
    """Link an on-disk HF-format model into VLLM_MODEL_DIR as ``name``.

    The entry is an absolute symlink to the original directory: no copy, no
    download. The vLLM containers do not mount that directory, so the answer
    carries a ``warning`` and POST /models/vllm/activate refuses the entry.
    """
    name = req.name.strip()
    if not _valid_local_name(name) or name in VLLM_SLOTS.values():
        raise HTTPException(status_code=400, detail="Invalid name")
    if _is_downloading(name):
        # Also while a download's start checks the free space: it would write
        # through the new link into the registered model.
        raise HTTPException(status_code=409, detail=f"{name} is being downloaded")

    try:
        src = Path(req.path).resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise HTTPException(status_code=404, detail=f"Not found: {req.path}")
    except RuntimeError:            # a loop of links (Python < 3.13)
        raise HTTPException(status_code=400, detail=f"The path {SKIP_LOOP}")
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise HTTPException(status_code=400, detail=f"The path {SKIP_LOOP}")
        if e.errno == errno.ENAMETOOLONG:   # no such path can exist
            raise HTTPException(status_code=404, detail=f"Not found: {req.path}")
        logger.warning("Register: cannot read %s (%s: %s)", req.path, type(e).__name__, e)
        raise unavailable(MODEL_FOLDER_UNREADABLE)
    roots = [r.resolve() for r in (MODELS_ROOT, CHECKPOINTS_ROOT) if r.exists()]
    if not any(src.is_relative_to(r) and src != r for r in roots):
        raise HTTPException(status_code=400,
                            detail="Path must be under the models or checkpoints root")
    if VLLM_MODEL_DIR.exists() and src.is_relative_to(VLLM_MODEL_DIR.resolve()):
        raise HTTPException(status_code=400, detail="Already in the vLLM model directory")
    if src.is_dir():
        # A folder that cannot be listed is not "not a model": say why.
        try:
            next(src.iterdir(), None)
        except OSError as e:
            logger.warning("Register: cannot list %s (%s: %s)", src, type(e).__name__, e)
            raise unavailable(MODEL_FOLDER_UNREADABLE)
    if not src.is_dir() or _model_format(src) != "hf":
        raise HTTPException(status_code=400,
                            detail="Not an HF-format model directory (no config.json)")

    _check_vllm_dir()
    link = VLLM_MODEL_DIR / name
    if link.exists() or link.is_symlink():
        logger.info("Register refused: %s already exists", link)
        raise HTTPException(status_code=409, detail=f"{name} already exists in the vLLM model directory")
    try:
        VLLM_MODEL_DIR.mkdir(parents=True, exist_ok=True)
        link.symlink_to(src, target_is_directory=True)
    except OSError:
        logger.exception("Registering model %s: symlink failed", name)
        raise HTTPException(status_code=500, detail="Symlink failed; see the loadout-manager log")
    # Always outside VLLM_MODEL_DIR: a source inside it was refused above.
    return {"status": "registered", "name": name, "path": str(src),
            "warning": _not_mounted_message(src)}


def _running_vllm_endpoints() -> List[str]:
    """vLLM services of the active profile, from the loadout state's running_services.

    VLLM_URLS (config.py) is the service -> internal URL map. The state lives in
    main.py, which imports this module, so it is read lazily.
    """
    try:
        from main import state
    except ImportError:
        from ..main import state
    return [s for s in state.get("running_services") or [] if s in VLLM_URLS]


async def _fetch_vllm_models(name: str) -> Dict:
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.get(f"{VLLM_URLS[name]}/v1/models")
        response.raise_for_status()
        return response.json()


@router.get("/models/vllm/models")
async def list_vllm_models(endpoint: Optional[str] = None) -> Dict:
    """List models served by vLLM.

    With ``endpoint`` (a VLLM_URLS key) only that service is queried. Without it,
    every vLLM service in the active profile is queried and the results merged.
    503 (with a reason) when nothing is reachable.
    """
    if endpoint is not None:
        if endpoint not in VLLM_URLS:
            raise HTTPException(status_code=400, detail=f"Unknown endpoint: {endpoint}")
        targets = [endpoint]
    else:
        targets = _running_vllm_endpoints()
        if not targets:
            raise HTTPException(
                status_code=503,
                detail="No vLLM service is running in the active profile")

    models: List[Dict] = []
    errors: Dict[str, str] = {}
    for name in targets:
        try:
            data = await _fetch_vllm_models(name)
            models.extend({**m, "endpoint": name} for m in data.get("data", []))
        except Exception as e:
            logger.error("vLLM endpoint %s unreachable: %s: %s", name, type(e).__name__, e)
            errors[name] = type(e).__name__
    if len(errors) == len(targets):
        reason = "; ".join(f"{n}: {e}" for n, e in errors.items())
        raise HTTPException(status_code=503, detail=f"No vLLM endpoint reachable ({reason})")
    return {"object": "list", "data": models, "errors": errors}


# Written into a download's directory before the first file is fetched and
# removed when it finishes. A directory that still has it is a partial download
# (cancelled, failed, or cut off by a restart): not listed as a model, not
# activatable (#289).
DOWNLOADING_MARKER = ".downloading"


def _is_partial(d: Path) -> bool:
    try:
        return (d / DOWNLOADING_MARKER).exists()
    except OSError:
        return False


def _leaves_model_dir(link: Path) -> bool:
    """Whether an entry of VLLM_MODEL_DIR fails to resolve inside that directory.

    The vLLM containers see that directory only, as /models (compose.inference.yml;
    #84's mounts are held back until a planned window). So it is resolved as they
    would, one component at a time: an absolute target, as a registered model has,
    or a ``..`` above the directory leads nowhere there, even if it comes back in."""
    pending = list(link.relative_to(VLLM_MODEL_DIR).parts)
    inside: List[str] = []              # resolved components below /models
    followed = 0
    while pending:
        part = pending.pop(0)
        if part == "..":
            if not inside:
                return True
            inside.pop()
            continue
        path = VLLM_MODEL_DIR.joinpath(*inside, part)
        if not path.is_symlink():
            inside.append(part)
            continue
        followed += 1
        target = os.readlink(path)
        if os.path.isabs(target) or followed > 40:
            return True
        pending[:0] = Path(target).parts
    return False


def _not_mounted_message(model: Path) -> str:
    """For a model that _leaves_model_dir, or would once registered. The advice
    depends on where ``model`` really is. Names the mounted directory only, not
    the model's path (#364)."""
    mounted = VLLM_MODEL_DIR.as_posix()
    if model.resolve().is_relative_to(VLLM_MODEL_DIR.resolve()):
        advice = ("Its files are already there, but a link on the way to them is absolute "
                  "or leads out of the directory: replace it with a relative link that "
                  "stays inside, or with a real folder, then load it")
    else:
        advice = (f"Remove the link to it first, if there is one (a registered model is a "
                  f"link), then move the model folder under {mounted} and load it")
    return f"vLLM cannot load this model: the vLLM containers mount only {mounted}. {advice}"


def _slot_problem(link: Path) -> Optional[str]:
    """Why vLLM would find no model behind a slot link; None when it would.
    Raises OSError when that cannot be told."""
    try:
        if not stat.S_ISDIR(os.stat(link).st_mode):
            return "is not a directory"
    except FileNotFoundError:
        return ("points to a directory that does not exist" if link.is_symlink()
                else "does not exist")
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            return "does not lead to a directory"
        raise
    if _leaves_model_dir(link):
        return (f"leads outside {VLLM_MODEL_DIR.as_posix()}, which the vLLM container does "
                f"not see; copy the model there")
    names = os.listdir(link)
    if DOWNLOADING_MARKER in names:
        return "points to an incomplete download"
    # params.json: Mistral's own format, which vLLM reads too.
    if "config.json" not in names and "params.json" not in names:
        return "points to a directory without a model (no config.json)"
    return None


def slot_warnings(services: List[str]) -> List[str]:
    """Why vLLM services among `services` would find no model to load: one line per
    service whose slot link does not lead to a model. A loadout is started anyway
    (the switch reports success once the container runs, and vLLM then exits and
    restarts), so this is said beforehand.

    What cannot be read is unknown, not missing: no warning. Never raises."""
    warnings = []
    try:
        if not VLLM_MODEL_DIR.is_dir():
            return []
    except OSError:
        return []
    for slot, service in SLOT_TO_SERVICE.items():
        if service not in services:
            continue
        try:
            why = _slot_problem(VLLM_MODEL_DIR / VLLM_SLOTS[slot])
        except OSError as e:
            warn_occasionally(logger, "Cannot check the vLLM %s slot (%s)", slot,
                              type(e).__name__)
            continue
        if why:
            warnings.append(f"{service} has no model to load: the slot link "
                            f"'{VLLM_SLOTS[slot]}' {why}. Set slot {slot} under "
                            f"Resources > Models")
    return warnings


def _marker_repo_id(d: Path) -> Optional[str]:
    """The repo a partial download came from, as written in its marker; None when
    the marker cannot be read or does not hold a repo id."""
    try:
        repo_id = (d / DOWNLOADING_MARKER).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return repo_id if _valid_repo_id(repo_id) else None


# A download's own files in its directory, which are no part of the model.
_BOOKKEEPING = (DOWNLOADING_MARKER, hf_download.RECORD_NAME)


def _holds_nothing(d: Path) -> bool:
    """Empty, or nothing but the download's own files: a download into it can
    mix nothing up or overwrite anything, whatever the repo."""
    return all(f.name in _BOOKKEEPING for f in d.iterdir())


def _downloaded_bytes(d: Path) -> int:
    """Bytes of files under ``d``, partial ones included. Raises OSError when
    ``d`` cannot be read all through, so that it is not taken for empty."""
    def fail(error: OSError):
        raise error
    total = 0
    for root, _dirs, names in os.walk(d, onerror=fail):
        for name in names:
            if name not in _BOOKKEEPING:
                found = os.lstat(os.path.join(root, name))
                if stat.S_ISREG(found.st_mode):
                    total += found.st_size
    return total


def _lacks_weights(d: Path) -> bool:
    """No weight file anywhere under ``d``, as a download of a GGUF-only repo used
    to leave it (config and readme, no model). A folder that cannot be read all
    through is not said to lack them."""
    def fail(error: OSError):
        raise error
    try:
        return not any(hf_download.is_weights(name)
                       for _root, _dirs, names in os.walk(d, onerror=fail) for name in names)
    except OSError:
        return False


NO_WEIGHTS = ("No model weights that vLLM can load are in this folder (GGUF files are not "
              "served here). If you are still copying the model in, wait until the copy has "
              "finished and press Rescan. If not, download the safetensors repo of the model "
              "under this name, or remove the folder on the workstation")


def _entry_problem(entry: Path) -> Optional[str]:
    """Why an entry of VLLM_MODEL_DIR cannot be listed (a SKIP_* text), or None.
    None too for one that is not a folder, or is gone: those are not listed and
    not reported."""
    try:
        found = os.stat(entry)
    except FileNotFoundError:
        return SKIP_BROKEN if entry.is_symlink() else None
    except OSError as e:
        if e.errno == errno.ELOOP:
            return SKIP_LOOP
        if e.errno == errno.ENOTDIR:        # a link through a file
            return SKIP_BROKEN
        warn_occasionally(logger, "The vLLM model list leaves out %s, it cannot be read (%s)",
                          entry.name, type(e).__name__)
        return SKIP_UNREADABLE
    if not stat.S_ISDIR(found.st_mode):
        return None
    try:
        next(entry.iterdir(), None)                     # read permission
        os.lstat(entry / DOWNLOADING_MARKER)            # search permission
    except FileNotFoundError:
        pass
    except OSError as e:
        warn_occasionally(logger, "The vLLM model list leaves out %s, it cannot be read (%s)",
                          entry.name, type(e).__name__)
        return SKIP_UNREADABLE
    return None


def _vllm_entry(entry: Path) -> Optional[tuple]:
    """(list name, row) for an entry of VLLM_MODEL_DIR, list name being models,
    not_ready, incomplete or skipped; None for one that is not listed."""
    problem = _entry_problem(entry)
    if problem:
        return "skipped", {"name": entry.name, "reason": problem}
    if not entry.is_dir():
        return None
    if not entry.is_symlink() and _is_partial(entry):
        return "incomplete", {"name": entry.name, "repo_id": _marker_repo_id(entry),
                              "size_gb": _dir_size_gb(entry)}
    # A symlink here is a model registered from elsewhere on disk
    # (POST /models/local/register); size it at its target.
    registered = entry.is_symlink()
    target = entry.resolve() if registered else entry
    if not registered and _lacks_weights(entry):
        return "not_ready", {"name": entry.name, "size_gb": _dir_size_gb(entry),
                             "reason": NO_WEIGHTS}
    return "models", {
        "name": entry.name,
        "size_gb": _dir_size_gb(target),
        "registered_from": str(target) if registered else None,
        "warning": _not_mounted_message(entry) if _leaves_model_dir(entry) else None,
    }


def _scan_vllm_local() -> Dict:
    skip = set(VLLM_SLOTS.values())  # {"current", "current-b", "large"}
    lists: Dict[str, List[Dict]] = {"models": [], "not_ready": [], "incomplete": [],
                                    "skipped": []}

    _check_vllm_dir()
    try:
        entries = sorted(VLLM_MODEL_DIR.iterdir()) if VLLM_MODEL_DIR.exists() else []
    except OSError as e:
        raise _vllm_dir_unavailable(e)
    for entry in entries:
        if entry.name in skip or entry.name.startswith("."):
            continue
        try:
            listed = _vllm_entry(entry)
        except (OSError, RuntimeError) as e:     # RuntimeError: a loop (Python < 3.13)
            warn_occasionally(logger, "The vLLM model list leaves out %s (%s)",
                              entry.name, type(e).__name__)
            listed = "skipped", {"name": entry.name, "reason": SKIP_UNREADABLE}
        if listed:
            lists[listed[0]].append(listed[1])
    models, not_ready = lists["models"], lists["not_ready"]
    incomplete_downloads = lists["incomplete"]
    incomplete = [d["name"] for d in incomplete_downloads]

    slots = {}
    for slot, link_name in VLLM_SLOTS.items():
        link = VLLM_MODEL_DIR / link_name
        try:
            target = link.resolve()
            slots[slot] = target.name if target.exists() else None
        except Exception as e:
            warn_occasionally(logger, "Cannot resolve the vLLM %s slot, shown as empty (%s)",
                              slot, type(e).__name__)
            slots[slot] = None

    return {"models": models, "not_ready": not_ready, "slots": slots, "incomplete": incomplete,
            "incomplete_downloads": incomplete_downloads, "skipped": lists["skipped"]}


@router.get("/models/vllm/local")
async def list_vllm_local() -> Dict:
    """List model directories in /data/models/vllm and current slot assignments.
    ``models`` are the ones to load; ``not_ready`` are folders without weights and
    ``incomplete`` the unfinished downloads. ``skipped`` are entries that cannot
    be listed (``name`` and a fixed ``reason``: a link loop, a broken link, an
    unreadable folder); the cause is in the log. 503 ``VLLM_DIR_UNREADABLE``
    when the folder itself cannot be read.

    Sized with an rglob per model, so the scan runs in a thread (see
    list_local_models)."""
    return await asyncio.to_thread(_scan_vllm_local)


class ActivateRequest(BaseModel):
    slot: str = Field(max_length=limits.MAX_ID)
    model: str = Field(max_length=limits.MAX_FILE_NAME_BYTES)


@router.post("/models/vllm/activate")
async def activate_vllm_model(req: ActivateRequest) -> Dict:
    """Point a vLLM slot symlink at a model directory in VLLM_MODEL_DIR.

    409 for an entry that leads out of it (a registered model), or that cannot
    be read (listed under ``skipped``): the vLLM container would find nothing
    there, so the slot is left as it is. 503 when the vLLM model folder cannot
    be read."""
    if req.slot not in VLLM_SLOTS:
        raise HTTPException(status_code=400, detail=f"Unknown slot: {req.slot}")
    _check_vllm_dir()

    target = VLLM_MODEL_DIR / req.model
    if (not _valid_local_name(req.model) or req.model in VLLM_SLOTS.values()
            or not target.is_dir()):
        raise HTTPException(status_code=404, detail=f"Model directory not found: {req.model}")
    # One that GET /models/vllm/local lists under ``skipped``: vLLM could not
    # read it either.
    problem = _entry_problem(target)
    if problem:
        raise HTTPException(status_code=409, detail=(
            f"{req.model} {problem}. The slot is left as it is"))
    # A finished model being overwritten has no marker until the repo answered.
    if _is_downloading(req.model):
        raise HTTPException(status_code=409, detail=f"{req.model} is being downloaded")
    if _is_partial(target):
        raise HTTPException(status_code=409, detail=(
            f"{req.model} is an incomplete download; download it again first"))
    if _leaves_model_dir(target):
        raise HTTPException(status_code=409, detail=_not_mounted_message(target))

    link = VLLM_MODEL_DIR / VLLM_SLOTS[req.slot]
    tmp = link.parent / f".{link.name}.tmp"
    try:
        if tmp.exists() or tmp.is_symlink():
            tmp.unlink()
        # Relative target (basename only): the symlink lives in the same dir as the
        # model, so it resolves both on the host AND inside the vLLM container, which
        # mounts this dir at /models. An absolute target breaks inside the container.
        tmp.symlink_to(target.name)
        os.replace(tmp, link)
    except Exception:
        logger.exception("Updating the model symlink failed")
        raise HTTPException(status_code=500, detail="Symlink update failed; see the loadout-manager log")

    return {"slot": req.slot, "model": req.model, "status": "active"}


# Incomplete downloads being deleted right now; a download may not start into one.
_deleting: set = set()
# local_name of a download whose start is checking the free space (the repo
# is listed then), or None.
_starting: Optional[str] = None


def _is_downloading(name: str) -> bool:
    return (_starting == name
            or (_download_state.get("status") in ("running", "cancelling")
                and _download_state.get("local_name") == name))


def _container_serving(name: str) -> Optional[str]:
    """Name of a running container whose command serves /models/<name> (the
    huihui vLLM services name a model directory instead of a slot link), or None.
    Raises when Docker cannot be asked."""
    client = services_api.get_client()
    path = f"/models/{name}"
    for c in client.containers.list():           # running only
        for arg in (c.attrs or {}).get("Args") or []:
            arg = arg.removeprefix("--model=")
            if arg == path or arg.startswith(path + "/"):
                return (c.name or "").lstrip("/")
    return None


def _delete_partial(d: Path) -> None:
    """Remove a partial download, its marker last: if this fails halfway, what is
    left must still count as incomplete, not show up as a model."""
    for child in d.iterdir():
        if child.name == DOWNLOADING_MARKER:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    (d / DOWNLOADING_MARKER).unlink(missing_ok=True)
    d.rmdir()


def _empty_file(path: Path) -> bool:
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(found.st_mode) and found.st_size == 0


def _paths_of(d: Path, rf) -> List[Path]:
    """What fetching ``rf`` into ``d`` can create there: the folders below ``d``
    that it is in, its partial file and the file itself."""
    target = d.joinpath(*PurePosixPath(rf.path).parts)
    above = [d / q for q in list(target.relative_to(d).parents)[:-1]]
    return [*above, hf_download.part_path(target), target]


def _fetch_noting_made(fetch, d: Path, rf, made: List[Path]) -> None:
    """Run ``fetch()``, the fetch of ``rf`` into ``d``, and add to ``made`` what
    it created there: the paths of _paths_of that were not there before. Done
    also when it raises (a cancel), so that the clean-up knows what this run
    wrote and leaves alone what someone else put in with the same name."""
    there = {p for p in _paths_of(d, rf) if os.path.lexists(p)}
    try:
        fetch()
    finally:
        made.extend(p for p in _paths_of(d, rf) if p not in there and p not in made)


def _remove_new_folder(d: Path, repo_id: str, made=()) -> bool:
    """Remove the folder ``d`` that a download made and downloaded nothing into,
    removing only what the download wrote: of ``made`` (paths that this run
    created in ``d``, see _fetch_noting_made), the empty files (partial ones,
    and finished empty ones like an empty __init__.py) and the empty folders,
    then its bookkeeping files, the marker last, and then the folder with
    rmdir. Anything else in it, also an empty file or folder with the name of
    one of the repo's and what is copied in while this runs, stays: rmdir fails
    then, the marker is written back so that the folder is still an incomplete
    download (never a model), and False is returned. Raises OSError when
    something cannot be removed (FileNotFoundError when ``d`` is not there)."""
    for path in sorted(made, key=lambda p: len(p.parts), reverse=True):   # deepest first
        above = list(path.relative_to(d).parents)[:-1]          # below d only
        if path.is_symlink() or any((d / q).is_symlink() for q in above):
            continue                    # not this download's file or folder
        if _empty_file(path):
            path.unlink()
        elif path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass                    # not empty, or gone: the last rmdir tells
    hf_download.forget_record(d)
    marker = d / DOWNLOADING_MARKER
    try:
        marker.unlink()
        had_marker = True
    except FileNotFoundError:
        had_marker = False
    try:
        d.rmdir()
    except OSError as e:
        if had_marker:
            marker.write_text(repo_id + "\n")
        if e.errno in (errno.ENOTEMPTY, errno.EEXIST):
            return False
        raise
    return True


# Why a download that did not finish left its folder; {name} is the local name.
LEFT_OTHER_FILES = ("The folder {name} is kept: it holds files that this download did not "
                    "write. It is listed under Incomplete downloads, where Delete removes "
                    "those files too, so move them out first if you want to keep them")
LEFT_WAS_THERE = ("The folder {name} was there before this download and is left as it was. "
                  "It is listed under Incomplete downloads, where Delete removes everything "
                  "in it, also files that this download did not write")
LEFT_NOT_REMOVED = ("The folder {name} could not be removed (the details are in the "
                    "loadout-manager log); it is listed under Incomplete downloads")


@router.delete("/models/vllm/incomplete/{name}")
async def delete_incomplete_download(name: str) -> Dict:
    """Delete a partial download from the vLLM model directory (#398). Only a
    directory with the .downloading marker: finished and registered models are
    never removed here. 409 while it is being downloaded or a slot or a running
    server uses it. 503 when the vLLM model folder cannot be read."""
    _check_vllm_dir()
    d = VLLM_MODEL_DIR / name
    if (not _valid_local_name(name) or name in VLLM_SLOTS.values()
            or d.is_symlink() or not d.is_dir()):
        raise HTTPException(status_code=404, detail=f"Model directory not found: {name}")
    if not _is_partial(d):
        raise HTTPException(status_code=409, detail=f"{name} is not an incomplete download")
    if _is_downloading(name):
        raise HTTPException(status_code=409,
                            detail=f"{name} is being downloaded; cancel the download first")

    target = d.resolve()
    for slot, link_name in VLLM_SLOTS.items():
        link = VLLM_MODEL_DIR / link_name
        if link.is_symlink() and link.resolve().is_relative_to(target):
            raise HTTPException(status_code=409, detail=(
                f"The {slot} slot points at {name}; load another model into that slot first"))
    if name in _deleting:
        raise HTTPException(status_code=409, detail=f"{name} is already being deleted")
    # Claimed before the first await, so no download can start into it meanwhile.
    _deleting.add(name)
    try:
        try:
            server = await asyncio.to_thread(_container_serving, name)
        except Exception:
            logger.exception("Cannot list running containers; refusing to delete model %s", name)
            raise HTTPException(
                status_code=503,
                detail="Cannot check what running containers serve, refusing to delete")
        if server:
            raise HTTPException(status_code=409, detail=f"{server} serves {name}; stop it first")
        try:
            await asyncio.to_thread(_delete_partial, d)
        except OSError:
            logger.exception("Deleting incomplete download %s failed", name)
            raise HTTPException(status_code=500,
                                detail="Cannot delete the download; see the loadout-manager log")
    finally:
        _deleting.discard(name)
    _forget_ended_download(name)
    log_event("model", f"deleted incomplete download {name}")
    return {"status": "deleted", "name": name}


def _forget_ended_download(name: str) -> None:
    """Drop the status of a cancelled or failed download into ``name``: what it
    says is kept has been deleted."""
    with _download_lock:
        if (_download_state.get("local_name") == name
                and _download_state.get("status") in ("cancelled", "error")):
            _download_state.clear()


def _leave_cancelled(dest: Path, repo_id: str, created: bool, made=()) -> Dict:
    """What a cancelled download leaves: what an interrupted one does (marker,
    finished files, the partial one), so that the same download carries on from
    there. Only a folder this run made with nothing downloaded into it goes,
    with what this run made in it (``made``), and only when nothing else is
    in it either (see _remove_new_folder).
    Returns the status fields ``unfinished``, ``kept_bytes`` and
    ``folder_note`` (why a folder made by this run is kept, or None). Never
    raises for a file system error: the download must still end."""
    try:
        kept: Optional[int] = _downloaded_bytes(dest)
    except OSError as e:
        logger.warning("Cannot size what the cancelled download of %s left in %s (%s)",
                       repo_id, dest, type(e).__name__)
        kept = None
    note = None
    if created and kept == 0 and not dest.is_symlink():
        try:
            if not _remove_new_folder(dest, repo_id, made):
                note = LEFT_OTHER_FILES.format(name=dest.name)
        except OSError as e:
            # It keeps its marker, so it is listed and can be deleted there.
            logger.warning("Download of %s cancelled, but the empty folder %s could not be "
                           "removed: %s", repo_id, dest, e)
            note = LEFT_NOT_REMOVED.format(name=dest.name)
    unfinished = _is_partial(dest)
    return {"unfinished": unfinished, "kept_bytes": kept if unfinished else None,
            "folder_note": note if unfinished else None}


def _leave_failed(dest: Path, repo_id: str, created: bool) -> Optional[str]:
    """Clean up after a download that failed before the repo was listed (so
    nothing was fetched): a folder this run made goes while it holds nothing
    but the download's own files. Returns why the folder is left, for the
    error message, or None (removed, or never made). Never raises."""
    if dest.is_symlink():
        return None                     # swapped for a link meanwhile: not ours
    if not created:
        # Said only for one listed under Incomplete downloads, whose Delete
        # removes all of it; any other is not touched and not offered for removal.
        return LEFT_WAS_THERE.format(name=dest.name) if _is_partial(dest) else None
    # No empty "incomplete" entry for a typo.
    try:
        if _holds_nothing(dest) and _remove_new_folder(dest, repo_id):
            return None
        return LEFT_OTHER_FILES.format(name=dest.name)
    except FileNotFoundError:
        return None                     # never made (mkdir failed), or gone already
    except OSError as error:
        logger.warning("Download of %s failed, and the empty folder %s could "
                       "not be removed: %s", repo_id, dest, error)
        return LEFT_NOT_REMOVED.format(name=dest.name)


def _folder_notes(repo_id: str, removed: List[str], unlisted: List[str]) -> List[str]:
    """What a finished download says about files the repo does not list."""
    def named(paths: List[str]) -> str:
        more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
        return ", ".join(paths[:5]) + more

    notes = []
    if removed:
        notes.append(f"Removed what an earlier try had downloaded and {repo_id} no longer "
                     f"has: {named(removed)}.")
    if unlisted:
        notes.append(f"The folder also holds weight or index files that {repo_id} does not "
                     f"list, left as they are: {named(unlisted)}. Check them before you load "
                     "the model.")
    return notes


class DownloadRequest(BaseModel):
    repo_id: str = Field(max_length=limits.MAX_REPO_ID)
    local_name: str = Field(max_length=limits.MAX_FILE_NAME_BYTES)
    # Download into a directory that already holds a finished model (#398).
    overwrite: bool = False


def _refuse_unusable_target(dest: Path, local_name: str, repo_id: str,
                            overwrite: bool) -> None:
    """409 when ``dest`` may not be downloaded into: a link (a registered
    model, written through), a name being deleted, a file, a folder that
    cannot be read, another repo's incomplete download, or a finished model
    without ``overwrite``."""
    if dest.is_symlink():
        raise HTTPException(status_code=409,
                            detail=f"{local_name} is already a link; pick another name")
    if local_name in _deleting:
        raise HTTPException(status_code=409, detail=f"{local_name} is being deleted")
    if dest.exists():
        if not dest.is_dir():
            raise HTTPException(status_code=409,
                                detail=f"{local_name} is a file; pick another name")
        # Listed under ``skipped``: what is in it cannot be told (it was a 500).
        problem = _entry_problem(dest)
        if problem:
            raise HTTPException(status_code=409, detail=(
                f"{local_name} {problem}. Nothing can be downloaded into it until it "
                "can be read; or pick another name"))
        if not _holds_nothing(dest):
            if _is_partial(dest):
                # overwrite does not apply: two repos' files would be mixed.
                if _marker_repo_id(dest) != repo_id:
                    source = _marker_repo_id(dest) or "an unknown repo"
                    raise HTTPException(status_code=409, detail=(
                        f"{local_name} is an incomplete download of {source}; resume it "
                        "from that repo, delete it, or pick another name"))
            elif not overwrite:
                raise HTTPException(status_code=409, detail=(
                    f"{local_name} already exists in the vLLM model directory; send "
                    "overwrite: true to download into it, or pick another name"))


@router.post("/models/vllm/download")
async def download_vllm_model(req: DownloadRequest) -> Dict:
    """Download a HuggingFace model into /data/models/vllm/<local_name>.

    Runs in a thread; GET .../download/status reports its progress and
    POST .../download/cancel stops it (#361). A repo whose weights are only GGUF
    files is a 400, as they are not downloaded. A name that already holds a model
    is a 409 unless ``overwrite`` is set; an incomplete download is resumed by
    the repo it came from only (#398).

    A resume takes the repo as it is now: a finished file is kept when its hash
    still matches and fetched again when not, and one that an earlier try wrote
    and the repo no longer has is removed once the download completes. It ends
    in an error, with everything left as it was, when weights in the folder are
    gone from the repo and the repo has no weight files, or a weight index that
    names shards it does not list.

    Before the start the repo is listed and the size still to fetch (files
    already there and partial files count as fetched) is compared with the free
    space on the model disk: 507 when it lacks the size plus a margin. A listing
    the Hub refuses or fails is refused with its reason: 404 (the Hub's 401,
    403 or 404), 503 (its 429) or 502. When the Hub does not answer in time, or
    the free space cannot be read, the download starts anyway and ``warnings``
    (in the answer and the status) says the check was skipped."""
    global _download_cancel, _starting
    if _starting is not None or _download_state.get("status") in ("running", "cancelling"):
        raise HTTPException(status_code=409, detail="A download is already in progress")

    repo_id = req.repo_id.strip()
    if not _valid_repo_id(repo_id):
        raise HTTPException(status_code=400,
                            detail="Invalid repo_id (expected owner/name)")

    # Same rules as register/activate, plus: never a slot link name, and never a
    # name that is already a symlink. The download writes THROUGH a symlink,
    # so a registered model's name (or a slot's) would be overwritten in place.
    local_name = req.local_name.strip()
    if not _valid_local_name(local_name) or local_name in VLLM_SLOTS.values():
        raise HTTPException(status_code=400, detail="Invalid local_name")
    dest = VLLM_MODEL_DIR / local_name
    _check_vllm_dir()
    _refuse_unusable_target(dest, local_name, repo_id, req.overwrite)

    # Claimed before the first await: no second download, and no delete of
    # this name, while the repo is listed for the free space check.
    _starting = local_name
    try:
        prelisted, warnings = await _check_space_before_start(repo_id, dest)
        # The check awaited (up to LIST_TIMEOUT): the name may have changed
        # meanwhile, e.g. a model registered under it is a link now.
        _refuse_unusable_target(dest, local_name, repo_id, req.overwrite)
    finally:
        _starting = None

    # A cancel keeps what is downloaded. A folder that was there before may
    # hold a model this download replaces files of; the status says which, so
    # that the UI can ask truthfully.
    created = not dest.exists()
    cancel = Event()
    with _download_lock:
        _download_cancel = cancel
        _download_state.clear()
        _download_state.update({
            "status": "running",
            "repo_id": repo_id,
            "local_name": local_name,
            "new_folder": created,
            "phase": "listing",
            "bytes_done": 0,
            "bytes_total": None,
            "percent": None,
            "files_done": 0,
            "files_total": None,
            "current_file": None,
            "files": [],
            "warnings": list(warnings),
        })

    def _end_cancelled():
        left = _leave_cancelled(dest, repo_id, created, made)
        with _download_lock:
            _download_state.update(left)
        _finish("cancelled")
        log_event("model", f"download of {repo_id} cancelled"
                  + (f"; the unfinished model is kept as {local_name}"
                     if left["unfinished"] else "")
                  + (f". {left['folder_note']}" if left["folder_note"] else ""))

    made: List[Path] = []       # what this run created in dest

    def _run():
        listed = False
        files = prelisted
        try:
            dest.mkdir(parents=True, exist_ok=True)
            # A new directory is marked at once. An existing one only once the
            # repo has answered: a mistyped or refused repo id must not leave a
            # finished model marked incomplete (#398).
            if created:
                (dest / DOWNLOADING_MARKER).write_text(repo_id + "\n")
            token = _hf_token()
            if files is None:
                # The list could not be had before the start: check the
                # space now, before anything is written. A cancel ends the
                # listing at once, and so does its time limit.
                files = hf_download.list_files(repo_id, token, cancel=cancel,
                                               timeout=WORKER_LIST_TIMEOUT)
                refusal, _ = _space_verdict(repo_id, files, dest)
                if refusal:
                    raise hf_download.DownloadError(refusal["message"])
            if not files:
                raise NoFiles(repo_id)
            if cancel.is_set():
                raise hf_download.Cancelled()
            if _is_partial(dest):
                # Before anything is fetched, so that nothing is overwritten.
                with hf_download.client(token) as http:
                    hf_download.check_resume(http, repo_id, files, dest, cancel)
            else:
                # A record without a marker is not from an unfinished download.
                hf_download.forget_record(dest)
            (dest / DOWNLOADING_MARKER).write_text(repo_id + "\n")
            listed = True
            _set_file_list(files)
            with hf_download.client(token) as http:
                for i, rf in enumerate(files):
                    if cancel.is_set():
                        raise hf_download.Cancelled()
                    with _download_lock:
                        _download_state["current_file"] = rf.path
                    _fetch_noting_made(
                        lambda rf=rf, i=i: hf_download.fetch_file(
                            http, repo_id, rf, dest, cancel,
                            lambda n: _file_progress(i, n)),
                        dest, rf, made)
                    _file_done(i)
            # Before the marker goes: if this fails, the folder stays incomplete.
            notes = _folder_notes(repo_id, *hf_download.tidy(dest, files))
            (dest / DOWNLOADING_MARKER).unlink(missing_ok=True)
            with _download_lock:
                _download_state["notes"] = notes
            _finish("done")
            log_event("model", " ".join([f"downloaded {repo_id} as {local_name}", *notes]))
        except hf_download.Cancelled:
            _end_cancelled()
        except Exception as e:
            if cancel.is_set():
                # Failed as the cancel came, or cut off by it: the user asked
                # for the end, and what is kept is as after any cancel.
                logger.warning("Download of %s ended with %s after it was cancelled",
                               repo_id, type(e).__name__)
                _end_cancelled()
                return
            logger.exception("Download of %s failed", repo_id)
            message = hf_download.describe_error(e)
            if not listed:
                # Once listed, the folder is a partial download kept to resume.
                note = _leave_failed(dest, repo_id, created)
                if note:
                    message = f"{message.rstrip('.')}. {note}"
            _finish("error", error=message)
            log_event("model", f"download of {repo_id} failed: {message}")

    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "repo_id": repo_id, "local_name": local_name,
            "new_folder": created, "warnings": list(warnings)}


class NoFiles(hf_download.DownloadError):
    """The Hub listed no file to download: an empty repo, or an answer without
    a file list (``{}``). Ending "done" would leave an empty model folder."""

    def __init__(self, repo_id: str):
        super().__init__(
            f"Hugging Face listed no files to download for {repo_id}: the repo has no "
            "files, or the Hub's answer had no file list. Check the repo id on "
            "huggingface.co and try again")


# How long the start waits for the Hub's file list before it starts without
# the free space check (the download then lists the repo itself, for up to
# WORKER_LIST_TIMEOUT, and can be cancelled meanwhile).
LIST_TIMEOUT = 30.0
WORKER_LIST_TIMEOUT = 120.0
# The listing ends itself at its time limit; the start does not wait for it
# longer than this beyond.
LIST_GRACE = 5.0
SPACE_UNKNOWN = ("The download size or the free disk space could not be determined, so "
                 "free space was not checked before the start")


def _space_verdict(repo_id: str, files, dest: Path):
    """(refusal, warning) for downloading ``files`` into ``dest``. ``refusal``
    is the 507 ``detail`` when the disk lacks the space plus a margin; ``warning``
    is set when the free space cannot be read. Never both."""
    needed = hf_download.bytes_to_fetch(files, dest)
    try:
        free = hf_download.free_bytes(dest)
    except OSError as e:
        logger.warning("Cannot read the free space for the download of %s (%s); not checked",
                       repo_id, type(e).__name__)
        return None, SPACE_UNKNOWN
    margin = hf_download.space_margin(needed)
    if needed == 0 or needed + margin <= free:
        return None, None
    gib = hf_download.gib
    return {"message": (f"Not enough free disk space to download {repo_id}: it needs "
                        f"{gib(needed + margin)} ({gib(needed)} of files plus a "
                        f"{gib(margin)} margin), and {gib(free)} is free on the model disk"),
            "code": "insufficient_storage",
            "needed_bytes": needed, "margin_bytes": margin, "free_bytes": free}, None


async def _check_space_before_start(repo_id: str, dest: Path):
    """List the repo and refuse it when it has no model to download, or no file
    at all (400), or its files do not fit on the disk (507). A definite error
    from the Hub is refused too, with its reason: 404 when the Hub refused the
    repo (401, 403, 404: it does not exist, or is gated or private), 503 for its
    429, 502 for any other status or an answer that is not a file list.
    Returns (files, warnings); files is None when the list could not be had in
    time or the network failed, and the download then starts unchecked (it
    lists the repo itself and reports any error with the status). 503 while
    docker/.env, which may hold the token, cannot be read."""
    token = _hf_token(strict=True)
    try:
        files = await asyncio.wait_for(
            asyncio.to_thread(hf_download.list_files, repo_id, token, timeout=LIST_TIMEOUT),
            LIST_TIMEOUT + LIST_GRACE)
    except hf_download.OnlyGguf:
        log_event("model", f"download of {repo_id} refused: it has its model only as GGUF files")
        raise HTTPException(status_code=400, detail=hf_download.OnlyGguf.MESSAGE)
    except hf_download.ListingFailed as e:
        code = e.status_code
        status = 404 if code in (401, 403, 404) else 503 if code == 429 else 502
        log_event("model", f"download of {repo_id} refused: {e}")
        raise HTTPException(status_code=status, detail=str(e))
    except hf_download.HubUnreachable as e:
        logger.warning("Cannot list %s before the download (%s); free space not checked",
                       repo_id, e)
        return None, [SPACE_UNKNOWN]
    except hf_download.DownloadError as e:      # a file name not safe to write
        log_event("model", f"download of {repo_id} refused: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:      # the network, a timeout: unknown, not a refusal
        logger.warning("Cannot list %s before the download (%s); free space not checked",
                       repo_id, type(e).__name__)
        return None, [SPACE_UNKNOWN]
    if not files:
        message = str(NoFiles(repo_id))
        log_event("model", f"download of {repo_id} refused: {message}")
        raise HTTPException(status_code=400, detail=message)
    refusal, warning = await asyncio.to_thread(_space_verdict, repo_id, files, dest)
    if refusal:
        log_event("model", f"download of {repo_id} refused: {refusal['message']}")
        raise HTTPException(status_code=507, detail=refusal)
    if warning:
        return files, [warning]
    return files, []


def _set_file_list(files) -> None:
    sizes = [f.size for f in files]
    with _download_lock:
        _download_state.update({
            "phase": "downloading",
            "files_total": len(files),
            "bytes_total": sum(sizes) if None not in sizes else None,
            "files": [{"path": f.path, "size": f.size, "bytes_done": 0, "done": False}
                      for f in files],
        })
        _update_percent()


def _update_percent() -> None:
    total = _download_state.get("bytes_total")
    _download_state["percent"] = (
        round(100.0 * _download_state["bytes_done"] / total, 1) if total else None)


def _file_progress(i: int, n: int) -> None:
    with _download_lock:
        entry = _download_state["files"][i]
        _download_state["bytes_done"] += n - entry["bytes_done"]
        entry["bytes_done"] = n
        _update_percent()


def _file_done(i: int) -> None:
    with _download_lock:
        _download_state["files"][i]["done"] = True
        _download_state["files_done"] += 1


def _finish(status: str, error: Optional[str] = None) -> None:
    with _download_lock:
        _download_state["status"] = status
        _download_state["current_file"] = None
        if status == "done":
            # Also when every file was empty (bytes_total 0, no percent so far).
            _download_state["percent"] = 100.0
        if error is not None:
            _download_state["error"] = error


@router.post("/models/vllm/download/cancel")
async def cancel_vllm_download() -> Dict:
    """Stop the running download. The worker stops within a fraction of a
    second, also while the Hub sends nothing or is still listing the files, and
    sets the status to ``cancelled``; poll the status to see it finish. A
    failure that comes with the cancel ends as ``cancelled`` too.

    What is downloaded stays, as after a failed download: the finished files,
    the partial one and the .downloading marker. The folder is listed in GET
    /models/vllm/local ``incomplete``, cannot be activated, is carried on by
    the same download (repo and name) and is removed with DELETE
    /models/vllm/incomplete/{name}. A folder this download made with nothing
    downloaded into it yet is removed, unless something else was put in it:
    then the status's ``folder_note`` says it is kept and why."""
    with _download_lock:
        if _download_state.get("status") not in ("running", "cancelling"):
            raise HTTPException(status_code=409, detail="No download is in progress")
        _download_state["status"] = "cancelling"
        _download_cancel.set()
        return {"status": "cancelling", "repo_id": _download_state.get("repo_id"),
                "local_name": _download_state.get("local_name")}


@router.get("/models/vllm/download/status")
async def vllm_download_status() -> Dict:
    """Return the current download state: ``status`` (running, cancelling,
    done, cancelled, error), byte and file totals with ``percent``, and per
    file ``bytes_done``. ``new_folder`` is true when this download made the
    model's folder. A cancelled one says whether the folder is now an incomplete
    download (``unfinished``) and how many bytes it holds (``kept_bytes``, null
    when nothing is left or it cannot be read). A finished one may carry
    ``notes`` about files in the folder that the repo does not list.
    ``bytes_total``/``percent`` are null until the file list is known. Deleting
    the incomplete download of a cancelled or failed one empties the state. It
    is in memory only; after a restart a cut-off download shows up in GET
    /models/vllm/local `incomplete` (its directory keeps the .downloading
    marker)."""
    with _download_lock:
        return copy.deepcopy(_download_state)
