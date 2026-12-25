// Operations: /api/operations/services and /logs answer 503 when Docker cannot be
// queried (#289; until then 200 {available: false}). The helpers turn that back
// into {available: false, reason} so the panel says "unavailable" either way.
import { afterEach, describe, expect, it } from 'vitest';
import { operationsAPI } from '../../src/utils/operationsAPI';
import { createMockApi, error } from '../../tools/mock-api/index.js';

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

describe('operations helpers and the 503 answers', () => {
  it('services: 503 reads as unavailable with the API message', async () => {
    globalThis.fetch = createMockApi({ mode: 'unavailable' }).fetch;
    expect(await operationsAPI.getServices()).toEqual({
      services: [], available: false, reason: 'Docker cannot be queried; see the loadout-manager log',
    });
  });

  it('logs: 503 reads as unavailable; a 404 still throws with its message', async () => {
    globalThis.fetch = createMockApi({ mode: 'unavailable' }).fetch;
    expect(await operationsAPI.getLogs('caddy')).toEqual({
      logs: [], available: false, reason: 'container caddy does not exist on this host',
    });
    globalThis.fetch = createMockApi({
      overrides: { 'GET /api/operations/logs': () => error(404, "'nope' is not a service in the compose files") },
    }).fetch;
    await expect(operationsAPI.getLogs('nope')).rejects.toThrow("'nope' is not a service in the compose files");
  });
});
