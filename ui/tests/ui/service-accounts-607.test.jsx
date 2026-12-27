// #607: Admin > Users marks Authentik service accounts and offers no Delete for
// them, nor for an account whose type it does not know.
import { within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

const user = (pk, username, type) => ({
  pk, username, email: `${username}@example.org`, type,
  is_active: true, is_superuser: false, last_login: null, group_names: [],
});
const USERS = [
  user(1, 'alice', 'internal'),
  user(2, 'bob', 'external'),
  user(3, 'app', 'service_account'),
  user(4, 'outpost', 'internal_service_account'),
  user(5, 'mystery', undefined),
  user(6, 'robot', 'robot'),
];

async function usersTable() {
  const { container } = await renderPage('/admin/users', {
    overrides: { 'GET /api/admin/users': () => ({ users: USERS, count: USERS.length }) },
  });
  const rows = [...container.querySelectorAll('.user-list .table-row')];
  return Object.fromEntries(rows.map((row, i) => [USERS[i].username, row]));
}

describe('Admin > Users: service accounts', () => {
  it('labels service accounts and unknown types, and nothing else', async () => {
    const rows = await usersTable();
    const labels = Object.fromEntries(Object.entries(rows)
      .map(([name, row]) => [name, row.querySelector('.account-badge')?.textContent ?? null]));
    expect(labels).toEqual({
      alice: null, bob: null,
      app: 'service account', outpost: 'service account',
      mystery: 'unknown type', robot: 'unknown type',
    });
  });

  it('keeps a space between the username and the label', async () => {
    const rows = await usersTable();
    expect(rows.app.querySelector('.col-username').textContent).toBe('app service account');
    expect(rows.alice.querySelector('.col-username').textContent).toBe('alice');
  });

  it('offers Delete only for a person\'s account', async () => {
    const rows = await usersTable();
    for (const name of ['alice', 'bob']) {
      expect(within(rows[name]).getByRole('button', { name: `Delete user ${name}` })).toBeTruthy();
    }
    for (const name of ['app', 'outpost', 'mystery', 'robot']) {
      expect(within(rows[name]).queryByRole('button', { name: /Delete/ })).toBeNull();
      expect(within(rows[name]).getByRole('button', { name: `Edit user ${name}` })).toBeTruthy();
    }
  });
});
