"""
The UI's mock API (ui/tools/mock-api) refuses as this API does: for the same
request in the same state both answer with the same status and the same error
body. Only refusals whose text depends on nothing the mock's made-up data and
the real profiles.yaml disagree on are compared; the mock's own tests
(ui/tests/mockApiRefusals.test.mjs) cover the rest.

The mock is run with node. Without node the tests are skipped on a workstation
and fail in CI (the CI variable), as in mcp-code-exec.yml: a runner image
without node must not turn this into a silent skip. Each case is a request, the state it is sent in, and the mock options
that give that state.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import ENV_SAMPLE
from test_admin_api import ak  # noqa: F401  (a fixture)
from test_no_fabricated_data import dk  # noqa: F401  (a fixture)
from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401  (svc is a fixture)
from test_stack_rollback import _healthy_rollback, _record, stack  # noqa: F401  (stack is a fixture)

REPO = Path(__file__).resolve().parents[2]
MOCK = REPO / "ui" / "tools" / "mock-api" / "index.js"
NODE = shutil.which("node")

if NODE is None and os.environ.get("CI"):
    raise RuntimeError("node is not installed; the mock API cannot be compared with the API")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Reads [{options, method, url, body}] on stdin, writes [{status, body}].
_RUN_MOCK = """
import { pathToFileURL } from 'node:url';
const { createMockApi } = await import(pathToFileURL(process.argv[1]).href);
let input = '';
for await (const chunk of process.stdin) input += chunk;
const out = [];
for (const c of JSON.parse(input)) {
  const api = createMockApi(c.options);
  const r = await api.handle(c.method, c.url, c.body === null ? undefined : JSON.stringify(c.body));
  out.push({ status: r.status, body: JSON.parse(r.text) });
}
process.stdout.write(JSON.stringify(out));
"""


def _node(script, stdin):
    """Run `script` (an ES module) with the mock's path as its argument."""
    # Popen: the lm fixture replaces subprocess.run with its fake docker
    with subprocess.Popen([NODE, "--input-type=module", "-e", script, str(MOCK)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        out, err = proc.communicate(json.dumps(stdin), timeout=60)
    assert proc.returncode == 0, err
    return json.loads(out)


def mock(method, url, body=None, **options):
    """The mock's answer to one request, as (status, body)."""
    cases = [{"options": options, "method": method, "url": url, "body": body}]
    (answer,) = _node(_RUN_MOCK, cases)
    return answer["status"], answer["body"]


def real(client, method, url, body=None):
    r = client.request(method, url, json=body)
    return r.status_code, r.json()


def same(client, method, url, body=None, **options):
    got = real(client, method, url, body)
    assert got[0] >= 400, got
    assert mock(method, url, body, **options) == got


# ── services (api/services.py) ───────────────────────────────────────────────

@pytest.mark.parametrize("method,url", [
    ("POST", "/api/services/nosuch/start"),
    ("POST", "/api/services/nosuch/stop"),
    ("GET", "/api/services/nosuch/logs"),
    ("GET", "/api/services/vllm-4gpu/logs?n=0"),
])
def test_mock_refuses_an_unknown_service_as_the_api(lm, svc, method, url):
    svc.install()
    same(svc.api.client, method, url)


def test_mock_refuses_a_gpu_service_outside_the_loadout_as_the_api(lm, svc):
    lm.make_active("inference-4gpu")
    svc.install(FakeContainer("vllm-pair-a", "exited"))
    same(svc.api.client, "POST", "/api/services/vllm-pair-a/start", activeProfile="inference-4gpu")
    same(svc.api.client, "POST", "/api/services/vllm-pair-a/stop", activeProfile="inference-4gpu")


@pytest.mark.parametrize("method,name", [("POST", "dify-web/start"), ("POST", "open-webui/stop")])
def test_mock_refuses_log_only_and_system_services_as_the_api(lm, svc, method, name):
    svc.install(FakeContainer(name.split("/")[0], "running"))
    same(svc.api.client, method, f"/api/services/{name}")


def test_mock_refuses_an_opted_out_service_as_the_api(lm, svc):
    env = svc.mod._ENV_FILE
    env.write_text(env.read_text() + "DISABLED_SERVICES=openhands\n")
    svc.install(FakeContainer("openhands", "exited"))
    same(svc.api.client, "POST", "/api/services/openhands/start", disabledServices=["openhands"])


# ── loadouts (main.py) ───────────────────────────────────────────────────────

def test_mock_refuses_an_unknown_loadout_as_the_api(lm):
    same(lm.client, "POST", "/activate/nosuch")


def test_mock_refuses_a_second_switch_as_the_api(lm):
    lm.make_active("inference-4gpu")
    lm.state["switching"] = True
    same(lm.client, "POST", "/activate/inference-pair-a", switching=True)
    same(lm.client, "POST", "/stop", switching=True)


# ── operations (api/operations.py) ───────────────────────────────────────────

def test_mock_refuses_an_out_of_range_limit_as_the_api(api):
    same(api.client, "GET", "/api/operations/logs?limit=501")
    same(api.client, "GET", "/api/operations/logs?limit=x")


@pytest.mark.parametrize("query", ["model=qwen", "status=error"])
def test_mock_refuses_the_old_trace_filters_as_the_api(api, query):
    same(api.client, "GET", f"/api/traces?{query}")


def test_mock_refuses_a_restart_as_the_api(lm, dk):
    lm.make_active("inference-4gpu")
    dk.host.add("vllm-pair-a", "running")
    same(dk.client, "POST", "/api/operations/restart-service", {"service": "nosuch"})
    same(dk.client, "POST", "/api/operations/restart-service", {"service": "vllm-pair-a"},
         activeProfile="inference-4gpu")


def test_mock_refuses_a_restart_during_a_switch_as_the_api(lm, dk):
    dk.host.add("searxng", "running")
    lm.state["switching"] = True
    same(dk.client, "POST", "/api/operations/restart-service", {"service": "searxng"}, switching=True)


# ── custom loadouts (main.py _write_loadout) and models ──────────────────────

@pytest.mark.parametrize("method,url,body", [
    ("PUT", "/loadouts/inference-4gpu", {}),
    ("DELETE", "/loadouts/idle", None),
    ("POST", "/loadouts", {"name": "image-studio"}),
    ("PUT", "/loadouts/nosuch", {}),
    ("DELETE", "/loadouts/nosuch", None),
])
def test_mock_refuses_a_loadout_write_as_the_api(lm, method, url, body):
    same(lm.client, method, url, body)


def test_mock_refuses_a_stale_loadout_version_as_the_api(lm):
    assert lm.client.post("/loadouts", json={
        "name": "my-coder-pair", "description": "d", "services": ["comfyui"],
        "vram_required_gb": 8}).status_code == 201
    same(lm.client, "PUT", "/loadouts/my-coder-pair", {"version": "stale"})


def test_mock_refuses_a_model_without_a_slot_as_the_api(api):
    same(api.client, "POST", "/api/models/vllm/activate", {"model": "m"})


# ── stack, voice, users and files ───────────────────────────────────────────

@pytest.mark.parametrize("method,url,body", [
    ("POST", "/api/stack/rollback/nosuch", None),
    ("POST", "/api/voice/synthesize", {"text": " "}),
    ("POST", "/api/voice/synthesize", {"text": "\U0001f50a" * 4097}),    # over MAX_SPEECH_CHARS
    ("PATCH", "/api/admin/users/1", {}),
    ("POST", "/api/admin/users", {"username": "a", "email": "a@b"}),
])
def test_mock_refuses_a_stack_voice_or_user_action_as_the_api(api, method, url, body):
    same(api.client, method, url, body)


def test_mock_refuses_a_transcription_without_whisper_as_the_api(lm):
    r = lm.client.post("/api/voice/transcribe", files={"file": ("a.wav", b"x", "audio/wav")})
    assert r.status_code == 409, r.text                 # no loadout is active
    assert mock("POST", "/api/voice/transcribe", activeProfile=None) == (r.status_code, r.json())


def test_mock_refuses_to_roll_back_a_database_as_the_api(stack):
    r = stack.client.post("/api/stack/rollback/qdrant")
    status, body = mock("POST", "/api/stack/rollback/qdrant")
    assert (status, r.status_code) == (409, 409)
    # the mock leaves out the API's how-to
    assert r.json()["detail"]["message"].startswith(body["detail"]["message"].rstrip("."))


# ── success answers ─────────────────────────────────────────────────────────

# The mock sends no field the API does not. Of a user, Authentik sends more than
# the mock does; the rest have the same fields.

def test_mock_answers_a_user_write_with_fields_of_the_api(ak):
    new = {"username": "carol", "email": "carol@x.test", "password": "pw-long-enough", "groups": ["Developer"]}
    made = ak.client.post("/api/admin/users", json=new)
    edited = ak.client.patch(f"/api/admin/users/{made.json()['pk']}", json={"name": "C"})
    for r, request in [(made, ("POST", "/api/admin/users", dict(new, groups=["users"]))),
                       (edited, ("PATCH", "/api/admin/users/2", {"name": "C"}))]:
        assert r.status_code == 200, r.text
        status, body = mock(*request)
        assert status == 200, body
        assert set(body) <= set(r.json())
        assert {"pk", "username", "email", "is_active", "is_superuser", "group_names"} <= set(body)


def test_mock_answers_a_rollback_with_the_fields_of_the_api(stack):
    _record(stack)
    _healthy_rollback(stack)
    r = stack.client.post("/api/stack/rollback/grafana")
    assert r.status_code == 200, r.text
    status, body = mock("POST", "/api/stack/rollback/prometheus")
    assert status == 200, body
    assert set(body) == set(r.json())


def test_mock_answers_rotate_all_with_the_fields_of_the_api(api):
    api.env_file.write_text(ENV_SAMPLE)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    r = api.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text
    real, (status, body) = r.json(), mock("POST", "/api/secrets/rotate-all")
    assert status == 200, body
    assert set(body) == set(real)
    for rows in ("services", "skipped"):
        assert real[rows] and body[rows], rows
        assert {k for row in body[rows] for k in row} <= {k for row in real[rows] for k in row}, rows


# ── what the mock knows ──────────────────────────────────────────────────────

_KNOWN = """
import { pathToFileURL } from 'node:url';
const root = pathToFileURL(process.argv[1]).href;
const no = await import(new URL('./refusals.js', root).href);
const d = await import(new URL('./data.js', root).href);
for await (const _ of process.stdin) { /* none */ }
const services = Object.fromEntries(Object.entries(no.knownServices())
  .map(([n, s]) => [n, [s.container, s.gpu]]));
const loadouts = Object.keys({ ...no.OTHER_LOADOUTS, ...d.PROFILES });
const builtin = Object.keys(d.PROFILES).filter((n) => !d.PROFILES[n].custom);
process.stdout.write(JSON.stringify({ services, loadouts, builtin, other: no.OTHER_LOADOUTS }));
"""


def test_the_mock_knows_every_service_and_loadout_of_the_api(lm):
    """data.js plus refusals.js OTHER_SERVICES are config.SERVICE_MAP, with the
    same containers and GPU flags; their built-in loadouts are profiles.yaml's."""
    from api import services
    from config import SERVICE_MAP
    known = _node(_KNOWN, [])
    profiles = lm.main.load_builtin_profiles()
    gpu = services._gpu_services(profiles)
    real = {n: [c, services._compose_service(n) in gpu or n in gpu] for n, c in SERVICE_MAP.items()}
    assert known["services"] == real
    assert set(known["builtin"]) | set(known["other"]) == set(profiles)
    for name, listed in known["other"].items():
        assert listed == profiles[name].get("services", []), name


# ── roles (api/access.py) ────────────────────────────────────────────────────

_REQUIRES_ADMIN = """
import { pathToFileURL } from 'node:url';
const no = await import(new URL('./refusals.js', pathToFileURL(process.argv[1]).href).href);
let input = '';
for await (const chunk of process.stdin) input += chunk;
process.stdout.write(JSON.stringify(JSON.parse(input).map(([m, p]) => no.requiresAdmin(m, p))));
"""


def test_the_mock_asks_for_the_admin_role_where_the_api_does(main_module):
    """requiresAdmin in refusals.js against api/access.py requires_admin, for
    every route in the app's OpenAPI schema (a path parameter filled in as "x")."""
    from api import access
    routes = sorted({(m.upper(), re.sub(r"\{[^}]*\}", "x", path))
                     for path, ops in main_module.app.openapi()["paths"].items() for m in ops})
    assert len(routes) > 100
    real = [access.requires_admin(m, p) for m, p in routes]
    got = _node(_REQUIRES_ADMIN, routes)
    assert [r for r, a, b in zip(routes, real, got) if a != b] == []


# ── GPU rows of GET /status (main.py _annotate_gpus) ─────────────────────────

_GPU_ROWS = """
import { pathToFileURL } from 'node:url';
const { createMockApi } = await import(pathToFileURL(process.argv[1]).href);
let input = '';
for await (const chunk of process.stdin) input += chunk;
const out = [];
for (const options of JSON.parse(input)) {
  const r = await createMockApi(options).handle('GET', '/status');
  out.push(JSON.parse(r.text).gpus.map((g) => [g.claimed_by_profile, g.active_service, g.service_type]));
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.parametrize("active,switching", [
    ("inference-pair-a", False), ("inference-4gpu", False), ("inference-4gpu", True),
])
def test_the_mock_claims_the_gpus_the_api_claims(lm, active, switching):
    """Claim, service and type of each GPU, for the loadouts whose services
    data.js lists as profiles.yaml does (not image-studio, which data.js gives
    other services)."""
    lm.set_free(20)
    lm.make_active(active)
    lm.state["switching"] = switching
    real = [[g["claimed_by_profile"], g["active_service"], g["service_type"]]
            for g in lm.client.get("/status").json()["gpus"]]
    (got,) = _node(_GPU_ROWS, [{"activeProfile": active, "switching": switching}])
    assert got == real
