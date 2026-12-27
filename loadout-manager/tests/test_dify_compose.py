"""Dify in compose.agentic.yml (#244): the pieces Dify 1.x needs are there, and an
upgrade without the new keys in docker/.env cannot break the file."""
import re
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "docker" / "compose.agentic.yml"
DIFY_KEYS = ("DIFY_INNER_API_KEY", "DIFY_PLUGIN_DAEMON_KEY", "DIFY_SANDBOX_API_KEY",
             "DIFY_REDIS_PASSWORD", "DIFY_INIT_PASSWORD")


def _services():
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


def _env(svc):
    out = {}
    for item in svc.get("environment", []):
        k, _, v = item.partition("=")
        out[k] = v
    return out


def test_no_required_variable_syntax_in_the_agentic_file():
    """compose interpolates the whole file for every command over it (n8n, the MCP
    servers, a loadout switch's `down`), so a `${VAR:?}` for a key that an older
    docker/.env lacks would break all of them."""
    text = "\n".join(l for l in COMPOSE.read_text(encoding="utf-8").splitlines()
                     if not l.lstrip().startswith("#"))
    assert re.findall(r"\$\{[A-Z_]+:\?", text) == []


def test_every_dify_service_is_defined():
    names = set(_services())
    assert {"dify-api", "dify-worker", "dify-beat", "dify-web", "dify-plugin-daemon",
            "dify-sandbox", "dify-plugin-db-init", "dify-init-permissions",
            "dify-db", "dify-redis", "dify-ssrf-proxy"} <= names


def test_only_dify_api_migrates_and_the_celery_services_have_a_broker():
    svcs = _services()
    assert _env(svcs["dify-api"])["MIGRATION_ENABLED"] == "true"
    for name, mode in (("dify-worker", "worker"), ("dify-beat", "beat")):
        env = _env(svcs[name])
        assert env["MODE"] == mode and env["MIGRATION_ENABLED"] == "false"
    for name in ("dify-api", "dify-worker", "dify-beat"):
        # Dify has no default broker; without one the worker has no queue
        env = _env(svcs[name])
        assert env["CELERY_BROKER_URL"] == "redis://:${DIFY_REDIS_PASSWORD:-}@dify-redis:6379/1"
        assert env["REDIS_PASSWORD"] == "${DIFY_REDIS_PASSWORD:-}"


def test_the_keys_match_on_both_sides_of_each_connection():
    svcs = _services()
    api, worker = _env(svcs["dify-api"]), _env(svcs["dify-worker"])
    daemon, sandbox = _env(svcs["dify-plugin-daemon"]), _env(svcs["dify-sandbox"])
    for env in (api, worker):
        assert env["PLUGIN_DAEMON_KEY"] == "${DIFY_PLUGIN_DAEMON_KEY}"
        assert env["INNER_API_KEY_FOR_PLUGIN"] == "${DIFY_INNER_API_KEY}"
        assert env["CODE_EXECUTION_API_KEY"] == "${DIFY_SANDBOX_API_KEY}"
        assert env["PLUGIN_DAEMON_URL"] == "http://dify-plugin-daemon:5002"
        assert env["CODE_EXECUTION_ENDPOINT"] == "http://dify-sandbox:8194"
    assert daemon["SERVER_KEY"] == "${DIFY_PLUGIN_DAEMON_KEY}"
    assert daemon["DIFY_INNER_API_KEY"] == "${DIFY_INNER_API_KEY}"
    assert sandbox["API_KEY"] == "${DIFY_SANDBOX_API_KEY}"


def test_dify_web_reaches_the_api_by_container_name():
    env = _env(_services()["dify-web"])
    assert env["SERVER_CONSOLE_API_URL"] == "http://dify-api:5001"
    assert env["MARKETPLACE_API_URL"].startswith("https://")


def test_the_dify_keys_are_in_env_example_and_the_generators():
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    for key in DIFY_KEYS:
        assert re.search(rf"^{key}=$", example, re.MULTILINE), key
        assert f"{key}=$(gen" in script, key
        assert f" {key} " in script, key  # GENERATED_KEYS: kept across a --force re-run


# ── fail closed without `${VAR:?}` ─────────────────────────────────────────

import subprocess  # noqa: E402


def _script(svc, key):
    """The shell snippet a service runs as `bash -c <snippet>`."""
    argv = svc[key]
    assert argv[:2] == ["/bin/bash", "-c"], argv
    return argv[2].replace("$$", "$")


def _run(snippet, env, replace):
    for old, new in replace.items():
        assert old in snippet, old
        snippet = snippet.replace(old, new)
    return subprocess.run(["bash", "-c", snippet], env={"PATH": "/usr/bin:/bin", **env},
                          capture_output=True, text=True)


def test_plugin_daemon_refuses_to_start_without_its_keys():
    snippet = _script(_services()["dify-plugin-daemon"], "command")
    stand_in = {"/app/commandline migrate && exec /app/main": "echo started"}
    for env in ({}, {"SERVER_KEY": ""}, {"SERVER_KEY": "k"},
                {"SERVER_KEY": "k", "DIFY_INNER_API_KEY": ""},
                {"SERVER_KEY": "", "DIFY_INNER_API_KEY": "i"}):
        r = _run(snippet, env, stand_in)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = _run(snippet, {"SERVER_KEY": "k", "DIFY_INNER_API_KEY": "i"}, stand_in)
    assert r.returncode == 0 and r.stdout.strip() == "started"


def test_plugin_daemon_keeps_the_images_entrypoint_and_start_command():
    svc = _services()["dify-plugin-daemon"]
    assert "entrypoint" not in svc  # the image's tini stays PID 1
    assert "/app/commandline migrate && exec /app/main" in _script(svc, "command")


def test_sandbox_refuses_to_start_without_a_key_and_keeps_the_images_entrypoint():
    snippet = _script(_services()["dify-sandbox"], "entrypoint")
    stand_in = {"exec /entrypoint.sh": "echo started"}
    for env in ({}, {"API_KEY": ""}):
        r = _run(snippet, env, stand_in)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = _run(snippet, {"API_KEY": "k"}, stand_in)
    assert r.returncode == 0 and r.stdout.strip() == "started"


def test_sandbox_is_only_on_the_internal_network_with_its_clients():
    doc = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    svcs = doc["services"]
    assert doc["networks"]["dify-internal"] == {"internal": True}
    assert list(svcs["dify-sandbox"]["networks"]) == ["dify-internal"]
    for name in ("dify-api", "dify-worker"):
        assert set(svcs[name]["networks"]) == {"default", "dify-internal", "dify-backend"}
    on_internal = {n for n, s in svcs.items() if "dify-internal" in (s.get("networks") or [])}
    assert on_internal == {"dify-api", "dify-worker", "dify-sandbox", "dify-ssrf-proxy"}


def test_knowledge_bases_use_the_platform_qdrant():
    svcs = _services()
    for name in ("dify-api", "dify-worker"):
        env = _env(svcs[name])
        assert env["VECTOR_STORE"] == "qdrant" and env["QDRANT_URL"] == "http://qdrant:6333"


def test_dify_api_is_not_marked_unhealthy_while_migrating():
    hc = _services()["dify-api"]["healthcheck"]
    assert int(hc["start_period"].rstrip("s")) >= 300 and hc["retries"] >= 10


# ── dify-redis: password, fail closed, healthchecks (#290) ──────────────────

def test_every_dify_redis_client_sends_the_password():
    svcs = _services()
    assert _env(svcs["dify-redis"])["REDISCLI_AUTH"] == "${DIFY_REDIS_PASSWORD:-}"
    for name in ("dify-api", "dify-worker", "dify-beat", "dify-plugin-daemon"):
        env = _env(svcs[name])
        assert env["REDIS_HOST"] == "dify-redis", name
        assert env["REDIS_PASSWORD"] == "${DIFY_REDIS_PASSWORD:-}", name


def test_dify_redis_refuses_to_start_without_a_password():
    svc = _services()["dify-redis"]
    argv = svc["entrypoint"]
    assert argv[:2] == ["/bin/sh", "-c"], argv
    snippet = argv[2].replace("$$", "$")
    image_entrypoint = 'exec docker-entrypoint.sh redis-server --requirepass "$REDISCLI_AUTH"'
    assert image_entrypoint in snippet
    snippet = snippet.replace(image_entrypoint, 'echo "started $REDISCLI_AUTH"')
    for env in ({}, {"REDISCLI_AUTH": ""}):
        r = subprocess.run(["sh", "-c", snippet], env={"PATH": "/usr/bin:/bin", **env},
                           capture_output=True, text=True)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = subprocess.run(["sh", "-c", snippet], env={"PATH": "/usr/bin:/bin", "REDISCLI_AUTH": "pw"},
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "started pw"


def test_dify_waits_for_healthy_db_and_redis():
    svcs = _services()
    for name in ("dify-db", "dify-redis"):
        assert svcs[name].get("healthcheck"), name
    for name in ("dify-api", "dify-worker", "dify-beat"):
        deps = svcs[name]["depends_on"]
        assert deps["dify-db"]["condition"] == "service_healthy", name
        assert deps["dify-redis"]["condition"] == "service_healthy", name
    assert svcs["dify-plugin-daemon"]["depends_on"]["dify-redis"]["condition"] == "service_healthy"
    assert svcs["dify-plugin-db-init"]["depends_on"]["dify-db"]["condition"] == "service_healthy"


# ── healthchecks and start order of the rest (#290) ─────────────────────────

def test_the_probes_of_sandbox_plugin_daemon_and_web():
    svcs = _services()
    env = _env(svcs["dify-sandbox"])
    assert svcs["dify-sandbox"]["healthcheck"]["test"] == [
        "CMD", "curl", "-f", "--noproxy", "*", f"http://127.0.0.1:{env['SANDBOX_PORT']}/health"]
    env = _env(svcs["dify-plugin-daemon"])
    # the daemon logs every probe request unless this is off (default true)
    assert env["HEALTH_API_LOG_ENABLED"] == "false"
    assert svcs["dify-plugin-daemon"]["healthcheck"]["test"] == [
        "CMD", "curl", "-f", f"http://127.0.0.1:{env['SERVER_PORT']}/health/check"]
    # Alpine: no curl in dify-web
    assert svcs["dify-web"]["healthcheck"]["test"] == ["CMD", "nc", "-z", "127.0.0.1", "3000"]
    assert svcs["dify-web"]["ports"][0].endswith(":3000")


def test_the_probes_do_not_count_the_first_start_as_failure():
    svcs = _services()
    for name, seconds in (("dify-sandbox", 60), ("dify-plugin-daemon", 300), ("dify-web", 60)):
        assert int(svcs[name]["healthcheck"]["start_period"].rstrip("s")) >= seconds, name


@pytest.mark.parametrize("name,waits_for", [("dify-web", "dify-api"),
                                            ("dify-sandbox", "dify-ssrf-proxy")])
def test_web_and_sandbox_wait_for_a_healthy_dependency(name, waits_for):
    svcs = _services()
    assert svcs[name]["depends_on"][waits_for]["condition"] == "service_healthy"
    assert svcs[waits_for]["healthcheck"]["test"]


def test_sandbox_probe_does_not_go_through_the_ssrf_proxy():
    """The container's HTTP(S)_PROXY is the SSRF proxy, which refuses loopback: a probe
    through it would always fail. Runs the real command against a local server."""
    if not shutil.which("curl"):
        pytest.skip("needs curl")

    class Ok(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        argv = _services()["dify-sandbox"]["healthcheck"]["test"][1:]
        argv = [a.replace(":8194/", f":{server.server_port}/") for a in argv]
        dead = "http://127.0.0.1:9"
        env = {"PATH": "/usr/bin:/bin", "HTTP_PROXY": dead, "http_proxy": dead, "ALL_PROXY": dead}
        assert subprocess.run(argv, env=env, capture_output=True, timeout=30).returncode == 0
    finally:
        server.shutdown()
        server.server_close()


# ── first-admin setup and exposure (#329) ───────────────────────────────────

def test_dify_api_asks_for_the_init_password_before_the_first_admin():
    svcs = _services()
    assert _env(svcs["dify-api"])["INIT_PASSWORD"] == "${DIFY_INIT_PASSWORD:-}"
    # setup is served by dify-api only; the others must not carry the secret
    for name in ("dify-worker", "dify-beat", "dify-web", "dify-plugin-daemon"):
        assert "INIT_PASSWORD" not in _env(svcs[name]), name


def test_dify_api_is_published_on_loopback_only():
    assert _services()["dify-api"]["ports"] == ["127.0.0.1:5001:5001"]


def test_init_password_generators_stay_within_difys_30_characters():
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert re.search(r"^DIFY_INIT_PASSWORD=\$\(gen30\)$", script, re.M)
    assert re.search(r"^gen30\(\)\s*\{ gen32 \| cut -c1-30; \}$", script, re.M)
    assert "HEX_KEY_BYTES=15 ensure_hex_keys DIFY_INIT_PASSWORD" in script
    from config import GENERATED_SECRETS, MANAGED_SECRETS, OPTIONAL_SECRETS, SECRET_HEX_BYTES
    assert "DIFY_INIT_PASSWORD" in GENERATED_SECRETS and "DIFY_INIT_PASSWORD" in OPTIONAL_SECRETS
    assert MANAGED_SECRETS["DIFY_INIT_PASSWORD"]["rotate"]      # never rotated (token_urlsafe(32) is 43)
    assert 2 * SECRET_HEX_BYTES["DIFY_INIT_PASSWORD"] <= 30


@pytest.fixture
def tree(tmp_path):
    if not shutil.which("openssl") or not shutil.which("bash"):
        pytest.skip("needs bash and openssl")
    (tmp_path / "scripts" / "lib").mkdir(parents=True)
    (tmp_path / "docker").mkdir()
    shutil.copy(REPO / "scripts" / "init-secrets.sh", tmp_path / "scripts")
    for lib in ("env-file.sh", "workstation-host.sh"):
        shutil.copy(REPO / "scripts" / "lib" / lib, tmp_path / "scripts" / "lib")
    return tmp_path


def test_ensure_dify_keys_adds_a_30_hex_init_password_and_keeps_existing(tree):
    env = tree / "docker" / ".env"
    env.write_text("A=1\nDIFY_REDIS_PASSWORD=keep\n")
    r = subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), "--ensure-dify-keys"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    values = dict(l.split("=", 1) for l in env.read_text().splitlines())
    assert values["A"] == "1" and values["DIFY_REDIS_PASSWORD"] == "keep"
    assert re.fullmatch(r"[0-9a-f]{30}", values["DIFY_INIT_PASSWORD"])
    assert re.fullmatch(r"[0-9a-f]{64}", values["DIFY_INNER_API_KEY"])
    assert values["DIFY_INIT_PASSWORD"] not in r.stdout + r.stderr       # never printed
    before = env.read_text()
    r = subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), "--ensure-dify-keys"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and env.read_text() == before               # never rotated


# ── SSRF proxy (#305) ───────────────────────────────────────────────────────

import functools  # noqa: E402
import ipaddress  # noqa: E402
import random  # noqa: E402

SQUID_CONF = REPO / "configs" / "dify" / "ssrf-proxy" / "squid.conf"
PROXY_URL = "http://dify-ssrf-proxy:3128"


def test_ssrf_proxy_service_is_pinned_unpublished_and_unprivileged():
    svc = _services()["dify-ssrf-proxy"]
    image = svc["image"]
    # Dify's compose uses ubuntu/squid; pinned by digest (the tags are rebuilt in place)
    m = re.fullmatch(r"ubuntu/squid:\$\{DIFY_SSRF_PROXY_TAG:-([^@}]+)@sha256:([0-9a-f]{64})\}", image)
    assert m, image
    assert "ports" not in svc and "expose" not in svc
    assert svc["cap_drop"] == ["ALL"] and "cap_add" not in svc
    assert "no-new-privileges:true" in svc["security_opt"]
    # not read-only: the image's pebble supervisor writes /var/lib/pebble/default
    assert "read_only" not in svc and "tmpfs" not in svc
    assert svc["command"] == ["--verbose"]  # pebble enter: squid's log to docker logs
    assert "user" not in svc  # the image's non-root user
    assert svc["volumes"] == ["../configs/dify/ssrf-proxy/squid.conf:/etc/squid/squid.conf:ro"]
    assert set(svc["networks"]) == {"default", "dify-internal"}
    assert svc["healthcheck"]["test"][0] == "CMD"


def test_dify_sends_its_outbound_requests_through_the_proxy():
    svcs = _services()
    for name in ("dify-api", "dify-worker", "dify-plugin-daemon"):
        env = _env(svcs[name])
        assert env["SSRF_PROXY_HTTP_URL"] == PROXY_URL, name
        assert env["SSRF_PROXY_HTTPS_URL"] == PROXY_URL, name
        assert "SSRF_PROXY_ALL_URL" not in env, name
    for name in ("dify-api", "dify-worker"):
        assert svcs[name]["depends_on"]["dify-ssrf-proxy"]["condition"] == "service_started", name


def test_plugin_processes_keep_direct_access_to_the_model_servers():
    """Plugin daemon 0.6.15 hands a plugin process HTTP(S)_PROXY only; through the
    proxy, model provider plugins could not reach vLLM / Ollama on ai-workstation."""
    env = _env(_services()["dify-plugin-daemon"])
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "PLUGIN_RUNTIME_HTTP_PROXY", "PLUGIN_RUNTIME_HTTPS_PROXY"):
        assert key not in env, key


def test_sandbox_has_network_only_through_the_proxy():
    svc = _services()["dify-sandbox"]
    env = _env(svc)
    # Dify 1.20 sends enable_network=true on every run; false makes the sandbox refuse them
    assert env["ENABLE_NETWORK"] == "true"
    assert env["HTTP_PROXY"] == PROXY_URL and env["HTTPS_PROXY"] == PROXY_URL
    assert list(svc["networks"]) == ["dify-internal"]


def _squid():
    lines = []
    for raw in SQUID_CONF.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line.split())
    return lines


@functools.cache
def _denied_networks():
    return [ipaddress.ip_network(l[3]) for l in _squid()
            if l[:3] == ["acl", "to_private_networks", "dst"]]


def _blocked(addr):
    ip = ipaddress.ip_address(addr)
    if ip.version == 6 and ip.ipv4_mapped is not None:  # squid keeps IPv4 as mapped
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in _denied_networks())


def test_squid_refuses_private_targets_before_it_allows_anything():
    rules = [l[1:] for l in _squid() if l[0] == "http_access"]
    assert rules[-1] == ["deny", "all"]
    first_allow = next(i for i, r in enumerate(rules) if r[0] == "allow")
    refusals = rules[:first_allow]
    for acl in ("to_private_networks", "to_localhost", "to_linklocal", "manager"):
        assert ["deny", acl] in refusals, acl
    # nothing is allowed by destination (no allow-list), only by client
    assert {tuple(r) for r in rules[first_allow:-1]} == {("allow", "client_localnet"), ("allow", "localhost")}
    assert ["http_port", "3128"] in _squid()
    assert ["cache", "deny", "all"] in _squid()
    # no include: Ubuntu's conf.d/debian.conf would `allow localnet` for any target
    assert not any(l[0] == "include" for l in _squid())


@pytest.mark.parametrize("addr", [
    "10.1.2.3", "172.17.0.1", "172.20.0.5", "192.168.1.104", "127.0.0.1", "127.255.255.254",
    "169.254.169.254", "100.100.100.200", "100.64.0.1", "0.0.0.0", "0.1.2.3", "224.0.0.1",
    "239.255.255.250", "255.255.255.255", "240.0.0.1", "198.18.0.1", "192.0.0.8",
    "192.0.2.1", "198.51.100.1", "203.0.113.1", "192.88.99.1",
    "::", "::1", "::127.0.0.1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "::ffff:10.0.0.1",
    "fd00:ec2::254", "fc00::1", "fe80::1", "fec0::1", "ff02::1", "64:ff9b::7f00:1",
    "64:ff9b:1::1", "100::1", "2001::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    "2001:db8::1", "2002:7f00:1::", "2002:c0a8:101::1", "3fff::1", "5f00::1",
])
def test_squid_refuses(addr):
    assert _blocked(addr)


@pytest.mark.parametrize("addr", [
    "1.1.1.1", "8.8.8.8", "93.184.215.14", "104.16.0.1", "185.199.108.153",
    "2606:4700::1111", "2a00:1450:4001:80b::200e", "2620:fe::fe",
])
def test_squid_forwards_public_addresses(addr):
    assert not _blocked(addr)


def test_squid_ipv4_policy_matches_mcp_fetchs():
    """Same rule as mcp-fetch's egress guard (#272/#336): refuse unless global unicast.
    Random addresses, fixed seed; 192.0.0.0/24 is refused whole (Python counts two of
    its hosts as global)."""
    rng = random.Random(305)
    special = ipaddress.ip_network("192.0.0.0/24")
    for _ in range(50000):
        ip = ipaddress.IPv4Address(rng.getrandbits(32))
        if ip in special:
            continue
        assert _blocked(str(ip)) == (not ip.is_global or ip.is_multicast), ip
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"):
        n = ipaddress.ip_network(net)
        for ip in (n.network_address, n.broadcast_address):
            assert _blocked(str(ip)), ip
