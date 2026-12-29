// #288 owner decision: Admin > Users is the only user-management screen.
// Settings > Auth keeps the sign-in status and links to Admin > Users; the
// /api/auth/users API it used is gone, and promote / demote moved to Admin.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const button = (root, name) => within(root).getByRole('button', { name });
const dialogNamed = (name) => within(document.body).getByRole('dialog', { name });
const userCalls = (api) => api.calls.filter((c) => c.path.startsWith('/api/auth/users'));

afterEach(() => { vi.restoreAllMocks(); });

describe('Settings > Auth', () => {
  it('shows the sign-in status and links to Admin > Users instead of a user list', async () => {
    const { container, api } = await renderPage('/settings');
    const section = container.querySelector('.auth-section');
    expect(pageText(section)).toMatch(/Authentik SSO/);
    const link = within(section).getByRole('link', { name: 'Admin › Users' });
    expect(link.getAttribute('href')).toBe('#/admin/users');
    // No second user list and no user actions here.
    expect(section.querySelector('table')).toBeNull();
    expect(within(section).queryByRole('button', { name: /Promote|Demote|Delete/ })).toBeNull();
    expect(userCalls(api)).toEqual([]);
  });

  it('says why Authentik does not count as running', async () => {
    const reason = 'Authentik is starting up';
    const { container } = await renderPage('/settings', {
      overrides: { 'GET /api/auth/status': () => ({ running: false, port: 9100, reason }) },
    });
    const text = pageText(container.querySelector('.auth-section'));
    expect(text).toMatch(/not running/);
    expect(text).toContain(reason);
  });

  it('the link opens Admin on the Users tab', async () => {
    const { container, api } = await renderPage('/settings');
    await click(api, within(container.querySelector('.auth-section')).getByRole('link', { name: 'Admin › Users' }));
    expect(within(container).getByRole('heading', { name: 'User Management' })).toBeTruthy();
    expect(within(container).getByRole('tab', { name: /^Users/ }).getAttribute('aria-selected')).toBe('true');
    expect(pageText(container)).toMatch(/guest@example\.org/);
  });
});

describe('Admin tabs have routes', () => {
  it.each([
    ['/admin', 'System Overview'],
    ['/admin/users', 'User Management'],
    ['/admin/keys', 'API Keys'],
    ['/admin/not-a-tab', 'System Overview'],
  ])('%s opens %s', async (route, heading) => {
    const { container } = await renderPage(route);
    expect(within(container).getByRole('heading', { name: heading, level: 2 })).toBeTruthy();
  });
});

describe('Admin > Users: role and promote / demote (moved from Settings > Auth)', () => {
  it('shows each user\'s role', async () => {
    const { container } = await renderPage('/admin/users');
    const roles = [...container.querySelectorAll('.user-list .table-row')]
      .map((r) => [r.querySelector('.col-username').textContent, r.querySelector('.role-badge').textContent]);
    expect(roles).toEqual([['kasem', 'admin'], ['guest', 'user']]);
  });

  it('asks before promoting, then promotes through /api/admin and reloads the users', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/admin/users');
    const before = api.callsTo('/api/admin/users').length;

    await click(api, button(container, 'Promote guest'));
    await click(api, button(dialogNamed('Make guest an admin?'), 'Cancel'));
    expect(api.callsTo('/api/admin/users/2/promote', 'POST')).toHaveLength(0);

    await click(api, button(container, 'Promote guest'));
    await click(api, button(dialogNamed('Make guest an admin?'), 'Promote'));
    expect(api.callsTo('/api/admin/users/2/promote', 'POST')).toHaveLength(1);
    expect(api.callsTo('/api/admin/users').length).toBe(before + 1);
    expect(native).not.toHaveBeenCalled();
    expect(userCalls(api)).toEqual([]);
  });

  it('demotes an admin, and shows why the backend refused (last admin)', async () => {
    const detail = 'User 1 is the only active admin; demoting them would leave Authentik without one';
    const { container, api } = await renderPage('/admin/users', {
      overrides: { 'POST /api/admin/users/1/demote': () => reply(409, { detail }) },
    });
    await click(api, button(container, 'Demote kasem'));
    await click(api, button(dialogNamed('Remove admin rights from kasem?'), 'Demote'));
    expect(api.callsTo('/api/admin/users/1/demote', 'POST')).toHaveLength(1);
    expect(within(container).getByRole('alert').textContent).toBe(`Could not demote kasem: ${detail}`);
  });
});
