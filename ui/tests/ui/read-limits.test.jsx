// A page reads some things once. A server that takes such a request and never
// answers must not leave the page "loading" for ever: it says that there was no
// answer, as for any other failure. Also: the server's reason and an empty list on
// Operations.
import { act, fireEvent, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, hangingApi, pageText, renderPage } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { adminAPI } from '../../src/utils/adminAPI';
import { operationsAPI } from '../../src/utils/operationsAPI';
import { setupAPI } from '../../src/utils/setupAPI';
import * as settingsAPI from '../../src/utils/settingsAPI';
import { getBackupJob, runBackup } from '../../src/utils/backupRun';
import { DOCKER_READ_TIMEOUT_MS, READ_TIMEOUT_MS } from '../../src/utils/readLimit';

const realFetch = globalThis.fetch;
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  globalThis.fetch = realFetch;
});

const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

const READS = {
  'admin status': () => adminAPI.getStatus(),
  users: () => adminAPI.listUsers(),
  groups: () => adminAPI.listGroups(),
  'OAuth2 apps': () => adminAPI.listOAuth2Apps(),
  policies: () => adminAPI.getSecurityPolicies(),
  'auth logs': () => adminAPI.getAuthLogs(),
  'API keys': () => adminAPI.listKeys(),
  runbook: () => operationsAPI.getRunbook(),
  'setup status': () => setupAPI.getStatus(),
  'network choice': () => setupAPI.getNetwork(),
  'loadout status': () => setupAPI.getLoadoutStatus(),
  'hardware probe': () => setupAPI.probeHardware(),
  recommendation: () => setupAPI.recommendProfile({ gpus: [] }),
  secrets: () => settingsAPI.getSecrets(),
  'backup history': () => settingsAPI.getBackupHistory(10),
};
// These resolve, with the reason in this field.
const TOLD = {
  'auth status': [() => settingsAPI.getAuthStatus(), 'unavailable'],
  'backup config': [() => settingsAPI.getBackupConfig(), 'unavailable'],
  'platform setup': [() => settingsAPI.getPlatformSetup(), 'unavailable'],
  config: [() => settingsAPI.getConfig(), 'error'],
};
// Through Docker, which gets longer.
const DOCKER = {
  health: [() => operationsAPI.getHealth()],
  services: [() => operationsAPI.getServices()],
  diagnostics: [() => operationsAPI.runDiagnostics()],
  logs: [() => operationsAPI.getLogs('caddy')],
  images: [() => settingsAPI.getStackImages(), 'error'],
};
// These say only that they could not be read.
const QUIET = {
  'update job': [() => settingsAPI.getUpdateJob(), undefined],
  'backup job': [() => getBackupJob(), null],
  'model warnings': [() => setupAPI.getModelWarnings('coder'), []],
};
const outcome = ([read, field]) => read().then((v) => (field ? v[field] : 'answered'), (e) => e.message);

const LIMITED = [
  ...Object.entries(READS).map(([name, read]) => [name, 30, [read]]),
  ...Object.entries(TOLD).map(([name, read]) => [name, 30, read]),
  ...Object.entries(DOCKER).map(([name, read]) => [name, 90, read]),
];

// A server that never answers; `part` is what it keeps back.
function hang(part, what) {
  vi.useFakeTimers();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  const server = hangingApi();
  server.hang(what, part);
  globalThis.fetch = server.api.fetch;
  return server;
}

describe.each(['headers', 'body'])('a read whose %s never come', (part) => {
  it.each(LIMITED)('%s: gives up after %i seconds and says so', async (_, seconds, read) => {
    const server = hang(part);
    const said = vi.fn();
    outcome(read).then(said);
    await vi.advanceTimersByTimeAsync((seconds - 1) * 1000);
    expect(said).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1001);
    expect(said).toHaveBeenCalledExactlyOnceWith(`no answer within ${seconds} seconds`);
    expect(server.held.every((h) => h.signal.aborted)).toBe(true);
  });

  it.each(Object.entries(QUIET))('%s: gives up after 30 seconds', async (_, [read, value]) => {
    hang(part);
    const said = vi.fn();
    read().then(said);
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS - 1000);
    expect(said).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1001);
    expect(said).toHaveBeenCalledExactlyOnceWith(value);
  });
});

it('a backup that has ended is not "running" for ever when its result cannot be read', async () => {
  hang('headers', ['/api/backup/history']);
  const ended = vi.fn();
  runBackup().then(ended);
  await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS + 5000);
  expect(ended).toHaveBeenCalledOnce();
  expect(ended.mock.calls[0][0].notice.text).toMatch(/^Backup finished, but the run could not be read/);
});

it('an error whose body never ends is no answer either, not a bare status code', async () => {
  vi.useFakeTimers();
  globalThis.fetch = (_, { signal }) => Promise.resolve(new Response(new ReadableStream({
    start(c) { signal.addEventListener('abort', () => c.error(signal.reason)); },
  }), { status: 500 }));
  const said = vi.fn();
  outcome([READS.users]).then(said);
  await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS + 1);
  expect(said).toHaveBeenCalledExactlyOnceWith('no answer within 30 seconds');
});

it('a read that is answered leaves no timer behind', async () => {
  vi.useFakeTimers();
  globalThis.fetch = async () => new Response('{"status": "healthy"}');
  await operationsAPI.getHealth();
  expect(vi.getTimerCount()).toBe(0);
});

describe('a server that never answers', () => {
  it.each([
    ['/admin', /Loading admin data/],
    ['/operations', /Loading operations data/],
    ['/setup', /Checking setup status/],
    ['/settings', /Loading (secrets|auth status|configuration|stack images|backup config|platform setup)/],
  ])('%s stops saying that it is loading', async (route, loading) => {
    fakePollTimers();
    const server = hangingApi();
    server.hang();
    const { container } = await renderPage(route, { api: server.api, wait: false });
    // The page's own code is loaded first, in real time.
    await waitFor(() => expect(pageText(container)).toMatch(loading), { timeout: 5000 });
    await advance(DOCKER_READ_TIMEOUT_MS + 1000);
    expect(pageText(container)).not.toMatch(loading);
    expect(pageText(container)).toMatch(/no answer within (30|90) seconds/);
  });
});

describe('Operations', () => {
  it('shows what the API says about a Docker that hangs, which takes it 60 seconds', async () => {
    fakePollTimers();
    const late = (value) => async () => { await new Promise((r) => { setTimeout(r, 60000); }); return value; };
    const { container } = await renderPage('/operations', {
      wait: false,
      overrides: {
        'GET /api/operations/health': late({ status: 'degraded', reasons: ['Docker daemon unavailable: timed out'],
          uptime_seconds: 86400, timestamp: '2026-12-29T12:00:00Z' }),
      },
    });
    await waitFor(() => expect(pageText(container)).toMatch(/Loading operations data/), { timeout: 5000 });
    await advance(61000);
    expect(pageText(container)).toMatch(/Docker daemon unavailable: timed out/);
    expect(pageText(container)).toMatch(/1d 0h/);
  });

  const openTab = async (overrides, name) => {
    const view = await renderPage('/operations', { overrides });
    await act(async () => { fireEvent.click(within(view.container).getByRole('tab', { name })); });
    return pageText(view.container.querySelector('.ops-content'));
  };

  it('Services gives the server\'s reason for a failure', async () => {
    const failing = () => reply(500, { detail: { message: 'the compose files cannot be read' } });
    expect(await openTab({ 'GET /api/operations/services': failing }, /^Services/)).toMatch(/the compose files cannot be read/);
  });

  it('Runbook gives the server\'s reason for a failure', async () => {
    const failing = () => reply(500, { detail: { message: 'profiles.yaml cannot be read' } });
    const text = await openTab({ 'GET /api/operations/runbook': failing }, 'Runbook');
    expect(text).toMatch(/profiles.yaml cannot be read/);
    expect(text).not.toMatch(/has no sections/);
  });

  it('an empty list has a sentence', async () => {
    expect(await openTab({ 'GET /api/operations/services': () => ({ services: [] }) }, /^Services/)).toMatch(/No services found/);
  });

  it('names the compose files that could not be read instead of "No services found"', async () => {
    const text = await openTab({
      'GET /api/operations/services': () => ({ services: [], unreadable_compose_files: ['compose.voice.yml'] }),
    }, /^Services/);
    expect(text).toMatch(/could not be read: compose\.voice\.yml/);
    expect(text).not.toMatch(/No services found/);
  });

  it('an empty runbook has a sentence', async () => {
    expect(await openTab({ 'GET /api/operations/runbook': () => ({ runbook: [] }) }, 'Runbook')).toMatch(/The runbook has no sections/);
  });
});
