// The short actions have the time limit of a save (utils/saveLimit.js): a server
// that never answers does not keep their button busy for ever. After the limit the
// button is free, the page says it is not known whether it was done (never that it
// failed), and reads the state again where that is cheap. An answer just before
// the limit is shown as usual, and an HTTP error keeps the server's reason.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked } from './dialogHelpers.jsx';
import { createMockApi, error } from '../../tools/mock-api/index.js';

afterEach(() => { vi.useRealTimers(); });

const UNKNOWN = 'No answer from the server after 60 seconds. '
  + 'It is not known whether the change was made; the server may still be working on it.';
const REASON = 'Authentik refused it for a reason of its own';

const text = () => document.body.textContent.replace(/\s+/g, ' ');
const button = (name) => screen.getByRole('button', { name });
const press = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => { await act(async () => { fireEvent.change(el, { target: { value } }); }); };
const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const busy = (el) => el.getAttribute('aria-busy') === 'true';
// Whether the button with this (busy) text is there and busy.
const busyNamed = (name) => {
  const el = screen.queryByRole('button', { name });
  return el !== null && busy(el);
};
const atStep = (step, data = { profile: 'inference-huihui-fp8-dual' }) => {
  sessionStorage.setItem('setup_step', String(step));
  sessionStorage.setItem('setup_data', JSON.stringify(data));
};
const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };

// The mock API with one request ("DELETE /loadouts/x") held: it gets no answer
// until `release()` sends it on to the mock, and giving its signal up rejects it,
// as fetch does.
function holding(key, mock = {}) {
  const api = createMockApi(mock);
  const send = api.fetch;
  const held = [];
  api.fetch = (input, init = {}) => {
    const { pathname } = new URL(String(input), 'http://localhost');
    if (`${String(init.method || 'GET').toUpperCase()} ${pathname}` !== key) return send(input, init);
    return new Promise((resolve, reject) => {
      held.push({ signal: init.signal, release: () => send(input, init).then(resolve, reject) });
      init.signal?.addEventListener('abort', () => reject(init.signal.reason));
    });
  };
  return { api, held };
}

// Each action: where it is (`path`, `overrides`, `at`: a wizard step), the request
// that gets no answer (`key`), how it is started, how its busy state is seen
// (`busy`), the words with no answer (`unknown`), the read sent again then
// (`reread`), what an answer shows (`done`) and how an HTTP error is said (`failed`).
const ACTIONS = {
  'Create a user': {
    path: '/admin/users',
    key: 'POST /api/admin/users',
    start: async (api) => {
      await press(api, button('+ Create User'));
      const form = within(document.querySelector('form.create-form'));
      await type(form.getByLabelText('Username'), 'bob');
      await type(form.getByLabelText('Email'), 'bob@example.org');
      await type(form.getByLabelText('Password'), 'not-a-real-one');
      await press(api, form.getByRole('button', { name: 'Create User' }));
    },
    busy: () => busyNamed('Creating…'),
    unknown: `Not confirmed, creating user bob: ${UNKNOWN}`,
    reread: 'GET /api/admin/users',
    done: () => expect(document.querySelector('.user-list').textContent).toMatch(/bob/),
    failed: REASON,
  },
  'Change a user': {
    path: '/admin/users',
    key: 'PATCH /api/admin/users/2',
    start: async (api) => {
      await press(api, button('Edit user guest'));
      await type(within(document.querySelector('form.edit-user-form')).getByLabelText('Email'), 'new@example.org');
      await press(api, within(document.querySelector('form.edit-user-form')).getByRole('button', { name: 'Save' }));
    },
    busy: () => busyNamed('Saving…'),
    unknown: `Not confirmed, saving user guest: ${UNKNOWN}`,
    reread: 'GET /api/admin/users',
    done: () => expect(document.querySelector('form.edit-user-form')).toBeNull(),
    failed: REASON,
  },
  'Delete a user': {
    path: '/admin/users',
    key: 'DELETE /api/admin/users/2',
    start: async (api) => {
      await press(api, button('Delete user guest'));
      await answer(api, 'Delete');
    },
    busy: () => busy(button('Delete user guest')),
    unknown: `Not confirmed, deleting user guest: ${UNKNOWN}`,
    reread: 'GET /api/admin/users',
    done: () => expect(screen.queryByRole('button', { name: 'Delete user guest' })).toBeNull(),
    failed: `Delete failed: ${REASON}`,
  },
  'Promote a user': {
    path: '/admin/users',
    key: 'POST /api/admin/users/2/promote',
    start: async (api) => {
      await press(api, button('Promote guest'));
      await answer(api, 'Promote');
    },
    busy: () => busy(button('Promote guest')),
    unknown: `Not confirmed, promoting guest: ${UNKNOWN}`,
    reread: 'GET /api/admin/users',
    done: () => expect(text()).not.toContain('Could not promote'),
    failed: `Could not promote guest: ${REASON}`,
  },
  'Demote a user': {
    path: '/admin/users',
    key: 'POST /api/admin/users/1/demote',
    start: async (api) => {
      await press(api, button('Demote kasem'));
      await answer(api, 'Demote');
    },
    busy: () => busy(button('Demote kasem')),
    unknown: `Not confirmed, demoting kasem: ${UNKNOWN}`,
    reread: 'GET /api/admin/users',
    done: () => expect(text()).not.toContain('Could not demote'),
    failed: `Could not demote kasem: ${REASON}`,
  },
  'Save an assistant config': {
    path: '/loadout',
    key: 'PUT /api/assistant/configs/default',
    start: async (api) => {
      await press(api, button('Configs'));
      await press(api, within(document.querySelector('.la-settings')).getByRole('button', { name: 'Save' }));
    },
    // Save had no text while it ran, only a disabled button
    busy: () => busy(within(document.querySelector('.la-settings')).getByRole('button', { name: 'Save' }))
      && text().includes('Saving…'),
    unknown: `Not confirmed, saving: ${UNKNOWN}`,
    reread: 'GET /api/assistant/config',
    done: () => expect(text()).toContain('Saved'),
    failed: REASON,
  },
  'Test an assistant config': {
    path: '/loadout',
    key: 'POST /api/assistant/configs/default/test',
    start: async (api) => {
      await press(api, button('Configs'));
      await press(api, within(document.querySelector('.la-settings')).getByRole('button', { name: 'Test' }));
    },
    busy: () => busy(within(document.querySelector('.la-settings')).getByRole('button', { name: 'Test' }))
      && text().includes('Testing…'),
    // a test changes nothing: not "Not confirmed", and nothing to read again
    unknown: 'No answer from the server after 60 seconds. The test gave no result; nothing was saved.',
    done: () => expect(text()).toMatch(/OK — models:/),
    failed: REASON,
  },
  'Switch the active assistant config': {
    path: '/loadout',
    key: 'POST /api/assistant/configs/claude/activate',
    start: async (api) => {
      await act(async () => { fireEvent.change(screen.getByLabelText('Active config'), { target: { value: 'claude' } }); });
      await settle(api);
    },
    busy: null,     // a <select>: nothing is shown busy
    unknown: `Not confirmed, switching the assistant to config "claude": ${UNKNOWN}`,
    reread: 'GET /api/assistant/config',
    done: () => expect(text()).toMatch(/Anthropic API · claude-sonnet/),
    failed: REASON,
  },
  'Confirm what the assistant proposed': {
    path: '/loadout',
    key: 'POST /api/assistant/confirm',
    start: async (api) => {
      await type(screen.getByLabelText('Message to the loadout assistant'), 'switch to pair a');
      await press(api, button('Send'));
      await press(api, button('Confirm'));
    },
    busy: () => busy(button('Confirm')) && text().includes('Working…'),
    unknown: `Not confirmed, running "Switch to loadout 'inference-pair-a' (stops inference-4gpu first)": ${UNKNOWN}`,
    reread: 'GET /loadouts',
    done: () => expect(text()).toContain("✓ Switching to 'inference-pair-a'"),
    failed: REASON,
  },
  'Delete a loadout': {
    path: '/loadout',
    key: 'DELETE /loadouts/my-coder-pair',
    start: async (api) => {
      const del = screen.getAllByRole('button', { name: 'Delete' })
        .find((b) => b.closest('.profile-custom-actions') && !b.disabled);
      await press(api, del);
      await answer(api, 'Delete');
    },
    busy: () => document.querySelector('.profile-custom-actions [aria-busy="true"]') !== null,
    unknown: `Not confirmed, deleting loadout "my-coder-pair": ${UNKNOWN}`,
    reread: 'GET /loadouts',
    done: () => expect(text()).not.toContain('Could not delete'),
    failed: `Could not delete: ${REASON}`,
  },
  'Change a configuration value': {
    path: '/settings',
    key: 'PATCH /api/config/WORKSTATION_HOST',
    start: async (api) => {
      const row = () => [...document.querySelectorAll('.config-entry')]
        .find((r) => r.querySelector('.config-key').textContent === 'WORKSTATION_HOST');
      await press(api, within(row()).getByText('Edit'));
      await type(row().querySelector('input'), 'box.local');
      await press(api, within(row()).getByRole('button', { name: 'Save' }));
    },
    busy: () => document.querySelector('.config-entry [aria-busy="true"]') !== null,
    unknown: `WORKSTATION_HOST may not have been saved: ${UNKNOWN}`,
    done: () => expect(text()).not.toContain('may not have been saved'),
    failed: `Failed to save WORKSTATION_HOST: ${REASON}`,
    status: 400,
  },
  'Register a model': {
    path: '/resources?tab=models',
    key: 'POST /api/models/local/register',
    start: async (api) => {
      await press(api, screen.getAllByRole('button', { name: 'Register' })[0]);
    },
    busy: () => busyNamed('Registering…'),
    unknown: (name) => `Not confirmed, registering "${name}": ${UNKNOWN}`,
    reread: 'GET /api/models/local',
    done: () => expect(text()).not.toContain('Not confirmed'),
    failed: REASON,
  },
  'Test the alert channels': {
    path: '/monitor/alerts',
    key: 'POST /api/alerts/channels/test',
    start: async (api) => { await press(api, button('Send test')); },
    busy: () => busyNamed('Sending...'),
    unknown: 'Not confirmed, sending the test notification: No answer from the server after 60 seconds. '
      + 'It is not known whether the test notification was sent; the server may still be sending it.',
    reread: 'GET /api/alerts/channels',
    done: () => expect(document.querySelector('.alert-channels-result.failed')).toBeNull(),
    failed: `Test failed: ${REASON}`,
  },
  'Test an MCP server': {
    path: '/expose',
    key: 'POST /api/mcp/test',
    start: async (api) => {
      const card = [...document.querySelectorAll('.mcp-card')].find((c) => c.textContent.includes('mcp-filesystem'));
      await press(api, within(card).getByRole('button', { name: 'Test' }));
    },
    busy: () => busyNamed('Testing…'),
    unknown: 'No answer from the server after 60 seconds. The test gave no result.',
    done: () => expect(document.querySelector('.test-result')?.textContent ?? '').not.toMatch(/No answer/),
    failed: REASON,
  },
  'Generate the secrets (setup wizard)': {
    path: '/setup',
    at: 2,
    overrides: incomplete,
    key: 'POST /api/setup/generate-secrets',
    start: async () => {},   // on opening the step
    busy: () => text().includes('Generating secrets...'),
    unknown: `Not confirmed, generating the secrets: ${UNKNOWN}`,
    done: () => expect(text()).toContain('Next: Network'),
    failed: `Secret generation failed: ${REASON}`,
  },
  'Save the network settings (setup wizard)': {
    path: '/setup',
    at: 3,
    overrides: incomplete,
    key: 'POST /api/setup/network',
    start: async (api) => { await press(api, button('Continue →')); },
    busy: () => busyNamed('Configuring...'),
    unknown: `Not confirmed, saving the network settings: ${UNKNOWN}`,
    reread: 'GET /api/setup/network',
    done: () => expect(text()).toContain('Network configured successfully'),
    failed: REASON,
  },
  'Finish setup (setup wizard)': {
    path: '/setup',
    at: 6,
    overrides: incomplete,
    key: 'POST /api/setup/complete',
    start: async () => {},   // on opening the step
    busy: () => text().includes('Marking setup complete…'),
    unknown: `Not confirmed, marking setup complete: ${UNKNOWN}`,
    reread: 'GET /api/setup/status',
    done: () => expect(text()).toContain('Setup is complete.'),
    failed: `Could not mark setup complete: ${REASON}`,
  },
  'Re-open the setup wizard': {
    path: '/settings',
    key: 'DELETE /api/setup/completion-flag',
    start: async (api) => {
      await press(api, button('Re-run First-Boot Wizard'));
      await answer(api, 'Re-open wizard');
    },
    busy: () => busyNamed('Re-opening…'),
    unknown: `Not confirmed, re-opening the setup wizard: ${UNKNOWN}`,
    reread: 'GET /api/setup/status',
    done: () => expect(text()).not.toContain('Could not re-open'),
    failed: REASON,
  },
};

const count = (api, key) => api.calls.filter((c) => `${c.method} ${c.path}` === key).length;

// `failing`: the request is answered at once, with that error, and not held.
async function open(name, failing) {
  const action = ACTIONS[name];
  if (action.at !== undefined) atStep(action.at);
  const mock = { overrides: { ...action.overrides, ...(failing && { [action.key]: failing }) } };
  const { api, held } = failing ? { api: createMockApi(mock), held: [] } : holding(action.key, mock);
  fakePollTimers();
  const view = await renderPage(action.path, { api, wait: action.at === undefined });
  if (action.at !== undefined) await settle(api);
  // the name a model is registered as: the field's
  const registered = document.querySelector('[aria-label^="Name to register"]')?.value;
  await action.start(api);
  await confirmIfAsked(api);
  return { ...view, action, held, registered };
}

describe.each(Object.keys(ACTIONS))('%s', (name) => {
  it('with no answer in 60 s: free again, not known whether it was done, the state read again', async () => {
    const { api, action, held, registered } = await open(name);
    expect(held).toHaveLength(1);
    await advance(58000);
    if (action.busy) expect(action.busy()).toBe(true);
    const before = action.reread ? count(api, action.reread) : 0;
    await advance(2000);
    await settle(api);

    if (action.busy) expect(action.busy()).toBe(false);
    expect(held[0].signal.aborted).toBe(true);
    const said = text();
    const unknown = typeof action.unknown === 'function' ? action.unknown(registered) : action.unknown;
    expect(said).toContain(unknown);
    expect(said).not.toMatch(/failed: |Could not |Error [a-z]+ing /);
    if (action.reread) expect(count(api, action.reread)).toBeGreaterThan(before);
    // nothing is sent again
    await advance(10 * 60 * 1000);
    expect(held).toHaveLength(1);
  });

  it('with an answer just before the limit: the usual result', async () => {
    const { api, action, held } = await open(name);
    await advance(58000);
    await act(async () => { held[0].release(); });
    await settle(api);
    await advance(10000);
    await settle(api);
    expect(held[0].signal.aborted).toBe(false);
    expect(text()).not.toContain('No answer from the server');
    expect(text()).not.toContain('Not confirmed');
    action.done();
  });

  it('with an HTTP error: the server\'s reason, as before', async () => {
    const action = ACTIONS[name];
    const { api } = await open(name, () => error(action.status ?? 409, REASON));
    await settle(api);
    expect(count(api, action.key)).toBe(1);
    const said = text();
    expect(said).toContain(action.failed);
    expect(said).not.toContain('Not confirmed');
    expect(said).not.toContain('No answer from the server');
  });
});

// Only fetch's own rejection is no answer (apiErrors.js noAnswer): a TypeError
// thrown by the page's code is said as an error, not as "not confirmed".
describe('a TypeError that is not a lost connection', () => {
  const run = async (fetchFails) => {
    const view = await renderPage('/admin/users', {
      overrides: { 'DELETE /api/admin/users/2': () => { throw new TypeError("Cannot read properties of undefined (reading 'pk')"); } },
    });
    if (!fetchFails) {
      // the same error, but not from fetch: as if the page's own code threw it
      const marked = window.fetch;
      window.fetch = (input, init) => marked(input, init).catch((e) => {
        throw new TypeError(e.message);
      });
      globalThis.fetch = window.fetch;
    }
    await press(view.api, button('Delete user guest'));
    await answer(view.api, 'Delete');
    await settle(view.api);
    return pageText(view.container) + text();
  };

  it('from fetch: not confirmed, and the users are read again', async () => {
    const said = await run(true);
    expect(said).toContain("Not confirmed, deleting user guest: no answer came (Cannot read properties of undefined (reading 'pk')).");
  });

  it('from the page\'s own code: an error with its words', async () => {
    const said = await run(false);
    expect(said).toContain("Delete failed: Cannot read properties of undefined (reading 'pk')");
    expect(said).not.toContain('Not confirmed');
  });
});

describe('Finish setup with no answer', () => {
  it('goes on when the setup status, read again, says it was marked', async () => {
    atStep(6);
    let complete = false;
    const { api, held } = holding('POST /api/setup/complete', {
      overrides: { 'GET /api/setup/status': () => ({ complete, source: complete ? 'flag' : 'none', flag_path: '/data/.setup-complete' }) },
    });
    fakePollTimers();
    await renderPage('/setup', { api, wait: false });
    await settle(api);
    expect(held).toHaveLength(1);
    complete = true;   // the server did it, and its answer was lost
    await advance(60000);
    await settle(api);
    expect(text()).toContain('Setup is complete.');
    expect(text()).not.toContain('Not confirmed');
    expect(sessionStorage.getItem('setup_step')).toBeNull();
  });
});
