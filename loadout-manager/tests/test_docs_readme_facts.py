"""README.md facts that can be read back from the repository.

The top-level README lists the host ports published on all interfaces, the compose
stacks and the built-in loadouts with their GPUs and VRAM. Each of those is compared
here with docker/compose.*.yml and loadout-manager/profiles.yaml, so a new public port,
a new stack, or a loadout added, removed or moved to other GPUs or another VRAM figure
fails until the README says so too. Not covered: the port numbers in the "What's
running" table and services without `ports:` (such as `network_mode: host`).
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
README = (REPO / "README.md").read_text(encoding="utf-8")
COMPOSE_FILES = sorted((REPO / "docker").glob("compose.*.yml"))


def _published_ports():
    """{host port: loopback?} for every `ports:` entry of every compose file."""
    found = {}
    for path in COMPOSE_FILES:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, svc in (doc.get("services") or {}).items():
            for entry in svc.get("ports") or []:
                assert isinstance(entry, str), f"{path.name}: {name}: long-form port {entry!r} not handled here"
                parts = entry.split("/")[0].split(":")
                assert "[" not in entry, f"{path.name}: {name}: IPv6 bind {entry!r} not handled here"
                if len(parts) == 3:
                    ip, host = parts[0], parts[1]
                elif len(parts) == 2:
                    ip, host = "", parts[0]
                else:
                    raise AssertionError(f"{path.name}: {name}: port {entry!r} has no host port")
                assert host.isdigit(), f"{path.name}: {name}: host port {entry!r} is not a plain number"
                found.setdefault(host, set()).add(ip == "127.0.0.1")
    return found


def test_readme_lists_exactly_the_ports_published_on_all_interfaces():
    line = re.search(r"^Host ports on all interfaces: ([0-9, ]+)\.$", README, re.M)
    assert line, "README.md: the 'Host ports on all interfaces:' line is missing"
    listed = {p.strip() for p in line.group(1).split(",")}
    public = {port for port, loopback in _published_ports().items() if False in loopback}
    assert listed == public


def test_the_port_scan_sees_loopback_and_public_ports():
    ports = _published_ports()
    assert ports["8800"] == {False}        # loadout-manager, all interfaces
    assert ports["8002"] == {True}         # vllm-4gpu, loopback only


def _table_after(heading_cells):
    """Rows (lists of cells) of the README table whose header row starts with heading_cells."""
    lines = README.splitlines()
    for i, text in enumerate(lines):
        cells = [c.strip() for c in text.strip().strip("|").split("|")]
        if cells[:len(heading_cells)] == heading_cells:
            rows = []
            for row in lines[i + 2:]:
                if not row.startswith("|"):
                    break
                rows.append([c.strip() for c in row.strip().strip("|").split("|")])
            return rows
    raise AssertionError(f"README.md: no table with header {heading_cells}")


def test_readme_stack_table_names_every_compose_file():
    listed = {row[0].strip("`") for row in _table_after(["File", "Services"])}
    assert listed == {p.name for p in COMPOSE_FILES}


def test_readme_loadout_table_matches_profiles_yaml():
    profiles = yaml.safe_load((REPO / "loadout-manager" / "profiles.yaml").read_text(encoding="utf-8"))["profiles"]
    rows = _table_after(["Profile", "GPUs", "VRAM (GiB)"])
    listed = {row[0].strip("`"): row for row in rows}
    assert set(listed) == set(profiles)
    for name, row in listed.items():
        assert float(row[2]) == profiles[name]["vram_required_gb"], name
        gpus = {"0", "1", "2", "3"} if row[1] == "all" else set(re.findall(r"\d", row[1]))
        assert gpus == set(profiles[name]["exclusive_gpus"]), name
