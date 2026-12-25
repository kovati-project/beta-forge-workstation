"""
reconcile_state() differs from what it was before #533 only when a listed
(DISABLED_SERVICES) service is not running.

So with nothing listed, with a docker/.env that cannot be read, and with every
running service listed, it must adopt exactly what it adopted before. That is
checked for every combination of running services against the old function,
kept here as the reference.
"""

import itertools
import subprocess

import pytest

# Custom loadouts next to the built-ins, for the tie-breaks.
CUSTOM = {
    "built-ins only": {},
    # copies of built-ins, and two identical ones with no built-in twin
    "copies": {
        "copy-of-4gpu": ["vllm-4gpu", "vllm-embed", "whisper"],
        "copy-of-lora-image": ["kohya", "label-studio"],
        "only-kohya": ["kohya"],
        "only-label-studio": ["label-studio"],
        "comfy-a": ["comfyui"],
        "comfy-b": ["comfyui"],
    },
    # needs nothing to be up, so it is always a candidate
    "whisper alone": {"only-whisper": ["whisper"]},
}


def reconcile_before_533(main):
    """reconcile_state() of 38b7b83^, loadout-manager/main.py."""
    state, config, logger = main.state, main.config, main.logger
    if state["active_profile"] or state["switching"]:
        return
    try:
        out = main.subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                                  capture_output=True, text=True, timeout=15)
    except Exception as e:
        logger.warning(f"reconcile: docker ps failed: {e}")
        return
    if out.returncode != 0:
        return
    profiles = main.load_profiles()
    managed = {s for p in profiles.values() for s in p.get("services") or []}
    live = set(out.stdout.split()) & managed
    if not live:
        return
    optional = config.OPTIONAL_LOADOUT_SERVICES
    candidates = {n: set(p["services"]) for n, p in profiles.items()
                  if p.get("services") and set(p["services"]) - optional <= live}
    widest = [n for n, s in candidates.items()
              if all(o <= s for o in candidates.values())]
    if len(widest) > 1:
        # A custom loadout with the same services as a built-in is a copy of
        # it; the running stack is indistinguishable, so prefer the built-in
        # rather than adopt nothing (which blinds the incompatibility gate).
        builtin = [n for n in widest if not profiles[n].get("custom")]
        if len(builtin) == 1:
            widest = builtin
    if len(widest) != 1:
        logger.info(f"reconcile: running {sorted(live)} match "
                    f"{sorted(candidates) or 'no profile'}; not adopting")
        return
    name = widest[0]
    state["active_profile"] = name
    state["running_services"] = [s for s in profiles[name]["services"] if s in live]
    main.save_state()
    logger.info(f"reconcile: adopted already-running profile {name}")


def _adopted(main, reconcile):
    main.state.update(active_profile=None, running_services=[], skipped_services=[])
    reconcile()
    return (main.state["active_profile"], main.state["running_services"],
            main.state["skipped_services"])


@pytest.mark.parametrize("custom", list(CUSTOM))
@pytest.mark.parametrize("env", ["nothing listed", "unreadable", "running ones listed"])
def test_reconcile_adopts_what_it_did_before_533(lm, monkeypatch, env, custom):
    from api import optional_services    # here: api/ must not load before the lm stubs
    main = lm.main
    profiles = {**lm.profiles,
                **{n: {"services": s, "custom": True} for n, s in CUSTOM[custom].items()}}
    services = sorted({s for p in profiles.values() for s in p.get("services") or []})
    running = []

    def disabled(path):
        if env == "unreadable":
            raise PermissionError(13, "Permission denied", str(path))
        return frozenset(running if env == "running ones listed" else ())

    # Tens of thousands of runs: no file writes, log lines or recorded calls.
    monkeypatch.setattr(optional_services, "disabled_services", disabled)
    monkeypatch.setattr(main, "load_profiles", lambda: profiles)
    monkeypatch.setattr(main, "save_state", lambda: None)
    monkeypatch.setattr(main.logger, "disabled", True)
    monkeypatch.setattr(optional_services.logger, "disabled", True)
    monkeypatch.setattr(main.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, "\n".join(running), ""))

    adopted = set()
    for size in range(len(services) + 1):
        for combination in itertools.combinations(services, size):
            running[:] = combination
            before = _adopted(main, lambda: reconcile_before_533(main))
            now = _adopted(main, main.reconcile_state)
            assert now == before, f"running: {combination}"
            adopted.add(before[0])

    # the comparison is not of two functions that adopt nothing
    builtins = {n for n, p in lm.profiles.items() if p["services"]}
    if custom == "whisper alone":        # then only loadouts with whisper nest over it
        builtins = {n for n in builtins if "whisper" in lm.profiles[n]["services"]}
    assert builtins <= adopted
