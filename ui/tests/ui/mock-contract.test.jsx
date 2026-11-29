// The mock API answers the routes the backend really has, in the backend's shape.
import { describe, expect, it } from 'vitest';
import { createMockApi } from '../../tools/mock-api/index.js';
import { deleteVectorCollection } from '../../src/utils/resourcesAPI';
import { setupAPI } from '../../src/utils/setupAPI';

describe('mock API vs the backend', () => {
  it('deletes a vector collection (DELETE /api/vectors/collections/{name}), name URL-encoded', async () => {
    const api = createMockApi();
    globalThis.fetch = api.fetch;
    const out = await deleteVectorCollection('my.docs v2');
    expect(out).toEqual({ status: 'deleted', collection: 'my.docs v2' });
    expect(api.callsTo('/api/vectors/collections/my.docs%20v2', 'DELETE')).toHaveLength(1);
    expect(api.unmocked).toEqual([]);
  });

  it('POST /api/setup/network answers {jumpbox_ip, wireguard_pubkey, caddy_enabled} like api/setup.py', async () => {
    const api = createMockApi();
    globalThis.fetch = api.fetch;
    const out = await setupAPI.setupNetwork('10.8.0.1', true);
    expect(out).toEqual({ jumpbox_ip: '10.8.0.1', wireguard_pubkey: expect.any(String), caddy_enabled: true });
    expect(await setupAPI.setupNetwork('', false)).toMatchObject({ jumpbox_ip: null, caddy_enabled: false });
  });
});
