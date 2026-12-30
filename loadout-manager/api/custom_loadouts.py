"""User-defined loadouts, kept next to the built-in ones in profiles.yaml.

profiles.yaml ships with the repo and is mounted read-only (/app), so loadouts
created from the GUI or by the assistant live in their own file under
/data/loadout-manager (LOADOUT_CUSTOM_PROFILES_PATH). main.load_profiles()
merges them in; everything downstream (gates, switch, /status) sees one dict.

Only the operator's intent is stored: description, services, VRAM figure,
optional exclusive GPUs / incompatibilities / accent. What the switch actually
depends on is derived from the managed compose files every time:

  compose_files   the managed files that define the services, in teardown order
  gpu_assignment  each service's deploy.resources.reservations.devices (device_ids,
                  else count)
  exclusive_gpus  defaults to every GPU the services reserve

do_switch starts services with `docker compose up` and never applies
gpu_assignment itself; the containers get the GPUs their compose entry
reserves. Deriving the field from compose keeps the VRAM gate and the GPU
claims honest no matter what a caller (or a model) writes.

Services must come from the managed compose files
(switch_steps.MANAGED_COMPOSE_FILES) because those are the only stacks a switch
or /stop tears down. A loadout that started anything else would leave it holding
VRAM behind the manager's back.

A save writes back what was read, so what reading leaves out would be gone: a
repeated name, anything outside 'loadouts:', or every loadout of a file that was
emptied or removed. The file that still holds it is first kept as <name>.damaged,
and notes() says so.
"""

import copy
import hashlib
import logging
import math
import os
import re
import stat
import threading
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import yaml

from . import limits, state_files, yaml_load
from .activity import log_event
from .env_number import env_number
from .json_depth import TOO_DEEP, too_deep
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

CUSTOM_PATH = Path(os.environ.get("LOADOUT_CUSTOM_PROFILES_PATH",
                                  "/data/loadout-manager/custom-profiles.yaml"))


GPU_COUNT = int(env_number("LOADOUT_GPU_COUNT", 4, minimum=1, maximum=64))
# GiB per card, the unit of vram_required_gb and of the GPU telemetry (api/gpu.py).
CARD_VRAM_GB = env_number("LOADOUT_GPU_VRAM_GB", 24, minimum=0.001, maximum=1_000_000)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$")
SPEC_KEYS = {"description", "services", "vram_required_gb", "exclusive_gpus",
             "incompatible_with", "accent"}
ACCENTS = {"cyan", "amber", "purple"}
# Built-in loadouts that no longer exist. A stored custom loadout may still list one in
# incompatible_with; that must not make it invalid, or it would vanish from the list.
RETIRED = {"dual-stack"}
MAX_SERVICES = 8
MAX_DESCRIPTION = 200

# Loadouts the last merge() left out, name -> why (for the UI / assistant).
_skipped: Dict[str, str] = {}
# Of those, the built-in ones (api/profiles_file.py).
_unusable: Dict[str, str] = {}

# Reasons merge() gives when the cause is not the stored spec; the detail is logged.
UNREADABLE_FILE = "the custom loadouts file cannot be read; see the loadout-manager log"
UNREADABLE_COMPOSE = "the managed compose files cannot be read; see the loadout-manager log"
INVALID_ENTRY = "the stored entry cannot be checked; see the loadout-manager log"


def skipped() -> Dict[str, str]:
    return dict(_skipped)


def notes() -> List[str]:
    """What to know about the custom loadouts file, apart from what is left out:
    what the next save copies first, and the copies that are there."""
    # Looked up now, not in merge(): load_profiles() caches that, and these change
    # with files its cache does not watch.
    found = []
    try:
        load_specs(CUSTOM_PATH)     # one that cannot be read is in skipped(), and stays
    except Exception:
        pass
    else:
        pending = _risk_note(CUSTOM_PATH)
        if pending:
            found.append(pending)
    kept = [c.name for c in _copy_names(CUSTOM_PATH) if os.path.lexists(c)]
    if kept:
        found.append(f"{', '.join(kept)} beside it holds what a save would have lost; "
                     f"remove it once you have what you need")
    return found


def unusable() -> Dict[str, str]:
    """The entries of profiles.yaml the last merge() could not use, name -> why.
    One of them may be the active loadout: what it holds is then unknown."""
    return dict(_unusable)


def _with_unusable(builtins: Dict) -> Dict:
    """``builtins``, plus the names of its unusable entries, so that a custom
    loadout cannot take one and may go on listing it in incompatible_with."""
    return {**dict.fromkeys(getattr(builtins, "unusable", {}), {}), **builtins}


# One writer at a time; reads go through the atomic replace and need no lock.
_write_lock = threading.Lock()


class LoadoutError(ValueError):
    """A loadout spec was refused. `errors` lists every problem found."""

    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# ── Compose catalog ──────────────────────────────────────────────────────────

_catalog_cache: Dict[Tuple, Dict] = {}


def _gpu_count(value) -> Optional[int]:
    """A reservation's ``count`` as a number. None stands for every GPU: not set,
    "all" or -1, and anything not readable here (a ${VAR}, which compose fills in)."""
    if isinstance(value, str):
        try:
            value = int(value)          # compose takes "2" as 2
        except ValueError:
            return None
    return value if type(value) is int and value >= 0 else None


def _part(node: Dict, key: str, kind: type):
    """``node[key]``, empty when absent or blank; TypeError for another type."""
    value = node.get(key)
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise TypeError(f"'{key}' is not a {kind.__name__}")
    return value


def _service_gpus(svc: Dict) -> Tuple[List[str], bool]:
    """(GPU indices a compose service reserves, whether it reserves some number of
    them instead of naming them in device_ids). Raises for what cannot be read:
    that must not come out as "no GPU"."""
    devices = _part(_part(_part(svc, "deploy", dict), "resources", dict),
                    "reservations", dict)
    every = {str(i) for i in range(GPU_COUNT)}
    gpus: Set[str] = set()
    counted = unread = False
    for dev in _part(devices, "devices", list):
        if not isinstance(dev, dict):
            unread = True
            continue
        caps = {c for group in dev.get("capabilities") or []
                for c in (group if isinstance(group, list) else [group])}
        if dev.get("driver") != "nvidia" and "gpu" not in caps:
            continue
        ids = dev.get("device_ids")
        if ids:
            gpus.update(str(i) for i in ids)
            continue
        count = _gpu_count(dev.get("count"))
        if count is None or count >= GPU_COUNT:
            gpus.update(every)
        elif count:
            # The first ``count``, as Docker's nvidia runtime hands them out. The
            # compose file does not promise that: see _conflict_gpus.
            gpus.update(str(i) for i in range(count))
            counted = True
    if unread and not gpus:
        raise TypeError("a device is not a mapping")
    return sorted(gpus, key=int), counted


def _host_ports(svc: Dict) -> List[int]:
    """Published host ports ("8002:8000", "127.0.0.1:8002:8000", long syntax)."""
    out = []
    for p in svc.get("ports") or []:
        published = None
        if isinstance(p, dict):
            published = p.get("published")
        elif isinstance(p, (str, int)):
            parts = str(p).split(":")
            if len(parts) >= 2:
                published = parts[-2]
        try:
            out.append(int(str(published).split("-")[0]))
        except (TypeError, ValueError):
            continue
    return out


def _catalog_entry(name, svc, compose_file: str) -> Dict:
    """The catalog entry of one service. One whose definition cannot be read has
    ``unusable`` (why) and counts as using every GPU; what can still be read of
    its name and ports is kept, for the assistant to recognise itself by."""
    entry = {"compose_file": compose_file, "gpus": [str(i) for i in range(GPU_COUNT)],
             "counted": False, "host_ports": [], "container_name": name}
    try:
        svc = {} if svc is None else svc        # a blank definition is an empty one
        if not isinstance(svc, dict):
            raise TypeError("it is not a mapping")
        entry["container_name"] = _part(svc, "container_name", str) or name
        entry["host_ports"] = _host_ports(svc)
        entry["gpus"], entry["counted"] = _service_gpus(svc)
    except Exception as e:
        # the type only: the text of the error can quote the file
        warn_occasionally(logger, "The definition of service %s in %s cannot be read (%s): no "
                          "custom loadout can use it", name, compose_file, type(e).__name__)
        entry["unusable"] = f"its definition in {compose_file} cannot be read"
    return entry


def compose_catalog(compose_dir: Path, files: Sequence[str]) -> Dict[str, Dict]:
    """service -> {compose_file, gpus, counted, host_ports, container_name} over the
    managed compose files (and ``unusable``, see _catalog_entry). Cached on the
    files' mtimes. Raises if a file is missing or unparsable: callers fail closed."""
    paths = [Path(compose_dir) / f for f in files]
    key = tuple((str(p), p.stat().st_mtime_ns) for p in paths)
    cached = _catalog_cache.get(key)
    if cached is not None:
        return cached
    catalog: Dict[str, Dict] = {}
    for f, path in zip(files, paths):
        doc = yaml_load.load(path) or {}
        for name, svc in (doc.get("services") or {}).items():
            name = _label(name)     # a name that is not text would break sorting
            catalog.setdefault(name, _catalog_entry(name, svc, f))
    _catalog_cache.clear()
    _catalog_cache[key] = catalog
    return catalog


def _gpu_union(services: Sequence[str], catalog: Dict[str, Dict]) -> Set[str]:
    return {g for s in services for g in (catalog.get(s) or {}).get("gpus", [])}


def _conflict_gpus(services: Sequence[str], catalog: Dict[str, Dict]) -> Set[str]:
    """The GPUs that decide what a loadout is incompatible with: those reserved,
    or every one when a service only says how many."""
    if any((catalog.get(s) or {}).get("counted") for s in services):
        return {str(i) for i in range(GPU_COUNT)}
    return _gpu_union(services, catalog)


def _listed(spec, key: str) -> List[str]:
    """The strings under ``key`` of a stored spec; [] for a hand-edited entry
    that is not a mapping or whose value is not a list."""
    value = spec.get(key) if isinstance(spec, dict) else None
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _others(specs: Dict, catalog: Dict[str, Dict], skip) -> Dict[str, Set[str]]:
    """Conflict GPUs of the stored loadouts other than the names in ``skip``. An entry
    whose name is not text is left out: nothing could sort or serve its name."""
    return {n: _conflict_gpus(_listed(sp, "services"), catalog)
            for n, sp in specs.items()
            if isinstance(n, str) and _encodable(n) and n not in skip}


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:       # a lone surrogate, which JSON and YAML allow
        return False
    return True


def _all_encodable(*values) -> bool:
    """Whether every string in ``values``, however nested, can be sent as UTF-8."""
    stack, seen = list(values), set()
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if not _encodable(value):
                return False
        elif isinstance(value, (dict, list, tuple, set)) and id(value) not in seen:
            seen.add(id(value))      # YAML anchors can make a value contain itself
            stack.extend(value)
            if isinstance(value, dict):
                stack.extend(value.values())
    return True


def _label(value) -> str:
    """``value`` as text that a response can always carry."""
    try:
        text = str(value)
    except ValueError:      # an integer past Python's digit limit (hex in YAML)
        text = hex(value)[:40] + "..."
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _profile_gpus(p: Dict) -> Set[str]:
    """Every GPU a (built-in or normalized) profile touches."""
    gpus = {str(g) for g in p.get("exclusive_gpus") or []}
    for idxs in (p.get("gpu_assignment") or {}).values():
        gpus.update(str(g) for g in idxs or [])
    return gpus


# ── Validation / normalization ───────────────────────────────────────────────

def normalize(name: str, spec: Dict, builtins: Dict, catalog: Dict[str, Dict],
              others: Optional[Dict[str, Set[str]]] = None) -> Tuple[Dict, List[str]]:
    """Validate a spec and return (profile as load_profiles() serves it, warnings).

    `others`: conflict GPUs of the other custom loadouts, for automatic
    incompatibility. Raises LoadoutError listing every problem."""
    errors: List[str] = []
    warnings: List[str] = []
    others = others or {}

    # First: the messages below quote the input, and the response must encode.
    if not _all_encodable(name, spec):
        raise LoadoutError(["text must be valid UTF-8 (it has a lone surrogate)"])
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        errors.append("name must be 3-48 characters of a-z, 0-9 and '-', "
                      "starting and ending with a letter or digit")
    elif name in builtins:
        errors.append(f"'{name}' is a built-in loadout (profiles.yaml) and is read-only")
    if not isinstance(spec, dict):
        raise LoadoutError(errors + ["spec must be an object"])
    unknown = sorted(set(spec) - SPEC_KEYS, key=str)
    if unknown:
        errors.append(f"unknown field(s) {unknown}; allowed: {sorted(SPEC_KEYS)} "
                      f"(compose_files and gpu_assignment are derived from compose)")

    description = spec.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append("description is required")
    elif len(description) > MAX_DESCRIPTION:
        errors.append(f"description is longer than {MAX_DESCRIPTION} characters")

    services = spec.get("services")
    if not isinstance(services, list) or not services or \
            not all(isinstance(s, str) for s in services):
        errors.append("services must be a non-empty list of compose service names")
        services = []
    else:
        if len(services) > MAX_SERVICES:
            errors.append(f"at most {MAX_SERVICES} services")
        if len(set(services)) != len(services):
            errors.append("services contains duplicates")
        missing = [s for s in services if s not in catalog]
        if missing:
            usable = sorted(n for n, e in catalog.items() if "unusable" not in e)
            errors.append(f"service(s) {missing} are not defined in the managed compose "
                          f"files; available: {usable}")
        broken = [f"service '{s}' cannot be used: {catalog[s]['unusable']}"
                  for s in dict.fromkeys(services) if "unusable" in catalog.get(s, {})]
        if broken:      # nothing below can be judged: what it reserves is not known
            raise LoadoutError(errors + broken)

    known = [s for s in dict.fromkeys(services) if s in catalog]
    union = _gpu_union(known, catalog)

    exclusive = spec.get("exclusive_gpus")
    if exclusive is None:
        exclusive_set = set(union)
    elif not isinstance(exclusive, list):
        errors.append("exclusive_gpus must be a list of GPU indices")
        exclusive_set = set(union)
    elif len(exclusive) > limits.MAX_LIST_ITEMS:    # repeats would be saved as sent
        errors.append(f"exclusive_gpus has more than {limits.MAX_LIST_ITEMS} entries")
        exclusive_set = set(union)
    else:
        exclusive_set = {str(g) for g in exclusive}
        bad = sorted(exclusive_set - union, key=lambda g: (len(g), g))
        if bad:
            errors.append(f"exclusive_gpus {bad} are not reserved by any of the "
                          f"services (they use GPUs {sorted(union, key=int) or 'none'})")
        # The VRAM and incompatibility gates look at exclusive_gpus. Listing
        # fewer GPUs than the services reserve would make them check less than
        # the containers will actually take.
        missing_gpus = sorted(union - exclusive_set, key=int)
        if missing_gpus and not bad:
            errors.append(f"exclusive_gpus must include every GPU the services reserve; "
                          f"missing {missing_gpus}")

    vram = spec.get("vram_required_gb")
    if union:
        # NaN compares False with everything, so it would pass the checks below.
        if isinstance(vram, bool) or not isinstance(vram, (int, float)) or vram <= 0 \
                or (isinstance(vram, float) and not math.isfinite(vram)):
            errors.append("vram_required_gb must be a positive number for a loadout "
                          "that uses GPUs")
        elif exclusive_set and vram > CARD_VRAM_GB * len(exclusive_set):
            # An integer can be too large for :g, and a refused GPU index need
            # not be a number.
            shown = f"{vram:g}" if vram < 1e15 else "(too large)"
            errors.append(f"vram_required_gb {shown} exceeds the "
                          f"{CARD_VRAM_GB * len(exclusive_set):g} GiB of GPUs "
                          f"{sorted(exclusive_set, key=lambda g: (len(g), g))}")
    else:
        if vram not in (None, 0):
            errors.append("vram_required_gb must be 0 or absent for a loadout "
                          "whose services reserve no GPU")
        vram = 0

    declared = spec.get("incompatible_with") or []
    if not isinstance(declared, list) or not all(isinstance(n, str) for n in declared):
        errors.append("incompatible_with must be a list of loadout names")
        declared = []
    elif len(declared) > limits.MAX_LIST_ITEMS:     # repeats would be saved as sent
        errors.append(f"incompatible_with has more than {limits.MAX_LIST_ITEMS} entries")
        declared = []
    declared = [n for n in declared if n not in RETIRED or n in builtins or n in others]
    all_names = set(builtins) | set(others)
    unknown_refs = [n for n in declared if n not in all_names or n == name]
    if unknown_refs:
        errors.append(f"incompatible_with names unknown loadout(s) {unknown_refs}")

    accent = spec.get("accent")
    if accent is not None and (not isinstance(accent, str) or accent not in ACCENTS):
        errors.append(f"accent must be one of {sorted(ACCENTS)}")

    if errors:
        raise LoadoutError(errors)

    # GPU overlap inside the loadout: allowed (built-ins pair vllm-embed with a
    # 4-GPU server), but worth saying so the VRAM figure accounts for it.
    seen: Dict[str, str] = {}
    for s in known:
        for g in catalog[s]["gpus"]:
            if g in seen:
                warnings.append(f"{seen[g]} and {s} both reserve GPU{g}; "
                                f"vram_required_gb must cover both")
            else:
                seen[g] = s

    # Incompatible with anything that touches the same GPUs, like the built-ins.
    taken = _conflict_gpus(known, catalog)
    auto = {n for n, p in builtins.items() if taken & _profile_gpus(p)}
    auto |= {n for n, g in others.items() if n != name and taken & g}
    incompatible = sorted(set(declared) | auto)

    profile = {
        "description": description.strip(),
        "compose_files": sorted({catalog[s]["compose_file"] for s in known}),
        "services": known,
        "gpu_assignment": {s: list(catalog[s]["gpus"]) for s in known if catalog[s]["gpus"]},
        "exclusive_gpus": sorted(exclusive_set, key=int),
        "vram_required_gb": vram,
        "incompatible_with": incompatible,
        "custom": True,
    }
    if accent:
        profile["accent"] = accent
    return profile, warnings


# ── Storage ──────────────────────────────────────────────────────────────────

def load_specs(path: Optional[Path] = None) -> Dict[str, Dict]:
    """Stored specs by name. Absent or empty file -> {}. A corrupt file raises."""
    path = path or CUSTOM_PATH
    if not path.exists():
        return {}
    doc = yaml_load.load(path)
    if doc is None:
        if path.stat().st_size == 0:
            warn_occasionally(logger, "The custom loadouts file %s is empty: it is read as "
                              "holding no loadouts", path)
        return {}
    # Anything else must not read as "no loadouts": the next save would replace it.
    if not isinstance(doc, dict) or (doc and "loadouts" not in doc):
        raise ValueError(f"{path}: not a mapping with 'loadouts'")
    specs = doc.get("loadouts")
    if specs is None:
        return {}
    if not isinstance(specs, dict):
        raise ValueError(f"{path}: 'loadouts' is not a mapping")
    return specs


class _Dumper(yaml.SafeDumper):
    pass


def _represent_int(dumper: yaml.SafeDumper, value: int) -> yaml.Node:
    try:
        return dumper.represent_int(value)
    except ValueError:
        # Past Python's digit limit: only a hand edit in hex (or octal, binary)
        # gets here, and that entry must not stop every later save.
        return dumper.represent_scalar("tag:yaml.org,2002:int", hex(value))


_Dumper.add_representer(int, _represent_int)


def spec_version(spec) -> str:
    """What an update compares (GET /loadouts `version`): it changes when the
    stored entry does, by whatever means, and not with comments or order."""
    try:
        text = yaml.dump(spec, Dumper=_Dumper, sort_keys=True)
    except RecursionError:      # too deep to be listed: no reader has its version
        return ""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# ── What a save would lose ───────────────────────────────────────────────────

_NULL = "tag:yaml.org,2002:null"


def _bak(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".bak")


def _copy_names(path: Path) -> List[Path]:
    """<name>.damaged, .damaged-2, ...: the names state_files.set_aside() gives."""
    return [path.with_name(path.name + ".damaged" + (f"-{n}" if n > 1 else ""))
            for n in range(1, state_files.MAX_COPIES + 1)]


def _compose(path: Path) -> Optional[yaml.Node]:
    """The document at ``path`` as nodes, which still have what loading drops.
    Errors as yaml_load.load() gives them: they quote nothing of the file."""
    try:
        return yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    except OSError:
        raise
    except Exception as e:
        raise yaml_load.YamlParseError(
            f"{type(e).__name__} in {path.name}{yaml_load.position(e)}") from None


def _repeated(node: yaml.Node) -> List[str]:
    """The keys a mapping has more than once: loading keeps only the last, of
    '<<' merge keys too."""
    seen: Set[Tuple] = set()
    twice: Dict[str, None] = {}
    for key, _ in node.value if isinstance(node, yaml.MappingNode) else []:
        if not isinstance(key, yaml.ScalarNode):
            continue
        if (key.tag, key.value) in seen:
            twice[key.value] = None
        seen.add((key.tag, key.value))
    return list(twice)


def _any_repeated(node: yaml.Node) -> bool:
    stack, seen = [node], set()
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.ScalarNode) or id(node) in seen:
            continue
        seen.add(id(node))      # an alias can make a node contain itself
        if _repeated(node):
            return True
        for item in node.value:
            stack.extend(item if isinstance(item, tuple) else (item,))
    return False


def _dropped(root: Optional[yaml.Node]) -> List[str]:
    """What the file holds that a save would not write back."""
    if not isinstance(root, yaml.MappingNode):
        return []
    found = []
    if any(k.value != "loadouts" for k, _ in root.value):
        found.append("it has entries outside 'loadouts:'")
    blocks = [v for k, v in root.value if k.value == "loadouts"]
    if len(blocks) > 1:
        found.append("it has more than one 'loadouts:' block, and only the last one counts")
    names = [_label(n)[:60] for block in blocks for n in _repeated(block)]
    if names:
        found.append(f"the name(s) {names} are there more than once, and only the last one counts")
    elif any(_any_repeated(v) for block in blocks if isinstance(block, yaml.MappingNode)
             for _, v in block.value):
        found.append("a key is there twice in one entry, and only the last one counts")
    return found


def _emptied(root: Optional[yaml.Node]) -> bool:
    """A save always writes 'loadouts:' with a mapping, `{}` once the last one is
    deleted. A file without that was not left so by this app."""
    return not (isinstance(root, yaml.MappingNode)
                and any(k.value == "loadouts" and v.tag != _NULL for k, v in root.value))


def _holds_loadouts(path: Path) -> bool:
    """Whether the previous version at ``path`` is worth keeping."""
    try:
        root = _compose(path)
    except FileNotFoundError:
        return False
    except yaml_load.YamlParseError:
        return True         # what it holds cannot be told
    if not isinstance(root, yaml.MappingNode):
        return root is not None and root.tag != _NULL
    return any(v.tag != _NULL and not (isinstance(v, yaml.MappingNode) and not v.value)
               for _, v in root.value)


def _at_risk(path: Path) -> List[Tuple[Path, str]]:
    """What the next save of ``path`` would lose for good: (the file that still
    holds it, what is wrong)."""
    there = path.exists()
    root = _compose(path) if there else None
    risks = []
    dropped = _dropped(root)
    if dropped:
        risks.append((path, "; ".join(dropped)))
    bak = _bak(path)
    if _emptied(root) and _holds_loadouts(bak):    # a removed one: the second save takes .bak
        now = "holds no loadouts" if there else "is missing"
        risks.append((bak, f"it {now}, but {bak.name}, the version before it, still has some"))
    return risks


def _keep_copy(source: Path, path: Path) -> Path:
    """Copy ``source`` to a <path>.damaged name that is free, and return it. One
    that already holds the same serves, so a save tried again adds no copy."""
    data = source.read_bytes()
    for copy_path in _copy_names(path):
        try:
            state_files.create_durably(copy_path, data, mode=stat.S_IMODE(source.stat().st_mode))
        except FileExistsError:
            if copy_path.is_file() and copy_path.read_bytes() == data:
                return copy_path
            continue
        return copy_path
    raise Unreadable(f"Nothing was changed: the save would lose part of {source.name}, and every "
                     f"name for a copy of it is taken ({path.name}.damaged and on). On the host, "
                     f"in /data/loadout-manager, move those away first")


def _keep_what_a_save_would_lose(path: Path) -> List[str]:
    """Call before ``path`` and its .bak are replaced. Returns what to tell the
    caller of the save."""
    notes = []
    for source, why in _at_risk(path):
        kept = _keep_copy(source, path)
        logger.warning("The custom loadouts file %s: %s. %s is kept as %s",
                       path, why, source.name, kept.name)
        log_event("loadout", f"Custom loadouts file: {why}. {source.name} is kept as {kept.name}")
        notes.append(f"the custom loadouts file: {why}; {source.name} is kept as {kept.name}")
    return notes


def _save_specs(specs: Dict[str, Dict], path: Path) -> None:
    try:
        dumped = yaml.dump({"loadouts": specs}, Dumper=_Dumper, sort_keys=True)
    except RecursionError:
        # A hand-edited entry can load and still be too deep to write back.
        # Refuse, rather than drop it; deleting that entry still works.
        deep = sorted(_label(n) for n, sp in specs.items() if too_deep(sp))
        raise LoadoutError([f"stored loadout(s) {deep} are {TOO_DEEP} and cannot be saved; "
                            f"delete them or fix the custom loadouts file"])
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ("# Custom loadouts written by Loadout Manager (GUI / assistant).\n"
            "# Built-in loadouts are in loadout-manager/profiles.yaml.\n"
            + dumped)
    def keep_backup(_tmp) -> None:
        if path.exists():
            state_files.copy_durably(path, _bak(path))

    state_files.replace_durably(path, body, path.with_suffix(path.suffix + ".tmp"),
                                before_replace=keep_backup)


def merge(builtins: Dict, compose_dir: Path, files: Sequence[str],
          path: Optional[Path] = None) -> Dict:
    """builtins plus every stored custom loadout that still validates. What is
    left out, the unusable built-ins included, is in skipped().

    Never raises: a missing/corrupt custom file or a loadout whose services
    left compose is logged and skipped, so the built-ins always load. A
    skipped loadout that is active is then "not defined in profiles.yaml" to
    the gates, which refuse to switch past it until it is stopped."""
    global _skipped, _unusable
    # Built locally and published in one assignment: merge() runs in several
    # request threads at once, and clearing and refilling the shared dict let
    # one request read another's half-built result (#289).
    skipped_now: Dict[str, str] = {}
    unusable_now = dict(getattr(builtins, "unusable", {}))
    try:
        merged = _merge(builtins, compose_dir, files, path, skipped_now)
    finally:
        skipped_now.update(unusable_now)
        _skipped, _unusable = skipped_now, unusable_now
    return merged


def _safe(e: BaseException) -> bool:
    """Whether str(e) can be served: a YamlParseError is written to be (#688)."""
    return isinstance(e, yaml_load.YamlParseError)


def _merge(builtins: Dict, compose_dir: Path, files: Sequence[str],
           path: Optional[Path], skipped: Dict[str, str]) -> Dict:
    # The reasons in `skipped` are served (GET /loadouts/catalog, the switch
    # refusal). OS errors and the rest name paths and internals: they go to the
    # log, and the reason is a fixed text. Passed on are only LoadoutError, which
    # describes the stored spec itself, and YamlParseError, which names just the
    # error kind, the file name and the position (#688).
    merged = dict(builtins)
    try:
        specs = load_specs(path)
    except Exception as e:
        logger.exception(f"Ignoring unreadable custom loadouts ({path or CUSTOM_PATH})")
        skipped["(custom loadouts file)"] = (f"unreadable: {e}" if _safe(e)
                                             else UNREADABLE_FILE)
        return merged
    _risk_note(path or CUSTOM_PATH)         # logged before any save
    if not specs:
        return merged
    try:
        catalog = compose_catalog(compose_dir, files)
    except Exception as e:
        logger.exception("Custom loadouts not loaded: cannot read compose files")
        skipped["(custom loadouts)"] = (f"cannot read the compose files: {e}" if _safe(e)
                                        else UNREADABLE_COMPOSE)
        return merged
    known = _with_unusable(builtins)
    others = _others(specs, catalog, known)
    for name, spec in specs.items():
        try:
            merged[name], _ = normalize(name, spec, known, catalog, others)
            merged[name]["version"] = spec_version(spec)
        except LoadoutError as e:
            logger.warning(f"Skipping custom loadout '{_label(name)}': {_label(e)}")
            skipped[_label(name)] = _label(e)
        except Exception:  # whatever a hand edit does, it costs only its own entry
            logger.exception(f"Skipping custom loadout '{_label(name)}'")
            skipped[_label(name)] = INVALID_ENTRY
    return merged


def _risk_note(path: Path) -> Optional[str]:
    """What the next save of ``path`` would lose, logged and returned; None for
    nothing. Never raises."""
    try:
        risks = _at_risk(path)
    except Exception as e:      # the save meets it again, and writes nothing
        warn_occasionally(logger, "Cannot check what a save of %s would lose (%s)",
                          path, type(e).__name__)
        return None
    if not risks:
        return None
    why = "; ".join(w for _, w in risks)
    files = " and ".join(source.name for source, _ in risks)
    warn_occasionally(logger, "The custom loadouts file %s: %s", path, why)
    return f"{why[0].upper()}{why[1:]}; {files} is copied before the next save"


def referenced_by(name: str, path: Optional[Path] = None) -> List[str]:
    """Stored custom loadouts that list `name` in incompatible_with. Deleting
    `name` would make them invalid, and invalid ones are dropped from the list."""
    try:
        specs = load_specs(path)
    except Exception:
        return []
    return sorted(_label(n) for n, sp in specs.items()
                  if n != name and name in _listed(sp, "incompatible_with"))


class Changed(Exception):
    """The stored entry is no longer the one of the version the caller sent."""


class Unreadable(Exception):
    """What a change needs cannot be read, so nothing was written. str() is served."""


def _needed(read, unreadable: str):
    try:
        return read()
    except Exception as e:
        raise Unreadable(f"Nothing was changed: {e if _safe(e) else unreadable}") from e


def write(op: str, name: str, spec: Optional[Dict], builtins: Dict,
          compose_dir: Path, files: Sequence[str],
          path: Optional[Path] = None,
          version: Optional[str] = None) -> Tuple[Optional[Dict], List[str]]:
    """op = create | update | delete. Returns (normalized profile or None, warnings).
    ``version`` (update only, optional): the spec_version() the caller read.

    Raises LoadoutError (invalid spec), KeyError (no such custom loadout),
    FileExistsError (create over an existing name), Changed (the stored entry is
    not that version) or Unreadable."""
    path = path or CUSTOM_PATH
    builtins = _with_unusable(builtins)
    with _write_lock:
        specs = _needed(lambda: load_specs(path), UNREADABLE_FILE)
        if op == "delete":
            if name not in specs:
                raise KeyError(name)
            del specs[name]
            notes = _keep_what_a_save_would_lose(path)      # first: the save drops it
            _save_specs(specs, path)
            return None, notes
        if op == "create" and (name in specs or name in builtins):
            raise FileExistsError(name)
        if op == "update" and name not in specs:
            raise KeyError(name)
        # Under the lock, so that no save comes between this and ours.
        if op == "update" and version is not None and version != spec_version(specs[name]):
            raise Changed(name)
        catalog = _needed(lambda: compose_catalog(compose_dir, files), UNREADABLE_COMPOSE)
        if too_deep(spec):      # before anything recurses into it
            raise LoadoutError([f"spec is {TOO_DEEP}"])
        clean = {k: copy.deepcopy(v) for k, v in (spec or {}).items() if v is not None}
        # The editor does not send this field, so that entries written by hand
        # survive: left out (or null) keeps the stored list, [] empties it.
        stored = specs.get(name)
        if op == "update" and "incompatible_with" not in clean and isinstance(stored, dict) \
                and stored.get("incompatible_with") is not None:
            clean["incompatible_with"] = stored["incompatible_with"]
        others = _others(specs, catalog, {name})
        profile, warnings = normalize(name, clean, builtins, catalog, others)
        specs[name] = clean
        warnings += _keep_what_a_save_would_lose(path)
        _save_specs(specs, path)
        return profile, warnings
