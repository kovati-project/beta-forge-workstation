"""Facts in the phase 07, 08 and 10 deployment pages that can be read back from the repo.

Each test reads the fact from docker/compose.*.yml, configs/ or a script and checks
that plan/deployment/phase0{7,8}-*.md, phase10-monitoring.md (and the live
plan/steps/07 page) say the same: the Kohya config mount and the command its template
gives, the MCP images (built locally) and the folders mcp-filesystem serves, the
Alertmanager scrape job and live config path, and where Node Exporter listens.
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
PHASE07 = (REPO / "plan" / "deployment" / "phase07-training-pipeline.md").read_text(encoding="utf-8")
STEPS07 = (REPO / "plan" / "steps" / "07-training-pipeline.md").read_text(encoding="utf-8")
PHASE08 = (REPO / "plan" / "deployment" / "phase08-agentic-mcp.md").read_text(encoding="utf-8")
PHASE10 = (REPO / "plan" / "deployment" / "phase10-monitoring.md").read_text(encoding="utf-8")


def _services(name):
    return yaml.safe_load((REPO / "docker" / name).read_text(encoding="utf-8"))["services"]


def _flat(text):
    """Text with shell line continuations and runs of whitespace collapsed."""
    return re.sub(r"\s+", " ", text.replace("\\\n", " "))


def test_kohya_mounts_its_configs_and_the_pages_say_so():
    assert "../configs/kohya:/configs:ro" in _services("compose.training.yml")["kohya"]["volumes"]
    for page in (PHASE07, STEPS07):
        assert "does not mount" not in page
        assert "/configs/sdxl_lora.toml" in page


def test_kohya_command_in_the_pages_is_the_one_in_the_template():
    head = []
    for line in (REPO / "configs" / "kohya" / "sdxl_lora.toml").read_text(encoding="utf-8").splitlines():
        if not line.startswith("#"):
            break
        head.append(line.lstrip("#").strip())
    start = next(i for i, line in enumerate(head) if line.startswith("docker exec"))
    command = _flat(" ".join(head[start:start + 2]).replace("\\", " "))
    assert "--config_file /configs/sdxl_lora.toml" in command
    for page in (PHASE07, STEPS07):
        assert command in _flat(page)


def test_mcp_images_are_built_locally_not_pulled():
    services = _services("compose.agentic.yml")
    mcp = {n: s for n, s in services.items() if n.startswith("mcp-")}
    # Other mcp-* services may be added (#659); these four are the ones the page names.
    four = {"mcp-filesystem", "mcp-fetch", "mcp-browser", "mcp-code-exec"}
    assert four <= set(mcp)
    for name in four:
        assert "build" in mcp[name], name
        assert mcp[name]["image"].startswith("kovati/"), name
        assert not mcp[name].get("ports"), f"{name} is published; the page says it is not"
    assert "--build" in (REPO / "scripts" / "deploy-phase08.sh").read_text(encoding="utf-8")
    assert "node image" not in PHASE08
    assert "builds the MCP images" in PHASE08


def test_mcp_filesystem_folders_match_the_page():
    volumes = _services("compose.agentic.yml")["mcp-filesystem"]["volumes"]
    hosts = {v.split(":")[0] for v in volumes}
    assert all(v.endswith(":ro") for v in volumes)
    assert _services("compose.agentic.yml")["mcp-filesystem"]["read_only"] is True
    assert "read-only container" in PHASE08
    assert hosts == {"/data/documents", "/data/datasets", "/data/outputs", "/data/notebooks"}
    for host in hosts:
        assert f"`{host}`" in PHASE08, host
    assert "/data/{documents,datasets,outputs,notebooks}" in PHASE08


def test_alertmanager_is_a_scrape_target_and_the_page_says_so():
    jobs = [j["job_name"] for j in yaml.safe_load(
        (REPO / "configs" / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))["scrape_configs"]]
    assert "alertmanager" in jobs
    assert "Caddy, Alertmanager and one per vLLM server" in PHASE10
    assert "not a scrape target" not in PHASE10
    assert "job `alertmanager`" in PHASE10


def test_alertmanager_live_config_path_matches_compose():
    volumes = _services("compose.monitoring.yml")["alertmanager"]["volumes"]
    assert "/data/loadout-manager/alertmanager:/etc/alertmanager:ro" in volumes
    assert "/data/loadout-manager/alertmanager/alertmanager.yml" in PHASE10


def test_node_exporter_listens_on_loopback_and_the_docker_gateway_only():
    svc = _services("compose.monitoring.yml")["node-exporter"]
    assert svc["network_mode"] == "host"
    listen = [a.split("=", 1)[1] for a in svc["command"] if a.startswith("--web.listen-address=")]
    assert len(listen) == 2, listen
    assert listen[0] == "127.0.0.1:9100"
    assert listen[1].startswith("${NODE_EXPORTER_DOCKER_GATEWAY")
    assert "Grafana and Node Exporter are loopback" not in PHASE10
    assert "`127.0.0.1:9100`" in PHASE10 and "NODE_EXPORTER_DOCKER_GATEWAY" in PHASE10


def test_only_grafana_is_published_beyond_loopback():
    for name, svc in _services("compose.monitoring.yml").items():
        for entry in svc.get("ports") or []:
            if name == "grafana":
                assert entry == "3001:3000"
            else:
                assert entry.startswith("127.0.0.1:"), (name, entry)
    assert "all but Grafana are loopback only" in PHASE10


def test_deploy_phase10_starts_the_six_services_the_page_names():
    script = (REPO / "scripts" / "deploy-phase10.sh").read_text(encoding="utf-8")
    up = re.search(r"compose\.monitoring\.yml up -d ([a-z -]+)\n", script)
    assert up, "deploy-phase10.sh: no `up -d <services>` line"
    started = up.group(1).split()
    assert len(started) == 6
    assert set(started) | {"alertmanager-init-permissions"} == set(_services("compose.monitoring.yml"))
    assert "Starts the 6 monitoring containers" in PHASE10
    assert "`alertmanager-init-permissions`" in PHASE10
    assert 'PHASE10_TIMEOUT:-120' in script and "Waits up to 120s" in PHASE10


def test_storage_page_lists_every_directory_the_setup_script_creates():
    script = (REPO / "scripts" / "setup-storage-phase07.sh").read_text(encoding="utf-8")
    created = []
    for line in script.splitlines():
        m = re.match(r"\s*sudo mkdir -p (.+)$", line)
        if m:
            created += m.group(1).split()
    assert "/data/datasets/images/{raw,tagged,rejected}" in created
    for path in created:
        assert f"`{path}`" in PHASE07, path
