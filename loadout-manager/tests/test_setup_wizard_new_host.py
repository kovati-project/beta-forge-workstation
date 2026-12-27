"""
The setup wizard on a new machine: WireGuard keys without the `wg` binary
(the image has none), finished one-shot containers, request bodies, a
docker/.env that cannot be read, sizes in GiB and the saved network choice.

Kept beside test_setup_api.py, which covers the rest of /api/setup/*. All key
material here is public (RFC 7748) or made up.
"""

import base64
import json
import logging
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from conftest import ENV_SAMPLE, NVML

REPO = Path(__file__).resolve().parents[2]
GIB = 1024 ** 3

# RFC 7748 section 6.1: Alice's and Bob's (private, public), hex.
RFC7748_PAIRS = [
    ("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a",
     "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"),
    ("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb",
     "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"),
]


def _b64(data) -> str:
    return base64.b64encode(bytes.fromhex(data) if isinstance(data, str) else data).decode()


def _env(api):
    return dict(l.split("=", 1) for l in api.env_file.read_text().splitlines()
                if l and not l.startswith("#") and "=" in l)


def _without_wg(api):
    """The loadout-manager image: there is no `wg` to run."""
    def rule(c):
        if c.cmd and c.cmd[0] == "wg":
            return FileNotFoundError(2, "No such file or directory: 'wg'")
    api.docker.rules.append(rule)


def _store_key(api, text: str) -> Path:
    key = api.setup._wg_key_file()
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(text)
    return key


def _sse_lines(text):
    return [l[len("data: "):] for l in text.splitlines() if l.startswith("data: ")]


# ── WireGuard without the binary ────────────────────────────────────────────

def test_network_needs_no_wg_binary(api):
    _without_wg(api)
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200, r.text
    key = base64.b64decode(api.setup._wg_key_file().read_text().strip(), validate=True)
    assert len(key) == 32
    # clamped as `wg genkey` clamps: RFC 7748 section 5
    assert key[0] & 7 == 0 and key[31] & 0x80 == 0 and key[31] & 0x40
    public = r.json()["wireguard_pubkey"]
    assert len(base64.b64decode(public, validate=True)) == 32
    assert _env(api)["WIREGUARD_PUBKEY"] == public
    assert not [c for c in api.docker.calls if c.cmd and c.cmd[0] == "wg"]


@pytest.mark.parametrize("fill, first, last", [(b"\xff", 248, 127), (b"\x00", 0, 64)])
def test_a_new_key_is_clamped_whatever_the_random_bytes(api, monkeypatch, fill, first, last):
    _without_wg(api)
    monkeypatch.setattr(api.setup.pysecrets, "token_bytes", lambda n: fill * n)
    assert api.client.post("/api/setup/network", json={}).status_code == 200
    key = base64.b64decode(api.setup._wg_key_file().read_text().strip())
    assert (key[0], key[31], key[1:31]) == (first, last, fill * 30)


@pytest.mark.parametrize("private, public", RFC7748_PAIRS, ids=["alice", "bob"])
def test_public_key_is_x25519_of_the_stored_key(api, private, public):
    _without_wg(api)
    _store_key(api, _b64(private) + "\n")
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200, r.text
    assert r.json()["wireguard_pubkey"] == _b64(public)
    assert api.setup._wg_key_file().read_text() == _b64(private) + "\n"     # reused, not rewritten


@pytest.mark.parametrize("stored", [
    "", "not base64 at all!", _b64(b"k" * 31), _b64(b"k" * 33), "é" * 44,
], ids=["empty", "junk", "31 bytes", "33 bytes", "not ascii"])
def test_a_stored_key_that_is_no_key_fails_without_showing_it(api, caplog, stored):
    _without_wg(api)
    api.env_file.write_text(ENV_SAMPLE)
    key = _store_key(api, stored)
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 500
    assert r.json()["detail"]["message"] == \
        "The WireGuard key could not be read, stored or used; see the loadout-manager log"
    assert api.env_file.read_text() == ENV_SAMPLE
    assert key.read_text() == stored                    # never replaced
    assert str(key) in caplog.text
    if stored:
        assert stored not in caplog.text + r.text


def test_an_unstorable_new_key_fails_without_writing_env(api):
    _without_wg(api)
    api.env_file.write_text(ENV_SAMPLE)
    directory = api.setup._wg_key_file().parent
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.write_text("a file where the directory should be")
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 500
    assert r.json()["detail"]["message"].startswith("The WireGuard key could not be")
    assert str(directory) not in r.text
    assert api.env_file.read_text() == ENV_SAMPLE


# ── the saved network choice ────────────────────────────────────────────────

def test_a_later_network_post_without_a_choice_keeps_the_saved_one(api):
    _without_wg(api)
    assert api.client.post("/api/setup/network", json={"enable_caddy": False}).status_code == 200
    for kwargs in ({"json": {}}, {}, {"json": {"enable_caddy": None}},
                   {"json": {"lan_ip": "192.168.1.20"}}):
        r = api.client.post("/api/setup/network", **kwargs)
        assert r.status_code == 200, r.text
        assert r.json()["caddy_enabled"] is False, kwargs
        assert _env(api)["CADDY_ENABLED"] == "false", kwargs


def test_the_choice_can_still_be_changed(api):
    _without_wg(api)
    api.client.post("/api/setup/network", json={"enable_caddy": False})
    r = api.client.post("/api/setup/network", json={"enable_caddy": True})
    assert r.json()["caddy_enabled"] is True and _env(api)["CADDY_ENABLED"] == "true"
    r = api.client.post("/api/setup/network", params={"enable_caddy": "false"})
    assert r.json()["caddy_enabled"] is False and _env(api)["CADDY_ENABLED"] == "false"


def test_a_first_run_without_a_choice_still_records_enabled(api):
    _without_wg(api)
    assert api.client.post("/api/setup/network", json={}).json()["caddy_enabled"] is True
    assert _env(api)["CADDY_ENABLED"] == "true"


@pytest.mark.parametrize("line, enabled", [
    (None, True), ("", True), ("CADDY_ENABLED=", True), ("CADDY_ENABLED=true", True),
    ("CADDY_ENABLED=false", False), ('export CADDY_ENABLED="False"', False),
    ("CADDY_ENABLED= f alse", False), ("CADDY_ENABLED=0", True),
])
def test_get_network_reports_the_choice_as_the_host_scripts_read_it(api, line, enabled):
    """caddy_disabled in scripts/lib/boot-services.sh: only "false" turns it off."""
    if line is not None:
        api.env_file.write_text(line + "\n")
    r = api.client.get("/api/setup/network")
    assert r.status_code == 200, r.text
    assert r.json() == {"caddy_enabled": enabled}


def test_reading_the_network_choice_needs_sign_in_like_the_other_routes(api):
    """Only /api/setup/status is open before sign-in."""
    from api import access
    assert access.is_protected("GET", "/api/setup/network")


# ── one-shot containers in the validation ───────────────────────────────────

def _stack(api, monkeypatch, rows, services):
    monkeypatch.setattr(api.setup, "CORE_STACKS", ["compose.storage.yml"])
    api.client.post("/api/setup/generate-secrets")
    api.exec.on(lambda a: a[-2:] == ["config", "--services"], lines=services)
    api.exec.on(lambda a: "ps" in a and "--format" in a, lines=[json.dumps(r) for r in rows])


MINIO = {"Service": "minio", "State": "running", "Health": "healthy", "ExitCode": 0}


def _init(state="exited", code=0, name="minio-init-permissions"):
    row = {"Service": name, "State": state, "Health": ""}
    if code is not None:
        row["ExitCode"] = code
    return row


@pytest.mark.parametrize("name", ["minio-init-permissions", "dify-plugin-db-init"])
def test_a_one_shot_that_exited_0_is_done(api, monkeypatch, name):
    _stack(api, monkeypatch, [MINIO, _init(name=name)], ["minio", name])
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert f"✓ {name}" in lines, lines
    assert "Progress: 3/3" in lines
    assert lines[-1] == "✓ Validation complete"


@pytest.mark.parametrize("row, why", [
    (_init(code=1), "exited with code 1"),
    (_init(code=137), "exited with code 137"),
    (_init(code=None), "exited with code unknown"),
    (_init(state="dead", code=0), "dead"),
    (_init(state="created", code=0), "created"),
])
def test_a_one_shot_that_did_not_succeed_still_fails(api, monkeypatch, row, why):
    _stack(api, monkeypatch, [MINIO, row], ["minio", "minio-init-permissions"])
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert f"✗ minio-init-permissions: {why}" in lines, lines
    assert lines[-1].startswith("✗ Validation failed: 1 of 3")


def test_a_one_shot_that_was_never_created_still_fails(api, monkeypatch):
    _stack(api, monkeypatch, [MINIO], ["minio", "minio-init-permissions"])
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✗ minio-init-permissions: not created" in lines


def test_a_long_running_service_that_exited_0_still_fails(api, monkeypatch):
    _stack(api, monkeypatch, [{**MINIO, "State": "exited", "Health": ""}], ["minio"])
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✗ minio: exited" in lines


def test_every_one_shot_of_the_compose_files_is_known_by_its_name(api):
    """The rule of is_one_shot (scripts/lib/boot-services.sh): every restart "no"
    service, and no other."""
    found = 0
    for path in sorted((REPO / "docker").glob("compose.*.yml")):
        for name, spec in (yaml.safe_load(path.read_text()).get("services") or {}).items():
            one_shot = str((spec or {}).get("restart")) == "no"
            found += one_shot
            assert api.setup._is_one_shot(name) == one_shot, f"{path.name}: {name}"
    assert found >= 4


# ── request bodies ──────────────────────────────────────────────────────────

def _refused(r, field):
    assert r.status_code == 422, r.text[:300]
    assert field in r.json()["detail"]["message"]
    assert len(r.content) < 2000


@pytest.mark.parametrize("hardware, field", [
    ({"gpus": 4}, "gpus"),
    ({"gpus": "four"}, "gpus"),
    ({"gpus": [1, 2]}, "gpus"),
    ({"gpus": [{}] * 257}, "gpus"),
    ({"nvlink_pairs": [[0, 1]] * 257}, "nvlink_pairs"),
    ({"nvlink_pairs": [[0, 1, 2]]}, "nvlink_pairs"),
    ({"total_vram_gb": "x" * 100_000}, "total_vram_gb"),
    ({"total_vram_gb": -1}, "total_vram_gb"),
])
def test_recommend_refuses_a_hardware_report_it_cannot_use(api, hardware, field):
    _refused(api.client.post("/api/setup/recommend", json=hardware), field)


@pytest.mark.parametrize("number", ["NaN", "Infinity"])
def test_recommend_refuses_a_vram_that_is_no_number(api, number):
    r = api.client.post("/api/setup/recommend", content=f'{{"total_vram_gb": {number}}}',
                        headers={"Content-Type": "application/json"})
    _refused(r, "total_vram_gb")


def test_recommend_takes_the_whole_probe_answer(api):
    """What the wizard sends back: the probe's own result."""
    probed = api.client.post("/api/setup/probe").json()
    r = api.client.post("/api/setup/recommend", json=probed)
    assert r.status_code == 200, r.text
    assert r.json() == {"recommended": "inference-4gpu",
                        "reason": "4 GPU(s), no NVLink, 96GiB VRAM", "missing_gpus": {},
                        "short_memory": {}}


@pytest.mark.parametrize("body, field", [
    ({"enable_caddy": "banana"}, "enable_caddy"),
    ({"enable_caddy": 2}, "enable_caddy"),
    ({"enable_caddy": []}, "enable_caddy"),
    ({"lan_ip": 5}, "lan_ip"),
    ({"lan_ip": ["10.0.0.1"]}, "lan_ip"),
    ({"lan_ip": "1" * 65}, "lan_ip"),
])
def test_network_refuses_a_bad_body_and_writes_nothing(api, body, field):
    _without_wg(api)
    api.env_file.write_text(ENV_SAMPLE)
    _refused(api.client.post("/api/setup/network", json=body), field)
    assert api.env_file.read_text() == ENV_SAMPLE
    assert not api.setup._wg_key_file().exists()


@pytest.mark.parametrize("content", [b"{", b"[1]", b"[" * 100_000],
                         ids=["cut off", "a list", "too deep"])
def test_network_refuses_a_body_that_is_no_object(api, content):
    r = api.client.post("/api/setup/network", content=content)
    assert r.status_code == 400, r.text[:300]


# ── a docker/.env that cannot be read ───────────────────────────────────────

UNREADABLE = ("docker/.env cannot be read, so nothing was changed. Fix the file on the host "
              "(permissions; it must be UTF-8 text), then try again.")
NEEDS_ENV = [
    ("post", "/api/setup/generate-secrets"), ("post", "/api/setup/network"),
    ("get", "/api/setup/network"), ("post", "/api/setup/provision"),
    ("post", "/api/setup/validate"),
]
NOT_UTF8 = b"GHCR_USER=octocat\nPOSTGRES_ADMIN_PASSWORD=fake-\xff\xfe-value\n"


@pytest.fixture(params=["not a file", "not UTF-8"])
def unreadable(api, monkeypatch, request):
    _without_wg(api)
    if request.param == "not a file":
        api.env_file.mkdir()                        # reading it raises IsADirectoryError
    else:
        api.env_file.write_bytes(NOT_UTF8)
        # The access middleware reads the file too and has its own answer (#708);
        # this is about the routes, so it gets no settings from the file.
        from api import access
        monkeypatch.setattr(access, "_env_file_values", lambda: {})
    return request.param


@pytest.mark.parametrize("method, url", NEEDS_ENV)
def test_an_unreadable_env_is_a_503_and_nothing_is_written(api, unreadable, caplog, method, url):
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = getattr(api.client, method)(url)
    assert r.status_code == 503, r.text[:300]
    assert r.json()["detail"]["message"] == UNREADABLE
    assert "fake-" not in r.text + caplog.text
    assert not api.setup._wg_key_file().exists()
    assert not api.exec.calls
    if unreadable == "not UTF-8":
        assert api.env_file.read_bytes() == NOT_UTF8


def test_status_answers_with_an_unreadable_env(api, unreadable):
    r = api.client.get("/api/setup/status")
    assert r.status_code == 200, r.text
    assert r.json()["complete"] is False


def test_an_unfinished_write_that_cut_env_short_still_says_how_to_restore_it(api, monkeypatch):
    from api import access
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    api.env_file.write_bytes(b"GHCR_USER=\xc3")             # cut inside a character
    (api.env_file.parent / ".env.bak-write-test").write_text("GHCR_USER=octocat\n")
    r = api.client.post("/api/setup/generate-secrets")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "env_write_pending"


# ── sizes in GiB ────────────────────────────────────────────────────────────

def test_probe_reports_sizes_in_gib(api, monkeypatch):
    monkeypatch.setattr(api.setup.psutil, "virtual_memory",
                        lambda: SimpleNamespace(total=256 * GIB))
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=8192 * GIB, free=2048 * GIB, used=0))
    r = api.client.post("/api/setup/probe")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [g["vram_gb"] for g in body["gpus"]] == [24.0] * len(NVML.devices)
    assert body["total_vram_gb"] == 24.0 * len(NVML.devices)
    assert body["cpu"]["ram_gb"] == 256.0
    assert (body["storage"]["total_gb"], body["storage"]["free_gb"]) == (8192.0, 2048.0)


def test_probe_measures_the_data_disk_and_names_none_when_it_cannot(api, monkeypatch, tmp_path):
    from api import operations
    monkeypatch.setattr(operations, "DATA_PROBE_PATHS", (str(tmp_path),))

    def disk_usage(path):
        if str(path) != str(tmp_path):      # the container's own filesystem
            return SimpleNamespace(total=GIB, free=GIB, used=0)
        return SimpleNamespace(total=8192 * GIB, free=2048 * GIB, used=0)
    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    storage = api.client.post("/api/setup/probe").json()["storage"]
    assert (storage["total_gb"], storage["free_gb"]) == (8192.0, 2048.0)

    def broken(path):
        raise OSError(5, "I/O error")
    monkeypatch.setattr(shutil, "disk_usage", broken)
    r = api.client.post("/api/setup/probe")
    assert r.status_code == 200, r.text
    assert (r.json()["storage"]["total_gb"], r.json()["storage"]["free_gb"]) == (None, None)


# ── services the host opted out of, in the validation ───────────────────────

OPTED_OUT = "opted out in DISABLED_SERVICES, not checked"


def _opt_out(api, *names):
    with api.env_file.open("a") as env:
        env.write(f"DISABLED_SERVICES={' '.join(names)}\n")


@pytest.mark.parametrize("state", [None, "exited", "created"])
def test_an_opted_out_service_that_is_not_running_is_listed_outside_the_count(api, monkeypatch, state):
    rows = [MINIO] + ([{"Service": "langfuse", "State": state, "Health": "", "ExitCode": 1}]
                      if state else [])
    _stack(api, monkeypatch, rows, ["minio", "langfuse"])
    _opt_out(api, "langfuse")
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert f"◇ langfuse: {OPTED_OUT}" in lines, lines
    assert "Progress: 2/2" in lines
    assert lines[-1] == "✓ Validation complete"


def test_a_stack_with_every_service_opted_out_counts_nothing(api, monkeypatch):
    _stack(api, monkeypatch, [], ["langfuse", "label-studio"])
    _opt_out(api, "langfuse", "label-studio")
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert [l for l in lines if l.startswith("◇")] == [
        f"◇ langfuse: {OPTED_OUT}", f"◇ label-studio: {OPTED_OUT}"], lines
    assert "Progress: 1/1" in lines     # the secrets
    assert lines[-1] == "✓ Validation complete"


def test_a_service_that_cannot_be_opted_out_still_fails_when_listed(api, monkeypatch):
    _stack(api, monkeypatch, [], ["minio", "langfuse"])
    _opt_out(api, "minio", "langfuse")
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✗ minio: not created" in lines, lines
    assert f"◇ langfuse: {OPTED_OUT}" in lines
    assert lines[-1].startswith("✗ Validation failed: 1 of 2")


def test_nothing_counts_as_opted_out_when_docker_env_cannot_be_read(api, monkeypatch):
    _stack(api, monkeypatch, [MINIO], ["minio", "langfuse"])
    _opt_out(api, "langfuse")

    def unreadable(*_):
        raise OSError("Permission denied")

    monkeypatch.setattr(api.setup.optional_services, "shell_value", unreadable)
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✗ langfuse: not created" in lines, lines
    assert lines[-1].startswith("✗ Validation failed: 1 of 3")


@pytest.mark.parametrize("listed, opted_out", [
    (("mcp-fetch", "mcp-browser"), True),
    (("mcp-fetch",), False),
    (("mcp-relay", "mcp-egress"), False),   # not names a host can list
])
def test_the_mcp_gateway_is_opted_out_with_both_servers_behind_it(api, monkeypatch, listed, opted_out):
    _stack(api, monkeypatch, [], ["mcp-relay", "mcp-egress"])
    _opt_out(api, *listed)
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    for name in ("mcp-relay", "mcp-egress"):
        assert (f"◇ {name}: {OPTED_OUT}" if opted_out else f"✗ {name}: not created") in lines, lines


def test_an_opted_out_service_that_runs_and_is_healthy_counts_and_says_so(api, monkeypatch):
    _stack(api, monkeypatch, [MINIO, {"Service": "langfuse", "State": "running", "Health": ""}],
           ["minio", "langfuse"])
    _opt_out(api, "langfuse")
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✓ langfuse (opted out in DISABLED_SERVICES, but running)" in lines, lines
    assert "Progress: 3/3" in lines


@pytest.mark.parametrize("state, health, why", [
    ("running", "unhealthy", "unhealthy"),
    ("restarting", "", "restarting"),
    ("paused", "", "paused"),
])
def test_an_opted_out_service_that_runs_badly_still_fails(api, monkeypatch, state, health, why):
    _stack(api, monkeypatch, [MINIO, {"Service": "langfuse", "State": state, "Health": health}],
           ["minio", "langfuse"])
    _opt_out(api, "langfuse")
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert (f"✗ langfuse: {why} (opted out in DISABLED_SERVICES but still running: stop it, "
            "or remove it from that list)") in lines, lines
    assert lines[-1].startswith("✗ Validation failed: 1 of 3")
