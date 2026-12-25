// The Tools page offers Restart (POST /api/operations/restart-service) for a
// running service the user may start and stop there, and for nothing else: not a
// GPU service (the loadout owns it; the endpoint refuses it), an opted-out one,
// a system, batch or log-only one, or loadout-manager itself.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockApi, error } from '../../tools/mock-api/index.js';
import { status } from '../../tools/mock-api/data.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, openDialog } from './dialogHelpers.jsx';

const ROUTE = '/api/operations/restart-service';
const row = (st, extra = {}) => ({
  status: st, status_detail: null, port: null, image: 'img:1', uptime_seconds: 60,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: null, ...extra,
});

const card = (container, name) => container.querySelector(`#svc-${name}`);
// Named "Restart X", and "Restarting X" while it runs.
const restartButton = (container, name) =>
  within(card(container, name)).queryByRole('button', { name: new RegExp(`^Restart(ing)? ${name}$`) });
// aria-disabled while it runs (it keeps focus), disabled otherwise.
const inactive = (button) => button.disabled || button.getAttribute('aria-disabled') === 'true';
const toggle = (container, name) => card(container, name).querySelector('input[type="checkbox"]');
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const go = async (api, route) => {
  await act(async () => { window.location.hash = `#${route}`; });
  await settle(api);
};
// Click Restart and say yes in the dialog.
const restart = async (api, container, name) => {
  await click(api, restartButton(container, name));
  expect(openDialog().textContent).toContain(`Restart ${name}?`);
  await answer(api, 'Restart');
};
const alerts = () => [...document.querySelectorAll('[role="alert"]')].map((a) => a.textContent);
const statusText = () => [...document.querySelectorAll('[role="status"]')].map((s) => s.textContent).join(' | ');

// A backend whose restarts answer only when finish() is called: finish(name)
// answers that service's restart, finish() all of them.
async function heldRestart(services, answerWith) {
  const mock = createMockApi({
    overrides: { 'GET /api/services': () => services, ...(answerWith ? { [`POST ${ROUTE}`]: answerWith } : {}) },
  });
  const releases = new Map();
  const posts = [];   // sent, answered or not (callsTo has only the answered ones)
  const api = {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    callsTo: (...a) => mock.callsTo(...a),
    fetch: async (url, init) => {
      if (init?.method === 'POST' && String(url).includes(ROUTE)) {
        const body = JSON.parse(init.body);
        posts.push(body);
        await new Promise((resolve) => { releases.set(body.service, resolve); });
      }
      return mock.fetch(url, init);
    },
  };
  const view = await renderPage('/tools', { api });
  const finish = async (name) => {
    await act(async () => {
      for (const [service, resolve] of releases) if (!name || service === name) resolve();
    });
    await settle(api, { limitMs: 8000 });
  };
  return { api, posts, finish, ...view };
}

// A restart answered with a text/event-stream the test writes to (api/progress.py):
// a wait for a database is a line, then the outcome.
async function streamedRestart(services) {
  const mock = createMockApi({ overrides: { 'GET /api/services': () => services } });
  const encoder = new TextEncoder();
  let controller;
  const api = {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    callsTo: (...a) => mock.callsTo(...a),
    fetch: async (url, init) => {
      if (init?.method !== 'POST' || !String(url).includes(ROUTE)) return mock.fetch(url, init);
      const body = new ReadableStream({ start(c) { controller = c; } });
      return new Response(body, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
    },
  };
  const view = await renderPage('/tools', { api });
  const send = async (text, end = false) => {
    await act(async () => {
      controller.enqueue(encoder.encode(text));
      if (end) controller.close();
    });
    await settle(api);
  };
  return {
    api, ...view,
    line: (text) => send(`data: ${text}\n\n`),
    result: (outcome) => send(`event: result\ndata: ${JSON.stringify(outcome)}\n\n`, true),
  };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Tools: which services offer Restart', () => {
  it('shows it for a running or degraded service the user controls', async () => {
    const { container } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({
        searxng: row('running'),
        qdrant: row('degraded', { status_detail: 'probe failed' }),
        minio: row('stopped'),
      }) },
    });
    expect(restartButton(container, 'searxng')).toBeTruthy();
    expect(restartButton(container, 'searxng').disabled).toBe(false);
    expect(restartButton(container, 'qdrant')).toBeTruthy();   // a restart is what a degraded one needs
    expect(restartButton(container, 'minio')).toBeNull();      // stopped: start it instead
  });

  it('hides it where the server refuses a restart or the page offers no start/stop', async () => {
    const services = {
      comfyui: row('running', { gpus: ['0'], gpu: true }),            // GPU: the loadout owns it
      rembg: row('running', { gpu: true }),                           // GPU by a custom loadout only
      openhands: row('running', { disabled_reason: 'openhands is listed in DISABLED_SERVICES' }),
      alertmanager: row('running', { log_only_reason: 'monitoring and alerting depend on it' }),
      postgres: row('running'),                                       // SYSTEM
      axolotl: row('running'),                                        // BATCH
      'loadout-manager': row('running', { log_only_reason: null }),   // cannot recreate itself
      searxng: row('running'),
    };
    const { container } = await renderPage('/tools', { overrides: { 'GET /api/services': () => services } });
    for (const name of Object.keys(services)) {
      expect(card(container, name), `${name} has a card`).toBeTruthy();
      if (name !== 'searxng') expect(restartButton(container, name), name).toBeNull();
    }
    expect(restartButton(container, 'searxng')).toBeTruthy();
  });
});

describe('Tools: Restart', () => {
  it('asks first and sends nothing when declined', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({ searxng: row('running') }) },
    });
    await click(api, restartButton(container, 'searxng'));
    await answer(api, 'Cancel', 'Restart searxng?');
    expect(api.callsTo(ROUTE, 'POST')).toHaveLength(0);
  });

  it('posts the container name to the Operations restart endpoint', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({
        searxng: row('running', { container: 'searxng' }),
        'piper-tts': row('running', { container: 'piper' }),   // not a compose or container name
      }) },
    });
    await restart(api, container, 'searxng');
    await restart(api, container, 'piper-tts');
    expect(api.callsTo(ROUTE, 'POST').map((c) => c.body)).toEqual([{ service: 'searxng' }, { service: 'piper' }]);
  });

  it('falls back to the service name when the list has no container name (an older server)', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({ searxng: row('running') }) },
    });
    await restart(api, container, 'searxng');
    expect(api.callsTo(ROUTE, 'POST')[0].body).toEqual({ service: 'searxng' });
  });

  it('is busy while the restart runs, also after the page is left and opened again', async () => {
    const { container, api, posts, finish } = await heldRestart({ searxng: row('running') });
    await restart(api, container, 'searxng');

    let button = restartButton(container, 'searxng');
    expect(button.textContent).toBe('Restarting…');
    expect(button.getAttribute('aria-label')).toBe('Restarting searxng');
    expect(inactive(button)).toBe(true);
    expect(button.getAttribute('aria-busy')).toBe('true');
    // a second click sends nothing and asks nothing
    await click(api, button);
    expect(openDialog()).toBeNull();
    expect(toggle(container, 'searxng').disabled).toBe(true);   // no stop in the middle of it

    await go(api, '/dashboard');
    await go(api, '/tools');
    button = restartButton(container, 'searxng');
    expect(button.textContent).toBe('Restarting…');
    expect(inactive(button)).toBe(true);
    expect(posts).toEqual([{ service: 'searxng' }]);

    await finish();
    button = restartButton(container, 'searxng');
    expect(button.textContent).toBe('Restart');
    expect(inactive(button)).toBe(false);
    expect(toggle(container, 'searxng').disabled).toBe(false);
  });

  it('shows what it waits for on the card while it runs', async () => {
    const WAIT = 'Waiting for postgres to be healthy (up to 180 s)…';
    const { container, api, line, result } = await streamedRestart({ searxng: row('running'), qdrant: row('running') });
    await restart(api, container, 'searxng');
    await line(WAIT);
    const statuses = (name) => [...card(container, name).querySelectorAll('[role="status"]')]
      .map((el) => el.textContent).filter(Boolean);
    expect(statuses('searxng')).toEqual([WAIT]);
    expect(statuses('qdrant')).toEqual([]);

    await result({ status: 200, body: { status: 'restarted', service: 'searxng', current_status: 'running' } });
    expect(statuses('searxng')).toEqual([]);
    expect(statusText()).toContain('searxng restarted (running).');
  });

  it('says it worked and fetches the service list again', async () => {
    const { container, api, finish } = await heldRestart({ searxng: row('running') });
    await restart(api, container, 'searxng');
    const before = api.callsTo('/api/services', 'GET').length;

    await finish();
    expect(api.callsTo('/api/services', 'GET').length).toBeGreaterThan(before);
    expect(statusText()).toContain('searxng restarted (running).');
    expect(alerts().join(' ')).not.toContain('searxng');
  });

  it('shows the note of a database that was restarted, not recreated', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ qdrant: row('running') }),
        [`POST ${ROUTE}`]: () => ({
          status: 'restarted', service: 'qdrant', container: 'qdrant', previous_status: 'running',
          current_status: 'running', note: 'It holds a database, so it was not recreated.',
        }),
      },
    });
    await restart(api, container, 'qdrant');
    expect(statusText()).toContain('qdrant restarted (running). It holds a database, so it was not recreated.');
  });
});

describe('Tools: a failed restart', () => {
  const FAILED = 'Recreating searxng failed (exit 1); see the loadout-manager log';

  it('is announced as an alert with the server\'s reason, again on a second try', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('running') }),
        [`POST ${ROUTE}`]: () => error(502, FAILED),
      },
    });
    const before = api.callsTo('/api/services', 'GET').length;
    await restart(api, container, 'searxng');
    expect(alerts()).toContain(`⚠Error restarting searxng: ${FAILED}×`);
    expect(api.callsTo('/api/services', 'GET').length).toBeGreaterThan(before);   // the list is fetched anyway

    // The same failure again is a new alert element, so it is read again.
    const first = [...document.querySelectorAll('[role="alert"]')].find((a) => a.textContent.includes(FAILED));
    await restart(api, container, 'searxng');
    const second = [...document.querySelectorAll('[role="alert"]')].find((a) => a.textContent.includes(FAILED));
    expect(second).toBeTruthy();
    expect(second).not.toBe(first);
  });

  it('shows a non-admin the 403 reason', async () => {
    const detail = "Admin only: sign in as a member of the 'authentik Admins' group or use an API key with scope 'admin'.";
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('running') }),
        [`POST ${ROUTE}`]: () => error(403, detail),
      },
    });
    await restart(api, container, 'searxng');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${detail}`);
  });

  it('is a busy notice, not an alert, when another action holds the service', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('running') }),
        [`POST ${ROUTE}`]: () => error(409, 'searxng is busy: a start is in progress', { code: 'busy' }),
      },
    });
    await restart(api, container, 'searxng');
    expect(statusText()).toContain('Busy: searxng is busy: a start is in progress');
    expect(alerts().join(' ')).not.toContain('busy');
  });

  it('that finished while the page was not shown is shown there, not announced', async () => {
    const { container, api, finish } = await heldRestart({ searxng: row('running') }, () => error(502, FAILED));
    await restart(api, container, 'searxng');
    await go(api, '/dashboard');
    await finish();
    await go(api, '/tools');

    const shown = [...container.querySelectorAll('.tools-error')].find((e) => e.textContent.includes(FAILED));
    expect(shown).toBeTruthy();
    expect(shown.textContent).toMatch(/\(finished at .+\)/);
    expect(shown.getAttribute('role')).toBeNull();
  });
});

describe('Tools: Restart during a loadout switch', () => {
  it('is disabled while a switch runs, and enabled after it', async () => {
    fakePollTimers();
    let switching = true;
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('running') }),
        'GET /status': () => ({ ...status(), switching }),
      },
    });
    const button = restartButton(container, 'searxng');
    expect(button.disabled).toBe(true);
    expect(button.title).toMatch(/loadout switch is running/);
    await click(api, button);
    expect(openDialog()).toBeNull();
    expect(api.callsTo(ROUTE, 'POST')).toHaveLength(0);

    switching = false;
    await act(async () => { vi.advanceTimersByTime(3100); });   // the next /status poll
    await settle(api);
    expect(restartButton(container, 'searxng').disabled).toBe(false);
  });
});

// Review of #647: a later restart hid an earlier failure, focus fell to <body>
// after the dialog, and the question said a database is recreated.
describe('Tools: several restarts', () => {
  const FAILED = 'Recreating searxng failed (exit 1); see the loadout-manager log';
  const answers = (r) => (r.body.service === 'searxng' ? error(502, FAILED)
    : { status: 'restarted', service: r.body.service, current_status: 'running' });
  const two = { searxng: row('running'), minio: row('running') };

  it('keeps a failure when another service is restarted and works', async () => {
    const { container, api, finish } = await heldRestart(two, answers);
    await restart(api, container, 'searxng');
    await restart(api, container, 'minio');
    await finish('searxng');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${FAILED}`);

    await finish('minio');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${FAILED}`);
    expect(statusText()).toContain('minio restarted (running).');
  });

  it('keeps a failure when another restart starts after it', async () => {
    const { container, api, finish } = await heldRestart(two, answers);
    await restart(api, container, 'searxng');
    await finish('searxng');
    await restart(api, container, 'minio');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${FAILED}`);
    await finish('minio');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${FAILED}`);
  });

  it('shows both outcomes when both finished while the page was not shown', async () => {
    const { container, api, finish } = await heldRestart(two, answers);
    await restart(api, container, 'searxng');
    await restart(api, container, 'minio');
    await go(api, '/dashboard');
    await finish();
    await go(api, '/tools');

    const failure = [...container.querySelectorAll('.tools-error')].find((e) => e.textContent.includes(FAILED));
    expect(failure).toBeTruthy();
    expect(failure.getAttribute('role')).toBeNull();
    expect(statusText()).toMatch(/minio restarted \(running\)\. \(finished at .+\)/);
  });

  it('replaces only the outcome of the service restarted again', async () => {
    const { container, api, finish } = await heldRestart(two, answers);
    await restart(api, container, 'searxng');
    await restart(api, container, 'minio');
    await finish();
    expect(statusText()).toContain('minio restarted');

    await restart(api, container, 'minio');   // minio's old outcome goes, searxng's stays
    expect(statusText()).not.toContain('minio restarted');
    expect(alerts().join(' ')).toContain(`Error restarting searxng: ${FAILED}`);
    await finish('minio');
    expect(statusText()).toContain('minio restarted');
  });

  it('dismisses one outcome and leaves the others', async () => {
    const { container, api, finish } = await heldRestart(two, answers);
    await restart(api, container, 'searxng');
    await restart(api, container, 'minio');
    await finish();
    await click(api, within(container).getByRole('button', { name: 'Dismiss the searxng restart error' }));
    expect(alerts().join(' ')).not.toContain(FAILED);
    expect(statusText()).toContain('minio restarted');
    await click(api, within(container).getByRole('button', { name: 'Dismiss the minio restart notice' }));
    expect(statusText()).not.toContain('minio restarted');
  });
});

describe('Tools: Restart and the keyboard', () => {
  it('keeps focus on the button after the dialog, and says the restart started', async () => {
    const { container, api, finish } = await heldRestart({ searxng: row('running') });
    const button = restartButton(container, 'searxng');
    button.focus();
    await restart(api, container, 'searxng');

    // The dialog gives focus back; a disabled button would drop it to <body>.
    expect(document.activeElement).toBe(restartButton(container, 'searxng'));
    expect(restartButton(container, 'searxng').disabled).toBe(false);
    expect(restartButton(container, 'searxng').getAttribute('aria-disabled')).toBe('true');
    const said = [...card(container, 'searxng').querySelectorAll('[role="status"]')].map((el) => el.textContent);
    expect(said).toContain('Restarting searxng…');

    await finish();
    expect(document.activeElement).toBe(restartButton(container, 'searxng'));
  });

  it('stays on the card while the service is briefly not running', async () => {
    fakePollTimers();
    let st = 'running';
    const { container, api, finish } = await heldRestart({ get searxng() { return row(st); } });
    await restart(api, container, 'searxng');
    st = 'stopped';                     // the container is being recreated
    await act(async () => { vi.advanceTimersByTime(10100); });   // the next /api/services poll
    await settle(api, { held: 1 });
    expect(card(container, 'searxng').querySelector('.service-name').closest('.service-card').textContent)
      .toMatch(/Stopped/i);
    expect(restartButton(container, 'searxng')?.textContent).toBe('Restarting…');
    st = 'running';
    await finish();
  });
});

describe('Tools: what the question says', () => {
  it('says a database is restarted as it is, not recreated', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({ qdrant: row('running', { database: true }), minio: row('running') }) },
    });
    await click(api, restartButton(container, 'qdrant'));
    expect(openDialog().textContent).toMatch(/restarted as it is, not recreated: a new image or docker\/\.env value is not applied/);
    await answer(api, 'Cancel');

    await click(api, restartButton(container, 'minio'));
    expect(openDialog().textContent).toMatch(/recreated, so a new image or docker\/\.env value is applied/);
    expect(openDialog().textContent).not.toMatch(/not recreated/);
    await answer(api, 'Cancel');
  });
});
