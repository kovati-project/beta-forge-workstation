// Run with `npm test` (node --test, no extra dependencies).
//
// The dashboard's "open" links for the apps Caddy serves must be the Caddy URLs
// (https://ai.local/<prefix>/ or the app's own *.ai.local host), not direct ports.
// loadout-manager/tests/test_caddyfile_routes.py checks the same table against the
// Caddyfile itself.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { SERVICE_GROUPS, SERVICE_URLS, displayGroups, getServiceUrl } from '../src/utils/serviceRegistry.js';

const CADDY = {
  'grafana': 'https://ai.local/grafana/',
  'prometheus': 'https://ai.local/prometheus/',
  'n8n': 'https://ai.local/n8n/',
  'jupyterlab': 'https://ai.local/jupyter/',
  'minio': 'https://ai.local/minio/',
  'minio-console': 'https://ai.local/minio/',
  'label-studio': 'https://ai.local/label-studio/',
  'open-webui': 'https://webui.ai.local/',
  'dify-web': 'https://dify.ai.local/',
  'openhands': 'https://openhands.ai.local/',
  'langfuse': 'https://langfuse.ai.local/',
  'authentik': 'https://auth.ai.local/',
  'comfyui': 'https://comfyui.ai.local/',
  'invokeai': 'https://invokeai.ai.local/',
  'kohya': 'https://kohya.ai.local/',
  'unsloth': 'https://unsloth.ai.local/',
};

test('apps served by Caddy open at their Caddy URL', () => {
  for (const [name, url] of Object.entries(CADDY)) {
    assert.equal(SERVICE_URLS[name], url, name);
  }
});

test('no app served by Caddy keeps a {host}:port link', () => {
  for (const name of Object.keys(CADDY)) {
    assert.doesNotMatch(SERVICE_URLS[name], /\{host\}/, name);
  }
});

test('Caddy URLs do not depend on the page host', () => {
  globalThis.window = { location: { hostname: '192.168.1.102' } };
  try {
    assert.equal(getServiceUrl('dify-web'), 'https://dify.ai.local/');
    assert.equal(getServiceUrl('n8n'), 'https://ai.local/n8n/');
    // services Caddy does not serve still use the host the dashboard was opened on
    assert.equal(getServiceUrl('axolotl'), 'http://192.168.1.102:6006');
    assert.equal(getServiceUrl('no-such-service'), null);
  } finally {
    delete globalThis.window;
  }
});

test('every service in a group that has a link, has a well-formed one', () => {
  for (const group of SERVICE_GROUPS) {
    for (const name of group.services) {
      const url = SERVICE_URLS[name];
      if (url === undefined) continue;   // no web page (exporters, MCP servers)
      assert.match(url, /^https?:\/\/(\{host\}(:\d+)?|[a-z.]+\.local)(\/|$)/, name);
    }
  }
});

// Loopback-only since #257 and not served by Caddy: no link (ServiceCard hides "Open").
test('loopback-only services have no Open link', () => {
  for (const name of ['rembg', 'piper-tts', 'searxng', 'qdrant', 'postgres',
                      // #213: vLLM and whisper ports are loopback only (LAN: https://ai.local/v1)
                      'vllm-pair-a', 'vllm-pair-b', 'vllm-4gpu', 'vllm-embed', 'vllm-huihui',
                      'vllm-huihui-coder', 'vllm-huihui-fp8', 'vllm-huihui-coder-fp8', 'whisper-stt']) {
    assert.equal(SERVICE_URLS[name], undefined, name);
    assert.equal(getServiceUrl(name), null, name);
  }
});

test('displayGroups puts reported services no group names under "Other" and counts what is shown (#287)', () => {
  const { groups, count } = displayGroups({
    'vllm-4gpu': { status: 'running' }, redis: { status: 'running' }, caddy: { status: 'running' },
  });
  const other = groups.find((g) => g.name === 'Other');
  assert.deepEqual(other.services, ['caddy', 'redis']);
  assert.equal(count, 3);   // grouped names the backend did not report are not counted
  assert.equal(displayGroups({ 'vllm-4gpu': {} }).groups.some((g) => g.name === 'Other'), false);
  assert.equal(displayGroups(null).count, 0);
});
