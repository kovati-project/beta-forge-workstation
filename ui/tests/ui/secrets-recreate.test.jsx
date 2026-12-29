// Settings -> Secrets: a rotation of a database superuser password says which
// database still has to be recreated (#379).
import { describe, it, expect, vi, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { SecretsSection } from '../../src/components/SecretsSection';
import { SERVICE_ACTION_TIMEOUT_MS } from '../../src/utils/serviceActions.js';
import { runRotation } from '../../src/utils/secretRotations.js';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked, notices } from './dialogHelpers.jsx';

const COMMAND = 'docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps postgres';
const RECOVERY = 'If the recreate fails after the stop, `docker start postgres` brings the old container back.';
const KEYS = ['POSTGRES_ADMIN_PASSWORD', 'WEBUI_SECRET_KEY'];

const json = (body) => ({ ok: true, status: 200, json: async () => body });

function backend() {
  globalThis.fetch = window.fetch = vi.fn(async (url) => {
    const key = KEYS.find((k) => url === `/api/secrets/${k}/rotate`);
    if (key) {
      return json({
        status: 'rotated', key, services: [], not_deployed: [],
        recreate_by_hand: key === 'POSTGRES_ADMIN_PASSWORD'
          ? [{ container: 'postgres', command: COMMAND, recovery: RECOVERY }] : [],
      });
    }
    return json({ secrets: KEYS.map((k) => ({ key: k, affects: [], rotatable: true })) });
  });
}

async function rotate(index) {
  const buttons = await screen.findAllByRole('button', { name: 'Rotate' });
  fireEvent.click(buttons[index]);
  await vi.waitFor(() => expect(globalThis.fetch.mock.calls.filter(([u]) => u === '/api/secrets')
    .length).toBeGreaterThan(1));
}

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

const byHand = () => document.querySelector('.secrets-by-hand[role="status"]');

describe('secret rotation that leaves a database to recreate', () => {
  it('shows the command and keeps it through a later rotation', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain(COMMAND));
    globalThis.fetch.mockClear();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Rotate' }))[1]);
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalledWith('/api/secrets', expect.anything()));
    expect(byHand().textContent).toContain(COMMAND);
    expect(byHand().textContent).toContain(RECOVERY);
    // the command stays on its own, so that selecting it copies nothing else
    expect(byHand().querySelector(':scope > code').textContent).toBe(COMMAND);
  });

  it('puts the command into a status region that was there before the rotation', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { container } = render(<SecretsSection />);
    await screen.findAllByRole('button', { name: 'Rotate' });
    const regions = [...container.querySelectorAll('[role="status"]')];
    expect(regions.map((r) => r.textContent)).toEqual(regions.map(() => ''));
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain(COMMAND));
    expect(regions).toContain(byHand());
  });

  it('says how to recover once for several databases', async () => {
    const entry = (container) => ({
      container, command: `recreate ${container}`,
      recovery: `Run \`docker start ${container}\`, then check \`docker logs ${container}\` and \`<hash>_${container}\`.`,
    });
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate') {
        return json({ status: 'rotated', recreate_by_hand: [entry('postgres'), entry('dify-db')] });
      }
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain('recreate dify-db'));
    expect(byHand().textContent.split('docker start')).toHaveLength(2);
    expect(byHand().textContent).toContain(
      'Run `docker start <container>`, then check `docker logs <container>` and `<hash>_<container>`.');
  });

  it('shows nothing for a secret no database holds', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(1);
    expect(byHand()).toBeNull();
  });
});

describe('secret rotation that holds services back', () => {
  const held = {
    service: 'authentik',
    status: 'held back',
    detail: 'not recreated, because it depends on authentik-redis, not running and healthy.',
  };

  function partial(services) {
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate') {
        return json({ status: 'partial', key: 'WEBUI_SECRET_KEY', services });
      }
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
  }

  it('names each held-back service and why', async () => {
    partial([held]);
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain(`authentik: ${held.detail}`);
    expect(alert).not.toContain('failed');
  });

  it('names failed and held-back services together', async () => {
    partial([{ service: 'redis', status: 'error' }, held]);
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain('Recreating redis failed');
    expect(alert).toContain(`authentik: ${held.detail}`);
  });
});

describe('secret rotation of stopped services', () => {
  const failed = {
    service: 'authentik',
    status: 'error',
    detail: 'it is stopped, and docker compose up --no-start failed (exit 1). Check that it was recreated before starting it.',
  };

  function answer(body) {
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate' || url === '/api/secrets/rotate-all') return json(body);
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    const asked = vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    return asked;
  }

  it('asks saying that stopped services are recreated too and lose their logs', async () => {
    const asked = answer({ status: 'rotated', services: [] });
    await rotate(0);
    expect(asked.mock.calls[0].join(' ')).toMatch(/a stopped one stays stopped\. Their old container logs are lost/);
  });

  it('says why a recreate failed, not only which', async () => {
    answer({ status: 'partial', services: [failed] });
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain('Recreating authentik failed.');
    expect(alert).toContain(`authentik: ${failed.detail}`);
    expect(alert).not.toContain('manually');
  });

  it('says why in a rotate-all too', async () => {
    answer({ status: 'partial', failed: [], services: [failed] });
    const prompted = vi.spyOn(window, 'prompt').mockReturnValue('rotate all');
    fireEvent.click(await screen.findByRole('button', { name: /rotate all/i }));
    const alert = (await screen.findByRole('alert')).textContent;
    expect(prompted.mock.calls[0][0]).toMatch(/stopped ones stay stopped\. Their old container logs are lost/);
    expect(alert).toContain('recreate failed: authentik');
    expect(alert).toContain(`authentik: ${failed.detail}`);
  });
});

// Leaving Settings unmounts the section and coming back mounts a new one; the
// rotation and what it said live outside both.
describe('secret rotation left running and come back to', () => {
  const KEY = 'POSTGRES_ADMIN_PASSWORD';
  const OTHER = 'DIFY_DB_PASSWORD';
  const DIFY = 'docker compose --env-file docker/.env -f docker/compose.agentic.yml up -d dify-db';
  const rows = [KEY, OTHER].map((key) => ({ key, affects: [], rotatable: true }));
  const rotated = (...recreate_by_hand) => ({ status: 'rotated', services: [], recreate_by_hand });
  const postgres = { container: 'postgres', command: COMMAND, recovery: RECOVERY };

  // Every rotation request waits to be answered; `answer(body, status)` answers
  // the oldest one, `drop()` loses its connection.
  function held(secrets = rows) {
    const waiting = [];
    const api = {
      posts: [],
      listed: 0,
      answer: (body, status = 200) => act(async () => {
        waiting.shift().resolve({ ok: status < 400, status, json: async () => body });
      }),
      answerNewest: (body, status = 200) => act(async () => {
        waiting.pop().resolve({ ok: status < 400, status, json: async () => body });
      }),
      drop: () => act(async () => { waiting.shift().reject(new TypeError('Failed to fetch')); }),
    };
    globalThis.fetch = window.fetch = vi.fn((url) => {
      if (url === '/api/secrets') {
        api.listed += 1;
        return Promise.resolve(json({ secrets }));
      }
      api.posts.push(url);
      return new Promise((resolve, reject) => waiting.push({ resolve, reject }));
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.spyOn(window, 'prompt').mockReturnValue('rotate all');
    vi.spyOn(console, 'error').mockImplementation(() => {});
    api.noticed = vi.spyOn(window, 'alert').mockImplementation(() => {});
    return api;
  }

  const visit = async () => {
    const view = render(<main id="main-content" tabIndex={-1}><SecretsSection /></main>);
    await screen.findByRole('button', { name: /Rotate All Secrets|Rotating all/ });
    return view;
  };
  // A turn of the event loop for what follows an answer, then the live regions.
  const pause = () => act(async () => { await new Promise((r) => setTimeout(r, 150)); });
  const rowButton = (key) => within(screen.getByText(key, { selector: '.key-name' }).closest('tr'))
    .getByRole('button');
  const allButton = () => screen.getByRole('button', { name: /Rotate All Secrets|Rotating all/ });
  const rotateKey = (key) => act(async () => { fireEvent.click(rowButton(key)); });
  const results = () => [...document.querySelectorAll('.secrets-result > div')].map((s) => s.textContent);
  const alerts = () => screen.queryAllByRole('alert').map((a) => a.textContent);
  const dismiss = (name) => act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
  // the commands, in a live region or not
  const commandBox = () => document.querySelector('.secrets-by-hand');
  const liveText = () => [...document.querySelectorAll('[role="status"]')].map((r) => r.textContent).join('');
  const busy409 = { detail: { message: 'a secret rotation is already in progress', code: 'busy' } };
  // api/secrets.py ROTATION_UNCERTAIN*, read there so that a reworded one is noticed
  const backend = readFileSync(resolve(process.cwd(), '../loadout-manager/api/secrets.py'), 'utf8');
  const constant = (name) => [...backend.match(new RegExp(`\\n${name} = \\(([\\s\\S]*?)\\)\\n(?=\\S|\\n)`))[1]
    .matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('');
  // Gives up on the rotation of KEY that was just started.
  const giveUp = async () => {
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS); });
    vi.useRealTimers();
  };
  const fakeTimeout = () => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

  it('is still running: its button is busy and the others are blocked', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    first.unmount();
    await visit();
    expect(rowButton(KEY).textContent).toContain('Rotating...');
    expect(rowButton(KEY).getAttribute('aria-busy')).toBe('true');
    expect(rowButton(OTHER).disabled).toBe(true);
    expect(allButton().disabled).toBe(true);
    await rotateKey(KEY);
    expect(api.posts).toHaveLength(1);
    await api.answer(rotated());
    await pause();
    expect(rowButton(OTHER).disabled).toBe(false);
  });

  it('keeps "Rotate All" busy too', async () => {
    const api = held();
    const first = await visit();
    await act(async () => { fireEvent.click(allButton()); });
    first.unmount();
    await visit();
    expect(allButton().textContent).toContain('Rotating all...');
    expect(allButton().getAttribute('aria-busy')).toBe('true');
    expect(rowButton(KEY).disabled).toBe(true);
    await api.answer(rotated());
    await pause();
    expect(results()).toEqual(['All rotatable secrets were rotated.']);
  });

  it('says a success and its commands until each is dismissed', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    first.unmount();
    await api.answer(rotated(postgres));
    await pause();
    // said app-wide at once, as before
    expect(api.noticed.mock.calls.join(' ')).toContain(COMMAND);

    const second = await visit();
    await pause();
    expect(results()[0]).toContain(`${KEY} was rotated. (finished at `);
    expect(byHand().textContent).toContain(COMMAND);
    second.unmount();
    await visit();
    await pause();
    expect(results()).toHaveLength(1);
    expect(commandBox().textContent).toContain(COMMAND);

    await dismiss(`Dismiss the ${KEY} rotation notice`);
    expect(results()).toEqual([]);
    expect(commandBox().textContent).toContain(COMMAND);
    await dismiss('Dismiss the database commands');
    expect(commandBox()).toBeNull();
  });

  it('keeps what was on the page when it is left after the end', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    await api.answer(rotated(postgres));
    await pause();
    expect(results()).toEqual([`${KEY} was rotated.`]);
    first.unmount();
    await visit();
    await pause();
    expect(results()[0]).toContain(`${KEY} was rotated.`);
    expect(commandBox().textContent).toContain(COMMAND);
    expect(api.noticed).not.toHaveBeenCalled();
  });

  it('keeps the commands of two rotations, one after the other', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    await api.answer(rotated(postgres));
    await pause();
    first.unmount();
    await visit();
    await rotateKey(OTHER);
    await api.answer(rotated({ container: 'dify-db', command: DIFY }));
    await pause();
    const commands = [...byHand().querySelectorAll(':scope > code')].map((c) => c.textContent);
    expect(commands).toEqual([COMMAND, DIFY]);
    expect(results()).toHaveLength(2);
  });

  it('says an error from the time away, as page content and not again as an alert', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    first.unmount();
    await api.answer({ detail: { message: 'compose failed' } }, 502);
    await pause();
    await visit();
    expect(results()[0]).toContain(`Failed to rotate ${KEY}: compose failed (finished at `);
    expect(alerts()).toEqual([]);
  });

  it('says which services of a partial "Rotate All" are behind', async () => {
    const api = held();
    const first = await visit();
    await act(async () => { fireEvent.click(allButton()); });
    first.unmount();
    await api.answer({
      status: 'partial', failed: [{ key: OTHER, detail: 'it is stopped' }],
      services: [{ service: 'langfuse', status: 'error' }], recreate_by_hand: [postgres],
    });
    await pause();
    await visit();
    await pause();
    expect(results()[0]).toContain(`not rotated: ${OTHER}; ${OTHER}: it is stopped; recreate failed: langfuse`);
    expect(byHand().textContent).toContain(COMMAND);
  });

  it('keeps a refusal that came while away', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    first.unmount();
    await api.answer({ detail: { message: 'a profile switch is in progress', code: 'busy' } }, 409);
    await pause();
    await visit();
    await pause();
    expect(results()[0]).toContain(`${KEY} was not rotated. Busy: a profile switch is in progress`);
  });

  it.each([
    ['one key', () => rotateKey(KEY)],
    ['"Rotate All"', () => act(async () => { fireEvent.click(allButton()); })],
  ])('calls a refusal during an image update busy, not a failure: %s', async (_, start) => {
    const api = held();
    await visit();
    await start();
    const message = 'A stack update is in progress; retry when it finishes';
    await api.answer({ detail: { message, code: 'busy' } }, 409);
    await pause();
    expect(results()[0]).toContain(`Busy: ${message}`);
    expect(results()[0]).not.toMatch(/Failed to rotate|may or may not|uncertain/);
  });

  const INTERNAL = 'Internal server error; see the loadout-manager log';
  it.each([
    ['a lost connection', (api) => api.drop(), 'Failed to fetch.'],
    ['a proxy error without detail', (api) => api.answer(undefined, 504), 'HTTP 504.'],
    ['an unhandled error in the API', (api) => api.answer({ detail: { message: INTERNAL } }, 500), `${INTERNAL}.`],
  ])('does not call %s a failed rotation', async (_, end, reason) => {
    const api = held();
    await visit();
    await rotateKey(KEY);
    const before = api.listed;
    await end(api);
    await pause();
    expect(alerts()[0]).toContain(`The rotation of ${KEY} may or may not have been done: ${reason}`);
    expect(alerts()[0]).toContain('Check Last Rotated before rotating again.');
    expect(alerts()[0]).toContain('Any commands to recreate a database by hand are lost with that answer');
    expect(alerts()[0]).not.toContain('Failed to rotate');
    expect(api.listed).toBeGreaterThan(before);
  });

  it('gives up waiting after a while, and still takes a later answer', async () => {
    const api = held();
    const first = await visit();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await rotateKey(KEY);
    first.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS); });
    vi.useRealTimers();
    await visit();
    await pause();
    expect(results()[0]).toContain('may or may not have been done: no answer after 11 minutes; '
      + 'the server may still be working on it.');
    expect(rowButton(KEY).getAttribute('aria-busy')).toBeNull();
    expect(rowButton(OTHER).disabled).toBe(false);

    await api.answer(rotated(postgres));
    await pause();
    expect(results()).toEqual([`${KEY} was rotated.`]);
    expect(byHand().textContent).toContain(COMMAND);
  });

  const many = (change = {}) => Array.from({ length: 11 }, (_, i) => ({
    key: `KEY_${i}`, affects: [], rotatable: true, ...change[i],
  }));
  const shown = () => document.querySelectorAll('.key-name').length;

  it('opens the list for a rotation running past the first eight rows', async () => {
    const api = held(many());
    const first = await visit();
    expect(shown()).toBe(8);
    fireEvent.click(screen.getByRole('button', { name: '[Show All]' }));
    await rotateKey('KEY_10');
    first.unmount();
    await visit();
    expect(shown()).toBe(11);
    expect(rowButton('KEY_10').textContent).toContain('Rotating...');
    await api.answer(rotated());
    await pause();
    expect(shown()).toBe(11); // the row and its button stay
  });

  // What a reload leaves to see: the list's own warning.
  it('opens the list for a row not confirmed recreated past the first eight', async () => {
    held(many({ 9: { last_rotated: '2026-03-04T05:06:07Z', all_services_recreated: false } }));
    await visit();
    expect(shown()).toBe(11);
  });

  it('says so when an answer cannot be used', async () => {
    const api = held();
    await visit();
    await rotateKey(KEY);
    await api.answer(null);
    await pause();
    expect(alerts()[0]).toContain(`The rotation of ${KEY} may or may not have been done`);
  });

  it.each(['ROTATION_UNCERTAIN', 'ROTATION_UNCERTAIN_NOT_ROLLED_BACK'])(
    'calls %s uncertain, not failed', async (name) => {
      const api = held();
      await visit();
      await rotateKey(KEY);
      await api.answer({ detail: { message: constant(name) } }, 502);
      await pause();
      expect(alerts()[0]).toBe(`The outcome of rotating ${KEY} is uncertain. ${constant(name)}.`);
    });

  it('does not call an unhandled error in "Rotate All" a failed rotation', async () => {
    const api = held();
    await visit();
    await act(async () => { fireEvent.click(allButton()); });
    await api.answer({ detail: { message: INTERNAL } }, 500);
    await pause();
    expect(alerts()[0]).toContain(`The rotation of all secrets may or may not have been done: ${INTERNAL}.`);
    expect(alerts()[0]).toContain('Any commands to recreate a database by hand are lost with that answer');
  });

  it('keeps the uncertain keys of "Rotate All" apart from those not rotated', async () => {
    const api = held();
    await visit();
    await act(async () => { fireEvent.click(allButton()); });
    await api.answer({
      status: 'partial', services: [],
      failed: [{ key: KEY, detail: constant('ROTATION_UNCERTAIN') }, { key: OTHER, detail: 'it is stopped' }],
    });
    await pause();
    expect(alerts()[0]).toContain(`(not rotated: ${OTHER}; outcome uncertain: ${KEY}; ${KEY}: Secret rotation`);
  });

  const partial = { status: 'partial', services: [{ service: 'langfuse', status: 'held back', detail: 'run X afterwards' }] };

  it.each([
    ['one key', () => rotateKey(KEY), `${KEY} was rotated.`],
    ['"Rotate All"', () => act(async () => { fireEvent.click(allButton()); }), 'All rotatable secrets were rotated.'],
  ])('keeps what is left to do for %s until a rotation succeeds', async (_, rotate, success) => {
    const api = held();
    await visit();
    await rotate();
    await api.answer(partial);
    await pause();
    await rotate();
    await api.answer(busy409, 409);
    await pause();
    expect(results()).toHaveLength(2);
    expect(results()[0]).toContain('run X afterwards');
    expect(results()[1]).toContain('Busy: ');
    await rotate();
    await api.answer(rotated());
    await pause();
    expect(results()).toEqual([success]);
  });

  it('lets a successful "Rotate All" settle what one key left to do', async () => {
    const api = held();
    await visit();
    await rotateKey(KEY);
    await api.answer(partial);
    await pause();
    await rotateKey(OTHER);
    await api.answer(rotated());
    await pause();
    expect(results()).toHaveLength(2); // another key's success settles nothing
    await act(async () => { fireEvent.click(allButton()); });
    await api.answer(rotated());
    await pause();
    expect(results()).toEqual([`${OTHER} was rotated.`, 'All rotatable secrets were rotated.']);
  });

  it('takes a late answer after a second try was refused as busy', async () => {
    const api = held();
    await visit();
    fakeTimeout();
    await rotateKey(KEY);
    await giveUp();
    await rotateKey(KEY);
    // the oldest request is the first one: answer the second
    await api.answerNewest(busy409, 409);
    await pause();
    expect(results()).toHaveLength(2);
    expect(results()[0]).toContain('may or may not have been done: no answer after 11 minutes');
    expect(results()[1]).toContain('Busy: a secret rotation is already in progress');

    await api.answer({ ...partial, recreate_by_hand: [postgres] });
    await pause();
    expect(results()).toHaveLength(2);
    expect(results().join()).not.toContain('may or may not');
    expect(results().join()).toContain('run X afterwards');
    expect(commandBox().textContent).toContain(COMMAND);
  });

  it('does not let a late success settle what failed after it began', async () => {
    const api = held();
    await visit();
    fakeTimeout();
    await rotateKey(KEY);
    await giveUp();
    await rotateKey(KEY);
    await api.answerNewest({ detail: { message: 'compose failed' } }, 502);
    await pause();
    await api.answer(rotated());
    await pause();
    expect(results()).toEqual([`Failed to rotate ${KEY}: compose failed`, `${KEY} was rotated.`]);
  });

  it('starts nothing while a rotation runs', async () => {
    let finish;
    const run = (name, send) => runRotation(name, {
      send, done: () => ({ tone: 'ok', text: 'done' }), failed: () => ({ tone: 'fail', text: 'no' }), tell: () => {},
    });
    const first = run(KEY, () => new Promise((r) => { finish = r; }));
    const second = vi.fn(async () => ({}));
    await run(OTHER, second);
    await run(KEY, second);
    expect(second).not.toHaveBeenCalled();
    finish({});
    await first;
    await run(OTHER, second);
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('reads an entry out on the visit that first shows it, not on later ones', async () => {
    const api = held();
    const first = await visit();
    await rotateKey(KEY);
    first.unmount();
    await api.answer(rotated(postgres));
    await pause();

    const second = await visit();
    await pause();
    expect(liveText()).toContain(`${KEY} was rotated.`);
    expect(liveText()).toContain(COMMAND);
    second.unmount();
    await visit();
    await pause();
    expect(results()).toHaveLength(1);
    expect(commandBox().textContent).toContain(COMMAND);
    expect(liveText()).toBe('');

    // a new one is read, without the old result
    await rotateKey(OTHER);
    await api.answer(rotated({ container: 'dify-db', command: DIFY }));
    await pause();
    expect(liveText()).toContain(`${OTHER} was rotated.`);
    expect(liveText()).not.toContain(`${KEY} was rotated.`);
    expect(liveText()).toContain(DIFY);
  });

  it('moves the focus to the next Dismiss button, then to the section', async () => {
    const api = held();
    await visit();
    await rotateKey(KEY);
    await api.answer(rotated(postgres));
    await pause();
    await rotateKey(OTHER);
    await api.answer(rotated());
    await pause();
    const named = (name) => screen.getByRole('button', { name });
    const press = async (name) => { named(name).focus(); await dismiss(name); };

    // the middle one: on to the next, not back to the first
    await press(`Dismiss the ${OTHER} rotation notice`);
    expect(document.activeElement).toBe(named('Dismiss the database commands'));
    // the last one: back to the one before
    await press('Dismiss the database commands');
    expect(document.activeElement).toBe(named(`Dismiss the ${KEY} rotation notice`));
    await press(`Dismiss the ${KEY} rotation notice`);
    expect(document.activeElement).toBe(screen.getByRole('group', { name: 'Secrets' }));
  });
});

it('in the app, a rotation is followed across pages', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const view = await renderPage('/settings', {
    overrides: {
      'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate': () => gate.then(
        () => ({ status: 'rotated', services: [] })),
    },
  });
  const go = async (path, held) => {
    await act(async () => { window.location.hash = `#${path}`; });
    await settle(view.api, { held });
  };
  const rotate = () => within(screen.getByText('LANGFUSE_DB_PASSWORD', { selector: '.key-name' })
    .closest('tr')).getByRole('button');
  await act(async () => { fireEvent.click(rotate()); });
  await confirmIfAsked({ get calls() { return view.api.calls; }, get inflight() { return view.api.inflight - 1; } });
  await go('/help', 1);
  await go('/settings', 1);
  expect(buttonState(rotate())).toBe('busy');
  await act(async () => { release(); });
  await settle(view.api);
  expect(buttonState(rotate())).toBe('ready');
  expect(document.querySelector('.secrets-result > div').textContent).toBe('LANGFUSE_DB_PASSWORD was rotated.');
  expect(notices()).toEqual([]);
});
