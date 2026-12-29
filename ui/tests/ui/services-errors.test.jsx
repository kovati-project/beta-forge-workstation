// Dashboard and Tools when /api/services or /status fail: say so (and why), and recover on
// the next poll, instead of "Loading services…" / skeleton cards forever.
import { act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

// Let the 10 s / 3 s polling intervals fire without waiting for them.
async function nextPoll(api, ms = 10000) {
  await act(async () => { vi.advanceTimersByTime(ms); });
  await settle(api);
}

describe('/api/services fails', () => {
  it('Dashboard shows why, never "Loading services…", and recovers on the next poll', async () => {
    fakePollTimers();
    let failing = true;
    const api = createMockApi({
      overrides: { 'GET /api/services': () => (failing ? reply(500, { detail: 'docker socket refused' }) : d.services()) },
    });
    const view = await renderPage('/dashboard', { api });
    let text = pageText(view.container.querySelector('.main-content'));
    expect(text).toMatch(/Unavailable: services/);
    expect(text).toMatch(/docker socket refused/);
    expect(text).toMatch(/Retrying every 10 seconds/);
    expect(text).not.toMatch(/Loading services/);

    failing = false;
    await nextPoll(api);
    text = pageText(view.container.querySelector('.main-content'));
    expect(text).not.toMatch(/Unavailable: services/);
    expect(text).toMatch(/vllm-4gpu:8002/);
  });

  it('Tools says the groups could not be loaded rather than "No services in this group"', async () => {
    const { container } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => reply(503, { detail: 'docker unavailable' }) },
    });
    const text = pageText(container.querySelector('.main-content'));
    expect(text).toMatch(/Unavailable: services.*docker unavailable/);
    expect(text).toMatch(/Services could not be loaded/);
    expect(text).not.toMatch(/No services in this group/);
  });

  it('without Docker the API answers 503 and the page shows its message (#289)', async () => {
    const { container } = await renderPage('/dashboard', { mode: 'unavailable' });
    const text = pageText(container.querySelector('.main-content'));
    expect(text).toMatch(/Unavailable: services.*Docker cannot be queried; see the loadout-manager log/);
    expect(text).toMatch(/Retrying every 10 seconds/);
  });

  it('an older server\'s empty (but successful) list still says the backend cannot reach Docker', async () => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /api/services': () => ({}) } });
    expect(pageText(container.querySelector('.main-content'))).toMatch(/Unavailable: services.*cannot reach Docker/);
  });

  it('a healthy backend shows no services notice', async () => {
    const { container } = await renderPage('/tools');
    expect(pageText(container.querySelector('.main-content'))).not.toMatch(/Unavailable: services/);
  });
});

describe('/status fails', () => {
  it('the GPU cards and the loadout banner say so instead of staying skeletons', async () => {
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => reply(502, { detail: 'status backend down' }) },
    });
    const main = container.querySelector('.main-content');
    expect(main.querySelectorAll('.gpu-card.skeleton')).toHaveLength(0);
    expect(pageText(main)).toMatch(/Telemetry unavailable/);
    expect(pageText(main)).toMatch(/GET \/status failed: status backend down/);
    expect(pageText(main)).toMatch(/Unavailable: active loadout/);
    expect(pageText(main)).not.toMatch(/No active loadout/);
  });

  it('the banner does not say "No active loadout" before /status has answered', async () => {
    let answer;
    const first = new Promise((resolve) => { answer = resolve; });
    const api = createMockApi({
      overrides: { 'GET /status': async (req) => { await first; return { ...d.status({ now: req.now }), active_profile: null }; } },
    });
    const { container } = await renderPage('/dashboard', { api, wait: false });
    await settle(api, { held: 1 });
    const banner = () => container.querySelector('.loadout-banner');
    expect(pageText(banner())).toBe('Loading the active loadout…');
    expect(banner().querySelector('button')).toBeNull();

    await act(async () => { answer(); });
    await settle(api);
    expect(pageText(banner())).toMatch(/No active loadout/);
    expect(banner().querySelector('button').textContent).toMatch(/Go to Loadout/);
  });

  it('the GPU cards come back when /status answers again', async () => {
    fakePollTimers();
    let failing = true;
    const api = createMockApi({
      overrides: { 'GET /status': (req) => (failing ? reply(500, { detail: 'down' }) : d.status({ now: req.now })) },
    });
    const view = await renderPage('/dashboard', { api });
    expect(pageText(view.container.querySelector('.main-content'))).toMatch(/Telemetry unavailable/);
    failing = false;
    await nextPoll(api, 3000);
    const text = pageText(view.container.querySelector('.main-content'));
    expect(text).toMatch(/GPU 0/);
    expect(text).not.toMatch(/Telemetry unavailable/);
  });
});
