// Admin for someone who is signed in and not an admin: every read answers 403. That
// is said once, not as a fault, and nothing is offered that would be refused too.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { ADMIN_ONLY, error } from '../../tools/mock-api/refusals.js';

// The same page, answered by another API from now on: the role has changed.
const refreshAgainst = async ({ container }, api) => {
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  await act(async () => { fireEvent.click(within(container).getByRole('button', { name: /^Refresh/ })); });
  await settle(api);
};
const page = (container) => container.querySelector('.admin-container');

describe('Admin for a non-admin', () => {
  it.each(['/admin', '/admin/users', '/admin/keys'])('%s says it once, with only Refresh to press', async (route) => {
    const { container } = await renderPage(route, { mock: { role: 'user' } });
    const admin = page(container);
    expect(pageText(admin).split(ADMIN_ONLY)).toHaveLength(2);
    expect(pageText(admin)).not.toMatch(/Unavailable/);
    expect(admin.querySelector('.error, .error-banner, .unavailable, [role=alert]')).toBeNull();
    expect(within(admin).queryAllByRole('tab')).toHaveLength(0);
    expect(within(admin).queryAllByRole('textbox')).toHaveLength(0);
    expect(within(admin).getAllByRole('button').map((b) => b.textContent)).toEqual(['Refresh']);
    expect(within(admin).getByRole('heading', { level: 1 }).textContent).toBe('Admin & Security');
  });

  it('shows the page after a Refresh once the role was given', async () => {
    const view = await renderPage('/admin/users', { mock: { role: 'user' } });
    expect(pageText(page(view.container))).toContain(ADMIN_ONLY);
    await refreshAgainst(view, createMockApi({ role: 'admin' }));
    expect(pageText(page(view.container))).not.toContain(ADMIN_ONLY);
    expect(page(view.container).querySelector('.unavailable')).toBeNull();
    expect(within(view.container).getByRole('button', { name: '+ Create User' })).toBeTruthy();
    expect(view.container.querySelectorAll('.users-table .table-row').length).toBeGreaterThan(0);
  });

  it('announces it when a Refresh finds the role gone', async () => {
    const view = await renderPage('/admin/users');
    expect(within(page(view.container)).getAllByRole('tab')).toHaveLength(6);
    await refreshAgainst(view, createMockApi({ role: 'user' }));
    expect(within(page(view.container)).getByRole('alert').textContent).toBe(ADMIN_ONLY);
    expect(within(page(view.container)).queryAllByRole('tab')).toHaveLength(0);
  });
});

describe('Admin when the role goes while the page is in use', () => {
  const press = async (api, scope, name) => {
    await act(async () => { fireEvent.click(within(scope).getByRole('button', { name })); });
    await settle(api);
  };
  const demote = (api) => { window.fetch = api.fetch; globalThis.fetch = api.fetch; };

  it('still shows a key that was just made, which is shown only once', async () => {
    const view = await renderPage('/admin/keys');
    fireEvent.change(within(view.container).getByLabelText('Key name'), { target: { value: 'ci' } });
    await press(view.api, view.container, 'Generate');
    const key = view.container.querySelector('.key-value').textContent;
    expect(key).not.toBe('');
    await refreshAgainst(view, createMockApi({ role: 'user' }));
    expect(pageText(page(view.container))).toContain(ADMIN_ONLY);
    expect(view.container.querySelector('.key-value').textContent).toBe(key);
  });

  it('does not repeat the refusal of an action above the note', async () => {
    const view = await renderPage('/admin/keys');
    const refused = createMockApi({ role: 'user' });
    demote(refused);
    await press(refused, view.container, 'Revoke API key ci-readonly');
    await press(refused, document.querySelector('[role=dialog], [role=alertdialog]'), 'Revoke');
    expect(view.container.querySelector('.error-banner').textContent).toContain(ADMIN_ONLY);
    await refreshAgainst(view, refused);
    expect(pageText(page(view.container)).split(ADMIN_ONLY)).toHaveLength(2);
    expect(view.container.querySelector('.error-banner')).toBeNull();
  });

  it('keeps an error that says something else, until a Refresh', async () => {
    let release;
    const view = await renderPage('/admin/keys', {
      overrides: { 'DELETE /api/keys/ci-readonly': () => new Promise((resolve) => { release = resolve; }) },
    });
    await press(view.api, view.container, 'Revoke API key ci-readonly');
    const dialog = document.querySelector('[role=dialog], [role=alertdialog]');
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Revoke' })); });
    await settle(view.api, { held: 1 });
    // the role goes before the answer: there is no row left to stand under
    const user = createMockApi({ role: 'user' });
    await refreshAgainst(view, user);
    await act(async () => { release(error(500, 'disk full')); });
    await settle(view.api);
    expect(view.container.querySelector('.error-banner').textContent).toContain('disk full');
    expect(pageText(page(view.container))).toContain(ADMIN_ONLY);
    await refreshAgainst(view, user);
    expect(view.container.querySelector('.error-banner')).toBeNull();
  });
});

describe('Admin when something is broken', () => {
  it('keeps the tabs and names the part that cannot be read', async () => {
    const { container } = await renderPage('/admin', {
      overrides: { 'GET /api/admin/status': () => error(500, 'boom') },
    });
    expect(container.querySelector('.status-indicator.error').textContent).toBe('● Unavailable');
    expect(within(container).getAllByRole('tab')).toHaveLength(6);
  });
});
