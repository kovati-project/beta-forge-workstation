// What a panel shows with no data: while its request is pending, when the answer is
// empty, and when the request fails (also after data was already shown). It must not
// claim "nothing there", "0", "offline" or "idle" about something it has not read.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { openDialog } from './dialogHelpers.jsx';
import { error, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const never = () => new Promise(() => {});
const offline = () => { throw new TypeError('Failed to fetch'); };
const FAILURES = [
  ['HTTP 500', () => error(500, 'boom'), /boom/],
  ['503 with a reason', () => error(503, 'the daemon is down'), /the daemon is down/],
  ['a network error', offline, /Failed to fetch/],
];

// The app at `route`, quiet except for the `held` requests that are never answered.
const open = async (route, overrides, held = 0) => {
  const view = await renderPage(route, { overrides, wait: false });
  await settle(view.api, { held });
  return view;
};
const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
const nextPoll = async (api, ms) => {
  await act(async () => { vi.advanceTimersByTime(ms); });
  await settle(api);
};
const text = (el) => el.textContent.replace(/\s+/g, ' ');

describe('Dashboard > activity', () => {
  const feed = (c) => text(c.querySelector('.activity-feed'));

  it('is loading, not "No recent activity", until the answer is in', async () => {
    const { container } = await open('/dashboard', { 'GET /api/activity': never }, 1);
    expect(feed(container)).toMatch(/Loading activity…/);
    expect(feed(container)).not.toMatch(/No recent activity/);
  });

  it('says "No recent activity" for an empty answer', async () => {
    const { container } = await open('/dashboard', { 'GET /api/activity': () => ({ events: [] }) });
    expect(feed(container)).toMatch(/No recent activity/);
    expect(feed(container)).not.toMatch(/Loading/);
  });

  it.each(FAILURES)('does not stay loading after %s', async (_, fail, reason) => {
    const { container } = await open('/dashboard', { 'GET /api/activity': fail });
    // the server's reason, or "API unreachable" for no answer
    expect(feed(container)).toMatch(reason.source === 'Failed to fetch' ? /API unreachable/ : reason);
    expect(feed(container)).not.toMatch(/Loading|No recent activity/);
  });
});

describe('Dashboard > system metrics', () => {
  it('shows a dash, not 0, for what the backend could not read', async () => {
    const { container } = await open('/dashboard', {
      'GET /api/metrics/system': () => ({ ...d.metricsSystem(), vram_used_gb: null, cpu_load_pct: null }),
    });
    const card = (label) => text([...container.querySelectorAll('.system-metrics .metric-card')]
      .find((c) => c.querySelector('.metric-card-label').textContent === label)
      .querySelector('.metric-card-value'));
    expect(card('VRAM Used')).toBe('—');
    expect(card('CPU Load')).toBe('—');
    expect(card('RAM')).toMatch(/^\d+ GiB$/);
  });
});

describe('the shell', () => {
  const footer = (c) => c.querySelector('.sidebar-footer');

  it('does not say the GPUs are unavailable, or show green, before /status has answered', async () => {
    const { container } = await open('/help', { 'GET /status': never }, 1);
    expect(text(footer(container))).toMatch(/Checking GPUs…/);
    expect(text(footer(container))).not.toMatch(/GPUs unavailable/);
    expect(footer(container).querySelector('.dot-green')).toBeNull();
  });

  it('still says GPUs unavailable when /status answers without telemetry', async () => {
    const { container } = await open('/help', { 'GET /status': () => d.statusNoTelemetry() });
    expect(text(footer(container))).toMatch(/GPUs unavailable/);
  });

  it('drops the uptime when the metrics can no longer be read', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await open('/help', {
      'GET /api/metrics/system': () => (failing ? error(500, 'boom') : d.metricsSystem()),
    });
    expect(text(footer(container))).toMatch(/uptime \d+d/);
    failing = true;
    await nextPoll(api, 10000);
    expect(text(footer(container))).toMatch(/uptime —/);
  });

  it('says the service counts in the top bar are out of date after a failed poll', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await open('/help', {
      'GET /api/services': () => (failing ? error(503, 'Docker not available') : d.services()),
    });
    const topbar = () => text(container.querySelector('.topbar'));
    expect(topbar()).toMatch(/\d+ running/);
    expect(topbar()).not.toMatch(/out of date/);
    failing = true;
    await nextPoll(api, 10000);
    expect(topbar()).toMatch(/\d+ running/);
    expect(topbar()).toMatch(/service counts out of date/);
    failing = false;
    await nextPoll(api, 10000);
    expect(topbar()).not.toMatch(/out of date/);
  });
});

describe('Loadout > NVLink topology', () => {
  const topology = (c) => c.querySelector('.nvlink-topology');

  it.each(FAILURES)('ends the skeleton and says why after %s', async (_, fail, why) => {
    const { container } = await open('/loadout', { 'GET /status': fail });
    expect(topology(container).classList.contains('skeleton')).toBe(false);
    expect(text(topology(container))).toMatch(/GPU telemetry unavailable/);
    expect(text(topology(container))).toMatch(why);
  });

  it('says the diagram is the last reading once /status fails', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await open('/loadout', {
      'GET /status': () => (failing ? error(500, 'boom') : d.status()),
    });
    expect(text(topology(container))).not.toMatch(/last reading/);
    failing = true;
    await nextPoll(api, 3000);
    expect(topology(container).querySelector('svg.nvlink-svg')).not.toBeNull();
    expect(text(topology(container))).toMatch(/boom.*last reading received/);
    failing = false;
    await nextPoll(api, 3000);
    expect(text(topology(container))).not.toMatch(/last reading/);
  });
});

describe('Loadout > free VRAM on the cards', () => {
  const checks = (c) => [...c.querySelectorAll('.profile-card .vram-check')].map(text)
    .filter((t) => !/CPU-only/.test(t));
  const expectUnknown = (container) => {
    const all = checks(container);
    expect(all.length).toBeGreaterThan(0);
    for (const t of all) {
      expect(t).toMatch(/free VRAM unknown/);
      expect(t).not.toMatch(/avail|✓|✗/);
    }
  };

  it('is unknown, not 0 GB, while /status is pending', async () => {
    const { container } = await open('/loadout', { 'GET /status': never }, 1);
    expectUnknown(container);
  });

  it.each([...FAILURES, ['no GPU telemetry', () => d.statusNoTelemetry()]])('is unknown after %s', async (_, fail) => {
    const { container } = await open('/loadout', { 'GET /status': fail });
    expectUnknown(container);
  });

  it('is not the old figure once /status fails', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await open('/loadout', {
      'GET /status': () => (failing ? error(500, 'boom') : d.status()),
    });
    expect(checks(container).join()).toMatch(/GiB avail/);
    failing = true;
    await nextPoll(api, 3000);
    expectUnknown(container);
  });
});

describe('Loadout > Activate when the active loadout is not known', () => {
  const activate = (container) => [...container.querySelectorAll('.profile-card')]
    .flatMap((c) => within(c).queryAllByRole('button', { name: 'Activate' }))
    .find((b) => !b.disabled);

  it.each(FAILURES)('asks first after %s from /status', async (_, fail) => {
    const { container, api } = await open('/loadout', { 'GET /status': fail });
    await click(api, activate(container));
    expect(openDialog()).not.toBeNull();
    expect(text(openDialog())).toMatch(/could not be read/);
    expect(api.calls.filter((c) => c.path.startsWith('/activate/'))).toHaveLength(0);
  });

  it('says the status has not been read yet, not that it failed, while /status is pending', async () => {
    const { container, api } = await open('/loadout', { 'GET /status': never }, 1);
    await click(api, activate(container), { held: 1 });
    expect(text(openDialog())).toMatch(/has not been read yet/);
    expect(text(openDialog())).not.toMatch(/could not be read/);
  });

  it('does not ask when /status says nothing is active', async () => {
    const { container, api } = await open('/loadout', {
      'GET /status': () => ({ ...d.status(), active_profile: null }),
      'GET /loadouts': () => Object.fromEntries(
        Object.entries(d.loadouts()).map(([k, v]) => [k, { ...v, active: false }])),
    });
    await click(api, activate(container));
    expect(openDialog()).toBeNull();
    expect(api.calls.filter((c) => c.path.startsWith('/activate/'))).toHaveLength(1);
  });
});

describe('Loadout > assistant', () => {
  const configs = (c) => within(c.querySelector('.loadout-assistant')).getByRole('button', { name: 'Configs' });

  it('cannot open the configs while they are loading', async () => {
    const { container } = await open('/loadout', { 'GET /api/assistant/config': never }, 1);
    expect(configs(container).disabled).toBe(true);
  });

  it.each(FAILURES)('cannot open the configs that %s kept from loading', async (_, fail, why) => {
    const { container } = await open('/loadout', { 'GET /api/assistant/config': fail });
    expect(configs(container).disabled).toBe(true);
    expect(text(container.querySelector('.la-error'))).toMatch(why);
  });
});

describe('Loadout > editor without the service catalog', () => {
  const purple = () => {
    const all = d.loadouts();
    all['my-coder-pair'].accent = 'purple';
    return all;
  };
  const edit = async (catalog, held = 0) => {
    const view = await open('/loadout', { 'GET /loadouts': purple, 'GET /loadouts/catalog': catalog }, held);
    // Held catalog requests: the grid asks on mount and when the list arrives, the editor once.
    await click(view.api, within(view.container).getByRole('button', { name: 'Edit' }), { held: held && held + 1 });
    return document.querySelector('.loadout-editor');
  };

  it.each([['while it is loading', never, 2], ['when it cannot be read', () => error(500, 'boom'), 0]])(
    'claims no GPUs and keeps the accent %s', async (_, catalog, held) => {
      const editor = await edit(catalog, held);
      expect(text(editor)).not.toMatch(/GPUs used: none/);
      expect(text(editor)).toMatch(/GPUs used: unknown/);
      expect(editor.querySelector('select').value).toBe('purple');
    });
});

describe('Tools', () => {
  const page = (c) => text(c.querySelector('.tools-page'));

  it('counts no services while the list is loading', async () => {
    const { container } = await open('/tools', { 'GET /api/services': never }, 1);
    expect(page(container)).toMatch(/Loading services…/);
    expect(page(container)).not.toMatch(/0 services/);
  });

  it.each(FAILURES)('counts no services after %s', async (_, fail) => {
    const { container } = await open('/tools', { 'GET /api/services': fail });
    expect(page(container)).toMatch(/Services could not be loaded/);
    expect(page(container)).not.toMatch(/0 services/);
  });

  it('a card\'s logs are loading, not "No logs available", until the answer is in', async () => {
    const { container, api } = await open('/tools', { 'GET /api/services/vllm-4gpu/logs': never });
    await click(api, within(container).getByRole('button', { name: 'vllm-4gpu details' }), { held: 1 });
    const logs = text(container.querySelector('#svc-vllm-4gpu .expanded-logs'));
    expect(logs).toMatch(/Loading logs…/);
    expect(logs).not.toMatch(/No logs available/);
  });
});

describe('Training > dataset list', () => {
  const browse = async (list, held = 0) => {
    const view = await open('/training', { 'GET /api/storage/list': list });
    await click(view.api, within(view.container).getByRole('button', { name: /Text Model/ }), { held });
    return text(view.container.querySelector('.browse-list').parentElement);
  };

  it.each(FAILURES)('does not say "No files found" after %s', async (_, fail, why) => {
    const shown = await browse(fail);
    expect(shown).toMatch(/Failed to load files/);
    expect(shown).toMatch(why);
    expect(shown).not.toMatch(/No files found|Loading files/);
  });

  it('is loading, not "No files found", until the folder is listed', async () => {
    const shown = await browse(never, 1);
    expect(shown).toMatch(/Loading files/);
    expect(shown).not.toMatch(/No files found/);
  });

  it('is loading again on the way back from Upload after a failure', async () => {
    let answer = () => error(500, 'boom');
    const { container, api } = await open('/training', { 'GET /api/storage/list': (req) => answer(req) });
    const button = (name) => within(container).getByRole('button', { name });
    await click(api, button(/Text Model/));
    answer = never;
    await click(api, button(/Check a local/));
    await click(api, button(/Browse \/data/), { held: 1 });
    const shown = text(container.querySelector('.browse-list').parentElement);
    expect(shown).toMatch(/Loading files/);
    expect(shown).not.toMatch(/Failed to load|No files found/);
  });

  it('says "No files found" for an empty folder', async () => {
    expect(await browse(() => ({ files: [] }))).toMatch(/No files found/);
  });
});

describe('Resources > local models', () => {
  const local = (c) => text([...c.querySelectorAll('.vllm-section')]
    .find((s) => s.querySelector('.local-header')));

  it.each(FAILURES)('does not say "No models found" after %s', async (_, fail) => {
    const { container } = await open('/resources', { 'GET /api/models/local': fail });
    expect(local(container)).toMatch(/Local models could not be read/);
    expect(local(container)).not.toMatch(/No models found|Scanning/);
  });

  it('does not say "No models found" when a rescan fails after an empty answer', async () => {
    let answer = () => ({ roots: ['/data/models'], models: [] });
    const { container, api } = await open('/resources', { 'GET /api/models/local': (req) => answer(req) });
    answer = () => error(500, 'boom');
    await click(api, within(container).getByRole('button', { name: 'Rescan' }));
    expect(local(container)).toMatch(/Local models could not be read/);
    expect(local(container)).not.toMatch(/No models found/);
  });

  it('says "No models found" for an empty answer', async () => {
    const { container } = await open('/resources', {
      'GET /api/models/local': () => ({ roots: ['/data/models'], models: [] }),
    });
    expect(local(container)).toMatch(/No models found/);
  });
});

describe('Resources > a download whose status can no longer be read', () => {
  const running = {
    status: 'running', repo_id: 'org/model', local_name: 'model', phase: 'downloading',
    bytes_done: 1024, bytes_total: 4096, percent: 25, files: [], files_done: 0, files_total: 1,
  };

  it.each(FAILURES)('keeps the progress and says it is old after %s', async (_, fail) => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await open('/resources', {
      'GET /api/models/vllm/download/status': () => (failing ? fail() : running),
    });
    const box = () => text(container.querySelector('.dl-status'));
    expect(box()).toMatch(/25%/);
    expect(box()).not.toMatch(/could not be read/);
    failing = true;
    await nextPoll(api, 2000);
    expect(box()).toMatch(/25%/);
    expect(box()).toMatch(/could not be read.*last progress received/i);
    failing = false;
    await nextPoll(api, 2000);
    expect(box()).not.toMatch(/could not be read/);
  });
});

describe('Resources > storage detail', () => {
  it.each(FAILURES)('gives the reason of %s, not "No data returned"', async (_, fail, why) => {
    const { container } = await open('/resources?tab=storage&detail=qdrant%3Adocs', {
      'GET /api/storage/detail': fail,
    });
    const shown = text(container.querySelector('.storage-detail [role="alert"]'));
    expect(shown).toMatch(why);
    expect(shown).not.toMatch(/No data returned/);
  });
});

describe('Expose', () => {
  const endpoints = (c) => c.querySelector('.openai-section');
  const mcp = (c) => c.querySelector('.mcp-section');
  const exportButton = (c) => within(mcp(c)).getByRole('button', { name: /Export config for Claude Code/ });

  it('shows endpoints the backend does not report as unknown, not stopped', async () => {
    const { container } = await open('/expose', { 'GET /api/services': () => ({}) });
    const tags = [...endpoints(container).querySelectorAll('.status-cell')].map(text);
    expect(tags.length).toBeGreaterThan(0);
    expect(new Set(tags)).toEqual(new Set(['unknown']));
  });

  it('offers no empty MCP config export when the backend reports none of the servers', async () => {
    const { container } = await open('/expose', { 'GET /api/services': () => ({}) });
    expect(exportButton(container).disabled).toBe(true);
  });

  it('cannot export the MCP config while the services are loading', async () => {
    const { container } = await open('/expose', { 'GET /api/services': never }, 1);
    expect(exportButton(container).disabled).toBe(true);
  });

  it.each(FAILURES)('cannot export the MCP config after %s', async (_, fail) => {
    const { container } = await open('/expose', { 'GET /api/services': fail });
    expect(exportButton(container).disabled).toBe(true);
  });

  it('can export once the servers are reported', async () => {
    const { container } = await open('/expose');
    expect(exportButton(container).disabled).toBe(false);
  });
});

describe('Voice', () => {
  const badges = (c) => text(c.querySelector('.voice-status'));

  it('is checking, not offline, while the status is pending', async () => {
    const { container } = await open('/voice', { 'GET /api/voice/status': never }, 1);
    expect(badges(container)).toMatch(/STT: Checking….*TTS: Checking…/);
    expect(badges(container)).not.toMatch(/Offline/);
  });

  it.each([
    ...FAILURES,
    ['503 naming no service', () => reply(503, { detail: { message: 'no answer' } })],
  ])('is unknown, not offline, after %s', async (_, fail) => {
    const { container } = await open('/voice', { 'GET /api/voice/status': fail });
    expect(badges(container)).toMatch(/STT: Unknown.*TTS: Unknown/);
    expect(badges(container)).not.toMatch(/Offline|Checking/);
    expect(pageText(container)).toMatch(/Voice init failed/);
  });
});

describe('Monitor > alerts tile', () => {
  it('is loading, not "could not be read", while the request is pending', async () => {
    const { container } = await open('/monitor', { 'GET /api/alerts': never }, 1);
    const tile = [...container.querySelectorAll('.mt-tile')]
      .find((t) => t.querySelector('.mt-tile-title').textContent === 'Alerts');
    expect(text(tile)).toMatch(/Loading/);
    expect(text(tile)).not.toMatch(/unknown|could not be read/);
  });
});

describe('Setup wizard > validation that did not run', () => {
  it.each(FAILURES)('counts no checks after %s', async (_, fail, why) => {
    sessionStorage.setItem('setup_step', '5');
    const { container } = await open('/setup', {
      'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
      'POST /api/setup/validate': fail,
    });
    expect(pageText(container)).toMatch(why);
    expect(pageText(container)).not.toMatch(/0 \/ 0 checks passing/);
    expect(pageText(container)).toMatch(/did not finish/);
    expect(within(container).getByRole('button', { name: 'Re-run checks' }).disabled).toBe(false);
  });
});
