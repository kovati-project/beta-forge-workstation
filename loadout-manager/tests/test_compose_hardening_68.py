"""#68: container hardening of the non-GPU services.

Static checks on the compose files; nothing is started. The GPU services (vLLM,
whisper, ComfyUI, InvokeAI, the training stack) are not covered yet: they are the
part of #68 that is still open.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"

# Compose files whose services must all be hardened, minus the exceptions below.
NON_GPU_FILES = ("compose.agentic.yml", "compose.auth.yml", "compose.caddy.yml",
                 "compose.codegen.yml", "compose.loadout.yml", "compose.monitoring.yml",
                 "compose.storage.yml", "compose.voice.yml", "compose.webui.yml",
                 "compose.studio.yml")

# Service -> why it has no `cap_drop: [ALL]`. Each one says so in its compose file.
NO_CAP_DROP = {
    "dify-sandbox": "chroots and installs seccomp filters per run; internal network only",
    "openhands": "Docker socket (read-write): root-equivalent anyway",
    "loadout-manager": "Docker socket: root-equivalent anyway",
    "dcgm-exporter": "needs CAP_SYS_ADMIN for DCGM",
    "cadvisor": "privileged, reads host and container metrics",
    "piper": "s6-overlay supervisor; capability set not verified on the host yet",
    # GPU services in compose.studio.yml, still open in #68
    "comfyui": "GPU service, not done yet",
    "invokeai": "GPU service, not done yet",
}


def _doc(name):
    return yaml.safe_load((DOCKER / name).read_text(encoding="utf-8"))


def _services(name):
    return _doc(name)["services"]


def _non_gpu_services():
    for f in NON_GPU_FILES:
        for name, svc in _services(f).items():
            yield f, name, svc


@pytest.mark.parametrize("f,name,svc", list(_non_gpu_services()),
                         ids=lambda v: v if isinstance(v, str) else "")
def test_service_drops_all_capabilities_or_is_a_listed_exception(f, name, svc):
    if name in NO_CAP_DROP:
        assert svc.get("cap_drop") != ["ALL"], f"{name} is hardened now: drop it from NO_CAP_DROP"
        text = (DOCKER / f).read_text(encoding="utf-8")
        start = text.index(f"\n  {name}:\n") + 1
        end = re.search(r"^  \S", text[start + 3:], re.M)
        block = text[start:start + 3 + end.start()] if end else text[start:]
        assert "#68" in block, f"{name}: say in its compose block why it keeps its capabilities (#68)"
        return
    assert svc.get("cap_drop") == ["ALL"], f"{f}:{name}"
    assert "no-new-privileges:true" in svc.get("security_opt", []), f"{f}:{name}"


def test_the_exception_list_has_no_stale_entries():
    names = {n for _, n, _ in _non_gpu_services()}
    assert set(NO_CAP_DROP) <= names


# ── non-root (#43) ───────────────────────────────────────────────────────────

def _uid(svc):
    return int(str(svc["user"]).split(":")[0])


def _init_chowns(script):
    """{container path: uid} an *-init-permissions script hands over."""
    m = re.search(r"for d in ([^;]+); do.*?chown -R (\d+):\2", script, re.S)
    if m:
        return {p: int(m.group(2)) for p in m.group(1).split()}
    return {p: int(u) for u, p in re.findall(r"^\s*chown -R (\d+):\1 (\S+)$", script, re.M)}


def _mounts(svc):
    return {v.split(":")[1]: v.split(":")[0] for v in svc.get("volumes", [])}


def test_caddy_runs_as_its_own_user_and_binds_low_ports_without_capabilities():
    svcs = _services("compose.caddy.yml")
    caddy = svcs["caddy"]
    assert _uid(caddy) == 10080
    assert caddy["cap_drop"] == ["ALL"] and "cap_add" not in caddy
    assert "net.ipv4.ip_unprivileged_port_start=0" in caddy["sysctls"]
    assert caddy["depends_on"]["caddy-init-permissions"]["condition"] == \
        "service_completed_successfully"


INIT_BACKED = (("compose.caddy.yml", "caddy"), ("compose.storage.yml", "minio"),
               ("compose.storage.yml", "qdrant"))


@pytest.mark.parametrize("compose_file,name", INIT_BACKED)
def test_init_hands_exactly_its_services_writable_mounts_to_its_user(compose_file, name):
    """Each non-root service has its own init, which chowns that service's writable
    mounts and nothing else: Qdrant's volume must not change owner when MinIO is
    recreated, under a root Qdrant that is report-only (#233)."""
    svcs = _services(compose_file)
    svc, init = svcs[name], svcs[f"{name}-init-permissions"]
    writable = {src for dst, src in _mounts(svc).items()
                if not any(v.startswith(f"{src}:{dst}:ro") for v in svc["volumes"])}
    chowned = _init_chowns(init["entrypoint"][-1])
    init_mounts = _mounts(init)
    assert set(init_mounts) == set(chowned), name          # mounts only what it chowns
    assert {init_mounts[p] for p in chowned} == writable, name
    assert set(chowned.values()) == {_uid(svc)}, name
    assert _uid(svc) != 0, name
    assert init["restart"] == "no" and init["network_mode"] == "none"
    assert init["cap_drop"] == ["ALL"] and init["cap_add"] == ["CHOWN", "DAC_OVERRIDE"]


@pytest.mark.parametrize("compose_file,name", INIT_BACKED)
def test_its_init_is_the_only_dependency(compose_file, name):
    """compose_deps.deps_flag drops --no-deps for these, so `up` must have nothing
    else to start: their init, and only it."""
    deps = _services(compose_file)[name]["depends_on"]
    assert deps == {f"{name}-init-permissions": {"condition": "service_completed_successfully"}}


def test_qdrant_uses_the_unprivileged_build():
    svc = _services("compose.storage.yml")["qdrant"]
    assert svc["image"].endswith("-unprivileged}"), svc["image"]
    assert _uid(svc) == 1000                     # the image's own qdrant user


# ── network isolation ───────────────────────────────────────────────────────

def test_dify_database_and_redis_are_on_an_internal_network_only():
    doc = _doc("compose.agentic.yml")
    svcs = doc["services"]
    assert doc["networks"]["dify-backend"] == {"internal": True}
    for name in ("dify-db", "dify-redis"):
        assert svcs[name]["networks"] == ["dify-backend"], name
    members = {n for n, s in svcs.items() if "dify-backend" in (s.get("networks") or [])}
    assert members == {"dify-db", "dify-redis", "dify-api", "dify-worker", "dify-beat",
                       "dify-plugin-daemon", "dify-plugin-db-init"}
    # every service that names dify-db or dify-redis in its environment is a member
    for n, s in svcs.items():
        env = " ".join(s.get("environment", []))
        if re.search(r"\bdify-(db|redis)\b", env + " ".join(map(str, s.get("entrypoint", [])))):
            assert n in members, n


def test_authentik_database_and_redis_are_on_an_internal_network_only():
    doc = _doc("compose.auth.yml")
    svcs = doc["services"]
    assert doc["networks"]["ai-auth-backend"]["internal"] is True
    for name in ("postgres", "redis"):
        assert svcs[name]["networks"] == ["ai-auth-backend"], name
    for name in ("authentik", "authentik-worker"):
        assert set(svcs[name]["networks"]) == {"ai-auth", "ai-auth-backend"}, name
    # Caddy's forward_auth reaches authentik on ai-auth, never the backend
    assert "ai-auth-backend" not in _services("compose.caddy.yml")["caddy"]["networks"]
