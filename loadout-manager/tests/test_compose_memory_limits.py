"""Every service that does not run GPU work has a memory limit (docker/compose.*.yml).

The limit is `mem_limit: ${<CONTAINER_NAME>_MEM_LIMIT:-<default>}`, documented with
the same default in docker/.env.example. Data stores default to 0 (no limit). GPU
services (GPU_SERVICES in scripts/update.sh) and the one-shot init containers have
none. A new service fails here until it is in one of those groups.
"""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"

# One-shots that are not named <service>-init-permissions.
OTHER_ONE_SHOTS = {"dify-plugin-db-init"}
# Data stores beyond the databases of scripts/lib/databases.sh.
OTHER_DATA_STORES = {("compose.storage.yml", "minio")}

SIZE = re.compile(r"0|[1-9][0-9]*[mg]")
FROM_ENV = re.compile(r"\$\{([A-Z0-9_]+):-([^}]*)\}")


def _services():
    """{(file, service): definition} of every compose file."""
    out = {}
    for path in sorted(DOCKER.glob("compose.*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for name, svc in (doc.get("services") or {}).items():
            out[path.name, name] = svc
    return out


def _shell_list(script, variable):
    """The words of VARIABLE="..." in a script, continuation lines included."""
    text = (REPO / "scripts" / script).read_text(encoding="utf-8")
    return set(re.search(rf'^{variable}="([^"]*)"', text, re.M)
               .group(1).replace("\\", " ").split())


GPU = _shell_list("update.sh", "GPU_SERVICES")


def _is_one_shot(name):
    return name.endswith("-init-permissions") or name in OTHER_ONE_SHOTS


def _is_mcp(key):
    """The MCP servers had fixed limits before the others got one."""
    return key[0] == "compose.agentic.yml" and key[1].startswith("mcp-")


def _limited():
    return {key: svc for key, svc in _services().items()
            if key[1] not in GPU and not _is_one_shot(key[1])}


def _from_env():
    """{(file, service): (variable, default)} of the limits set through docker/.env."""
    out = {}
    for key, svc in _limited().items():
        match = FROM_ENV.fullmatch(str(svc.get("mem_limit", "")))
        if match:
            out[key] = match.groups()
    return out


def _example():
    """{variable: value} of the *_MEM_LIMIT lines in docker/.env.example."""
    text = (DOCKER / ".env.example").read_text(encoding="utf-8")
    lines = re.findall(r"^# ([A-Z0-9_]+_MEM_LIMIT)=(.*)$", text, re.M)
    assert len(lines) == len(dict(lines)), "a variable is documented twice"
    return dict(lines)


def test_every_service_without_gpu_work_has_a_limit():
    services = _limited()
    assert ("compose.agentic.yml", "n8n") in services  # the scan works
    assert [key for key, svc in services.items() if "mem_limit" not in svc] == []


def test_gpu_services_have_no_limit():
    services = _services()
    gpu = {key: svc for key, svc in services.items() if key[1] in GPU}
    assert ("compose.inference.yml", "vllm-4gpu") in gpu
    limited = [key for key, svc in gpu.items()
               if "mem_limit" in svc
               or ((svc.get("deploy") or {}).get("resources") or {}).get("limits")]
    assert limited == []


def test_only_one_shots_are_exempt_as_one_shots():
    wrong = [key for key, svc in _services().items()
             if _is_one_shot(key[1]) and svc.get("restart") != "no"]
    assert wrong == []


def test_the_variable_is_named_after_the_container():
    services = {key: svc for key, svc in _limited().items() if not _is_mcp(key)}
    unnamed = [key for key, svc in services.items() if "container_name" not in svc]
    assert unnamed == [], "no container_name to name the _MEM_LIMIT variable after"
    wrong = {}
    for key, svc in services.items():
        expected = svc["container_name"].upper().replace("-", "_") + "_MEM_LIMIT"
        variable = _from_env().get(key, (None,))[0]
        if variable != expected:
            wrong[key] = (svc.get("mem_limit"), expected)
    assert wrong == {}


def test_every_limit_is_a_size():
    values = {key: str(svc["mem_limit"]) for key, svc in _limited().items()}
    values.update({key: default for key, (_, default) in _from_env().items()})
    assert {key: v for key, v in values.items() if not SIZE.fullmatch(v)} == {}


def test_the_example_documents_every_variable_with_its_default():
    assert _example() == {variable: default for variable, default in _from_env().values()}


def test_only_the_data_stores_are_unlimited_by_default():
    # A limit on a database also changes its definition, which update.sh does not
    # apply (#233): every host would be told to recreate it by hand.
    databases = {tuple(entry.split(":")) for entry in
                 _shell_list("lib/databases.sh", "DB_SERVICES")}
    unlimited = {key for key, (_, default) in _from_env().items() if default == "0"}
    assert unlimited == databases | OTHER_DATA_STORES
