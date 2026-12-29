// The log viewer's Download button, which the Monitor help page points at.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const RAW = '2026-11-29T11:00:00.000000000Z error X\rprogress 10%\n';
const raw = { __reply: true, status: 200, contentType: 'text/plain; charset=utf-8', text: RAW };

const change = async (api, fire) => {
  await act(async () => { fire(); });
  await settle(api);
};

// `download` answers the ?download=1 request; the panel's own request gets JSON.
async function downloadLogs(download, service = 'loadout-manager') {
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
  if (service !== 'loadout-manager') {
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

describe('Log viewer download state', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  const select = (api, value) => change(api, () => fireEvent.change(
    screen.getByRole('combobox', { name: 'Service' }), { target: { value } },
  ));
  const button = () => screen.getByRole('button', { name: /^Download/ });

  // The loadout-manager download stays unanswered until `answer(reply)`.
  async function slowDownload() {
    let answer;
    const held = new Promise((resolve) => { answer = resolve; });
    const names = [];
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => 'blob:mock');
    vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      names.push(this.download);
    });
    const { api } = await renderPage('/monitor/logs', {
      overrides: {
        'GET /api/services/loadout-manager/logs': (r) => (r.query.get('download') ? held : { logs: [] }),
      },
    });
    // Not settle(): the request is still in flight.
    await act(async () => { fireEvent.click(button()); });
    return { names, answer: (reply) => change(api, () => answer(reply)) };
  }

  // Changes the selection while the loadout-manager request is still unanswered.
  const selectWhileBusy = async (value) => {
    await act(async () => {
      fireEvent.change(screen.getByRole('combobox', { name: 'Service' }), { target: { value } });
    });
  };

  it('is busy and says Downloading… until the request ends', async () => {
    const { answer } = await slowDownload();
    expect(button().textContent).toBe('Downloading…');
    expect(buttonState(button())).toBe('busy');
    await answer(raw);
    expect(button().textContent).toBe('Download');
    expect(buttonState(button())).toBe('ready');
  });

  it('is busy only for the service being saved, and names the file after it', async () => {
    const { names, answer } = await slowDownload();
    await selectWhileBusy('whisper-stt');
    expect(button().textContent).toBe('Download');
    expect(buttonState(button())).toBe('ready');
    await selectWhileBusy('loadout-manager');
    expect(buttonState(button())).toBe('busy');
    await selectWhileBusy('whisper-stt');
    // The other service can be saved while the first download is unanswered.
    await act(async () => { fireEvent.click(button()); });
    await answer(raw);
    expect(names.map((n) => n.replace(/-\d{4}-.*\.log$/, '')).sort()).toEqual(['loadout-manager', 'whisper-stt']);
  });

  it('shows a failure that happened while another service was selected', async () => {
    const { answer } = await slowDownload();
    await selectWhileBusy('whisper-stt');
    await answer(error(500, 'Could not read the logs'));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(buttonState(button())).toBe('ready');
    await selectWhileBusy('loadout-manager');
    expect(screen.getByRole('alert').textContent).toBe('Download failed: Could not read the logs');
  });

  it('forgets a failure that was shown once the service is changed', async () => {
    const { api } = await downloadLogs(error(500, 'Could not read the logs'));
    expect(screen.getByRole('alert')).toBeTruthy();
    await select(api, 'whisper-stt');
    await select(api, 'loadout-manager');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says so and saves nothing when the log is empty', async () => {
    const { blobs } = await downloadLogs({ ...raw, text: '' });
    expect(screen.getByRole('alert').textContent).toBe('Download failed: No log lines returned');
    expect(blobs).toHaveLength(0);
  });
});
