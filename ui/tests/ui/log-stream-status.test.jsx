// The log viewer tells a screen reader when its stream is lost or comes back,
// and nothing else.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { FakeEventSource } from './setup.js';

const row = (status) => ({
  status, status_detail: null, port: null, image: 'x:1', uptime_seconds: 0, compose_file: 'compose.x.yml', gpus: [],
});
const LOST = 'Log stream disconnected, reconnecting';
const BACK = 'Log stream live again';

const streams = (name) => FakeEventSource.instances.filter((s) => s.url.startsWith(`/api/services/${name}/logs/stream`));
const latest = (name = 'n8n') => streams(name).at(-1);
const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const open = async () => { await act(async () => { latest().open(); }); };
const fail = async () => { await act(async () => { latest().fail(); }); };

async function viewer(services = { n8n: row('running') }) {
  const view = await renderPage('/monitor/logs', { overrides: { 'GET /api/services': () => services } });
  const footer = view.container.querySelector('.log-footer');
  // The region for the stream: the status region next to the footer.
  const region = footer.parentElement.querySelector(':scope > [role="status"]');
  // Every text the region takes after this point, in order.
  const said = [];
  new MutationObserver(() => {
    const text = region?.textContent ?? '';
    if (text !== (said.at(-1) ?? '')) said.push(text);
  }).observe(view.container, { subtree: true, childList: true, characterData: true });
  vi.useFakeTimers();
  return { ...view, region, footer, said };
}

describe('Log viewer stream status for screen readers', () => {
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it('says nothing while it first connects or while lines arrive', async () => {
    const { region, footer, said } = await viewer();
    expect(region).not.toBeNull();
    await open();
    await act(async () => { latest().emit('2026-11-29T11:00:00.000000000Z INFO one more'); });
    await advance(60000);
    expect(footer.textContent).toMatch(/· live/);
    expect(said).toEqual([]);
  });

  it('says once that the stream is lost, however long it keeps reconnecting, and once that it is back', async () => {
    const { said } = await viewer();
    await open();
    await advance(5000);
    for (const wait of [2000, 4000, 8000]) {
      await fail();
      await advance(wait);
    }
    expect(said).toEqual([LOST]);
    await open();
    await advance(4999);
    expect(said).toEqual([LOST]); // not before it has stayed
    await advance(1);
    expect(said).toEqual([LOST, BACK]);
  });

  it('does not repeat itself while a stream opens and ends at once, again and again', async () => {
    const { said } = await viewer();
    for (let i = 0; i < 4; i++) {
      await open();
      await fail();
      await advance(2000);
    }
    expect(said).toEqual([LOST]);
  });

  it('says a running service is lost when its stream never opens', async () => {
    const { said } = await viewer();
    await fail();
    expect(said).toEqual([LOST]);
  });

  it('is silent for a stopped service, whose stream ends after its last lines', async () => {
    const { footer, said } = await viewer({ n8n: row('stopped') });
    for (let i = 0; i < 3; i++) {
      await open();
      await fail();
      await advance(2000);
    }
    expect(footer.textContent).toMatch(/reconnecting/); // on screen as before
    expect(said).toEqual([]);
  });

  it('says a service that stops after a steady stream is lost', async () => {
    const services = { n8n: row('running') };
    const { said } = await viewer(services);
    await open();
    await advance(5000);
    services.n8n = row('stopped');
    await advance(60000); // the poll sees it
    await fail();
    expect(said).toEqual([LOST]);
  });

  it('clears the message without a new one when another service is chosen', async () => {
    const { api, region, said } = await viewer({ n8n: row('running'), comfyui: row('stopped') });
    vi.useRealTimers();
    const choose = async (name) => {
      await act(async () => { fireEvent.change(screen.getByRole('combobox', { name: 'Service' }), { target: { value: name } }); });
      await settle(api);
    };
    await act(async () => { latest().fail(); });
    expect(region.textContent).toBe(LOST);
    await choose('comfyui');
    await act(async () => { latest('comfyui').open(); });
    await act(async () => { latest('comfyui').fail(); });
    expect(region.textContent).toBe('');
    expect(said).toEqual([LOST, '']);
  });
});
