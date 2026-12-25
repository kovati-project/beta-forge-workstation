// The log viewer's Download button, which the Monitor help page points at.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const RAW = '2026-11-29T11:00:00.000000000Z error X\rprogress 10%\n';
const raw = { __reply: true, status: 200, contentType: 'text/plain; charset=utf-8', text: RAW };

const change = async (api, fire) => {
  await act(async () => { fire(); });
  await settle(api);
};

// `download` answers the ?download=1 request; the panel's own request gets JSON.
async function downloadLogs(download, service = 'axolotl') {
  const blobs = [];
  const names = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((b) => { blobs.push(b); return 'blob:mock'; });
  vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
    names.push(this.download);
  });
  const { api } = await renderPage('/monitor/logs', {
    overrides: {
      [`GET /api/services/${service}/logs`]: (r) => (r.query.get('download') ? download : { logs: [] }),
    },
  });
  if (service !== 'axolotl') {
    await change(api, () => fireEvent.change(screen.getByRole('combobox', { name: 'Service' }), { target: { value: service } }));
  }
  await change(api, () => fireEvent.click(screen.getByRole('button', { name: 'Download' })));
  return { api, blobs, names };
}

const readBlob = (blob) => new Promise((resolve) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.readAsText(blob);
});

describe('Log viewer download', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it("saves the selected service's download text, as <service>-<stamp>.log", async () => {
    const { api, blobs, names } = await downloadLogs(raw, 'whisper-stt');
    expect(api.calls.some((c) => c.path + c.query === '/api/services/whisper-stt/logs?n=500&download=1')).toBe(true);
    expect(blobs).toHaveLength(1);
    expect(await readBlob(blobs[0])).toBe(RAW);
    expect(names[0]).toMatch(/^whisper-stt-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d\.log$/);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it("shows the API's message and saves nothing when the download fails", async () => {
    const { blobs } = await downloadLogs(error(500, 'Could not read the logs'));
    expect(screen.getByRole('alert').textContent).toBe('Download failed: Could not read the logs');
    expect(blobs).toHaveLength(0);
  });

  it('saves nothing when the answer is not plain text', async () => {
    const { blobs } = await downloadLogs({ ...raw, contentType: 'text/html', text: '<html>' });
    expect(screen.getByRole('alert').textContent)
      .toBe('Download failed: The server did not return a text log');
    expect(blobs).toHaveLength(0);
  });
});
