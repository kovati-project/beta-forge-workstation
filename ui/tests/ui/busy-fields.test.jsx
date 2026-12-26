// What busy-button-focus.test.jsx left: the rest of the buttons, the text fields
// (read-only while their action runs, not disabled) and Run Diagnostics, which
// removes its own button.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DialogProvider } from '../../src/components/Dialogs';
import Step4Network from '../../src/components/setup/Step4Network';
import Step7Handoff from '../../src/components/setup/Step7Handoff';
import { AppProvider } from '../../src/context/AppContext';
import { createMockApi, error, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { style } from '../cssRules.mjs';
import { buttonState, captureConsole, renderPage, settle } from './helpers.jsx';
import { openDialog } from './dialogHelpers.jsx';

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};
const twice = (el) => act(async () => { el.click(); el.click(); });
const press = (el) => act(async () => { fireEvent.click(el); });
const type = (el, value) => act(async () => { fireEvent.change(el, { target: { value } }); });
const enterTwice = (el) => act(async () => {
  fireEvent.keyDown(el, { key: 'Enter' });
  fireEvent.keyDown(el, { key: 'Enter' });
});

// Requests of `endpoints` wait for release().
function holding(endpoints) {
  const work = deferred();
  const overrides = Object.fromEntries(Object.entries(endpoints)
    .map(([endpoint, answer]) => [endpoint, (req) => work.promise.then(() => answer(req))]));
  const release = async (api) => {
    await act(async () => { work.resolve(); });
    await settle(api);
  };
  return { overrides, release };
}
async function open(route, endpoints, more = {}) {
  const held = holding(endpoints);
  const view = await renderPage(route, { overrides: { ...more, ...held.overrides } });
  const [method, path] = Object.keys(endpoints)[0].split(' ');
  return {
    ...view,
    q: within(view.container),
    sent: () => view.api.callsTo(path, method).length,
    release: () => held.release(view.api),
  };
}

const BOOM = () => error(500, 'boom');
const USER = {
  pk: 7, username: 'alice', email: 'alice@example.org', name: 'Alice', type: 'internal',
  is_active: true, is_superuser: false, last_login: null, group_names: [],
};
const ADMIN = { ...USER, pk: 8, username: 'root', email: 'root@example.org', is_superuser: true };
const USERS = { 'GET /api/admin/users': () => ({ users: [USER, ADMIN], count: 2 }) };
const HALF = { name: 'half', repo_id: 'org/half', size_gb: 3 };
const INCOMPLETE = { 'GET /api/models/vllm/local': () => ({ ...d.vllmLocal(), incomplete_downloads: [HALF] }) };

const expectBusy = (button) => {
  expect(buttonState(button)).toBe('busy');
  expect(button.getAttribute('aria-busy')).toBe('true');
  expect(document.activeElement).toBe(button);
};

// `confirm`: the label of the confirm dialog's button.
const BUTTONS = [
  { name: 'Models: Resume', route: '/resources?tab=models', endpoint: 'POST /api/models/vllm/download',
    more: INCOMPLETE, button: 'Resume half' },
  { name: 'Users: Promote', route: '/admin/users', endpoint: 'POST /api/admin/users/7/promote',
    more: USERS, button: 'Promote alice', confirm: 'Promote' },
  { name: 'Users: Demote', route: '/admin/users', endpoint: 'POST /api/admin/users/8/demote',
    more: USERS, button: 'Demote root', confirm: 'Demote' },
  { name: 'Users: Delete', route: '/admin/users', endpoint: 'DELETE /api/admin/users/7',
    more: USERS, button: 'Delete user alice', confirm: 'Delete' },
  { name: 'Keys: Revoke', route: '/admin/keys', endpoint: 'DELETE /api/keys/legacy',
    button: 'Revoke API key legacy', confirm: 'Revoke' },
  { name: 'Keys: Generate', route: '/admin/keys', endpoint: 'POST /api/keys/generate', button: 'Generate',
    prepare: (t) => type(t.q.getByLabelText('Key name'), 'ci') },
  { name: 'Users: Create User', route: '/admin/users', endpoint: 'POST /api/admin/users', more: USERS,
    button: 'Create User',
    prepare: async (t) => {
      await press(t.q.getByRole('button', { name: '+ Create User' }));
      await type(t.q.getByLabelText('Username'), 'cy');
      await type(t.q.getByLabelText('Email'), 'cy@example.org');
      await type(t.q.getByLabelText('Password'), 'not-a-real-one');
    } },
  { name: 'Users: Save', route: '/admin/users', endpoint: 'PATCH /api/admin/users/7', more: USERS, button: 'Save',
    prepare: async (t) => {
      await press(t.q.getAllByRole('button', { name: /^Edit user/ })[0]);
      await type(t.q.getByLabelText('Email'), 'new@example.org');
    } },
];

describe('a button whose own action runs', () => {
  it.each(BUTTONS)('$name: keeps the focus, and sends one request', async (c) => {
    const t = await open(c.route, { [c.endpoint]: BOOM }, c.more);
    await c.prepare?.(t);
    const button = t.q.getByRole('button', { name: c.button });
    button.focus();

    await twice(button);
    if (c.confirm) await press(within(openDialog()).getByRole('button', { name: c.confirm }));
    await settle(t.api, { held: 1 });
    expectBusy(button);
    await press(button);
    await settle(t.api, { held: 1 });
    expect(openDialog()).toBeNull();
    expect(t.sent()).toBe(1);

    await t.release();
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });
});

// `act`: what starts the action, with the focus in the field.
const FIELDS = [
  { name: 'Vectors: collection name', route: '/resources?tab=vectors', endpoint: 'DELETE /api/vectors/collections/docs',
    prepare: async (t) => {
      await press(t.q.getByRole('button', { name: 'Delete docs' }));
      await type(screen.getByLabelText('Collection name'), 'docs');
    },
    field: () => screen.getByLabelText('Collection name'), start: enterTwice },
  { name: 'Hugging Face search', route: '/resources?tab=models', endpoint: 'GET /api/models/hf/search',
    prepare: (t) => press(t.q.getByRole('tab', { name: 'Browse Hugging Face' })),
    field: (t) => t.q.getByLabelText('Search Hugging Face'), start: enterTwice },
  { name: 'Register name', route: '/resources?tab=models', endpoint: 'POST /api/models/local/register',
    field: (t) => t.q.getAllByLabelText(/^Name to register/)[0],
    start: (_, t) => press(t.q.getAllByRole('button', { name: 'Register' })[0]) },
  { name: 'API key name', route: '/expose', endpoint: 'POST /api/keys/generate',
    prepare: async (t) => {
      await press(t.q.getByRole('button', { name: '+ Create New Key' }));
      await type(screen.getByLabelText('Key Name'), 'laptop');
    },
    field: () => screen.getByLabelText('Key Name'),
    start: () => press(screen.getByRole('button', { name: 'Generate Key' })) },
  ...['Repo ID', 'Save as'].map((label) => ({
    name: `Download: ${label}`, route: '/resources?tab=models', endpoint: 'POST /api/models/vllm/download',
    prepare: (t) => type(t.q.getByLabelText('Repo ID'), 'org/new'),
    field: (t) => t.q.getByLabelText(label),
    start: (_, t) => press(t.q.getByRole('button', { name: 'Download' })),
  })),
];

describe('a text field whose form is busy', () => {
  it.each(FIELDS)('$name: is read-only, keeps the focus and does not send twice', async (c) => {
    const t = await open(c.route, { [c.endpoint]: BOOM });
    await c.prepare?.(t);
    await settle(t.api);
    const field = c.field(t);
    field.focus();
    expect(field.readOnly).toBe(false);

    await c.start(field, t);
    await settle(t.api, { held: 1 });
    expect([field.readOnly, field.disabled]).toEqual([true, false]);
    expect(document.activeElement).toBe(field);
    await enterTwice(field);
    await settle(t.api, { held: 1 });
    expect(t.sent()).toBe(1);

    await t.release();
  });

  it('a read-only download field is dimmed', () => {
    const readOnly = style('components/ModelsTab.css', '.dl-field input:read-only', '1280');
    expect(Number(readOnly.opacity)).toBeLessThan(1);
    expect(style('tokens.css', 'input[readonly]', '1280').cursor).toBe('default');
  });
});

describe('Run Diagnostics', () => {
  const start = async () => {
    const t = await renderPage('/operations');
    const q = within(t.container);
    await press(q.getByRole('tab', { name: 'Maintenance' }));
    return { q, api: t.api, button: q.getByRole('button', { name: 'Run Diagnostics' }) };
  };

  it('moves the focus from its button to the Diagnostics tab', async () => {
    const { q, api, button } = await start();
    button.focus();
    await press(button);
    await settle(api);
    const tab = q.getByRole('tab', { name: 'Diagnostics' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(tab);
  });

  it('leaves the focus alone when the button did not have it', async () => {
    const { api, button } = await start();
    await press(button);
    await settle(api);
    expect(document.activeElement).toBe(document.body);
  });
});

describe('setup wizard', () => {
  // Renders one step on its own against the mock API.
  function mount(ui, overrides) {
    const api = createMockApi({ overrides });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    captureConsole();
    render(<AppProvider><DialogProvider>{ui}</DialogProvider></AppProvider>);
    return api;
  }

  it('Step 4: Continue keeps the focus and sends once', async () => {
    const held = holding({ 'POST /api/setup/network': () => reply(500, { detail: 'boom' }) });
    const api = mount(<Step4Network onComplete={() => {}} onData={() => {}} />, held.overrides);
    await settle(api);
    const button = screen.getByRole('button', { name: 'Continue →' });
    button.focus();
    await twice(button);
    await settle(api, { held: 1 });
    expectBusy(button);
    await press(button);
    expect(api.callsTo('/api/setup/network', 'POST')).toHaveLength(1);
    await held.release(api);
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });

  it('Step 7: Start keeps the focus while it starts and while the switch runs', async () => {
    let switching = false;
    const held = holding({ 'POST /activate/my-coder-pair': () => { switching = true; return { status: 'switching' }; } });
    const api = mount(<Step7Handoff profile="my-coder-pair" />, {
      ...held.overrides,
      'GET /status': () => ({ ...d.status({ now: Date.now() }), active_profile: 'inference-4gpu', switching }),
    });
    await settle(api);
    const button = screen.getByRole('button', { name: 'Start my-coder-pair' });
    button.focus();
    await twice(button);
    await settle(api);
    await press(within(openDialog()).getByRole('button', { name: /^Switch/ }));
    await settle(api, { held: 1 });
    expectBusy(button);
    await press(button);
    await held.release(api);
    expect(api.callsTo('/activate/my-coder-pair', 'POST')).toHaveLength(1);
    expectBusy(button);
    expect(openDialog()).toBeNull();
  });

  it('a busy .btn-primary looks like a disabled one', () => {
    const name = '.btn-primary';
    const busy = style('components/setup/SetupWizard.css', `${name}[aria-disabled="true"]`, '1280');
    const disabled = style('components/setup/SetupWizard.css', `${name}:disabled`, '1280');
    expect(Number(busy.opacity)).toBeLessThan(1);
    expect([busy.opacity, busy.cursor]).toEqual([disabled.opacity, disabled.cursor]);
  });
});
