// The three forms of the Admin page send their data with fetch. Without
// preventDefault() the browser would submit them as well and reload the page: the
// answer, and a new API key that is shown only once, would be gone.
import { act, fireEvent, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const USER = {
  pk: 7, username: 'alice', email: 'alice@example.org', name: 'Alice', type: 'internal',
  is_active: true, is_superuser: false, last_login: null, group_names: [],
};
const users = { 'GET /api/admin/users': () => ({ users: [USER], count: 1 }) };

// Submits the form and says whether the browser would go on to submit it itself.
async function browserSubmits(form) {
  let goesOn;
  await act(async () => { goesOn = fireEvent.submit(form); });
  return goesOn;
}
const type = (field, value) => fireEvent.change(field, { target: { value } });

it('Create User stays on the page, when refused and when sent', async () => {
  const created = [];
  const { container, api } = await renderPage('/admin/users', {
    overrides: { ...users, 'POST /api/admin/users': (r) => { created.push(r.body); return { ...USER, pk: 8, username: 'bob' }; } },
  });
  fireEvent.click(within(container).getByRole('button', { name: '+ Create User' }));
  const form = container.querySelector('form.create-form');
  expect(await browserSubmits(form)).toBe(false);
  expect(within(form).getByRole('alert').textContent).toBe('All fields are required');
  expect(created).toHaveLength(0);

  type(within(form).getByLabelText('Username'), 'bob');
  type(within(form).getByLabelText('Email'), 'bob@example.org');
  type(within(form).getByLabelText('Password'), 'not-a-real-one');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(created).toHaveLength(1);
  expect(container.querySelector('.user-list').textContent).toMatch(/bob/);
});

it('Edit user stays on the page', async () => {
  const saved = [];
  const { container, api } = await renderPage('/admin/users', {
    overrides: { ...users, 'PATCH /api/admin/users/7': () => { saved.push('7'); return { ...USER, email: 'new@example.org' }; } },
  });
  fireEvent.click(within(container).getByRole('button', { name: 'Edit' }));
  const form = container.querySelector('form.edit-user-form');
  type(within(form).getByLabelText('Email'), 'new@example.org');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(saved).toEqual(['7']);
  expect(container.querySelector('form.edit-user-form')).toBeNull();
  expect(container.querySelector('.user-list').textContent).toMatch(/new@example\.org/);
});

it('Generate key stays on the page, and the new key with it', async () => {
  const { container, api } = await renderPage('/admin/keys');
  const form = container.querySelector('form.create-form');
  expect(await browserSubmits(form)).toBe(false);
  expect(form.querySelector('.form-error').textContent).toBe('Key name is required');

  type(within(form).getByLabelText('Key name'), 'ci-runner');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(form.querySelector('.key-value').textContent).not.toBe('');
});
