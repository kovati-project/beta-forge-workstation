// The service card's log panel and the live training view tell a screen reader
// when their log stream is lost or comes back, by the log viewer's rules
// (log-stream-status.test.jsx). The training view also shows it, and does not
// call the end of a finished job's stream a lost connection.
import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { AppProvider } from '../../src/context/AppContext';
import { useServices } from '../../src/hooks/useServices';
import { renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { FakeEventSource } from './setup.js';

const row = (status) => ({
  status, status_detail: null, port: null, image: 'x:1', uptime_seconds: 60, compose_file: 'compose.x.yml', gpus: [],
});
const LOST = 'Log stream disconnected, reconnecting';
const BACK = 'Log stream live again';
const ENDED = 'Log stream ended: axolotl is stopped';

const streams = (name) => FakeEventSource.instances.filter((s) => s.url.startsWith(`/api/services/${name}/logs/stream`));
const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const open = async (name) => { await act(async () => { streams(name).at(-1).open(); }); };
const fail = async (name) => { await act(async () => { streams(name).at(-1).fail(); }); };

// Every text `region` takes from now on, in order.
function listen(root, region) {
  const said = [];
  new MutationObserver(() => {
    const text = region()?.textContent ?? '';
    if (text !== (said.at(-1) ?? '')) said.push(text);
  }).observe(root, { subtree: true, childList: true, characterData: true });
  return said;
}

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('Service card log stream status for screen readers', () => {
  async function card(services = { n8n: row('running') }) {
    const view = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => services, 'GET /api/services/n8n/logs': () => ({ logs: [] }) },
    });
    const el = view.container.querySelector('#svc-n8n');
    await act(async () => { fireEvent.click(within(el).getByRole('button', { name: 'n8n details' })); });
    await settle(view.api);
    const region = () => el.querySelector('.expanded-logs > [role="status"]');
    expect(region()).not.toBeNull(); // there before it has anything to say
    const said = listen(el, region);
    vi.useFakeTimers();
    return { ...view, el, region, said };
  }

  it('says once that the stream is lost, and once that it is back after 5 s', async () => {
    const { said } = await card();
    await open('n8n');
    await advance(5000);
    expect(said).toEqual([]);
    for (const wait of [2000, 4000, 8000]) {
      await fail('n8n');
      await advance(wait);
    }
    expect(said).toEqual([LOST]);
    await open('n8n');
    await advance(4999);
    expect(said).toEqual([LOST]);
    await advance(1);
    expect(said).toEqual([LOST, BACK]);
  });

  it('does not repeat itself while a stream opens and ends at once, again and again', async () => {
    const { said } = await card();
    for (let i = 0; i < 4; i++) {
      await open('n8n');
      await fail('n8n');
      await advance(2000);
    }
    expect(said).toEqual([LOST]);
  });

  it('is silent for a starting service, whose old stream ends after its last lines', async () => {
    const { el, said } = await card({ n8n: row('starting') });
    await open('n8n');
    await fail('n8n');
    expect(el.textContent).toMatch(/disconnected, reconnecting/); // on screen as before
    expect(said).toEqual([]);
  });
});

describe('Live training view log stream', () => {
  // The view with the app's own provider and service poll, as Training shows it.
  async function training(services) {
    const api = createMockApi({ overrides: { 'GET /api/services': () => services } });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    const Poll = () => { useServices(); return null; };
    const live = render(
      <AppProvider><Poll /><LiveTrainingView mode="text" config={{ run_name: 'r' }} /></AppProvider>,
    );
    await settle(api);
    const region = () => live.container.querySelector('.logs-section > [role="status"]');
    expect(region()).not.toBeNull();
    const header = () => live.container.querySelector('.logs-header').textContent;
    const said = listen(live.container, region);
    vi.useFakeTimers();
    return { api, header, said };
  }

  it('shows and says once that the stream of a running job is lost, then that it is back', async () => {
    const { header, said } = await training({ axolotl: row('running') });
    await open('axolotl');
    await advance(5000);
    expect(header()).toBe('LOG OUTPUT');
    expect(said).toEqual([]);

    await fail('axolotl');
    await advance(0);
    expect(header()).toMatch(/disconnected, reconnecting/);
    expect(said).toEqual([LOST]);

    await advance(2000);
    await open('axolotl');
    expect(header()).toBe('LOG OUTPUT');
    await advance(5000);
    expect(said).toEqual([LOST, BACK]);
  });

  it('says a finished job ended the stream, not that the connection was lost', async () => {
    const services = { axolotl: row('running') };
    const { header, said } = await training(services);
    await open('axolotl');
    await advance(5000);
    // The job finishes: the stream ends before the next poll has seen it.
    services.axolotl = row('stopped');
    await fail('axolotl');
    await advance(0);
    // Each reconnect to the exited container opens and ends at once.
    for (let i = 0; i < 4; i++) {
      await advance(2000);
      await open('axolotl');
      expect(header()).toMatch(/ended: axolotl is stopped/);
      await fail('axolotl');
    }
    expect(header()).not.toMatch(/reconnecting/);
    expect(said).toEqual([ENDED]);
  });

  it('says nothing is lost before the service list has answered again', async () => {
    const services = { axolotl: row('running') };
    const { api, header, said } = await training(services);
    await open('axolotl');
    await advance(5000);
    let answer;
    const fetchNow = window.fetch;
    window.fetch = (url, init) => (String(url).endsWith('/api/services')
      ? new Promise((resolve) => { answer = () => resolve(fetchNow(url, init)); })
      : fetchNow(url, init));
    services.axolotl = row('stopped');
    await fail('axolotl');
    await advance(1000);
    expect(header()).toBe('LOG OUTPUT');
    expect(said).toEqual([]);
    await act(async () => { answer(); });
    await advance(0);
    expect(said).toEqual([ENDED]);
    expect(api.callsTo('/api/services').length).toBeGreaterThan(1);
  });
});
