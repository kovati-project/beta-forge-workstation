// Admin > Users, API Keys and Auth Logs: the buttons were plain browser buttons (their
// classes had no rule on this page), and on a phone each value needs the name of
// its column. The layout rules are checked in tests/narrowLayout.test.mjs.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

// A button that is a Btn, in this variant.
const expectBtn = (button, variant) => expect([...button.classList], button.textContent)
  .toEqual(expect.arrayContaining(['btn', `btn-${variant}`]));

// The buttons of the section, without the tabs and Refresh above it.
const buttons = (container) => [...container.querySelectorAll('.admin-section button')];

describe('Admin > Users', () => {
  it('styles every button, red only for Delete', async () => {
    const { container, api } = await renderPage('/admin/users');
    const view = within(container);
    expectBtn(view.getByRole('button', { name: '+ Create User' }), 'cyan');
    expectBtn(view.getByRole('button', { name: 'Demote kasem' }), 'gray');
    expectBtn(view.getByRole('button', { name: 'Promote guest' }), 'gray');
    expectBtn(view.getByRole('button', { name: 'Delete user guest' }), 'red');

    await click(api, view.getByRole('button', { name: '+ Create User' }));
    await click(api, view.getByRole('button', { name: 'Edit user kasem' }));
    expectBtn(view.getByRole('button', { name: 'Create User' }), 'cyan');
    expectBtn(view.getByRole('button', { name: 'Save' }), 'cyan');
    for (const cancel of view.getAllByRole('button', { name: /^Cancel/ })) expectBtn(cancel, 'gray');
    for (const button of buttons(container)) expect([...button.classList], button.textContent).toContain('btn');
  });
});

describe('Admin > Users row buttons', () => {
  it('name the user, also while the button reads Cancel', async () => {
    const { container, api } = await renderPage('/admin/users');
    const view = within(container);
    const names = () => [...container.querySelectorAll('.user-list .col-actions button:first-child')]
      .map((b) => [b.textContent, b.getAttribute('aria-label')]);
    const users = [...container.querySelectorAll('.user-list .table-row .col-username')]
      .map((c) => c.firstChild.textContent);
    expect(users.length).toBeGreaterThan(1);
    expect(names()).toEqual(users.map((u) => ['Edit', `Edit user ${u}`]));

    await click(api, view.getByRole('button', { name: 'Edit user guest' }));
    expect(view.getByRole('button', { name: 'Cancel editing guest' }).textContent).toBe('Cancel');
    expect(view.getByRole('button', { name: 'Edit user kasem' })).toBeTruthy();
  });
});

describe('Admin > API Keys', () => {
  it('styles Generate and Revoke', async () => {
    const { container } = await renderPage('/admin/keys');
    const view = within(container);
    expectBtn(view.getByRole('button', { name: 'Generate' }), 'cyan');
    expectBtn(view.getByRole('button', { name: 'Revoke API key legacy' }), 'red');
  });
});

describe.each([
  ['/admin/users', '.user-list', ['Email', 'Role', 'Groups', 'Created', 'Last Login']],
  ['/admin/keys', '.keys-table', ['Access', 'Key (prefix)', 'Created', 'Last Used']],
  ['/admin/logs', '.logs-table', ['User', 'Event', 'IP Address', 'Application']],
])('the stacked table of %s', (route, table, labelled) => {
  it('labels each value with the header of its column', async () => {
    const { container } = await renderPage(route);
    const headers = [...container.querySelector(`${table} .table-header`).children].map((c) => c.textContent);
    const rows = [...container.querySelectorAll(`${table} .table-row`)];
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      const cells = [...row.children];
      expect(cells.map((c) => c.dataset.label).filter(Boolean)).toEqual(labelled);
      cells.forEach((cell, i) => {
        if (cell.dataset.label) expect(cell.dataset.label).toBe(headers[i]);
      });
    }
  });
});
