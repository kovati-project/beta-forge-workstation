// The mock API sends no field that the real API does not send. The UI tests run
// against the mock, so such a field hides that the UI reads something the API
// never sends (#705, and the model column of the traces panel).
//
// apiShapes.json lists the fields of the answers the UI uses most, taken from the
// real app by loadout-manager/tests/test_ui_api_shapes.py, which fails when the
// API and that file differ. That test says how to update the file.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { URL } from 'node:url';
import { createMockApi } from '../tools/mock-api/index.js';

const shapes = JSON.parse(readFileSync(new URL('./apiShapes.json', import.meta.url), 'utf-8'));

// The shape of `key` in an object shape: by its name, by a prefix ("GPU*") or,
// in a map keyed by names, by "*".
function childShape(shape, key) {
  if (shape === null || typeof shape !== 'object') return undefined;
  if (Object.hasOwn(shape, key)) return shape[key];
  const pattern = Object.keys(shape).find((k) => k.endsWith('*') && key.startsWith(k.slice(0, -1)));
  return pattern === undefined ? undefined : shape[pattern];
}

/** The paths in `body` that `shape` does not have. */
function extra(body, shape, path = '') {
  if (body === null || typeof body !== 'object') return [];
  if (Array.isArray(body)) {
    if (!Array.isArray(shape)) return [`${path}[]`];
    return body.flatMap((item) => extra(item, shape[0], `${path}[]`));
  }
  return Object.entries(body).flatMap(([key, value]) => {
    const at = path ? `${path}.${key}` : key;
    const child = childShape(Array.isArray(shape) ? null : shape, key);
    return child === undefined ? [at] : extra(value, child, at);
  });
}

test('the mock API sends no field the API does not send', async () => {
  const wrong = new Set();
  for (const mode of ['normal', 'unavailable']) {
    const api = createMockApi({ mode });
    for (const route of Object.keys(shapes)) {
      const [method, path] = route.split(' ');
      const answer = await api.handle(method, path);
      // Unavailable mode answers some with an error body, which has its own shape.
      if (mode === 'normal') assert.equal(answer.status, 200, route);
      if (answer.status !== 200) continue;
      for (const field of extra(JSON.parse(answer.text), shapes[route])) {
        wrong.add(`${route}: ui/tools/mock-api/data.js sends ${field}, which the API does not`);
      }
    }
    assert.deepEqual(api.unmocked, [], 'the mock API answers every one of these');
  }
  assert.equal(wrong.size, 0, `\n${[...wrong].join('\n')}`);
});

// The API sends its times with a zone; without one the browser reads a UTC time
// as its own local time.
test('the mock API sends its times with a zone', async () => {
  const api = createMockApi({ mode: 'normal' });
  const times = [];
  const collect = (value, key) => {
    if (typeof value === 'string' && /^(timestamp|modified|last_modified|created)$/.test(key)) times.push(value);
    else if (value && typeof value === 'object') Object.entries(value).forEach(([k, v]) => collect(v, k));
  };
  for (const path of ['/api/operations/health', '/api/operations/services', '/api/operations/diagnostics',
    '/api/storage/summary', '/api/storage/detail?type=minio&name=datasets', '/api/storage/buckets']) {
    const before = times.length;
    collect(JSON.parse((await api.handle('GET', path)).text), '');
    assert.ok(times.length > before, `${path} sends a time`);
  }
  for (const time of times) assert.match(time, /T[\d:.]+(Z|[+-]\d\d:\d\d)$/);
});

test('extra fields are found at every depth', () => {
  const shape = { 'GPU*': { temp: 'value' }, rows: [{ id: 'value' }], names: { '*': { n: 'value' } } };
  assert.deepEqual(extra({ GPU0: { temp: 1 }, rows: [{ id: 1 }], names: { a: { n: 1 } } }, shape), []);
  assert.deepEqual(
    extra({ GPU1: { heat: 1 }, rows: [{ id: 1, x: 1 }], names: { a: { m: 1 } }, more: 1, 'rows2': [] }, shape),
    ['GPU1.heat', 'rows[].x', 'names.a.m', 'more', 'rows2'],
  );
  assert.deepEqual(extra({ rows: [[1]], names: [] }, shape), ['rows[][]', 'names[]']);
});
