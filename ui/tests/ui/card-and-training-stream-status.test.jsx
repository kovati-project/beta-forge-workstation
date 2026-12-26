// The service card's log panel and the live training view tell a screen reader
// when their log stream is lost or comes back, by the log viewer's rules
// (log-stream-status.test.jsx). The training view also shows it, and does not
// call the end of a finished job's stream a lost connection.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { AppProvider } from '../../src/context/AppContext';
import { useServices } from '../../src/hooks/useServices';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { FakeEventSource } from './setup.js';

const row = (status) => ({
  status, status_detail: null, port: null, image: 'x:1', uptime_seconds: 60, compose_file: 'compose.x.yml', gpus: [],
});
const LOST = 'Log stream disconnected, reconnecting';
const BACK = 'Log stream live again';
const N8N_LOST = `n8n: ${LOST}`;
const N8N_BACK = `n8n: ${BACK}`;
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

// Every text that was in `region` at any time, also one replaced at once.
function everyText(region) {
  const seen = [];
  new MutationObserver((records) => {
    for (const r of records) {
      seen.push(r.oldValue ?? '', r.target.textContent, ...[...r.addedNodes, ...r.removedNodes].map((n) => n.textContent));
    }
  }).observe(region, { subtree: true, childList: true, characterData: true, characterDataOldValue: true });
  return seen;
}

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('Service card log stream status for screen readers', () => {
  // `fakePoll`: the service poll runs on the test's clock from the start.
  async function card(services = { n8n: row('running') }, { fakePoll = false } = {}) {
    if (fakePoll) fakePollTimers();
    const view = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => services, 'GET /api/services/n8n/logs': () => ({ logs: [] }) },
    });
    const el = view.container.querySelector('#svc-n8n');
    await act(async () => { fireEvent.click(within(el).getByRole('button', { name: 'n8n details' })); });
    await settle(view.api);
    const region = () => el.querySelector('.expanded-logs > [role="status"]');
    expect(region()).not.toBeNull(); // there before it has anything to say
    const said = listen(el, region);
    if (!fakePoll) vi.useFakeTimers();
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
    expect(said).toEqual([N8N_LOST]);
    await open('n8n');
    await advance(4999);
    expect(said).toEqual([N8N_LOST]);
    await advance(1);
    expect(said).toEqual([N8N_LOST, N8N_BACK]);
  });

  it('does not repeat itself while a stream opens and ends at once, again and again', async () => {
    const { said } = await card();
    for (let i = 0; i < 4; i++) {
      await open('n8n');
      await fail('n8n');
      await advance(2000);
    }
    expect(said).toEqual([N8N_LOST]);
  });

  it('is silent for a starting service, whose old stream ends after its last lines', async () => {
    const { el, said } = await card({ n8n: row('starting') });
    await open('n8n');
    await fail('n8n');
    expect(el.textContent).toMatch(/disconnected, reconnecting/); // on screen as before
    expect(said).toEqual([]);
  });

  const listReads = (api) => api.callsTo('/api/services').length;

  it('says a service that was starting when the card opened is lost, once it runs', async () => {
    const services = { n8n: row('starting') };
    const { api, said } = await card(services, { fakePoll: true });
    services.n8n = row('running');
    await advance(10100); // the next poll
    await settle(api);
    await fail('n8n');
    await advance(0);
    expect(said).toEqual([N8N_LOST]);
  });

  it('says nothing about a batch job that finishes before the next poll', async () => {
    const services = { n8n: row('running') };
    const { api, el, region, said } = await card(services);
    const seen = everyText(region());
    await open('n8n');
    await advance(5000);
    const before = listReads(api);
    services.n8n = row('stopped');
    await fail('n8n');
    await advance(60000);
    expect(el.textContent).toMatch(/not following: stopped/);
    expect(said).toEqual([]);
    expect(seen.filter(Boolean)).toEqual([]);
    expect(listReads(api)).toBeGreaterThan(before);
  });

  it('says no loss when the service turns out to be stopping', async () => {
    const services = { n8n: row('running') };
    const { said } = await card(services);
    await open('n8n');
    await advance(5000);
    services.n8n = row('stopping');
    for (let i = 0; i < 3; i++) {
      await fail('n8n');
      await advance(2000);
      await open('n8n');
    }
    expect(said).toEqual([]);
  });

  it('asks for the service list once for two cards that keep reconnecting', async () => {
    const services = { n8n: row('running'), comfyui: row('running') };
    const { api, container } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => services,
        'GET /api/services/n8n/logs': () => ({ logs: [] }),
        'GET /api/services/comfyui/logs': () => ({ logs: [] }),
      },
    });
    for (const name of ['n8n', 'comfyui']) {
      await act(async () => { fireEvent.click(within(container).getByRole('button', { name: `${name} details` })); });
    }
    await settle(api);
    vi.useFakeTimers();
    const before = listReads(api);
    await act(async () => {
      streams('n8n').at(-1).fail();
      streams('comfyui').at(-1).fail();
    });
    for (let i = 0; i < 3; i++) {
      await advance(2000);
      for (const name of ['n8n', 'comfyui']) {
        await open(name);
        await fail(name);
      }
    }
    // One, a second queued behind it, and at most the 10 s poll's own.
    expect(listReads(api) - before).toBeLessThanOrEqual(3);
  });
});

describe('Service card Stop with the log panel open', () => {
  // postgres is a system service with no switch; mcp-filesystem has one.
  const NAME = 'mcp-filesystem';

  it.each([
    ['before the request answers', false],
    ['after the service list shows it stopped', true],
  ])('is not announced as a lost connection when the stream ends %s', async (_, late) => {
    let st = 'running';
    let answer;
    const services = () => ({ [NAME]: row(st) });
    const view = await renderPage('/tools', {
      overrides: {
        'GET /api/services': services,
        [`GET /api/services/${NAME}/logs`]: () => ({ logs: [] }),
        [`POST /api/services/${NAME}/stop`]: () => ({ name: NAME, status: 'stopped' }),
      },
    });
    const el = view.container.querySelector(`#svc-${NAME}`);
    await act(async () => { fireEvent.click(within(el).getByRole('button', { name: `${NAME} details` })); });
    await settle(view.api);
    const said = listen(el, () => el.querySelector('.expanded-logs > [role="status"]'));
    vi.useFakeTimers();
    await open(NAME);
    await advance(5000);

    const fetchNow = window.fetch;
    window.fetch = (url, init) => (String(url).endsWith('/stop')
      ? new Promise((resolve) => { answer = () => resolve(fetchNow(url, init)); })
      : fetchNow(url, init));
    await act(async () => { fireEvent.click(el.querySelector('input[role="switch"]')); });
    const dialog = screen.getByRole('dialog', { name: `Stop ${NAME}?` });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Stop' })); });

    if (!late) {
      await fail(NAME); // the list still says running; the card says stopping
      await advance(1000);
    }
    st = 'stopped';
    await act(async () => { answer(); });
    await advance(0);
    if (late) await fail(NAME);
    await advance(60000);
    expect(el.textContent).toMatch(/not following: stopped/);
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

  it('says no "live again" for a loss it never announced', async () => {
    const services = { axolotl: row('running') };
    const { header, said } = await training(services);
    await open('axolotl');
    await advance(5000);
    const fetchNow = window.fetch;
    window.fetch = (url, init) => (String(url).endsWith('/api/services')
      ? new Promise(() => {}) // too slow to matter
      : fetchNow(url, init));
    await fail('axolotl');
    await advance(2000);
    await open('axolotl');
    await advance(6000);
    expect(header()).toBe('LOG OUTPUT');
    expect(said).toEqual([]);
  });

  it('says no "live again" for a second loss it never announced', async () => {
    const { said } = await training({ axolotl: row('running') });
    const recover = async () => {
      await advance(2000);
      await open('axolotl');
      await advance(6000);
    };
    await open('axolotl');
    await advance(5000);
    await fail('axolotl');
    await recover();
    expect(said).toEqual([LOST, BACK]);
    const fetchNow = window.fetch;
    window.fetch = (url, init) => (String(url).endsWith('/api/services')
      ? new Promise(() => {}) // too slow to matter
      : fetchNow(url, init));
    await fail('axolotl');
    await recover();
    expect(said).toEqual([LOST, BACK, '']);
  });

  it('asks again for each loss: a job that finishes after a recovered one ended', async () => {
    const services = { axolotl: row('running') };
    const { said } = await training(services);
    await open('axolotl');
    await advance(5000);
    await fail('axolotl');
    await advance(2000);
    await open('axolotl');
    await advance(5000);
    services.axolotl = row('stopped');
    await fail('axolotl');
    await advance(0);
    expect(said).toEqual([LOST, BACK, '', ENDED]);
  });
});

describe('A closed log stream', () => {
  it('cannot announce over the stream that took its place', async () => {
    const view = await renderPage('/monitor/logs', {
      overrides: { 'GET /api/services': () => ({ n8n: row('running'), comfyui: row('running') }) },
    });
    const region = () => view.container.querySelector('.log-footer').parentElement.querySelector(':scope > [role="status"]');
    vi.useFakeTimers();
    const choose = async (name) => {
      await act(async () => { fireEvent.change(screen.getByRole('combobox', { name: 'Service' }), { target: { value: name } }); });
      await advance(100);
    };
    await choose('n8n');
    await fail('n8n');
    await advance(2000);
    await open('n8n'); // back, but not yet for 5 s
    await choose('comfyui');
    await advance(6000);
    expect(region().textContent).toBe('');
  });
});
