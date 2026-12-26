// A save that the server never answers must not keep its dialog locked. After the
// limit the outcome is said to be unknown (not failed), nothing is sent again,
// the input stays, and closing the dialog reads the state again.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';
import { createMockApi, error } from '../../tools/mock-api/index.js';
import { rollbackService, rotateSecret, updateAllServices, updateConfig } from '../../src/utils/settingsAPI.js';
import { activateVllmModel, downloadVllmModel } from '../../src/utils/resourcesAPI.js';
import { startTraining } from '../../src/utils/trainingAPI.js';
import { operationsAPI } from '../../src/utils/operationsAPI.js';
import { assistantChat, confirmAssistantAction } from '../../src/utils/loadoutAPI.js';

const ORIGINAL_FETCH = globalThis.fetch;
afterEach(() => {
  vi.useRealTimers();
  globalThis.fetch = ORIGINAL_FETCH;
});

const UNKNOWN = (seconds) => `No answer from the server after ${seconds} seconds. `
  + 'It is not known whether the change was made; the server may still be working on it.';

// The mock API with requests ("POST /loadouts") that get no answer: not even a
// status line, or with `body` a success whose body never ends. As with a real
// fetch, giving the signal up rejects the request, or the read of the body, with
// its reason. `late(body)` answers a held request afterwards. `hang` and
// `recover` change which requests are held; `held` collects the first one's, and
// `waiting(request)` any one's.
function hangingApi(request, { body = false, ...mock } = {}) {
  const api = createMockApi(mock);
  const answer = api.fetch;
  const hung = new Set([request]);
  const all = [];
  const held = [];
  api.fetch = (input, init = {}) => {
    const { pathname } = new URL(String(input), 'http://localhost');
    const key = `${init.method || 'GET'} ${pathname}`;
    if (!hung.has(key)) return answer(input, init);
    const { signal } = init;
    const givenUp = (reject) => signal?.addEventListener('abort', () => reject(signal.reason));
    const hold = (entry) => {
      all.push({ key, ...entry });
      if (key === request) held.push(entry);
    };
    if (body) {
      hold({ signal });
      const stream = new ReadableStream({ start(c) { givenUp((reason) => c.error(reason)); } });
      return Promise.resolve(new Response(stream, { status: 200 }));
    }
    return new Promise((resolve, reject) => {
      hold({ signal, late: (data) => resolve(new Response(JSON.stringify(data), { status: 200 })) });
      givenUp(reject);
    });
  };
  return {
    api,
    held,
    hang: (what) => hung.add(what),
    recover: (what) => hung.delete(what),
    waiting: (what) => all.filter((e) => e.key === what),
  };
}

const button = (name) => screen.getByRole('button', { name });
const dialog = (name) => screen.queryByRole('dialog', name ? { name } : undefined);
const click = async (el) => { await act(async () => { el.focus(); fireEvent.click(el); }); };
const type = async (el, value) => { await act(async () => { fireEvent.change(el, { target: { value } }); }); };
const escape = async () => {
  await act(async () => { fireEvent.keyDown(document.activeElement, { key: 'Escape' }); });
};
const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const reads = (api, path) => api.callsTo(path, 'GET').length;
const warnings = () => [...document.querySelectorAll('[data-kind="warning"] .notice-text')].map((n) => n.textContent);

// The limit, to the millisecond. The fake clock also follows real time, hence the
// second of slack before it.
async function reachLimit(api, seconds, stillBusy) {
  await advance((seconds - 1) * 1000);
  expect(buttonState(stillBusy())).toBe('busy');
  await advance(1000);
  await settle(api);
}

describe('loadout editor', () => {
  async function newLoadout(options) {
    const { api, held } = hangingApi('POST /loadouts', options);
    fakePollTimers();
    await renderPage('/loadout', { api });
    await click(button('+ New loadout'));
    await settle(api);
    await type(screen.getByLabelText('Name'), 'my-new');
    await type(screen.getByLabelText('Description'), 'two models');
    await click(document.querySelector('.le-service input'));
    await click(button('Save'));
    return { api, held };
  }

  it.each([
    ['no answer', {}],
    ['a body that never ends', { body: true }],
  ])('after %s says the outcome is unknown, keeps the input and can be closed', async (_what, options) => {
    const { api, held } = await newLoadout(options);
    await reachLimit(api, 60, () => button('Saving…'));

    expect(dialog()).toBeTruthy();
    expect(screen.getByRole('alert').textContent)
      .toBe(`${UNKNOWN(60)} Close this form to see the loadouts as they are now.`);
    expect(screen.getByRole('alert').textContent).not.toMatch(/fail/i);
    expect(screen.getByLabelText('Name').value).toBe('my-new');
    expect(screen.getByLabelText('Name').readOnly).toBe(false);
    expect(screen.getByLabelText('Description').value).toBe('two models');
    expect(document.querySelector('.le-service input').checked).toBe(true);
    expect(buttonState(button('Save'))).toBe('ready');
    expect(buttonState(button('Cancel'))).toBe('ready');
    expect(notices()).toEqual([]);

    const before = reads(api, '/loadouts');
    await advance(10 * 60 * 1000);
    expect(held).toHaveLength(1); // nothing was sent again
    const polled = reads(api, '/loadouts') - before;
    const closing = reads(api, '/loadouts');
    await escape();
    await settle(api);
    expect(dialog()).toBeNull();
    expect(polled).toBeGreaterThan(0); // the slow poll is not what is counted below
    expect(reads(api, '/loadouts')).toBe(closing + 1);
  });

  it('ignores an answer that arrives after the limit', async () => {
    const { api, held } = await newLoadout();
    await reachLimit(api, 60, () => button('Saving…'));
    await act(async () => { held[0].late({ name: 'my-new', created: true }); });
    await settle(api);
    expect(dialog()).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('It is not known');
    expect(notices()).toEqual([]);
    expect(held).toHaveLength(1);
  });

  it('reads the list again on Cancel, for an edit too', async () => {
    const { api, held } = hangingApi('PUT /loadouts/my-coder-pair');
    fakePollTimers();
    await renderPage('/loadout', { api });
    await click(button('Edit'));
    await settle(api);
    await click(button('Save'));
    await reachLimit(api, 60, () => button('Saving…'));
    const before = reads(api, '/loadouts');
    await click(button('Cancel'));
    await settle(api);
    expect(dialog()).toBeNull();
    expect(reads(api, '/loadouts')).toBe(before + 1);
    expect(held).toHaveLength(1);
  });

  it('says it in a warning when the page was left', async () => {
    const { api } = await newLoadout();
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api);
    await advance(60000);
    await settle(api);
    expect(warnings()).toEqual([`Not confirmed, saving loadout "my-new": ${UNKNOWN(60)}`]);
    expect(notices()).toHaveLength(1);
  });

  it('does not read the list again on closing after a refusal', async () => {
    const { api } = await renderPage('/loadout', {
      overrides: { 'POST /loadouts': () => error(500, 'disk is full') },
    });
    await click(button('+ New loadout'));
    await settle(api);
    await type(screen.getByLabelText('Name'), 'my-new');
    await click(document.querySelector('.le-service input'));
    await click(button('Save'));
    await settle(api);
    expect(screen.getByRole('alert').textContent).toBe('disk is full');
    const before = reads(api, '/loadouts');
    await click(button('Cancel'));
    await settle(api);
    expect(reads(api, '/loadouts')).toBe(before);
  });
});

describe('API key dialog', () => {
  const nameField = () => screen.getByLabelText('Key Name');

  async function creating(api) {
    await renderPage('/expose', { api });
    await click(button('+ Create New Key'));
    await type(nameField(), 'new-laptop');
    await type(screen.getByLabelText('Scope'), 'admin');
    await click(button('Generate Key'));
  }

  const said = 'Not confirmed, creating API key "new-laptop": ' + UNKNOWN(60)
    + ' If it was created, its value cannot be shown again: if the key list has "new-laptop"'
    + ' with a Created time of just now, revoke it and create a new one.';

  it.each([
    ['no answer', {}],
    ['a body that never ends', { body: true }],
  ])('after %s warns about the lost key, keeps the input and reads the list on closing', async (_what, options) => {
    const { api, held } = hangingApi('POST /api/keys/generate', options);
    fakePollTimers();
    await creating(api);
    await reachLimit(api, 60, () => button('Generating…'));

    expect(warnings()).toEqual([said]);
    expect(said).not.toMatch(/fail/i);
    expect(notices()).toHaveLength(1);
    expect(dialog('Create New API Key')).toBeTruthy();
    expect(dialog('⚠ Save Your Token')).toBeNull();
    expect(nameField().value).toBe('new-laptop');
    expect(nameField().readOnly).toBe(false);
    expect(screen.getByLabelText('Scope').value).toBe('admin');
    expect(buttonState(button('Generate Key'))).toBe('ready');
    await advance(10 * 60 * 1000);
    expect(held).toHaveLength(1);

    const before = reads(api, '/api/keys');
    await escape();
    await settle(api);
    expect(dialog()).toBeNull();
    expect(reads(api, '/api/keys')).toBe(before + 1);

    // Once: a dialog opened and cancelled afterwards reads nothing.
    await click(button('+ Create New Key'));
    await click(button('Cancel'));
    await settle(api);
    expect(reads(api, '/api/keys')).toBe(before + 1);
  });

  it('shows the key of a quick success and leaves the request alone afterwards', async () => {
    const api = createMockApi();
    const answer = api.fetch;
    let signal;
    api.fetch = (input, init) => {
      if (String(input).includes('/api/keys/generate')) signal = init.signal;
      return answer(input, init);
    };
    fakePollTimers();
    await creating(api);
    await settle(api);
    expect(dialog('⚠ Save Your Token')).toBeTruthy();
    await advance(10 * 60 * 1000);
    expect(signal.aborted).toBe(false);
    expect(notices()).toEqual([]);
  });

  it('says a refusal as before, and does not read the list on closing', async () => {
    const api = createMockApi({ overrides: { 'POST /api/keys/generate': () => error(409, "Key name 'new-laptop' already exists") } });
    await creating(api);
    await settle(api);
    expect(notices()).toEqual(["Failed to create key: Key name 'new-laptop' already exists"]);
    const before = reads(api, '/api/keys');
    await click(button('Cancel'));
    await settle(api);
    expect(reads(api, '/api/keys')).toBe(before);
  });

  it('gives up on a revoke too, and reads the list again', async () => {
    const { api, held } = hangingApi('DELETE /api/keys/ci-readonly');
    fakePollTimers();
    await renderPage('/expose', { api });
    const revoke = () => button('Revoke API key ci-readonly');
    await click(revoke());
    await click(within(dialog()).getByRole('button', { name: 'Revoke' }));
    const before = reads(api, '/api/keys');
    await reachLimit(api, 60, revoke);
    expect(warnings()).toEqual([`Not confirmed, revoking API key "ci-readonly": ${UNKNOWN(60)}`]);
    expect(buttonState(revoke())).toBe('ready');
    expect(reads(api, '/api/keys')).toBe(before + 1);
    expect(held).toHaveLength(1);
  });
});

describe('vector collection delete dialog', () => {
  const LIST = '/api/vectors/collections';
  const field = () => screen.getByLabelText('Collection name');
  const remove = () => within(dialog()).getByRole('button', { name: /^Delet/ });

  async function deleting(api) {
    await renderPage('/resources?tab=vectors', { api });
    await click(button('Delete docs'));
    await type(field(), 'docs');
    await click(remove());
  }

  it('after no answer in 120 s can be closed, and closing reads the list again', async () => {
    const { api, held } = hangingApi(`DELETE ${LIST}/docs`);
    fakePollTimers();
    await deleting(api);
    await reachLimit(api, 120, remove);

    expect(warnings()).toEqual([`Not confirmed, deleting collection docs: ${UNKNOWN(120)}`]);
    expect(notices()).toHaveLength(1);
    expect(dialog()).toBeTruthy();
    expect(field().value).toBe('docs');
    expect(field().readOnly).toBe(false);
    expect(buttonState(remove())).toBe('ready');
    await advance(10 * 60 * 1000);
    expect(held).toHaveLength(1);

    const before = reads(api, LIST);
    await click(button('Cancel'));
    await settle(api);
    expect(dialog()).toBeNull();
    expect(reads(api, LIST)).toBe(before + 1);
  });

  it('says a refusal as before, and does not read the list on closing', async () => {
    const api = createMockApi({ overrides: { [`DELETE ${LIST}/docs`]: () => error(503, 'Qdrant unavailable') } });
    await deleting(api);
    await settle(api);
    expect(notices()).toEqual(['Delete of docs failed: Qdrant unavailable']);
    const before = reads(api, LIST);
    await click(button('Cancel'));
    await settle(api);
    expect(reads(api, LIST)).toBe(before);
  });
});

// What a list says when it could not be read after a save that got no answer.
const staleText = (what, reason) => `⚠ Could not reload the ${what} (${reason}). `
  + 'This is the last list received, so it may be out of date.';
const stale = () => document.querySelector('.stale-list')?.textContent ?? null;
const refresh = (what) => button(`Refresh ${what}`);

// A read's deadline, to the second.
async function reachDeadline(api, seconds) {
  await advance((seconds - 1) * 1000);
  expect(stale()).toBeNull();
  await advance(1000);
  await settle(api);
}

describe('Expose API keys after a save that got no answer', () => {
  const LIST = 'GET /api/keys';
  const rows = () => [...document.querySelectorAll('.keys-table td.key-name')].map((td) => td.textContent);
  const NAMES = ['laptop-kasem', 'ci-readonly', 'legacy'];
  const newList = { keys: [{ name: 'new-laptop', created: '2026-11-29T11:00:00Z', scope: 'read-only' }], count: 1 };

  async function unconfirmedCreate() {
    const server = hangingApi('POST /api/keys/generate');
    fakePollTimers();
    await renderPage('/expose', { api: server.api });
    await click(button('+ Create New Key'));
    await type(screen.getByLabelText('Key Name'), 'new-laptop');
    await click(button('Generate Key'));
    await advance(60000);
    await settle(server.api);
    server.hang(LIST);
    await click(button('Cancel'));
    await settle(server.api);
    return server;
  }

  it('says the list may be out of date when reading it gets no answer, and Refresh works again', async () => {
    const { api, recover, waiting } = await unconfirmedCreate();
    expect(buttonState(refresh('API keys'))).toBe('busy');
    await reachDeadline(api, 15);
    expect(stale()).toBe(staleText('API keys', 'no answer within 15 seconds'));
    expect(rows()).toEqual(NAMES);
    expect(buttonState(refresh('API keys'))).toBe('ready');

    // Still no answer: the same again.
    await click(refresh('API keys'));
    await advance(15000);
    await settle(api);
    expect(stale()).toBe(staleText('API keys', 'no answer within 15 seconds'));
    expect(rows()).toEqual(NAMES);
    expect(waiting(LIST)).toHaveLength(2);

    recover(LIST);
    api.fetch = ((answer) => (input, init) => (String(input).endsWith('/api/keys')
      ? Promise.resolve(new Response(JSON.stringify(newList))) : answer(input, init)))(api.fetch);
    globalThis.fetch = api.fetch;
    await click(refresh('API keys'));
    await settle(api);
    expect(stale()).toBeNull();
    expect(rows()).toEqual(['new-laptop']);
  });

  it('says so too when the read is refused', async () => {
    const api = createMockApi();
    const answer = api.fetch;
    let down = false;
    api.fetch = (input, init = {}) => {
      if (down && String(input).endsWith('/api/keys')) {
        return Promise.resolve(new Response('{"detail":{"message":"restarting"}}', { status: 503 }));
      }
      return answer(input, init);
    };
    const hang = api.fetch;
    api.fetch = (input, init = {}) => (String(input).includes('/api/keys/generate')
      ? new Promise((_, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason)))
      : hang(input, init));
    fakePollTimers();
    await renderPage('/expose', { api });
    await click(button('+ Create New Key'));
    await type(screen.getByLabelText('Key Name'), 'new-laptop');
    await click(button('Generate Key'));
    await advance(60000);
    await settle(api);
    down = true;
    await click(button('Cancel'));
    await settle(api);
    expect(stale()).toBe(staleText('API keys', 'restarting'));
    expect(rows()).toEqual(NAMES);
  });

  it('says so after a revoke', async () => {
    const { api, hang } = hangingApi('DELETE /api/keys/ci-readonly');
    fakePollTimers();
    await renderPage('/expose', { api });
    hang(LIST);
    await click(button('Revoke API key ci-readonly'));
    await click(within(dialog()).getByRole('button', { name: 'Revoke' }));
    await advance(60000);
    await settle(api);
    await reachDeadline(api, 15);
    expect(stale()).toBe(staleText('API keys', 'no answer within 15 seconds'));
    expect(rows()).toEqual(NAMES);
    expect(buttonState(button('Revoke API key ci-readonly'))).toBe('ready');
  });

  it('keeps the usual message for a read that fails otherwise', async () => {
    const { api, hang } = hangingApi('GET /api/nothing');
    fakePollTimers();
    await renderPage('/expose', { api });
    hang(LIST);
    await click(refresh('API keys'));
    await advance(15000);
    await settle(api);
    expect(screen.getByRole('alert').textContent).toContain('no answer within 15 seconds');
    expect(stale()).toBeNull();
    expect(rows()).toEqual([]);
    expect(buttonState(refresh('API keys'))).toBe('ready');
  });
});

describe('vector collections after a delete that got no answer', () => {
  const LIST = 'GET /api/vectors/collections';
  const rows = () => [...document.querySelectorAll('.vectors-table td.collection-name')].map((td) => td.textContent);

  it('says the list may be out of date when reading it gets no answer, and Refresh works again', async () => {
    const { api, hang, recover } = hangingApi('DELETE /api/vectors/collections/docs');
    fakePollTimers();
    await renderPage('/resources?tab=vectors', { api });
    await click(button('Delete docs'));
    await type(screen.getByLabelText('Collection name'), 'docs');
    await click(within(dialog()).getByRole('button', { name: 'Delete' }));
    await advance(120000);
    await settle(api);
    hang(LIST);
    await click(button('Cancel'));
    await settle(api);
    await reachDeadline(api, 30);
    expect(stale()).toBe(staleText('vector collections', 'no answer within 30 seconds'));
    expect(rows()).toEqual(['docs', 'code']);
    expect(buttonState(refresh('vector collections'))).toBe('ready');

    recover(LIST);
    await click(refresh('vector collections'));
    await settle(api);
    expect(stale()).toBeNull();
    expect(rows()).toEqual(['docs', 'code']);
  });

  it('gives up on a first load that gets no answer, with Retry', async () => {
    const { api } = hangingApi(LIST);
    fakePollTimers();
    await renderPage('/resources?tab=vectors', { api });
    await advance(30000);
    await settle(api);
    expect(document.querySelector('.vectors-tab').textContent).toContain('no answer within 30 seconds');
    expect(stale()).toBeNull();
    expect(buttonState(button('Retry vector collections'))).toBe('ready');
  });
});

describe('Admin API keys', () => {
  const LIST = 'GET /api/keys';
  const rows = () => [...document.querySelectorAll('.keys-table .table-row .col-username')].map((n) => n.textContent);
  const NAMES = ['laptop-kasem', 'ci-readonly', 'legacy'];
  const nameField = () => screen.getByLabelText('Key name');
  const formError = () => document.querySelector('.form-error')?.textContent ?? null;
  const said = 'Not confirmed, creating API key "new-laptop": ' + UNKNOWN(60)
    + ' If it was created, its value cannot be shown again: if the key list has "new-laptop"'
    + ' with a Created time of just now, revoke it and create a new one.';

  async function generating(options) {
    const server = hangingApi('POST /api/keys/generate', options);
    fakePollTimers();
    await renderPage('/admin/keys', { api: server.api });
    await type(nameField(), 'new-laptop');
    await click(button('Generate'));
    return server;
  }

  it.each([
    ['no answer', {}],
    ['a body that never ends', { body: true }],
  ])('after %s for a new key unlocks, warns about the value and reads the keys again', async (_what, options) => {
    const { api, held } = await generating(options);
    const before = reads(api, '/api/keys');
    const users = reads(api, '/api/admin/users');
    await reachLimit(api, 60, () => button('Generating…'));
    expect(formError()).toBe(said);
    expect(buttonState(button('Generate'))).toBe('ready');
    expect(nameField().value).toBe('new-laptop');
    expect(document.querySelector('.key-reveal')).toBeNull();
    expect(reads(api, '/api/keys')).toBe(before + 1);
    expect(reads(api, '/api/admin/users')).toBe(users); // only the keys
    expect(stale()).toBeNull();
    expect(notices()).toEqual([]);
    await advance(10 * 60 * 1000);
    expect(held).toHaveLength(1);
  });

  it('shows nothing of an answer that arrives after the limit', async () => {
    const { api, held } = await generating();
    await reachLimit(api, 60, () => button('Generating…'));
    await act(async () => {
      held[0].late({ name: 'new-laptop', key: 'kov_late', created: '2026-11-29T11:00:00Z', scope: 'read-only' });
    });
    await settle(api);
    expect(document.body.textContent).not.toContain('kov_late');
    expect(rows()).toEqual(NAMES);
    expect(formError()).toBe(said);
    expect(notices()).toEqual([]);
  });

  it('says the keys may be out of date when reading them gets no answer either', async () => {
    const { api, hang } = await generating();
    hang(LIST);
    await reachLimit(api, 60, () => button('Generating…'));
    expect(buttonState(button('Generate'))).toBe('ready'); // not held by the read
    await reachDeadline(api, 15);
    expect(stale()).toBe(staleText('API keys', 'no answer within 15 seconds'));
    expect(rows()).toEqual(NAMES);
    expect(buttonState(refresh('admin data'))).toBe('ready');
  });

  it('says it in a warning when the page was left', async () => {
    const { api } = await generating();
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api);
    await advance(60000);
    await settle(api);
    expect(warnings()).toEqual([said]);
    expect(notices()).toHaveLength(1);
  });

  it('gives up on a revoke, says it is not confirmed and reads the keys again', async () => {
    const { api, held } = hangingApi('DELETE /api/keys/ci-readonly');
    fakePollTimers();
    await renderPage('/admin/keys', { api });
    const revoke = () => button('Revoke API key ci-readonly');
    await click(revoke());
    await click(within(dialog()).getByRole('button', { name: 'Revoke' }));
    const before = reads(api, '/api/keys');
    await reachLimit(api, 60, revoke);
    const banner = document.querySelector('.error-banner').textContent;
    expect(banner).toBe(`Not confirmed, revoking API key "ci-readonly": ${UNKNOWN(60)}`);
    expect(buttonState(revoke())).toBe('ready');
    expect(reads(api, '/api/keys')).toBe(before + 1);
    expect(held).toHaveLength(1);
  });

  it('says refusals as before, and reads nothing again', async () => {
    const api = createMockApi({ overrides: {
      'POST /api/keys/generate': () => error(409, 'exists'),
      'DELETE /api/keys/ci-readonly': () => error(404, 'Key not found'),
    } });
    await renderPage('/admin/keys', { api });
    const before = reads(api, '/api/keys');
    await type(nameField(), 'new-laptop');
    await click(button('Generate'));
    await settle(api);
    expect(formError()).toBe('exists');
    await click(button('Revoke API key ci-readonly'));
    await click(within(dialog()).getByRole('button', { name: 'Revoke' }));
    await settle(api);
    expect(document.querySelector('.error-banner').textContent).toBe('Revoke key failed: Key not found');
    expect(reads(api, '/api/keys')).toBe(before);
  });
});

describe('long actions', () => {
  it.each([
    ['rotating a secret', () => rotateSecret('LITELLM_MASTER_KEY')],
    ['a config change that recreates services', () => updateConfig('HF_TOKEN', 'x')],
    ['an image update', () => updateAllServices()],
    ['a rollback', () => rollbackService('ollama')],
    ['a restart', () => operationsAPI.restartService('ollama')],
    ['loading a model', () => activateVllmModel('pair-a', 'm')],
    ['starting a download', () => downloadVllmModel('org/m', 'm')],
    ['starting training', () => startTraining({})],
    ['a chat with the assistant', () => assistantChat([])],
    ['confirming a switch', () => confirmAssistantAction('1')],
  ])('does not cut off %s', async (_what, run) => {
    vi.useFakeTimers();
    let settled = false;
    let signal;
    globalThis.fetch = (_url, init = {}) => {
      signal = init.signal;
      return new Promise((_, reject) => init.signal?.addEventListener('abort', () => reject(init.signal.reason)));
    };
    run().finally(() => { settled = true; }).catch(() => {});
    await vi.advanceTimersByTimeAsync(30 * 60 * 1000);
    expect(signal?.aborted ?? false).toBe(false);
    expect(settled).toBe(false);
  });
});
