// Resources tabs: what they show for the backend's real shapes, and that a failed
// request is reported rather than shown as an empty list.
import { describe, expect, it } from 'vitest';
import { act, fireEvent, within } from '@testing-library/react';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

describe('Resources > Vectors', () => {
  it('shows point count and dimension, and a dash where the backend says null', async () => {
    const { container } = await renderPage('/resources?tab=vectors');
    const rows = [...container.querySelectorAll('.vectors-table tbody tr')].map((tr) =>
      [...tr.querySelectorAll('td')].slice(0, 3).map((td) => td.textContent));
    expect(rows).toEqual([['docs', '18,234', '768'], ['code', '—', '—']]);
    const headers = [...container.querySelectorAll('.vectors-table th')].map((th) => th.textContent);
    expect(headers).toEqual(['Collection', 'Points', 'Dimension', 'Actions']);
  });

  it('offers Delete as the only action, no Re-embed button', async () => {
    const { container } = await renderPage('/resources?tab=vectors');
    const names = [...container.querySelectorAll('.vectors-table td.actions button')]
      .map((b) => b.getAttribute('aria-label'));
    expect(names).toEqual(['Delete docs', 'Delete code']);
    expect(within(container).queryByRole('button', { name: /re-?embed/i })).toBeNull();
  });

  it('shows the detail of a failed request, not "No vector collections"', async () => {
    const { container } = await renderPage('/resources?tab=vectors', {
      overrides: { 'GET /api/vectors/collections': () => reply(503, { detail: 'Qdrant unavailable: All connection attempts failed' }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: vector collections/);
    expect(text).toMatch(/Qdrant unavailable: All connection attempts failed/);
    expect(text).not.toMatch(/No vector collections/);
  });

  it('says "No vector collections" only for a real empty list', async () => {
    const { container } = await renderPage('/resources?tab=vectors', {
      overrides: { 'GET /api/vectors/collections': () => ({ collections: [] }) },
    });
    expect(pageText(container)).toMatch(/No vector collections/);
    expect(pageText(container)).not.toMatch(/Unavailable/);
  });
});

describe('Resources > Models', () => {
  it('shows why the vLLM models cannot be listed instead of "No models yet"', async () => {
    const { container } = await renderPage('/resources', {
      overrides: { 'GET /api/models/vllm/local': () => reply(500, { detail: 'model directory unreadable' }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: vLLM models/);
    expect(text).toMatch(/model directory unreadable/);
    expect(text).not.toMatch(/No models yet/);
  });

  it('shows the server\'s refusal when loading a model into a slot is admin-only', async () => {
    const detail = "Admin only: sign in as a member of the 'authentik Admins' group or use an API key with scope 'admin'.";
    const { container, api } = await renderPage('/resources', {
      overrides: { 'POST /api/models/vllm/activate': () => reply(403, { detail }) },
    });
    const load = [...container.querySelectorAll('.load-row button')].find((b) => b.textContent === 'Load');
    await act(async () => { fireEvent.click(load); });
    await settle(api);
    expect(within(container).getByRole('alert').textContent).toBe(`Load failed: qwen3.8-27b → Pair A: ${detail}`);
  });
});

describe('Resources > Datasets and Checkpoints', () => {
  it.each([['datasets', /dataset listing/], ['checkpoints', /checkpoint listing/]])(
    '%s says listing is not available yet and asks for no endpoint that does not exist', async (tab, what) => {
      const { container, api } = await renderPage(`/resources?tab=${tab}`);
      expect(pageText(container)).toMatch(what);
      expect(pageText(container)).toMatch(/not available yet/);
      expect(api.calls.filter((c) => c.path.startsWith('/api/storage/buckets/'))).toEqual([]);
      expect(api.unmocked).toEqual([]);
    });

  it('offers no upload on the datasets tab: no file picker and no drop zone', async () => {
    const { container, api } = await renderPage('/resources?tab=datasets');
    const tab = container.querySelector('.datasets-tab');
    expect(tab.querySelector('input, button, .upload-zone')).toBeNull();
    expect(tab.textContent).not.toMatch(/upload|drop|choose files/i);
    // A file dropped on the tab is not sent anywhere.
    fireEvent.drop(tab.firstElementChild, { dataTransfer: { files: [new File(['{}'], 'a.jsonl')] } });
    await settle(api);
    expect(api.calls.filter((c) => c.method === 'POST')).toEqual([]);
  });
});

describe('Resources > Storage', () => {
  it('shows the systemd timer schedule read-only, with no editable box', async () => {
    const { container } = await renderPage('/resources?tab=storage');
    const schedule = container.querySelector('[data-testid="backup-schedule"]');
    expect(schedule.textContent).toMatch(/\*-\*-\* 06:00:00/);
    expect(schedule.textContent).toMatch(/timer: active, enabled/);
    expect(schedule.textContent).toMatch(/systemd ai-workstation-backup\.timer/);
    expect(container.querySelector('.storage-tab input')).toBeNull();
    expect(pageText(container)).not.toMatch(/0 6 \* \* \*/);
  });

  it('says "Not installed" when the backend reports no timer', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/backup/config': () => ({
        timer: 'not_installed', schedule: null, schedule_editable: false,
        schedule_source: 'systemd: ai-workstation-backup.timer is not installed (run scripts/install-backup-timer.sh)',
        destination: '/data/backups', last_backup: null,
      }) },
    });
    const schedule = container.querySelector('[data-testid="backup-schedule"]').textContent;
    expect(schedule).toMatch(/Not installed/);
    expect(schedule).toMatch(/install-backup-timer\.sh/);
  });

  it('offers no way into a directory the API will not list', async () => {
    const directory = (name, browsable) =>
      ({ name, path: `/data/${name}`, browsable, size_human: '8.0 GiB', mountpoint: '/data' });
    const { container, api } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': () => ({
        partitions: [],
        collections: { minio: [], qdrant: [], postgres: [],
          filesystem: [directory('models', true), directory('backups', false)] },
      }) },
    });
    const view = within(container);
    expect(view.getByRole('button', { name: 'Open models' })).toBeTruthy();
    expect(view.queryByRole('button', { name: 'Open backups' })).toBeNull();
    const row = [...container.querySelectorAll('.collection-row')]
      .find((tr) => tr.textContent.includes('/data/backups'));
    expect(row.textContent).toMatch(/8\.0 GiB/);
    fireEvent.click(row);
    await settle(api);
    expect(api.callsTo('/api/storage/detail', 'GET')).toEqual([]);
  });

  it('reports a failed storage summary and a failed backup history separately', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: {
        'GET /api/storage/summary': () => reply(500, { detail: 'disk scan failed' }),
        'GET /api/backup/history': () => reply(500, { detail: 'backup root unreadable' }),
      },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: storage summary.*disk scan failed/);
    expect(text).toMatch(/Unavailable: backup history.*backup root unreadable/);
    expect(text).not.toMatch(/No partition data|No backups/);
    // the schedule still shows: it is a separate request
    expect(text).toMatch(/Schedule:.*\*-\*-\* 06:00:00/);
  });
});
