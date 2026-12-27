// The tabs of the Admin page: what each shows when its list is empty or cannot be
// read, what the user forms send, and what is kept when another tab is shown.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';
import { createMockApi, error } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
};

const user = (pk, username, extra = {}) => ({
  pk, username, email: `${username}@example.org`, name: username.toUpperCase(), type: 'internal',
  is_active: true, is_superuser: false, last_login: null, group_names: [], ...extra,
});
const usersAre = (...users) => ({ 'GET /api/admin/users': () => ({ users, count: users.length }) });

async function open(tab, overrides) {
  const { container, api } = await renderPage(`/admin/${tab}`, { overrides });
  const view = within(container);
  const section = () => container.querySelector('.admin-section');
  const show = (name) => click(api, view.getByRole('tab', { name }));
  const refresh = () => click(api, view.getByRole('button', { name: 'Refresh admin data' }));
  const rowOf = (name) => [...container.querySelectorAll('.table-row')]
    .find((r) => r.querySelector('.col-username').textContent === name);
  return { container, api, view, section, show, refresh, rowOf };
}

describe('Admin: an empty list', () => {
  it.each([
    ['users', 'GET /api/admin/users', { users: [] }, /^Users \(0\)$/, /^No users configured\./],
    ['apps', 'GET /api/admin/oauth2-apps', { applications: [] }, /^OAuth2 Apps \(0\)$/, /^No OAuth2 providers are configured/],
    ['logs', 'GET /api/admin/auth-logs', { logs: [] }, /^Auth Logs$/, /^Authentik has no authentication events yet\.$/],
    ['keys', 'GET /api/keys', { keys: [] }, /^API Keys \(0\)$/, /^No API keys configured\.$/],
  ])('%s says so, with no table', async (tab, request, body, tabName, message) => {
    const { view, section } = await open(tab, { [request]: () => body });
    expect(view.getByRole('tab', { selected: true }).textContent).toMatch(tabName);
    expect(within(section()).getByText(message)).toBeTruthy();
    expect(section().querySelector('.table-header, .app-card')).toBeNull();
  });
});

describe('Admin: deactivated accounts', () => {
  const people = usersAre(
    user(1, 'ana'), user(2, 'bo', { is_active: false }), user(3, 'cy', { is_active: undefined }),
  );

  it('are not counted as active users, but stay in the list and its count', async () => {
    const { view, section, show } = await open('users', people);
    expect(view.getByRole('tab', { selected: true }).textContent).toBe('Users (3)');
    await show('Overview');
    const tile = within(section()).getByRole('heading', { name: 'Active Users' }).parentElement;
    expect(tile.querySelector('.status-value').textContent).toBe('2');
  });

  it('are marked in words, and the mark goes when one is activated again', async () => {
    const { api, view, container, rowOf } = await open('users', {
      ...people, 'PATCH /api/admin/users/2': () => user(2, 'bo'),
    });
    const names = () => [...container.querySelectorAll('.user-list .table-row .col-username')].map((c) => c.textContent);
    expect(names()).toEqual(['ana', 'bo deactivated', 'cy']);
    await click(api, within(rowOf('bo deactivated')).getByRole('button', { name: /^Edit user/ }));
    await click(api, view.getByRole('checkbox', { name: 'Active' }));
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(names()).toEqual(['ana', 'bo', 'cy']);
  });
});

describe('Admin: a list that cannot be read', () => {
  it.each([
    ['apps', 'GET /api/admin/oauth2-apps', 'OAuth2 applications', /^OAuth2 Apps \(\?\)$/],
    ['policies', 'GET /api/admin/security-policies', 'security policies', /^Security Policies$/],
    ['logs', 'GET /api/admin/auth-logs', 'authentication logs', /^Auth Logs$/],
    ['keys', 'GET /api/keys', 'API keys', /^API Keys \(\?\)$/],
  ])('%s says why, not that there is nothing', async (tab, request, what, tabName) => {
    const { view, section } = await open(tab, { [request]: () => error(503, 'the daemon is down') });
    expect(view.getByRole('tab', { selected: true }).textContent).toMatch(tabName);
    expect(section().querySelector('.unavailable').textContent).toBe(`Unavailable: ${what}the daemon is down`);
    expect(section().querySelector('.empty, .table-header, .app-card, .policy-item')).toBeNull();
  });

  it.each([
    ['apps', '/api/admin/oauth2-apps'],
    ['policies', '/api/admin/security-policies'],
    ['logs', '/api/admin/auth-logs'],
    ['keys', '/api/keys'],
  ])('%s: a failed Refresh is an alert, and announced again on a repeat', async (tab, path) => {
    let down = false;
    const { section, refresh } = await open(tab, {
      [`GET ${path}`]: (req) => (down ? error(502, 'gone') : createMockApi().handle('GET', req.path).then((r) => JSON.parse(r.text))),
    });
    const alerts = () => [...section().querySelectorAll('.unavailable[role="alert"]')];
    down = true;
    await refresh();
    const [first] = alerts();
    expect(first.textContent).toContain('gone');
    await refresh();
    expect(alerts()).toHaveLength(1);
    expect(alerts()[0]).not.toBe(first);
  });
});

describe('Admin > OAuth2 Apps', () => {
  const applications = [
    { name: 'Grafana', client_id: 'id-grafana', enabled: true, redirect_uris: ['https://a.example.org/cb', 'https://b.example.org/cb'] },
    { name: 'Old', client_id: 'id-old', enabled: false, redirect_uris: [] },
    { name: 'Plain', client_id: 'id-plain' },
  ];

  it('shows each application\'s state, client ID and redirect addresses', async () => {
    const { container } = await open('apps', { 'GET /api/admin/oauth2-apps': () => ({ applications }) });
    const cards = [...container.querySelectorAll('.app-card')].map((card) => ({
      name: card.querySelector('h3').textContent,
      state: card.querySelector('.app-status')?.textContent ?? null,
      id: card.querySelector('.app-details p').textContent,
      uris: [...card.querySelectorAll('code')].map((c) => c.textContent),
    }));
    expect(cards).toEqual([
      { name: 'Grafana', state: '✓ Enabled', id: 'Client ID: id-grafana', uris: ['https://a.example.org/cb', 'https://b.example.org/cb'] },
      { name: 'Old', state: '○ Disabled', id: 'Client ID: id-old', uris: ['none configured'] },
      // Authentik did not say: no state is claimed.
      { name: 'Plain', state: null, id: 'Client ID: id-plain', uris: ['none configured'] },
    ]);
  });

  it('a Refresh that fails replaces the applications with an alert', async () => {
    let down = false;
    const { api, view, section, refresh } = await open('apps', {
      'GET /api/admin/oauth2-apps': () => (down ? error(502, 'Authentik is unreachable') : { applications }),
    });
    down = true;
    await refresh();
    expect(api.callsTo('/api/admin/oauth2-apps')).toHaveLength(2);
    expect(view.getByRole('alert').textContent).toContain('Authentik is unreachable');
    expect(section().querySelector('.app-card')).toBeNull();
  });
});

describe('Admin > Users: groups', () => {
  const groupBox = (view, name) => view.getByRole('checkbox', { name });

  async function fillNewUser(view) {
    await type(view.getByLabelText('Username'), 'ana');
    await type(view.getByLabelText('Email'), 'ana@example.org');
    await type(view.getByLabelText('Password'), 'not-a-real-password');
  }
  const creating = (sent) => ({
    'POST /api/admin/users': (req) => { sent.push(req.body); return user(3, 'ana'); },
  });

  it('a new user is put in the ticked groups, not in one ticked and unticked again', async () => {
    const sent = [];
    const { api, view } = await open('users', creating(sent));
    await click(api, view.getByRole('button', { name: '+ Create User' }));
    await fillNewUser(view);
    await click(api, groupBox(view, 'authentik Admins'));
    await click(api, groupBox(view, 'users'));
    await click(api, groupBox(view, 'authentik Admins'));
    expect(groupBox(view, 'authentik Admins').checked).toBe(false);
    expect(groupBox(view, 'users').checked).toBe(true);
    await click(api, view.getByRole('button', { name: 'Create User' }));
    expect(sent.map((u) => u.groups)).toEqual([['users']]);
  });

  it('an edit starts from the user\'s groups and sends the changed set', async () => {
    const sent = [];
    const { api, view, rowOf } = await open('users', {
      ...usersAre(user(7, 'ana', { group_names: ['users'] })),
      'PATCH /api/admin/users/7': (req) => { sent.push(req.body); return user(7, 'ana', { group_names: ['authentik Admins'] }); },
    });
    await click(api, within(rowOf('ana')).getByRole('button', { name: /^Edit user/ }));
    expect(groupBox(view, 'users').checked).toBe(true);
    expect(groupBox(view, 'authentik Admins').checked).toBe(false);
    await click(api, groupBox(view, 'users'));
    await click(api, groupBox(view, 'authentik Admins'));
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(sent.map((u) => u.groups)).toEqual([['authentik Admins']]);
    expect([...rowOf('ana').querySelectorAll('.group-chip')].map((c) => c.textContent)).toEqual(['authentik Admins']);
  });

  it('with the group list unreadable, the form says why and a user can still be created', async () => {
    const sent = [];
    const { api, view, container } = await open('users', {
      ...creating(sent),
      'GET /api/admin/groups': () => error(503, 'groups are not readable'),
    });
    await click(api, view.getByRole('button', { name: '+ Create User' }));
    const fieldset = container.querySelector('.group-fieldset');
    expect(fieldset.textContent).toContain('Unavailable: Authentik groupsgroups are not readable');
    await fillNewUser(view);
    await click(api, view.getByRole('button', { name: 'Create User' }));
    expect(sent.map((u) => u.groups)).toEqual([[]]);
  });

  it('with no groups in Authentik, the form says so', async () => {
    const { api, view, container } = await open('users', { 'GET /api/admin/groups': () => ({ groups: [] }) });
    await click(api, view.getByRole('button', { name: '+ Create User' }));
    expect(container.querySelector('.group-fieldset').textContent).toContain('No Authentik groups available.');
  });
});

describe('Admin > Users: editing', () => {
  // Answers a PATCH like the API: the stored user with the sent fields.
  const patching = (stored, sent) => ({
    [`PATCH /api/admin/users/${stored.pk}`]: (req) => {
      sent.push(req.body);
      const { groups, ...fields } = req.body;
      return { ...stored, ...fields, group_names: groups ?? stored.group_names };
    },
  });
  const edit = (api, rowOf, name) => click(api, within(rowOf(name)).getByRole('button', { name: /^Edit user/ }));

  it('a deactivated user stays deactivated when something else is changed', async () => {
    const ana = user(7, 'ana', { is_active: false });
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana), ...patching(ana, sent) });
    await edit(api, rowOf, 'ana deactivated');
    expect(view.getByRole('checkbox', { name: 'Active' }).checked).toBe(false);
    await type(view.getByLabelText('Email'), 'new@example.org');
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(sent).toEqual([{ email: 'new@example.org' }]);
    expect(rowOf('ana deactivated')).toBeTruthy();
  });

  it('an emptied name is left as it is: with nothing else changed, nothing is sent', async () => {
    const ana = user(7, 'ana');
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana), ...patching(ana, sent) });
    await edit(api, rowOf, 'ana');
    await type(view.getByLabelText('Name'), '');
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(sent).toEqual([]);
    expect(view.queryByLabelText('Name')).toBeNull();
    expect(notices()).toEqual(['Nothing to save for ana.']);
  });

  it.each([
    ['the email emptied', async (view) => type(view.getByLabelText('Email'), ''), { email: '' }],
    ['the name', async (view) => type(view.getByLabelText('Name'), 'Ana B'), { name: 'Ana B' }],
    ['Active', async (view) => fireEvent.click(view.getByRole('checkbox', { name: 'Active' })), { is_active: false }],
    ['the last group removed', async (view) => fireEvent.click(view.getByRole('checkbox', { name: /^users/ })), { groups: [] }],
  ])('sends only what was changed: %s', async (_, change, body) => {
    const ana = user(7, 'ana', { group_names: ['users'] });
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana), ...patching(ana, sent) });
    await edit(api, rowOf, 'ana');
    await change(view);
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(sent).toEqual([body]);
  });

  it('groups picked in another order are not a change', async () => {
    const ana = user(7, 'ana', { group_names: ['authentik Admins', 'users'] });
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana), ...patching(ana, sent) });
    await edit(api, rowOf, 'ana');
    const box = () => view.getByRole('checkbox', { name: /^authentik Admins/ });
    await act(async () => { fireEvent.click(box()); });
    await act(async () => { fireEvent.click(box()); });
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(sent).toEqual([]);
  });

  // The API writes the fields first, then one group at a time: a failed save may be
  // stored in part, so the values put back must be sent, not taken for "no change".
  it.each([['in the same form', false], ['in a form opened again', true]])(
    'after a failed save, values put back are sent: %s', async (_, reopen) => {
      const ana = user(7, 'ana', { group_names: [] });
      const sent = [];
      const { api, view, rowOf } = await open('users', { ...usersAre(ana),
        'PATCH /api/admin/users/7': (req) => { sent.push(req.body); return sent.length === 1 ? error(502, 'half done') : ana; } });
      const save = () => click(api, view.getByRole('button', { name: 'Save' }));
      const group = () => act(async () => { fireEvent.click(view.getByRole('checkbox', { name: /^users/ })); });
      await edit(api, rowOf, 'ana');
      await type(view.getByLabelText('Email'), 'new@example.org');
      await group();
      await save();
      if (reopen) {
        await click(api, within(rowOf('ana')).getByRole('button', { name: /^Cancel editing/ }));
        await edit(api, rowOf, 'ana');
      } else {
        await type(view.getByLabelText('Email'), 'ana@example.org');
        await group();
      }
      await save();
      expect(sent).toEqual([
        { email: 'new@example.org', groups: ['users'] }, { email: 'ana@example.org', groups: [] },
      ]);
      await edit(api, rowOf, 'ana');
      await save();
      expect(sent).toHaveLength(2);
    });

  it('a failed save of one user adds nothing to the save of another', async () => {
    const bo = user(8, 'bo');
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(user(7, 'ana'), bo), ...patching(bo, sent),
      'PATCH /api/admin/users/7': () => error(502, 'half done') });
    const save = () => click(api, view.getByRole('button', { name: 'Save' }));
    await edit(api, rowOf, 'ana');
    await type(view.getByLabelText('Email'), 'new@example.org');
    await save();
    await edit(api, rowOf, 'bo');
    await type(view.getByLabelText('Name'), 'Bo B');
    await save();
    expect(sent).toEqual([{ name: 'Bo B' }]);
  });

  it('a failed save is not forgotten when a later one fails before it is put back', async () => {
    const ana = user(7, 'ana');
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana),
      'PATCH /api/admin/users/7': (req) => { sent.push(req.body); return error(502, 'half done'); } });
    const save = () => click(api, view.getByRole('button', { name: 'Save' }));
    await edit(api, rowOf, 'ana');
    await type(view.getByLabelText('Email'), 'new@example.org');
    await save();
    await type(view.getByLabelText('Email'), 'ana@example.org');
    await type(view.getByLabelText('Name'), 'Ana B');
    await save();
    await save();
    expect(sent.slice(1)).toEqual([
      { email: 'ana@example.org', name: 'Ana B' }, { email: 'ana@example.org', name: 'Ana B' },
    ]);
  });

  it('Cancel sends nothing, and the form opens with the stored values again', async () => {
    const { api, view, rowOf, container } = await open('users', usersAre(user(7, 'ana')));
    await edit(api, rowOf, 'ana');
    await type(view.getByLabelText('Email'), 'typo@example.org');
    await click(api, within(rowOf('ana')).getByRole('button', { name: /^Cancel editing/ }));
    expect(container.querySelector('.edit-user-form')).toBeNull();
    expect(api.callsTo('/api/admin/users/7', 'PATCH')).toHaveLength(0);
    await edit(api, rowOf, 'ana');
    expect(view.getByLabelText('Email').value).toBe('ana@example.org');
  });

  it('saving one user leaves the others as they were', async () => {
    const ana = user(7, 'ana');
    const sent = [];
    const { api, view, rowOf } = await open('users', { ...usersAre(ana, user(8, 'bo')), ...patching(ana, sent) });
    await edit(api, rowOf, 'ana');
    await type(view.getByLabelText('Email'), 'new@example.org');
    await click(api, view.getByRole('button', { name: 'Save' }));
    expect(rowOf('ana').querySelector('.col-email').textContent).toBe('new@example.org');
    expect(rowOf('bo').querySelector('.col-email').textContent).toBe('bo@example.org');
  });

  it('a user with no email, groups or sign-in yet is listed, and edits with an empty email', async () => {
    const bare = { pk: 9, username: 'bare', type: 'internal' };
    const { api, view, rowOf } = await open('users', usersAre(bare));
    const cell = (col) => rowOf('bare').querySelector(`.${col}`).textContent;
    expect(['col-email', 'col-groups', 'col-created', 'col-last'].map(cell)).toEqual(['N/A', '—', '—', 'Never']);
    await edit(api, rowOf, 'bare');
    expect(view.getByLabelText('Email').value).toBe('');
    expect(view.getByLabelText('Name').value).toBe('');
    expect(view.getByRole('checkbox', { name: 'Active' }).checked).toBe(true);
  });
});

describe('Admin > API Keys: the list', () => {
  it('shows created and last used in local time, a dash or Never when there is none', async () => {
    const keys = [
      { name: 'used', created: '2026-11-01T09:00:00Z', last_used: '2026-11-28T18:22:00Z', prefix: 'kov_a...' },
      { name: 'old', created: 'unknown', last_used: null, prefix: 'kov_b...' },
    ];
    const { rowOf } = await open('keys', { 'GET /api/keys': () => ({ keys }) });
    const times = (name) => ['col-created', 'col-last'].map((c) => rowOf(name).querySelector(`.${c}`).textContent);
    const local = (iso) => new Date(iso).toLocaleString();
    expect(times('used')).toEqual([local(keys[0].created), local(keys[0].last_used)]);
    expect(times('old')).toEqual(['—', 'Never']);
  });

  const secret = 'kov_0123456789abcdefghij';
  // An older backend: the answer names no scope and no access.
  const generating = { 'POST /api/keys/generate': () => ({ name: 'ops', key: secret, created: '2026-11-29' }) };

  async function generate({ api, view }, access) {
    await type(view.getByLabelText('Key name'), 'ops');
    await type(view.getByLabelText('Key access'), access);
    await click(api, view.getByRole('button', { name: 'Generate' }));
  }

  it.each([['admin', 'Full access'], ['read-only', 'Read-only']])(
    'a new %s key is listed as %s, by its first characters only', async (scope, label) => {
      const page = await open('keys', generating);
      await generate(page, scope);
      const row = page.rowOf('ops');
      expect(row.querySelector('.col-access').textContent).toBe(label);
      expect(row.querySelector('.col-email').textContent).toBe('kov_012345...');
      expect(row.querySelector('.col-last').textContent).toBe('Never');
      expect(page.view.getByLabelText('Key name').value).toBe('');
    },
  );

  it('the new key is still shown after another tab was opened', async () => {
    const page = await open('keys', generating);
    await generate(page, 'read-only');
    await page.show('Overview');
    expect(page.container.textContent).not.toContain(secret);
    await page.show(/^API Keys/);
    expect(page.section().querySelector('.key-value').textContent).toBe(secret);
  });

  it('with the list unreadable, a new key is still shown', async () => {
    const page = await open('keys', { ...generating, 'GET /api/keys': () => error(500, 'keys file is broken') });
    await generate(page, 'read-only');
    expect(page.section().querySelector('.key-value').textContent).toBe(secret);
    expect(page.section().querySelector('.unavailable').textContent).toContain('keys file is broken');
  });

  it('Cancel in the revoke dialog keeps the key', async () => {
    const { api, view, rowOf } = await open('keys');
    await click(api, view.getByRole('button', { name: 'Revoke API key legacy' }));
    await answer(api, 'Cancel');
    expect(api.calls.filter((c) => c.method === 'DELETE')).toEqual([]);
    expect(rowOf('legacy')).toBeTruthy();
    expect(buttonState(view.getByRole('button', { name: 'Revoke API key legacy' }))).toBe('ready');
  });
});

describe('Admin: what was typed outlasts a tab change', () => {
  it('the Create User form is as it was left', async () => {
    const { api, view, show } = await open('users');
    await click(api, view.getByRole('button', { name: '+ Create User' }));
    await type(view.getByLabelText('Username'), 'ana');
    await show('Overview');
    await show(/^Users/);
    expect(view.getByLabelText('Username').value).toBe('ana');
  });

  it('an open edit form is as it was left', async () => {
    const { api, view, rowOf, show } = await open('users', usersAre(user(7, 'ana')));
    await click(api, within(rowOf('ana')).getByRole('button', { name: /^Edit user/ }));
    await type(view.getByLabelText('Email'), 'half@example.org');
    await show('Overview');
    await show(/^Users/);
    expect(view.getByLabelText('Email').value).toBe('half@example.org');
  });
});

describe('Admin > Auth Logs', () => {
  it('lists the first 20 events, while the overview counts all of them', async () => {
    const logs = Array.from({ length: 25 }, (_, i) => ({ event: 'login', user: `u${i}` }));
    const { container, show } = await open('logs', { 'GET /api/admin/auth-logs': () => ({ logs }) });
    const users = [...container.querySelectorAll('.logs-table .table-row .col-user')].map((c) => c.textContent);
    expect(users).toEqual(logs.slice(0, 20).map((l) => l.user));
    await show('Overview');
    const tile = within(container).getByRole('heading', { name: 'Recent Auth Events' }).parentElement;
    expect(tile.querySelector('.status-value').textContent).toBe('25');
  });

  it('marks failures and errors, and dashes what an event does not say', async () => {
    const logs = [{ event: 'login_failed' }, { event: 'configuration_error' }, { event: 'logout' }, {}];
    const { container } = await open('logs', { 'GET /api/admin/auth-logs': () => ({ logs }) });
    const rows = [...container.querySelectorAll('.logs-table .table-row')];
    expect(rows.map((r) => r.classList.contains('error'))).toEqual([true, true, false, false]);
    expect([...rows[3].children].map((c) => c.textContent)).toEqual(['—', '—', '', '—', '—']);
  });
});

describe('Admin > Security Policies', () => {
  it('says what is not reported here, and nothing when the API has no such note', async () => {
    const note = 'Password rules are set in Authentik.';
    let reported = { source: 'configuration', policies: {}, not_reported: note };
    const { section, refresh } = await open('policies', { 'GET /api/admin/security-policies': () => reported });
    const lines = () => [...section().querySelectorAll('p')].map((p) => p.textContent);
    expect(lines()).toEqual(['Enforced by loadout-manager: configuration', note]);
    reported = { source: 'configuration', policies: {} };
    await refresh();
    expect(lines()).toEqual(['Enforced by loadout-manager: configuration']);
  });

  it('reads "none" for an empty list', async () => {
    const { section } = await open('policies', {
      'GET /api/admin/security-policies': () => ({ source: 'configuration', policies: { trusted_proxies: [] } }),
    });
    expect(section().querySelector('.policy-value').textContent).toBe('none');
  });
});
