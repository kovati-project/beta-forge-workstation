"""#68: mcp-browser and mcp-fetch have no network but mcp-isolated; mcp-relay and
mcp-egress are the way in and out. What the network then really lets through is
checked in CI against the containers (docker/mcp/gateway/tests/isolation_probe.sh)."""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DOC = yaml.safe_load((REPO / "docker" / "compose.agentic.yml").read_text(encoding="utf-8"))
SVCS = DOC["services"]
SERVERS = {"mcp-browser": 3101, "mcp-fetch": 3103}


def _networks(name):
    nets = SVCS[name].get("networks") or {"default": {}}
    return {n: {} for n in nets} if isinstance(nets, list) else {n: c or {} for n, c in nets.items()}


def test_the_network_has_no_way_out_and_nobody_else_on_it():
    net = DOC["networks"]["mcp-isolated"]
    assert net["internal"] is True and net["enable_ipv6"] is False
    # without this the host answers on the bridge's address
    assert net["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    members = {n for n in SVCS if "mcp-isolated" in _networks(n)}
    assert members == {*SERVERS, "mcp-relay", "mcp-egress"}
    assert DOC["networks"]["mcp-outbound"]["enable_ipv6"] is False
    assert {n for n in SVCS if "mcp-outbound" in _networks(n)} == {"mcp-egress"}


def test_who_is_on_which_network():
    for name in SERVERS:
        assert set(_networks(name)) == {"mcp-isolated"}, name
        assert "network_mode" not in SVCS[name] and "extra_hosts" not in SVCS[name]
    assert set(_networks("mcp-relay")) == {"default", "mcp-isolated"}
    assert set(_networks("mcp-egress")) == {"mcp-isolated", "mcp-outbound"}


def test_the_relay_takes_the_names_and_dials_each_server_by_its_own_alias():
    relay = _networks("mcp-relay")
    # It listens on the address of a name it has on the clients' network only.
    assert sorted(relay["default"]["aliases"]) == sorted([*SERVERS, "mcp-relay-clients"])
    assert not relay["mcp-isolated"].get("aliases")
    routes = {}
    for name, port in SERVERS.items():
        # On mcp-isolated the plain name means the server, on ai-workstation the
        # relay itself, and the relay is on both: it must not dial the plain name.
        alias = f"{name}-isolated"
        assert _networks(name)["mcp-isolated"]["aliases"] == [alias]
        routes[f"{port}={alias}:{port}"] = name
    listen, *command = SVCS["mcp-relay"]["command"]
    assert listen == "--listen=mcp-relay-clients"
    assert sorted(command) == sorted(routes)
    assert "'mcp-relay-clients'" in SVCS["mcp-relay"]["healthcheck"]["test"][-1]


def test_both_servers_send_their_requests_to_the_egress_proxy():
    assert "MCP_EGRESS_PROXY=mcp-egress:3128" in SVCS["mcp-browser"]["environment"]
    command = SVCS["mcp-fetch"]["command"]
    # after the "--": an argument of the fetch server, not of mcp-proxy
    assert command.index("--proxy-url=http://mcp-egress:3128") > command.index("/opt/fetch/bin/mcp-server-fetch")
    for name in SERVERS:
        assert set(SVCS[name]["depends_on"]) == {"mcp-relay", "mcp-egress"}


def test_the_gateway_containers_are_unprivileged_and_hold_no_token():
    for name in ("mcp-relay", "mcp-egress"):
        svc = SVCS[name]
        assert "environment" not in svc and "env_file" not in svc
        assert "ports" not in svc and "volumes" not in svc
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
        assert svc["security_opt"] == ["no-new-privileges:true"]
        assert svc["mem_limit"] and svc["pids_limit"] and svc["healthcheck"]["test"]
    # Built from one Dockerfile; a tag each, so that the two builds never race for one.
    assert SVCS["mcp-relay"]["image"] != SVCS["mcp-egress"]["image"]
    dockerfile = (REPO / "docker/mcp/gateway/Dockerfile").read_text(encoding="utf-8")
    for name in ("mcp-relay", "mcp-egress"):
        target = SVCS[name]["build"]["target"]
        assert re.search(rf"^FROM \S+ AS {target}$", dockerfile, re.M)
    assert re.search(r"^USER node$", dockerfile, re.M)
