/* global URL, Headers -- Node globals; the ESLint config (#148) only defines browser globals for js/jsx */
// Run with `npm test` (node --test, no extra dependencies).
//
// The UI is served at the root of the Loadout Manager (http://host:8800/) and
// behind Caddy under /loadout/. These tests cover how API paths find their way
// in both places (#161).

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { detectBasePath, withBase } from '../src/utils/basePath.js';
import {
  withBasePath,
  withBasePathEventSource,
  withCsrfHeader,
} from '../src/utils/http.js';

test('mount point is read from the page URL', () => {
  assert.equal(detectBasePath('https://ai.local/loadout/'), '/loadout');
  assert.equal(detectBasePath('https://ai.local/loadout/#/dashboard'), '/loadout');
  assert.equal(detectBasePath('https://ai.local/loadout/index.html'), '/loadout');
  assert.equal(detectBasePath('https://ai.local/loadout/?x=1#/tools'), '/loadout');
  assert.equal(detectBasePath('http://192.168.1.102:8800/'), '');
  assert.equal(detectBasePath('http://localhost:5173/#/dashboard'), '');
  assert.equal(detectBasePath('https://ai.local/a/b/'), '/a/b');
  assert.equal(detectBasePath('not a url'), '');
});

test('withBase prefixes root-absolute paths only', () => {
  const b = '/loadout';
  assert.equal(withBase('/api/services', b), '/loadout/api/services');
  assert.equal(withBase('/status', b), '/loadout/status');
  assert.equal(withBase('/activate/inference-small', b), '/loadout/activate/inference-small');
  assert.equal(withBase('/stop', b), '/loadout/stop');
  assert.equal(withBase('/api/x?path=%2Fdata&n=3', b), '/loadout/api/x?path=%2Fdata&n=3');
  assert.equal(withBase('/#/dashboard', b), '/loadout/#/dashboard');
  // untouched
  assert.equal(withBase('api/services', b), 'api/services');
  assert.equal(withBase('./x', b), './x');
  assert.equal(withBase('https://huggingface.co/x', b), 'https://huggingface.co/x');
  assert.equal(withBase('//cdn.example/x', b), '//cdn.example/x');
  assert.equal(withBase(undefined, b), undefined);
  // already prefixed: left alone; a path that merely starts with the same letters is not
  assert.equal(withBase('/loadout/api/x', b), '/loadout/api/x');
  assert.equal(withBase('/loadouts', b), '/loadout/loadouts');
});

test('no prefix at the root: paths are returned as they were', () => {
  for (const p of ['/api/services', '/status', '/#/dashboard', '/']) {
    assert.equal(withBase(p, ''), p);
  }
});

function recorder() {
  const calls = [];
  const fn = (input, init) => {
    calls.push({ input, init });
    return Promise.resolve({ ok: true });
  };
  return { fn, calls };
}

test('fetch wrapper rewrites string URLs and leaves everything else alone', async () => {
  const { fn, calls } = recorder();
  const f = withBasePath(fn, '/loadout');
  await f('/api/keys', { method: 'GET' });
  await f('https://example.com/x');
  const url = new URL('https://ai.local/api/y');
  await f(url);
  assert.equal(calls[0].input, '/loadout/api/keys');
  assert.deepEqual(calls[0].init, { method: 'GET' });
  assert.equal(calls[1].input, 'https://example.com/x');
  assert.equal(calls[2].input, url);
});

test('prefix and CSRF header compose: a write behind /loadout/ gets both', async () => {
  const { fn, calls } = recorder();
  const f = withCsrfHeader(withBasePath(fn, '/loadout'), 'https://ai.local/loadout/');
  await f('/stop', { method: 'POST' });
  assert.equal(calls[0].input, '/loadout/stop');
  assert.equal(new Headers(calls[0].init.headers).get('x-requested-with'), 'kovati-ui');
  await f('/api/storage/file?path=%2Fx', { method: 'DELETE' });
  assert.equal(calls[1].input, '/loadout/api/storage/file?path=%2Fx');
  assert.equal(new Headers(calls[1].init.headers).get('x-requested-with'), 'kovati-ui');
  // reads get the prefix but no header
  await f('/api/services');
  assert.equal(calls[2].input, '/loadout/api/services');
  assert.equal(calls[2].init, undefined);
});

test('EventSource wrapper rewrites the URL and keeps the class usable', () => {
  const seen = [];
  class FakeEventSource {
    static CONNECTING = 0;
    constructor(url, init) {
      seen.push([url, init]);
      this.url = url;
    }
  }
  const Wrapped = withBasePathEventSource(FakeEventSource, '/loadout');
  const es = new Wrapped('/api/services/vllm/logs/stream', { withCredentials: true });
  assert.equal(es.url, '/loadout/api/services/vllm/logs/stream');
  assert.deepEqual(seen[0][1], { withCredentials: true });
  assert.ok(es instanceof FakeEventSource);
  assert.equal(Wrapped.CONNECTING, 0);
  assert.equal(new Wrapped('https://other.example/stream').url, 'https://other.example/stream');
  // at the root nothing changes
  const Root = withBasePathEventSource(FakeEventSource, '');
  assert.equal(new Root('/api/x').url, '/api/x');
});
