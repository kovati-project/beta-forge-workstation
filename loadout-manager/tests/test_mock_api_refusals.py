"""
The UI's mock API (ui/tools/mock-api) refuses as this API does: for the same
request in the same state both answer with the same status and the same error
body. Only refusals whose text depends on nothing the mock's made-up data and
the real profiles.yaml disagree on are compared; the mock's own tests
(ui/tests/mockApiRefusals.test.mjs) cover the rest.

The mock is run with node (skipped without it: the UI job runs the mock's own
tests). Each case is a request, the state it is sent in, and the mock options
that give that state.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_no_fabricated_data import dk  # noqa: F401  (a fixture)
from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401  (svc is a fixture)

REPO = Path(__file__).resolve().parents[2]
MOCK = REPO / "ui" / "tools" / "mock-api" / "index.js"
NODE = shutil.which("node")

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


def mock(method, url, body=None, **options):
    """The mock's answer to one request, as (status, body)."""
    cases = [{"options": options, "method": method, "url": url, "body": body}]
    # Popen: the lm fixture replaces subprocess.run with its fake docker
    with subprocess.Popen([NODE, "--input-type=module", "-e", _RUN_MOCK, str(MOCK)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        out, err = proc.communicate(json.dumps(cases), timeout=60)
    assert proc.returncode == 0, err
    (answer,) = json.loads(out)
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


def test_mock_refuses_a_restart_as_the_api(lm, dk):
    lm.make_active("inference-4gpu")
    dk.host.add("vllm-pair-a", "running")
    same(dk.client, "POST", "/api/operations/restart-service", {"service": "nosuch"})
    same(dk.client, "POST", "/api/operations/restart-service", {"service": "vllm-pair-a"},
         activeProfile="inference-4gpu")
