// While a write of docker/.env by the host scripts is unfinished, the API refuses
// to start or apply anything (409 env_write_pending). /status says so, and one
// banner shows it wherever such an action is triggered. All names are fake.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { error } from '../../tools/mock-api/index.js';
import { loadouts, status } from '../../tools/mock-api/data.js';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, notices } from './dialogHelpers.jsx';

const COMMAND = "bash -c 'source scripts/lib/env-file.sh; env_file_complete docker/.env'";
const MESSAGE = `A write of docker/.env did not finish. To fix, run: ${COMMAND}`;
const copy = (suffix, more = {}) => ({
  name: `docker/.env.bak-write-${suffix}`, size: 812, modified: '2026-12-25 10:00:00', same_as_env: false, ...more,
});
const pending = (...copies) => ({
  message: MESSAGE, command: COMMAND, copies: copies.length ? copies : [copy('abc123')],
});
const withPending = (value = pending()) => ({
  'GET /status': () => ({ ...status(), env_write_pending: value }),
});
const refusal = () => error(409, MESSAGE, { code: 'env_write_pending', ...pending() });

const banner = () => document.querySelector('.env-write-banner');
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('the unfinished docker/.env write banner', () => {
  it.each(['/dashboard', '/loadout', '/tools', '/operations', '/settings', '/resources'])(
    'is on %s, with the copy and the command', async (route) => {
      await renderPage(route, { overrides: withPending() });
      expect(banner().getAttribute('role')).toBe('status');
      const text = pageText(banner());
      expect(text).toContain('A write of docker/.env did not finish');
      expect(text).toContain('Nothing is started or applied until this is fixed on the host');
      expect(text).toContain('docker/.env.bak-write-abc123 (812 bytes, written 2026-12-25 10:00:00)');
      expect(banner().querySelector('.env-write-command').textContent).toBe(COMMAND);
      expect(text).toContain('You can still stop services on the Tools page.');
      expect(text).toContain('Stop All and switching to idle usually work too, but can fail if the file was cut off.');
      expect(text).not.toContain('quoted value');
      expect(text).not.toContain('Stopping still works');
      expect(text).not.toContain('comparing');
    });

  it('lists every copy, and says not to restore one blindly', async () => {
    await renderPage('/dashboard', {
      overrides: withPending(pending(copy('zzz111'), copy('aaa222', { same_as_env: true, size: null, modified: null }))),
    });
    const rows = [...banner().querySelectorAll('li')].map((li) => li.textContent);
    expect(rows).toEqual([
      'docker/.env.bak-write-zzz111 (812 bytes, written 2026-12-25 10:00:00)',
      'docker/.env.bak-write-aaa222 (? bytes, written ?, same content as docker/.env now)',
    ]);
    expect(pageText(banner())).toContain('Do not restore a copy without comparing them.');
  });

  it('is in the setup wizard too', async () => {
    await renderPage('/setup', {
      overrides: {
        ...withPending(),
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
      },
    });
    expect(pageText(banner())).toContain('docker/.env.bak-write-abc123');
  });

  it('is not there when nothing is pending', async () => {
    const { container } = await renderPage('/dashboard');
    expect(banner()).toBeNull();
    expect(pageText(container)).not.toContain('did not finish');
  });

  it('goes into the status region that was there, and leaves once resolved', async () => {
    fakePollTimers();
    let value = null;
    const { api, container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...status(), env_write_pending: value }) },
    });
    const region = container.querySelector('main > [role="status"]');
    expect(region.textContent).toBe('');

    value = pending();
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(api);
    expect(region.textContent).toContain('docker/.env.bak-write-abc123');

    value = null;
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(api);
    expect(region.textContent).toBe('');
    vi.useRealTimers();
  });
});

describe('a refused action', () => {
  it('is an alert on the Tools page that names the fix', async () => {
    const { api, container } = await renderPage('/tools', {
      overrides: { ...withPending(), 'POST /api/services/vllm-pair-a/start': refusal },
    });
    await click(api, within(container).getByRole('switch', { name: 'vllm-pair-a running' }));
    const alert = container.querySelector('.tools-error[role="alert"]');
    expect(alert.textContent).toContain(COMMAND);
  });

  it('is an error notice after Activate', async () => {
    const { api, container } = await renderPage('/loadout', {
      // no active loadout: nothing to confirm, and no card is held back as incompatible
      overrides: {
        'GET /status': () => ({ ...status(), active_profile: null, env_write_pending: pending() }),
        'GET /loadouts': () => Object.fromEntries(Object.entries(loadouts())
          .map(([name, p]) => [name, { ...p, active: false }])),
        ...Object.fromEntries(Object.keys(loadouts()).map((name) => [`POST /activate/${name}`, refusal])),
      },
    });
    await click(api, within(container).getAllByRole('button', { name: 'Activate' })
      .find((b) => !b.disabled));
    await confirmIfAsked(api);
    expect(api.calls.some((c) => c.method === 'POST' && c.path.startsWith('/activate/'))).toBe(true);
    expect(notices()).toContain(`Failed to activate loadout: ${MESSAGE}`);
    expect(document.querySelector('.notice-region[data-kind="error"]').textContent).toContain(COMMAND);
  });
});

describe('the setup wizard, provisioning', () => {
  it('says why the pull was refused, in an alert', async () => {
    sessionStorage.setItem('setup_step', '4');
    const { container } = await renderPage('/setup', {
      overrides: {
        ...withPending(),
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
        'POST /api/setup/provision': refusal,
      },
    });
    const alert = within(container).getByRole('alert');
    expect(alert.textContent).toBe(`Images were not pulled: ${MESSAGE}`);
    expect(within(container).getByRole('button', { name: 'Retry pull' })).toBeTruthy();
  });
});

describe('Restart Service on the Models tab, which stops and then starts', () => {
  const restart = async (overrides) => {
    const view = await renderPage('/resources', { overrides });
    await click(view.api, within(view.container).getAllByRole('button', { name: 'Restart Service' })[0]);
    await answer(view.api, 'Restart');
    return view;
  };
  const sent = (api, action) => api.calls.filter((c) => new RegExp(`/api/services/[^/]+/${action}$`).test(c.path));

  it('stops nothing while a write is unfinished', async () => {
    const { api, container } = await restart(withPending());
    expect(sent(api, 'stop')).toEqual([]);
    expect(sent(api, 'start')).toEqual([]);
    const alert = within(container).getByText(/^Restart of .+ refused:/);
    expect(alert.getAttribute('role')).toBe('alert');
    expect(alert.textContent).toContain(COMMAND);
  });

  // The page polls every 3 s: the write can fail between the last poll and the click.
  it('asks /status again before the stop', async () => {
    let value = null;
    const view = await renderPage('/resources', {
      overrides: { 'GET /status': () => ({ ...status(), env_write_pending: value }) },
    });
    await click(view.api, within(view.container).getAllByRole('button', { name: 'Restart Service' })[0]);
    value = pending();
    await answer(view.api, 'Restart');
    expect(sent(view.api, 'stop')).toEqual([]);
    expect(within(view.container).getByText(/^Restart of .+ refused:/).textContent).toContain(COMMAND);
  });

  it('restarts when /status cannot be read and nothing was pending', async () => {
    let down = false;
    const view = await renderPage('/resources', {
      // the first slot is vllm-pair-a, which the API stops and starts only in its own loadout
      mock: { activeProfile: 'inference-pair-a' },
      overrides: { 'GET /status': () => (down ? error(500, 'no status') : { ...status(), active_profile: 'inference-pair-a' }) },
    });
    await click(view.api, within(view.container).getAllByRole('button', { name: 'Restart Service' })[0]);
    down = true;
    await answer(view.api, 'Restart');
    await act(async () => { await new Promise((r) => setTimeout(r, 1200)); });
    await settle(view.api);
    expect(sent(view.api, 'stop')).toHaveLength(1);
    expect(sent(view.api, 'start')).toHaveLength(1);
  });
});
