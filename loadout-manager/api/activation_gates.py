"""The incompatibility and VRAM checks a profile activation has to pass.

main.py runs them: validate_activation() before a switch (POST /activate, the
scheduler, the assistant) and do_switch again after teardown. They fail closed:
anything they cannot verify is refused.

They are given the profiles, the GPU telemetry and the manager's state by the
caller. Nothing here imports main.py.
"""

import logging
import os
import re
from typing import Dict, List, Optional, Set

from . import custom_loadouts
from . import secrets as secrets_api
from . import yaml_load

try:
    import config
except ImportError:
    from .. import config

logger = logging.getLogger(__name__)


def _vram_reserve_per_gpu() -> float:
    """GiB per GPU that NVML never reports as free on an otherwise empty card
    (driver and context reservation, typically 0.3-0.5 GiB on a 24 GiB card)."""
    raw = os.environ.get("LOADOUT_VRAM_RESERVE_GB_PER_GPU", "0.5")
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning(f"Ignoring invalid LOADOUT_VRAM_RESERVE_GB_PER_GPU={raw!r}; using 0.5")
        return 0.5


VRAM_RESERVE_GB_PER_GPU = _vram_reserve_per_gpu()

# NVML figures reach the gate rounded to 0.1 GiB (api/gpu.py); this much slack
# keeps a card that vLLM would accept from being refused by the rounding alone.
VLLM_ROUNDING_SLACK_GB = 0.1

_UTILIZATION_RE = re.compile(r"--gpu-memory-utilization[ =]+(\d*\.?\d+)(?=\s|$)")


def _command_utilization(command) -> Optional[float]:
    """--gpu-memory-utilization in a compose `command` (string or list), or
    None when it is absent or not a literal number in (0, 1], e.g. a ${VAR}
    that compose resolves at start."""
    if isinstance(command, list):
        command = " ".join(str(c) for c in command)
    m = _UTILIZATION_RE.search(command) if isinstance(command, str) else None
    if not m:
        return None
    value = float(m.group(1))
    return value if 0 < value <= 1 else None


def _vllm_gpu_fractions(profile: Dict) -> Dict[int, float]:
    """GPU index -> fraction of the card the profile's vLLM services claim,
    read from their --gpu-memory-utilization in the compose files. vLLM refuses
    to start unless that fraction of the card is free (and no more), so this is
    what the gate has to ask for, not the whole-card figure in
    vram_required_gb. Services sharing a card add up (vllm-embed's 0.08 next to
    vllm-huihui-coder's 0.84).

    Services in config.FIXED_VRAM_GB (whisper: no utilization flag) are not
    counted here; see _fixed_vram_gb.

    Only GPUs where every other assigned service is a vLLM service with a
    readable utilization are returned. Anything else (training, ComfyUI, an
    unreadable compose file, a ${VAR} utilization) is left out and the caller
    falls back to vram_required_gb. Never raises."""
    try:
        assigned = profile.get("gpu_assignment") or {}
        utilization: Dict[str, Optional[float]] = {}
        for cf in profile.get("compose_files") or []:
            doc = yaml_load.load(secrets_api.COMPOSE_DIR / cf.split("/")[-1]) or {}
            for svc, spec in (doc.get("services") or {}).items():
                if svc in assigned:
                    utilization[svc] = _command_utilization((spec or {}).get("command"))
        per_gpu: Dict[int, List[Optional[float]]] = {}
        for svc, idxs in assigned.items():
            if svc in config.FIXED_VRAM_GB:
                continue
            for idx in idxs or []:
                per_gpu.setdefault(int(idx), []).append(utilization.get(svc))
        return {g: sum(us) for g, us in per_gpu.items() if all(u is not None for u in us)}
    except Exception as e:
        logger.warning(f"Cannot derive vLLM utilization, using vram_required_gb: {e}")
        return {}


def _fixed_vram_gb(profile: Dict) -> Dict[int, float]:
    """GPU index -> GiB held by the profile's fixed-size services there (whisper,
    config.FIXED_VRAM_GB). Added to the vLLM figure on that GPU, so the gate
    asks for room for them too."""
    out: Dict[int, float] = {}
    for svc, idxs in (profile.get("gpu_assignment") or {}).items():
        if svc in config.FIXED_VRAM_GB:
            for idx in idxs or []:
                out[int(idx)] = out.get(int(idx), 0.0) + config.FIXED_VRAM_GB[svc]
    return out


def _gpu_needs(profile: Dict, wanted: List[int], by_index: Dict[int, Dict],
               required: float, shared: List[int] = ()) -> Dict[int, tuple]:
    """Per GPU: (GiB the profile holds there, GiB that must be free).

    vLLM GPUs: utilization x the card's total, plus any fixed-size service
    sharing the card (whisper), less the rounding slack.
    Others in `wanted` (exclusive_gpus): an even share of vram_required_gb,
    less the driver reserve (those requirements are whole-card figures; see
    _check_vram).
    `shared`: GPUs the profile's gpu_assignment uses outside `wanted`
    (vllm-embed on GPU1 in inference-pair-a). vram_required_gb does not cover
    them, so only what can be read is asked for: the vLLM figure, or the
    fixed-size services alone. A shared GPU with neither is left out."""
    fractions = _vllm_gpu_fractions(profile)
    fixed = _fixed_vram_gb(profile)
    share = required / len(wanted)
    needs = {}
    for i in list(wanted) + [g for g in shared if g not in wanted]:
        if i in fractions:
            held = fractions[i] * by_index[i]["vram_total_gb"] + fixed.get(i, 0.0)
            needs[i] = (held, max(0.0, held - VLLM_ROUNDING_SLACK_GB))
        elif i in wanted:
            needs[i] = (share, share - VRAM_RESERVE_GB_PER_GPU)
        elif i in fixed:
            needs[i] = (fixed[i], max(0.0, fixed[i] - VLLM_ROUNDING_SLACK_GB))
    return needs


def _assigned_gpus(profile: Dict) -> List[int]:
    """GPU indices named in the profile's gpu_assignment. Raises ValueError
    (or TypeError) when one is not an integer."""
    return sorted({int(i) for idxs in (profile.get("gpu_assignment") or {}).values()
                   for i in idxs or []})


def required_gpus(profile: Dict) -> Set[int]:
    """Every GPU index that has to be visible to activate the profile, as
    _check_vram requires: exclusive_gpus and whatever gpu_assignment adds to
    them. Raises ValueError, TypeError or AttributeError on a malformed one."""
    return {int(i) for i in profile.get("exclusive_gpus") or []} | set(_assigned_gpus(profile))


def _incompatible(a: str, b: str, profiles: Dict) -> bool:
    """Symmetric: either side declaring the other is enough."""
    return (b in (profiles.get(a) or {}).get("incompatible_with", [])
            or a in (profiles.get(b) or {}).get("incompatible_with", []))


def _check_incompatibility(profile_name: str, profiles: Dict, state: Dict) -> Optional[str]:
    """Refuse a target the active profile is declared incompatible with. The
    operator has to /stop the active profile first. Re-activating the active
    profile (a restart) and switching to a profile with no services (idle, the
    way out of anything) are always allowed."""
    active = state["active_profile"]
    if not active or active == profile_name:
        return None
    if not (profiles[profile_name].get("services") or []):
        return None
    if active not in profiles:
        broken = custom_loadouts.unusable().get(active)
        if broken:
            return (f"What the active loadout '{active}' holds is not known, as {broken}; "
                    f"stop it first")
        why = custom_loadouts.skipped().get(active)
        return (f"Active profile '{active}' is not defined in profiles.yaml, so "
                f"compatibility cannot be checked; stop it first"
                + (f" (custom loadout no longer valid: {why})" if why else ""))
    if _incompatible(active, profile_name, profiles):
        return (f"Profile '{profile_name}' is incompatible with the active "
                f"profile '{active}'; stop it first")
    return None


def _unreadable_gpus(profile_name: str, profile: Dict, telemetry: Dict) -> Optional[str]:
    """The refusal when a GPU the profile needs cannot be read. One that it does not
    need is no reason. A profile without exclusive_gpus, or with a list that cannot be
    read, needs every GPU."""
    bad = {u["index"]: u["error"] for u in telemetry.get("unreadable") or []}
    try:
        needed = required_gpus(profile) if profile.get("exclusive_gpus") else set(bad)
    except (TypeError, ValueError, AttributeError):
        needed = set(bad)
    hit = [f"GPU {i}: {bad[i]}" for i in sorted(needed & set(bad))]
    return f"Cannot verify VRAM for '{profile_name}': {'; '.join(hit)}" if hit else None


def _check_vram(profile_name: str, profile: Dict, telemetry: Dict,
                outgoing_running: bool) -> Optional[str]:
    """Free VRAM on the profile's own GPUs must cover vram_required_gb.

    A requirement of 0 (idle) needs no telemetry. A missing requirement is
    "unknown": telemetry must still be readable, but no amount is enforced.
    Only the profile's own GPUs count: another one that is lost does not matter.

    `outgoing_running`: a managed profile is still up and the switch will tear
    it (all three stacks) down before starting. Its VRAM is about to be freed,
    so current free memory says nothing; only check that the requirement can
    fit on these GPUs at all. do_switch re-checks free memory after teardown,
    and starts the outgoing profile again if that check refuses (_roll_back).

    The GPUs checked are exclusive_gpus (all visible GPUs when it is empty)
    plus any other GPU gpu_assignment puts a service on (vllm-embed on GPU1 in
    inference-pair-a); see _gpu_needs for what each is asked for.

    Units: every figure here is GiB (2**30 bytes), as api/gpu.py reads it from
    NVML and as profiles.yaml states vram_required_gb, despite the `_gb` names.

    Headroom: the requirements in profiles.yaml are whole-card figures (48 for
    two 24 GiB cards, 96 for four), but an empty card never reports all of its
    memory as free. The free-memory check therefore credits
    VRAM_RESERVE_GB_PER_GPU per GPU. Without that credit those profiles pass
    the capacity check, get the running profile torn down, and then are always
    refused after teardown. With it, the two checks agree: a switch that passes
    the capacity check fails after teardown only if something unmanaged holds
    more than the reserve.

    vLLM GPUs are the exception to those whole-card figures. vLLM starts only
    if utilization x card is free, so that is the requirement there (0.82 on a
    24 GiB card is 19.7 GiB, not the 22 GiB an even share of 88 would ask for),
    and it needs no driver reserve: see _gpu_needs.
    """
    raw = profile.get("vram_required_gb")
    try:
        required = None if raw is None else float(raw)
    except (TypeError, ValueError):
        return f"Profile '{profile_name}' has an invalid vram_required_gb: {raw!r}"
    if required is not None and required <= 0:
        return None

    if not telemetry["available"]:
        # Fail closed, but say why: "0.0GiB free" would be a false reading.
        return (f"Cannot verify VRAM for '{profile_name}': GPU telemetry "
                f"unavailable ({telemetry['error']})")
    unreadable = _unreadable_gpus(profile_name, profile, telemetry)
    if unreadable:
        return unreadable
    if required is None:
        logger.warning(f"Profile {profile_name} declares no vram_required_gb; "
                       f"only GPU telemetry availability was checked")
        return None

    by_index = {g["index"]: g for g in telemetry["gpus"]}
    try:
        wanted = sorted({int(i) for i in profile.get("exclusive_gpus") or []})
    except (TypeError, ValueError):
        return f"Profile '{profile_name}' has malformed exclusive_gpus"
    try:
        shared = [i for i in _assigned_gpus(profile) if i not in wanted]
    except (TypeError, ValueError, AttributeError):
        return f"Profile '{profile_name}' has malformed gpu_assignment"
    if not wanted:
        wanted = sorted(by_index)
        shared = [i for i in shared if i not in wanted]
    missing = [i for i in wanted + shared if i not in by_index]
    if missing:
        return f"GPU(s) {missing} required by '{profile_name}' are not visible"

    # Per GPU, not summed: a tensor-parallel group needs its share on every
    # card, so 24 GiB free on GPU0 and 20 on GPU3 is not 44 for vllm-pair-a.
    # On vLLM GPUs the share is what vLLM itself asks for (its utilization x the
    # card); elsewhere the requirement is split evenly over exclusive_gpus
    # (they are exclusive, so the profile owns each one whole).
    needs = _gpu_needs(profile, wanted, by_index, required, shared)
    gpus = [by_index[i] for i in sorted(needs)]
    if outgoing_running:
        small = [g["index"] for g in gpus if g["vram_total_gb"] < needs[g["index"]][0]]
        if small:
            share = max(needs[i][0] for i in small)
            return (f"Insufficient VRAM: GPU(s) {small} hold less than the "
                    f"{share:.1f}GiB per GPU that '{profile_name}' needs "
                    f"({required:g}GiB over GPUs {wanted})")
        # Free memory now says nothing (the outgoing profile is about to go).
        return None
    short = [(g["index"], g["vram_free_gb"]) for g in gpus
             if g["vram_free_gb"] < needs[g["index"]][1]]
    if short:
        detail = ", ".join(f"GPU{i} {free:.1f}GiB free (needs {needs[i][1]:.1f})"
                           for i, free in short)
        return (f"Insufficient VRAM: {detail} for '{profile_name}' "
                f"(vLLM GPUs: utilization x card; others: {required:g}GiB over "
                f"GPUs {wanted} less {VRAM_RESERVE_GB_PER_GPU:g}GiB driver reserve each)")
    return None
