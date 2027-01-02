"""First-boot wizard API endpoints."""

import base64
import ipaddress
import json
import logging
import os
import re
import subprocess
import secrets as pysecrets
import psutil
from pathlib import Path
from typing import Annotated, Dict, List, NamedTuple, Optional, Set
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
# pycryptodome: in the image for minio already, and listed in requirements.in
from Crypto.Protocol.DH import import_x25519_private_key
from pydantic import BaseModel, Field, ValidationError
import asyncio

try:
    from config import DATA_DIR, GENERATED_SECRETS, OPTIONAL_SECRETS, SECRET_HEX_BYTES, VLLM_URLS
except ImportError:
    from ..config import DATA_DIR, GENERATED_SECRETS, OPTIONAL_SECRETS, SECRET_HEX_BYTES, VLLM_URLS
from . import activation_gates, limits, nvml_thread, operations, optional_services, runtime, state_files
from .env_number import env_number
from .envfile import (EnvFileError, EnvPendingError, compose_value, control_character,
                      read_env, set_env_values)
from .errors import DISK_FULL_ADVICE, disk_full, read_env_or_503, unavailable
from .gpu import GATE_LIMIT, NOT_ANSWERING
from .jobs import MAX_DESCRIBE_LINES, Job, launch
from .llm_proxy import EMBED_SERVICES
from . import secrets as secrets_api  # owns COMPOSE_DIR and the compose invocation

router = APIRouter()
logger = logging.getLogger(__name__)

# docker/.env, bind-mounted read-write at /compose/.env (docker/compose.loadout.yml).
ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))
# Under /data/loadout-manager, the one data path compose.loadout.yml persists:
# /data itself is not mounted, so a flag written beside it was lost whenever the
# container was recreated and the wizard came back.
SETUP_COMPLETE_FLAG = DATA_DIR / "loadout-manager" / ".kovati-setup-complete"
# Where earlier versions wrote the flag. Still honoured (and copied to the
# persisted path on first sight) so an install that finished the wizard does
# not see it again after updating.
LEGACY_SETUP_COMPLETE_FLAG = DATA_DIR / ".kovati-setup-complete"
# Written by DELETE /setup/completion-flag: an explicit "run the wizard again"
# that stops the status being derived from the host's state (cleared by /complete).
# Same directory as the completion flag, for the same reason.
SETUP_RESET_FLAG = DATA_DIR / "loadout-manager" / ".kovati-setup-reset"
# The loadout manager's persisted state (main.py STATE_PATH, same env var).
STATE_PATH = Path(os.environ.get("LOADOUT_STATE_PATH", "/data/loadout-manager/state.json"))

GIB = 1024 ** 3     # the `_gb` fields below are binary, as in api/metrics.py (#722)


def _read_env() -> Dict[str, str]:
    """docker/.env; {} when there is none. When it cannot be read: a 503, or the
    409 that says how to restore it if an unfinished write is why."""
    return read_env_or_503(ENV_FILE)


def _missing_secrets(env: Dict[str, str]) -> List[str]:
    """Generated secrets a working host has to have and docker/.env lacks."""
    return [k for k in GENERATED_SECRETS if k not in OPTIONAL_SECRETS and not env.get(k)]


def _read_cpu_model() -> str:
    """Read CPU model name."""
    try:
        with open('/proc/cpuinfo') as f:
            for line in f:
                if line.startswith('model name'):
                    return line.split(':', 1)[1].strip()
    except OSError:
        pass
    return "Unknown CPU"


def _parse_nvlink_pairs(topo: str) -> List[List[int]]:
    """NVLink pairs from `nvidia-smi topo -m`: every NV# cell above the diagonal.

    The matrix header names the GPU columns (GPU0 GPU1 ...); each GPU row then
    has one cell per column, "X" on the diagonal (self) and NV<n> where the
    two GPUs are joined by n bonded NVLinks.
    """
    columns: List[int] = []
    pairs: List[List[int]] = []
    for line in topo.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        if not columns and tokens[0] == "GPU0":
            columns = [int(t[3:]) for t in tokens if re.fullmatch(r"GPU\d+", t)]
            continue
        m = re.fullmatch(r"GPU(\d+)", tokens[0])
        if not columns or not m:
            continue
        row = int(m.group(1))
        for col, cell in zip(columns, tokens[1:1 + len(columns)]):
            if re.fullmatch(r"NV\d+", cell) and row < col:
                pairs.append([row, col])
    return sorted(pairs)


def _detect_nvlink_pairs() -> List[List[int]]:
    """Detect NVLink connected GPU pairs ([], with a warning in the log, when
    nvidia-smi is unusable)."""
    try:
        result = subprocess.run(["nvidia-smi", "topo", "-m"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError) as e:  # ValueError: not text
        logger.warning("NVLink detection failed, reporting no NVLink: %s", e)
        return []
    if result.returncode != 0:
        logger.warning("NVLink detection failed, reporting no NVLink: nvidia-smi exit %s: %s",
                       result.returncode, (result.stderr or result.stdout or "").strip()[:200])
        return []
    return _parse_nvlink_pairs(result.stdout or "")


def _probe_gpus() -> tuple:
    """(gpus, total_vram_gb) from NVML. Blocking. nvmlShutdown runs even when a
    query fails, so a failed probe does not leave NVML initialised (#274).
    Raises NvmlNotAnswering when the driver hangs."""
    return nvml_thread.call(_probe_nvml, GATE_LIMIT)


def _probe_nvml() -> tuple:
    import pynvml
    pynvml.nvmlInit()
    try:
        gpus = []
        total_vram = 0
        for i in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):  # nvidia-ml-py < 12 returned bytes
                name = name.decode('utf-8', errors='ignore')
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_gb = mem.total / GIB
            total_vram += vram_gb
            gpus.append({
                "index": i,
                "name": name,
                "vram_gb": round(vram_gb, 1),
            })
        return gpus, total_vram
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception as e:  # must not replace the probe's result or error
            logger.warning("nvmlShutdown failed after the hardware probe: %s", e)


def _probe_blocking() -> Dict:
    """Body of POST /setup/probe: NVML, /proc, the disk and `nvidia-smi topo`
    (up to 10 s). Blocking; run in a worker thread (#274)."""
    gpus, total_vram = _probe_gpus()

    # os.cpu_count() counts logical CPUs (threads); the physical core count
    # comes from psutil (None where it cannot tell).
    threads = os.cpu_count() or 1
    cores = psutil.cpu_count(logical=False) or threads
    ram_gb = psutil.virtual_memory().total / GIB

    disk = operations.read_disk()   # not DATA_DIR: see operations.DATA_PROBE_PATHS

    return {
        "cpu": {
            "model": _read_cpu_model(),
            "cores": cores,
            "threads": threads,
            "ram_gb": round(ram_gb, 1),
        },
        "gpus": gpus,
        "nvlink_pairs": _detect_nvlink_pairs(),
        "total_vram_gb": round(total_vram, 1),
        "storage": {
            "data_path": str(DATA_DIR),
            "total_gb": round(disk["total"] / GIB, 1) if disk else None,
            "free_gb": round((disk["total"] - disk["used"]) / GIB, 1) if disk else None,
        }
    }


@router.post("/setup/probe")
async def probe_hardware() -> Dict:
    """Probe hardware and return configuration."""
    try:
        return await asyncio.to_thread(_probe_blocking)
    except nvml_thread.NvmlNotAnswering:
        logger.error("Hardware probe failed: %s", NOT_ANSWERING)
        raise HTTPException(status_code=503, detail=f"Hardware probe failed: {NOT_ANSWERING}")
    except Exception:
        logger.exception("Hardware probe failed")
        raise HTTPException(status_code=500, detail="Hardware probe failed; see the loadout-manager log")


_GpuPair = Annotated[List[int], Field(min_length=2, max_length=2)]


class HardwareReport(BaseModel):
    """What the recommendation reads of a POST /setup/probe answer; the wizard
    sends the whole answer back and the rest of it is ignored."""
    gpus: List[Dict] = Field(default_factory=list, max_length=limits.MAX_LIST_ITEMS)
    nvlink_pairs: List[_GpuPair] = Field(default_factory=list, max_length=limits.MAX_LIST_ITEMS)
    total_vram_gb: float = Field(0, ge=0, allow_inf_nan=False)


# The loadouts the wizard recommends, best first: inference-4gpu is the default
# stack (Qwen3.8-27B for every LLM client), then one NVLink pair.
RECOMMENDED_IN_ORDER = ("inference-4gpu", "inference-pair-a", "inference-pair-b")


class _Needs(NamedTuple):
    gpus: Set[int]              # every GPU that has to be visible
    exclusive: List[int]        # the GPUs vram_gb is spread over
    vram_gb: Optional[float]    # vram_required_gb; None when not declared
    no_model: List[str]         # its model servers, when DISABLED_SERVICES leaves none


def _loadout_needs() -> Dict[str, _Needs]:
    """What each built-in loadout needs, from profiles.yaml, as a switch would
    start it here: without the DISABLED_SERVICES ones, as activation checks it
    (main.validate_activation). A loadout whose entry cannot be read is left out."""
    disabled = optional_services.disabled_services_or_none(secrets_api.ENV_FILE)
    needs = {}
    for name, profile in runtime.load_profiles().items():
        try:
            skipped = optional_services.left_out(profile.get("services") or [], disabled)
            started = optional_services.without(profile, skipped)
            # As llm_proxy tells them apart: a vLLM server that is not the embedder.
            models = [s for s in profile.get("services") or []
                      if s in VLLM_URLS and s not in EMBED_SERVICES]
            left = models and {e["service"] for e in skipped}.issuperset(models)
            raw = started.get("vram_required_gb")
            needs[name] = _Needs(activation_gates.required_gpus(started),
                                 sorted({int(i) for i in started.get("exclusive_gpus") or []}),
                                 None if raw is None else float(raw),
                                 models if left else [])
        except (TypeError, ValueError, AttributeError, OverflowError) as e:
            logger.warning("Cannot tell what loadout %s needs: %s", name, e)
    return needs


def _reported_memory(gpus: List[Dict]) -> Dict[int, float]:
    """GPU index -> memory in GiB (`vram_gb`, as the probe sends it). The report
    comes from the client: an entry without a positive, finite number is left
    out, which means unknown."""
    memory = {}
    for gpu in gpus:
        index, vram = gpu.get("index"), gpu.get("vram_gb")
        if type(index) is int and type(vram) in (int, float) and 0 < vram < float("inf"):
            memory[index] = vram
    return memory


def _short_of_memory(needs: _Needs, memory: Dict[int, float]) -> Optional[Dict]:
    """The exclusive GPUs too small for the loadout, or None.

    profiles.yaml states vram_required_gb as a whole-card figure: an even share
    per exclusive GPU, less the driver reserve (activation_gates._gpu_needs).
    Here each card's total has to cover that share. It is per card because a
    tensor-parallel group needs its share on every one, so a large card does not
    make up for a small one.

    Stricter on purpose than the activation gate, which asks a vLLM card only
    for a share of its own size (utilization x card, plus whisper's fixed share
    where it runs), so it can pass cards too small for the model; vLLM then fails
    while loading it. A card of unknown size is not refused: nothing says it is
    too small."""
    if needs.vram_gb is None or needs.vram_gb <= 0 or not needs.exclusive:
        return None
    minimum = needs.vram_gb / len(needs.exclusive) - activation_gates.VRAM_RESERVE_GB_PER_GPU
    short = [{"gpu": i, "vram_gb": memory[i]}
             for i in needs.exclusive if i in memory and memory[i] < minimum]
    if not short:
        return None
    return {"required_gb": needs.vram_gb, "gpus": needs.exclusive,
            "min_per_gpu_gb": round(minimum, 2), "short": short}


def _memory_reason(name: str, entry: Dict) -> str:
    found = ", ".join(f"GPU {s['gpu']} has {s['vram_gb']:g}GiB" for s in entry["short"])
    return (f"{name} needs at least {entry['min_per_gpu_gb']:g}GiB on each of GPUs "
            f"{' '.join(map(str, entry['gpus']))} ({found})")


def _no_model_reason(name: str, servers: List[str]) -> str:
    return (f"{name} would start without its model ({', '.join(servers)} is listed in "
            f"DISABLED_SERVICES)")


@router.post("/setup/recommend")
async def recommend_profile(hardware: HardwareReport) -> Dict:
    """Recommend a loadout the found GPUs can start and are large enough for,
    and whose model server DISABLED_SERVICES does not list, else idle.

    `missing_gpus` names, for each built-in loadout that cannot start here, the
    GPU indices it needs that the report does not have. `short_memory` names the
    loadouts of RECOMMENDED_IN_ORDER that have their GPUs here but not the memory
    (see _short_of_memory)."""
    n_gpus = len(hardware.gpus)
    has_nvlink = len(hardware.nvlink_pairs) > 0
    total_vram = hardware.total_vram_gb
    # an entry without a whole-number index names no GPU (the probe sends one)
    found = {g["index"] for g in hardware.gpus if type(g.get("index")) is int}
    memory = _reported_memory(hardware.gpus)

    needs = _loadout_needs()
    missing = {name: sorted(n.gpus - found) for name, n in needs.items() if n.gpus - found}
    candidates = [name for name in RECOMMENDED_IN_ORDER if name in needs]
    short = {}
    for name in candidates:
        entry = None if name in missing else _short_of_memory(needs[name], memory)
        if entry:
            short[name] = entry
    no_model = {name: _no_model_reason(name, needs[name].no_model)
                for name in candidates if needs[name].no_model}
    profile = next((name for name in candidates
                    if name not in missing and name not in short and name not in no_model),
                   "idle")

    reason = f"{n_gpus} GPU(s), {'NVLink' if has_nvlink else 'no NVLink'}, {total_vram:g}GiB VRAM"
    if profile != "idle":
        for name in candidates[:candidates.index(profile)]:
            if name in no_model:
                reason += f"; {no_model[name]}"
            elif name in short:
                reason += f"; {_memory_reason(name, short[name])}"
        unknown = [i for i in needs[profile].exclusive if i not in memory]
        if unknown and needs[profile].vram_gb:
            reason += (f"; memory not checked for GPU(s) {' '.join(map(str, unknown))}: "
                       f"the report has no usable vram_gb")
    elif not candidates:
        reason += "; the loadouts in profiles.yaml could not be read"
    else:
        wanted = ", ".join(
            no_model[name] if name in no_model
            else _memory_reason(name, short[name]) if name in short
            else f"{name} needs GPUs {' '.join(map(str, sorted(needs[name].gpus)))}"
            for name in candidates)
        why = ("can run here" if short or no_model else "has all of its GPUs here")
        reason += f"; no loadout with a language model {why} ({wanted})"

    return {
        "recommended": profile,
        "reason": reason,
        "missing_gpus": missing,
        "short_memory": short,
    }


# The shared MCP token and the per-server ones (#215).
_MCP_TOKENS = ("MCP_AUTH_TOKEN", "MCP_FILESYSTEM_TOKEN", "MCP_BROWSER_TOKEN",
               "MCP_CODE_EXEC_TOKEN", "MCP_FETCH_TOKEN")


@router.post("/setup/generate-secrets")
async def generate_secrets() -> Dict:
    """Generate every platform secret that docker/.env does not have yet.

    Existing non-empty values are never replaced, so re-running is harmless
    (a running stack's databases keep their passwords), and every other entry
    in the file is kept. Only the newly generated values are returned, once,
    so the wizard can show or download them.

    When there was no MCP token at all, no client can be holding the shared
    one, so MCP_ACCEPT_LEGACY_TOKEN=0 is written too, as init-secrets.sh does
    on a fresh install. A value already set is never changed.
    """
    try:
        ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing = _read_env()
        new = {k: pysecrets.token_hex(SECRET_HEX_BYTES[k]) if k in SECRET_HEX_BYTES
               else pysecrets.token_urlsafe(32)
               for k in GENERATED_SECRETS if not existing.get(k)}
        if new:
            writes = dict(new)
            if all(k in new for k in _MCP_TOKENS) and not existing.get("MCP_ACCEPT_LEGACY_TOKEN"):
                writes["MCP_ACCEPT_LEGACY_TOKEN"] = "0"
            set_env_values(ENV_FILE, writes)
        return {
            "keys": list(new),
            "secrets": new,
            "kept": [k for k in GENERATED_SECRETS if k not in new],
            "file": str(ENV_FILE),
        }
    except EnvPendingError:
        raise
    except EnvFileError as e:              # names keys and lines only, never a value
        logger.error("Secret generation refused: %s", e)
        raise HTTPException(status_code=409, detail=str(e))
    except OSError as e:
        logger.exception("Secret generation failed")
        why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
        raise HTTPException(status_code=500, detail=f"Secret generation failed{why}")


# Under /data/loadout-manager, the one data path compose.loadout.yml persists
# (/data itself is not mounted): a key stored beside it was lost whenever the
# container was recreated, and the wizard then generated a new one, which
# breaks a tunnel already configured on the jumpbox with the old public key.
WIREGUARD_DIR = DATA_DIR / "loadout-manager" / "wireguard"
# Where earlier versions kept the key. Still read, and copied to WIREGUARD_DIR
# when found, so a key that is still there is not lost by updating.
LEGACY_WIREGUARD_DIR = DATA_DIR / "wireguard"


def _wg_key_file() -> Path:
    """The WireGuard private key lives under DATA_DIR, never in docker/.env,
    which several containers read."""
    return WIREGUARD_DIR / "private.key"


def _legacy_wg_key_file() -> Path:
    return LEGACY_WIREGUARD_DIR / "private.key"


def _holds_a_key(key_file: Path) -> bool:
    """False for no file and for an empty or blank one, which a power cut could
    leave when the key was written under its final name."""
    return key_file.exists() and bool(key_file.read_bytes().strip())


def _write_private_key(key_file: Path, privkey: str) -> None:
    """Create ``key_file`` (0600, in a 0700 directory); never overwrites a key."""
    key_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(key_file.parent, 0o700)
    if key_file.exists() and not _holds_a_key(key_file):
        key_file.unlink()
    state_files.create_durably(key_file, privkey + "\n")      # no half-written key is left


# The image has no `wg`: what `wg genkey` and `wg pubkey` do is done here.
def _new_private_key() -> str:
    """As `wg genkey`: 32 random bytes, clamped as an X25519 scalar
    (RFC 7748 section 5), in base64."""
    key = bytearray(pysecrets.token_bytes(32))
    key[0] &= 248
    key[31] = (key[31] & 127) | 64
    return base64.b64encode(key).decode("ascii")


def _public_key(privkey: str) -> str:
    """As `wg pubkey`: X25519 of ``privkey`` and the base point, in base64.
    ValueError when ``privkey`` is not 32 bytes in base64."""
    private = import_x25519_private_key(base64.b64decode(privkey, validate=True))
    return base64.b64encode(private.public_key().export_key(format="raw")).decode("ascii")


def migrate_wireguard_key() -> bool:
    """Copy a key found only at the old location to the persisted one.

    Never raises and never generates or overwrites anything; the old copy is
    left in place. Returns True if a key was copied. Called at startup too, so
    a key that is still in the running container is saved before the container
    is next recreated, not only when somebody next runs the wizard's network step.
    """
    key_file = _wg_key_file()
    try:
        if _holds_a_key(key_file):
            return False
        privkey = _legacy_wg_key_file().read_text().strip()
        if not privkey:
            return False
        _write_private_key(key_file, privkey)
        logger.info("Copied the WireGuard key to %s", key_file)
        return True
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as e:      # ValueError: an old key that is not valid text
        logger.warning("Could not copy the WireGuard key to %s: %s", key_file, e)
        return False


def _wireguard_keypair() -> tuple:
    """Reuse the stored key if there is one (a re-run must not break a tunnel
    that is already configured on the jumpbox); otherwise create it 0600.

    A key found only at the old location is copied to the persisted one (the
    old copy is left alone). If that copy fails the old key is still used and
    the failure is logged: the wizard must not break over it.
    """
    key_file = _wg_key_file()
    migrate_wireguard_key()
    try:
        if _holds_a_key(key_file):
            privkey = key_file.read_text().strip()
        else:
            try:
                privkey = _legacy_wg_key_file().read_text().strip()
            except (OSError, ValueError):   # unreadable or not text: same as no old key
                privkey = ""
            if not privkey:
                privkey = _new_private_key()
                _write_private_key(key_file, privkey)
        return privkey, _public_key(privkey)
    except (OSError, ValueError) as e:      # ValueError: not text, or not a key
        # the type only: the text of a decoding error can quote the key
        logger.error("WireGuard key %s could not be read, stored or used (%s)",
                     key_file, type(e).__name__)
        raise HTTPException(status_code=500, detail="The WireGuard key could not be read, "
                            "stored or used; see the loadout-manager log")


def _ip_or_400(field: str, value: str) -> str:
    try:
        address = str(ipaddress.ip_address(value.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} is not an IP address")
    kind = control_character(address)       # a zone id may be any text
    if kind:
        raise HTTPException(status_code=400,
                            detail=f"{field}: the value has {kind}. Nothing was saved.")
    return address


class NetworkSettings(BaseModel):
    """POST /setup/network. Omitted or null: the saved value stays."""
    enable_caddy: Optional[bool] = None
    # an IPv6 zone id ("fe80::1%...") may be any text at all
    lan_ip: Optional[str] = Field(None, max_length=limits.MAX_IP)


def _saved_caddy_choice() -> Optional[bool]:
    """CADDY_ENABLED of docker/.env, None when it has none. Only "false" turns
    Caddy off, as for the host scripts (caddy_disabled, scripts/lib/boot-services.sh)."""
    _read_env()         # the answer for a file that cannot be read
    value = compose_value(ENV_FILE, "CADDY_ENABLED")
    return None if value is None else value.replace(" ", "").lower() != "false"


@router.get("/setup/network")
async def get_network() -> Dict:
    """The saved network choice, for the wizard to show (on unless switched off)."""
    return {"caddy_enabled": _saved_caddy_choice() is not False}


@router.post("/setup/network")
async def setup_network(request: Request) -> Dict:
    """Configure network and WireGuard.

    Takes a JSON body (what the wizard UI sends) or query parameters, both
    optional: enable_caddy and lan_ip (NetworkSettings). lan_ip is validated as
    an IP address before anything is written, so nothing can inject extra lines
    into docker/.env, and only these keys are changed in it. A request without
    enable_caddy keeps what is saved (enabled on a first run).

    jumpbox_ip (removed in #218) may still arrive from a cached older UI: it is
    ignored, unvalidated, and the response carries a note saying so.
    """
    params: Dict = dict(request.query_params)
    if (await request.body()).strip():
        try:
            body = await request.json()
        except (ValueError, RecursionError):    # RecursionError: nested too deep
            raise HTTPException(status_code=400, detail="Body is not valid JSON")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        params.update(body)
    try:
        settings = NetworkSettings.model_validate(params)
    except ValidationError as e:
        raise RequestValidationError(e.errors())    # the usual 422, without the values
    lan_ip = _ip_or_400("lan_ip", settings.lan_ip) if settings.lan_ip else None

    saved = _saved_caddy_choice()
    enable_caddy = saved is not False if settings.enable_caddy is None else settings.enable_caddy
    updates = {}
    if settings.enable_caddy is not None or saved is None:
        updates["CADDY_ENABLED"] = "true" if enable_caddy else "false"
    if lan_ip:
        updates["KOVATI_OS_LAN_IP"] = lan_ip

    _, pubkey = _wireguard_keypair()
    updates["WIREGUARD_PUBKEY"] = pubkey
    try:
        ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        set_env_values(ENV_FILE, updates)
    except EnvPendingError:
        raise
    except EnvFileError as e:              # names keys and lines only, never a value
        logger.error("Network setup refused: %s", e)
        raise HTTPException(status_code=409, detail=str(e))
    except OSError as e:
        logger.exception("Network setup failed")
        why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
        raise HTTPException(status_code=500, detail=f"Network setup failed{why}")
    result = {"wireguard_pubkey": pubkey, "caddy_enabled": enable_caddy}
    notes = []
    if lan_ip and settings.lan_ip != settings.lan_ip.strip():
        notes.append("lan_ip was saved without the spaces around it.")
    if "jumpbox_ip" in params:
        notes.append("jumpbox_ip is no longer a setting: it was ignored and not saved.")
    if notes:
        result["note"] = " ".join(notes)
    return result


# Stacks whose containers have to be up for the platform to work; the GPU
# stacks (inference, training, studio) are started by the loadout manager.
CORE_STACKS = [f.strip() for f in os.getenv(
    "KOVATI_CORE_STACKS",
    "compose.storage.yml,compose.auth.yml,compose.monitoring.yml,compose.webui.yml",
).split(",") if f.strip()]
PULL_TIMEOUT_S = env_number("KOVATI_SETUP_PULL_TIMEOUT", 3600, minimum=1,
                            maximum=1_000_000, integer=True)  # per stack


def _stack_files() -> List[str]:
    """Every compose file the platform ships, in a stable order."""
    return sorted(p.name for p in secrets_api.COMPOSE_DIR.glob("compose.*.yml"))


def _sse(line: str) -> str:
    return "data: " + line.replace("\n", " ").replace("\r", " ") + "\n\n"


_provision_job: Optional[Job] = None   # the last image pull started from the wizard
_provision_task: Optional["asyncio.Task"] = None


async def _provision(job: Job) -> None:
    files = _stack_files()
    if not files:
        logger.error("No compose files found in %s", secrets_api.COMPOSE_DIR)
        job.finish("fail", "✗ No compose files found; see the loadout-manager log")
        return
    failed = []
    for i, cf in enumerate(files):
        job.add(f"Pulling {cf}...")
        cmd = secrets_api._compose(cf) + ["--profile", "*", "pull", "--ignore-buildable"]
        try:
            proc = await secrets_api.start_process(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env=secrets_api.compose_env())
            tail = ""

            async def drain(proc=proc):
                nonlocal tail
                async for raw in secrets_api.output_lines(proc.stdout):
                    line = raw.decode(errors="replace").strip()
                    if line:
                        tail = line
                return await proc.wait()
            try:
                rc = await asyncio.wait_for(drain(), PULL_TIMEOUT_S)
            except asyncio.TimeoutError:
                await secrets_api.stop_process(proc)    # the compose plugin too
                rc, tail = -1, f"timed out after {PULL_TIMEOUT_S}s"
            except BaseException:       # a cancel, or output that cannot be read
                await secrets_api.stop_process(proc)
                raise
        except EnvPendingError as e:
            job.finish("fail", f"✗ {e}")
            return
        except Exception as e:
            logger.exception("Pulling %s failed", cf)
            rc, tail = -1, f"{type(e).__name__}; see the loadout-manager log"
        if rc == 0:
            job.add(f"✓ {cf}")
        else:
            failed.append(cf)
            # redacted before the cut: no half a secret (#480)
            job.add(f"✗ {cf}: {secrets_api.redact(tail)[:200] or f'exit {rc}'}")
        job.add(f"Progress: {i + 1}/{len(files)}")
    if failed:
        job.finish("fail", f"✗ {len(failed)} of {len(files)} stacks failed to pull: "
                           f"{', '.join(failed)}")
    else:
        job.finish("success", "✓ All images provisioned")


@router.post("/setup/provision")
async def provision_stack():
    """Pull the images of every stack (SSE stream).

    One `docker compose pull` per compose file, including services behind
    compose profiles (the GPU stacks are mostly profiled) and skipping images
    that are built locally. Lines: "Pulling <file>...", then "✓ <file>" or
    "✗ <file>: ...", "Progress: i/n", and a final "✓ All images provisioned"
    only if every pull succeeded.

    The pull is a job of its own (api/jobs.py): a client that goes away does not
    stop it, and a POST while it runs follows that run instead of starting a
    second one, so a reloaded wizard page picks it up. GET /api/setup/provision/job
    describes the last run.
    """
    global _provision_job, _provision_task
    if _provision_job is None or not _provision_job.running:
        # a run already going is only followed
        secrets_api.refuse_if_env_pending()
        _read_env()         # compose could not read it either
        _provision_job = Job()
        _provision_task = launch(_provision_job, _provision)
    return StreamingResponse(_provision_job.follow(), media_type="text/event-stream")


@router.get("/setup/provision/job")
async def get_provision_job(n: Annotated[int, Query(ge=0, le=MAX_DESCRIBE_LINES)] = 200) -> Dict:
    """The last image pull started from the wizard: status, result and the last
    ``n`` lines (0..MAX_DESCRIBE_LINES, else 422; 0: none). ``{"job": null}``
    when none has run."""
    return {"job": _provision_job.describe(n) if _provision_job else None}


COMPOSE_CHECK_TIMEOUT_S = 30


async def _compose_output(cf: str, args: List[str]) -> tuple:
    """(exit code, stdout, stderr) of a read-only compose command. On timeout
    it is stopped, the compose plugin too, and (124, "", "timed out after 30s")
    is returned (#289). It is stopped as well when cancelled or when reading
    its output fails."""
    proc = await secrets_api.start_process(     # `config` and `ps` pass its .env gate
        *secrets_api._compose(cf), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=secrets_api.compose_env())
    try:
        out, err = await asyncio.wait_for(proc.communicate(), COMPOSE_CHECK_TIMEOUT_S)
    except asyncio.TimeoutError:
        await secrets_api.stop_process(proc)
        return 124, "", f"timed out after {COMPOSE_CHECK_TIMEOUT_S}s"
    except BaseException:
        await secrets_api.stop_process(proc)
        raise
    return proc.returncode, (out or b"").decode(errors="replace"), (err or b"").decode(errors="replace")


def _parse_ps(text: str) -> Dict[str, Dict]:
    """`docker compose ps --format json`: an array (older compose) or one
    object per line (2.21+). Keyed by service."""
    text = text.strip()
    if not text:
        return {}
    try:
        rows = json.loads(text)
        rows = rows if isinstance(rows, list) else [rows]
    except ValueError:
        rows = [json.loads(l) for l in text.splitlines() if l.strip()]
    return {r.get("Service"): r for r in rows if isinstance(r, dict)}


def _is_one_shot(service: str) -> bool:
    """is_one_shot of scripts/lib/boot-services.sh: a `restart: "no"` init
    container, known by its name."""
    return service.endswith(("-init", "-init-permissions"))


# What `docker ps` without -a lists, as update.sh and healthcheck.sh count "running".
_IN_USE = ("running", "restarting", "paused")


async def _check_stack(cf: str) -> List[tuple]:
    """[(label, ok, detail)] for each default (non-profiled) service of cf.

    ok is None for a service the host opted out of (DISABLED_SERVICES) that is
    not running: nothing to check. One that runs anyway is checked like any
    other, as healthcheck.sh does, and its detail says it is opted out. Only an
    optional service (and the MCP gateway behind two of them) can be opted out."""
    try:
        rc, out, err = await _compose_output(cf, ["config", "--services"])
        if rc != 0:
            return [(cf, False, f"compose config failed: {secrets_api.redact(err.strip())[:200]}")]
        expected = [s for s in out.split() if s]
        if not expected:
            return [(cf, False, "no services found")]
        rc, out, err = await _compose_output(cf, ["ps", "-a", "--format", "json"])
        if rc != 0:
            return [(cf, False, f"compose ps failed: {secrets_api.redact(err.strip())[:200]}")]
        running = _parse_ps(out)
    except Exception as e:
        logger.exception("Checking %s failed", cf)
        return [(cf, False, f"could not be checked ({type(e).__name__}); see the loadout-manager log")]
    # Other names do not count, as for boot-services.sh: start-all.sh reports them as
    # an error. Unreadable: nothing counts as opted out, so everything is checked.
    listed = optional_services.disabled_services_or_none(secrets_api.ENV_FILE) or frozenset()
    disabled = listed & optional_services.OPTIONAL_SERVICES
    results = []
    for svc in expected:
        row = running.get(svc)
        opted_out = optional_services.opt_out_reason(svc, disabled) is not None
        if opted_out and (row or {}).get("State") not in _IN_USE:
            results.append((svc, None, "opted out in DISABLED_SERVICES, not checked"))
            continue
        ok, detail = _check_row(svc, row)
        if opted_out:
            detail = (f"{detail} (opted out in DISABLED_SERVICES but still running: stop it, "
                      "or remove it from that list)" if detail else
                      "opted out in DISABLED_SERVICES, but running")
        results.append((svc, ok, detail))
    return results


def _check_row(svc: str, row: Optional[Dict]) -> tuple:
    """(ok, why not) of one service, from its `docker compose ps` row."""
    if not row:
        return False, "not created"
    st, health = row.get("State", ""), row.get("Health", "")
    if st == "exited" and _is_one_shot(svc):    # done, if it succeeded
        code = row.get("ExitCode")
        return (True, "") if code == 0 else (
            False, f"exited with code {'unknown' if code is None else code}")
    if st != "running":
        return False, st or "unknown state"
    if health and health != "healthy":
        return False, health
    return True, ""


@router.post("/setup/validate")
async def validate_stack():
    """Check that the platform is actually up (SSE stream).

    Every generated secret must be set in docker/.env (OPTIONAL_SECRETS aside), and every default
    service of the core stacks must be running (and healthy, where it has a
    healthcheck); a one-shot init container must have exited with code 0.
    A service the host opted out of (DISABLED_SERVICES) that is not running is
    listed and left out of the count.
    Lines: "Checking ...", "✓ <name>", "✗ <name>: <why>" or "◇ <name>: <why not
    checked>", "Progress: passed/total", then "✓ Validation complete" or a "✗"
    summary.
    """
    env = _read_env()       # before the stream starts: a 503, not a broken stream

    async def event_generator():
        passed = total = 0
        yield _sse("Checking secrets...")
        missing = _missing_secrets(env)
        total += 1
        if missing:
            yield _sse(f"✗ Secrets: {len(missing)} not set (run Generate secrets)")
        else:
            passed += 1
            yield _sse("✓ Secrets")
        for cf in CORE_STACKS:
            yield _sse(f"Checking {cf}...")
            for name, ok, detail in await _check_stack(cf):
                if ok is None:
                    yield _sse(f"◇ {name}: {detail}")
                    continue
                total += 1
                if ok:
                    passed += 1
                    yield _sse(f"✓ {name}" + (f" ({detail})" if detail else ""))
                else:
                    yield _sse(f"✗ {name}: {detail}")
        yield _sse(f"Progress: {passed}/{total}")
        if passed == total:
            yield _sse("✓ Validation complete")
        else:
            yield _sse(f"✗ Validation failed: {total - passed} of {total} checks failed")

    return StreamingResponse(event_generator(), media_type="text/event-stream")


def _reset_flag() -> Path:
    return SETUP_RESET_FLAG


def _has_profile_state() -> bool:
    """True if the loadout manager has ever activated a profile on this host."""
    try:
        saved = json.loads(STATE_PATH.read_text())
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(saved, dict) and bool(saved.get("active_profile") or saved.get("last_switched"))


def _completion_flag_present() -> bool:
    """The completion flag, at its persisted path or (older versions) beside /data.
    A flag found only at the old path is copied to the persisted one so it
    survives the next container recreate; failing to copy is not an error."""
    if SETUP_COMPLETE_FLAG.exists():
        return True
    if LEGACY_SETUP_COMPLETE_FLAG.exists():
        try:
            SETUP_COMPLETE_FLAG.parent.mkdir(parents=True, exist_ok=True)
            SETUP_COMPLETE_FLAG.write_text("")
        except OSError as e:
            logger.warning("Could not copy the setup completion flag to %s: %s",
                           SETUP_COMPLETE_FLAG, e)
        return True
    return False


def _setup_state() -> tuple:
    """(complete, source). The flag file wins; otherwise a host configured by
    scripts counts as complete when docker/.env has every generated secret and
    a profile has been activated, unless the wizard was explicitly reset."""
    if _completion_flag_present():
        return True, "flag"
    if _reset_flag().exists():
        return False, "reset"
    try:
        env = read_env(ENV_FILE)
    except (OSError, UnicodeError):
        return False, "none"
    if not _missing_secrets(env) and _has_profile_state():
        return True, "derived"
    return False, "none"


@router.post("/setup/complete")
async def mark_setup_complete() -> Dict:
    """Mark setup as complete."""
    try:
        SETUP_COMPLETE_FLAG.parent.mkdir(parents=True, exist_ok=True)
        SETUP_COMPLETE_FLAG.write_text("")
        _reset_flag().unlink(missing_ok=True)
        return {"status": "complete"}
    except Exception as e:
        logger.exception("Could not mark setup complete")
        why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
        raise HTTPException(status_code=500, detail=f"Could not mark setup complete{why}")


@router.get("/setup/status")
async def get_setup_status() -> Dict:
    """Check if setup is complete (see _setup_state for how it is decided)."""
    try:
        complete, source = _setup_state()
    except OSError as e:    # a flag cannot be looked for: not "setup is not complete"
        logger.error("Cannot read the setup state: %s", e)
        raise unavailable("Whether setup is complete cannot be read; see the loadout-manager log")
    return {
        "complete": complete,
        "source": source,
        "flag_path": str(SETUP_COMPLETE_FLAG),
    }


@router.delete("/setup/completion-flag")
async def delete_completion_flag() -> Dict:
    """Delete completion flag to allow re-run."""
    try:
        # Both: a flag left at the old path would bring the wizard's "complete"
        # back through the fallback.
        SETUP_COMPLETE_FLAG.unlink(missing_ok=True)
        LEGACY_SETUP_COMPLETE_FLAG.unlink(missing_ok=True)
        _reset_flag().parent.mkdir(parents=True, exist_ok=True)
        _reset_flag().write_text("")
        return {"status": "deleted"}
    except Exception as e:
        logger.exception("Could not delete the setup completion flag")
        why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
        raise HTTPException(status_code=500, detail=f"Could not reset the setup flag{why}")
