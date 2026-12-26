// The colours of the tags in the dashboard's activity list.
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

describe('activity list', () => {
  it('colours each event type the API writes, and an old one gray', async () => {
    const types = ['alert', 'alert_notify', 'backup', 'loadout', 'model', 'service', 'storage',
      'vector', 'whisper'];
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /api/activity': () => ({ events: types.map((type) => ({ ts: 1, type, detail: type })) }) },
    });
    expect([...container.querySelectorAll('.activity-item .tag')].map((t) => t.className))
      .toEqual(['amber', 'amber', 'green', 'cyan', 'purple', 'amber', 'red', 'red', 'gray']
        .map((v) => `tag tag-${v}`));
  });
});
