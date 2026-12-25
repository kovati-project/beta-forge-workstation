// The service card's Export saves the ?download=1 text, not the JSON lines, which
// drop what a carriage return overwrote (#480).
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const RAW = '2026-11-29T11:00:00.000000000Z error X\rprogress 10%\n';
const raw = { __reply: true, status: 200, contentType: 'text/plain; charset=utf-8', text: RAW };

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

async function exportPostgres(logs) {
  const blobs = [];
  const names = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((b) => { blobs.push(b); return 'blob:mock'; });
  vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
    names.push(this.download);
  });
  const view = await renderPage('/tools', {
    overrides: { 'GET /api/services/postgres/logs': logs },
  });
  const card = view.container.querySelector('#svc-postgres');
  await click(view.api, within(card).getByRole('button', { name: 'postgres details' }));
  await click(view.api, within(card).getByRole('button', { name: 'Export' }));
  return { ...view, card, blobs, names };
}

const readBlob = (blob) => new Promise((resolve) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.readAsText(blob);
});

describe('Service card log export', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('saves the download text unchanged, as <service>-<stamp>.log', async () => {
    const { api, blobs, names } = await exportPostgres(
      (r) => (r.query.get('download') === '1' ? raw : { logs: ['progress 10%'] }),
    );
    expect(api.calls.some((c) => /\/logs\?n=5000&download=1$/.test(c.path + c.query))).toBe(true);
    expect(blobs).toHaveLength(1);
    expect(await readBlob(blobs[0])).toBe(RAW);
    expect(names[0]).toMatch(/^postgres-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d\.log$/);
  });

  it("shows the API's message and saves nothing when the download fails", async () => {
    const { card, blobs } = await exportPostgres(
      (r) => (r.query.get('download') ? error(500, 'Could not read the logs') : { logs: [] }),
    );
    expect(within(card).getByRole('alert').textContent).toBe('Export failed: Could not read the logs');
    expect(blobs).toHaveLength(0);
  });

  it('saves nothing when the answer is not plain text', async () => {
    const { card, blobs } = await exportPostgres(
      (r) => (r.query.get('download') ? { ...raw, contentType: 'text/html', text: '<html>' } : { logs: [] }),
    );
    expect(within(card).getByRole('alert').textContent)
      .toBe('Export failed: The server did not return a text log');
    expect(blobs).toHaveLength(0);
  });

  it('saves nothing when there are no lines', async () => {
    const { card, blobs } = await exportPostgres(
      (r) => (r.query.get('download') ? { ...raw, text: '' } : { logs: [] }),
    );
    expect(within(card).getByRole('alert').textContent).toBe('Export failed: No log lines returned');
    expect(blobs).toHaveLength(0);
  });
});
