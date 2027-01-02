// Deletes and account changes the API refuses: the page says why, keeps what was
// not deleted or saved, and the message goes once a later try works.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { answer, notices, openDialog } from './dialogHelpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
};
// Refuses until `.allow()`, then answers `ok`.
function refusing(status, message, ok) {
  let refuse = true;
  return { handler: (req) => (refuse ? error(status, message) : ok(req)), allow: () => { refuse = false; } };
}
const byName = (container, name) => within(container).queryByRole('button', { name });
const banner = (container) => container.querySelector('.error-banner[role="alert"]')?.textContent ?? null;

describe('Admin: a refused delete', () => {
  it('keeps the user, says why, and the message goes once a delete works', async () => {
    const del = refusing(409, 'guest is the owner of an application', () => ({ status: 'deleted', user_id: 2 }));
    const { container, api } = await renderPage('/admin/users', { overrides: { 'DELETE /api/admin/users/2': del.handler } });

    await click(api, byName(container, 'Delete user guest'));
    await answer(api, 'Delete');
    expect(banner(container)).toBe('Delete failed: guest is the owner of an application');
    expect(byName(container, 'Delete user guest').disabled).toBe(false);
    expect(byName(container, 'Delete user guest').textContent).toBe('Delete');

    del.allow();
    await click(api, byName(container, 'Delete user guest'));
    await answer(api, 'Delete');
    expect(byName(container, 'Delete user guest')).toBeNull();
    expect(banner(container)).toBeNull();
  });

  it('keeps the API key, says why, and the message goes once a revoke works', async () => {
    const del = refusing(500, 'the key store is not writable', () => ({ status: 'deleted', name: 'legacy' }));
    const { container, api } = await renderPage('/admin/keys', { overrides: { 'DELETE /api/keys/legacy': del.handler } });

    await click(api, byName(container, 'Revoke API key legacy'));
    await answer(api, 'Revoke');
    expect(banner(container)).toBe('Revoke key failed: the key store is not writable');
    expect(buttonState(byName(container, 'Revoke API key legacy'))).toBe('ready');

    del.allow();
    await click(api, byName(container, 'Revoke API key legacy'));
    await answer(api, 'Revoke');
    expect(byName(container, 'Revoke API key legacy')).toBeNull();
    expect(banner(container)).toBeNull();
  });
});

describe('Admin: a refused user form', () => {
  it('Create User keeps what was typed and can be sent again', async () => {
    const create = refusing(409, 'A user named "ana" already exists',
      (req) => ({ pk: 3, username: req.body.username, email: req.body.email, type: 'internal', is_active: true, group_names: [] }));
    const { container, api } = await renderPage('/admin/users', { overrides: { 'POST /api/admin/users': create.handler } });
    const view = within(container);
    await click(api, view.getByRole('button', { name: '+ Create User' }));
    await type(view.getByLabelText('Username'), 'ana');
    await type(view.getByLabelText('Email'), 'ana@example.org');
    await type(view.getByLabelText('Password'), 'not-a-real-password');
    await click(api, view.getByRole('button', { name: 'Create User' }));

    expect(view.getByRole('alert').textContent).toBe('A user named "ana" already exists');
    expect(view.getByLabelText('Username').value).toBe('ana');
    expect(buttonState(view.getByRole('button', { name: 'Create User' }))).toBe('ready');
    expect(byName(container, 'Delete user ana')).toBeNull();

    create.allow();
    await click(api, view.getByRole('button', { name: 'Create User' }));
    expect(view.queryByLabelText('Username')).toBeNull();
    expect(byName(container, 'Delete user ana')).not.toBeNull();
    expect(view.queryByRole('alert')).toBeNull();
  });

  it('Save keeps the edit form open with the reason', async () => {
    const { container, api } = await renderPage('/admin/users', {
      overrides: { 'PATCH /api/admin/users/2': () => error(500, 'Authentik rejected the change') },
    });
    const view = within(container);
    const row = [...container.querySelectorAll('.table-row')].find((r) => r.textContent.includes('guest'));
    await click(api, within(row).getByRole('button', { name: 'Edit user guest' }));
    await type(view.getByLabelText('Email'), 'new@example.org');
    await click(api, view.getByRole('button', { name: 'Save' }));

    expect(view.getByRole('alert').textContent).toBe('Authentik rejected the change');
    expect(view.getByLabelText('Email').value).toBe('new@example.org');
    expect(buttonState(view.getByRole('button', { name: 'Save' }))).toBe('ready');
    // the list still shows what the server has
    expect(row.querySelector('.col-email').textContent).toBe('guest@example.org');
  });
});

describe('Expose > API keys: a refused revoke', () => {
  it('shows the server\'s reason and keeps the key', async () => {
    const { container, api } = await renderPage('/expose', {
      overrides: { 'DELETE /api/keys/legacy': () => error(403, 'Admin role required') },
    });
    await click(api, byName(container, 'Revoke API key legacy'));
    await answer(api, 'Revoke');
    expect(banner(container)).toBe('Failed to revoke key: Admin role required');
    expect(notices()).toEqual([]);
    expect(buttonState(byName(container, 'Revoke API key legacy'))).toBe('ready');
  });
});

describe('Resources > Vectors: a refused delete', () => {
  it('keeps the dialog and the collection, and wants the name typed again', async () => {
    const { container, api } = await renderPage('/resources?tab=vectors', {
      overrides: { 'DELETE /api/vectors/collections/docs': () => error(503, 'Qdrant is not reachable') },
    });
    await click(api, byName(container, 'Delete docs'));
    const dialog = () => within(openDialog('Delete collection docs?'));
    await type(dialog().getByRole('textbox', { name: 'Collection name' }), 'docs');
    await click(api, dialog().getByRole('button', { name: 'Delete' }));

    expect(notices()).toEqual(['Delete of docs failed: Qdrant is not reachable']);
    expect(dialog().getByRole('textbox', { name: 'Collection name' }).value).toBe('');
    expect(dialog().getByRole('button', { name: 'Delete' }).disabled).toBe(true);
    expect(byName(container, 'Delete docs')).not.toBeNull();
  });
});
