// The mock API answers the routes the backend really has, in the backend's shape.
import { describe, expect, it } from 'vitest';
import { createMockApi } from '../../tools/mock-api/index.js';
import { deleteVectorCollection } from '../../src/utils/resourcesAPI';
import { setupAPI } from '../../src/utils/setupAPI';

describe('mock API vs the backend', () => {
  it('deletes a vector collection (DELETE /api/vectors/collections/{name})', async () => {
    const api = createMockApi();
    globalThis.fetch = api.fetch;
    const out = await deleteVectorCollection('docs');   // one GET /api/vectors/collections lists
    expect(out).toEqual({ status: 'deleted', collection: 'docs' });
    expect(api.callsTo('/api/vectors/collections/docs', 'DELETE')).toHaveLength(1);
    expect(api.unmocked).toEqual([]);
  });

  it('URL-encodes the collection name', async () => {
    // Qdrant has no such name (the API answers 400 for it), so this request is
    // answered by an override: only the path the client sends is checked.
    const api = createMockApi({
      overrides: { 'DELETE /api/vectors/collections/my.docs%20v2': () => ({ status: 'deleted', collection: 'my.docs v2' }) },
    });
    globalThis.fetch = api.fetch;
    expect(await deleteVectorCollection('my.docs v2')).toEqual({ status: 'deleted', collection: 'my.docs v2' });
    expect(api.callsTo('/api/vectors/collections/my.docs%20v2', 'DELETE')).toHaveLength(1);
  });

  it('refuses a collection Qdrant does not have, and a name it cannot have', async () => {
    const api = createMockApi();
    globalThis.fetch = api.fetch;
    await expect(deleteVectorCollection('nosuch')).rejects.toThrow('Collection nosuch not found');
    await expect(deleteVectorCollection('my.docs v2')).rejects.toThrow('invalid collection name');
  });

  it('POST /api/setup/network answers {wireguard_pubkey, caddy_enabled} like api/setup.py', async () => {
    const api = createMockApi();
    globalThis.fetch = api.fetch;
    const out = await setupAPI.setupNetwork(true);
    expect(out).toEqual({ wireguard_pubkey: expect.any(String), caddy_enabled: true });
    expect(await setupAPI.setupNetwork(false)).toMatchObject({ caddy_enabled: false });
  });
});
