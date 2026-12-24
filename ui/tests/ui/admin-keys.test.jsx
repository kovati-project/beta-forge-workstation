// #269: Admin > API Keys sent no scope, and the backend makes a key without a
// scope a full admin key, while Expose > API Keys defaults to a read-only scope.
// Also: the one-time token dialog on Expose closed on a stray backdrop click.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
};
const generated = (api) => api.callsTo('/api/keys/generate', 'POST')
  .map((c) => Object.fromEntries(new URLSearchParams(c.query)));

async function openAdminKeys() {
  const view = await renderPage('/admin');
  await click(view.api, within(view.container).getByRole('button', { name: /^API Keys/ }));
  return view;
}

describe('Admin > API Keys scope (#269)', () => {
  it('defaults to read-only and sends the scope', async () => {
    const { container, api } = await openAdminKeys();
    const access = within(container).getByRole('combobox', { name: 'Key access' });
    expect(access.value).toBe('read-only');
    await type(within(container).getByRole('textbox', { name: 'Key name' }), 'ci-runner');
    await click(api, within(container).getByRole('button', { name: 'Generate' }));
    expect(generated(api)).toEqual([{ name: 'ci-runner', scope: 'read-only' }]);
  });

  it('sends admin only when it is chosen', async () => {
    const { container, api } = await openAdminKeys();
    await type(within(container).getByRole('textbox', { name: 'Key name' }), 'ops');
    await type(within(container).getByRole('combobox', { name: 'Key access' }), 'admin');
    await click(api, within(container).getByRole('button', { name: 'Generate' }));
    expect(generated(api)).toEqual([{ name: 'ops', scope: 'admin' }]);
  });

  it('shows what each key may do, including legacy keys without a scope', async () => {
    const { container } = await openAdminKeys();
    const rows = [...container.querySelectorAll('.keys-table .table-row')]
      .map((r) => [r.querySelector('.col-username').textContent, r.querySelector('.col-access').textContent.trim()]);
    expect(rows).toEqual([
      ['laptop-kasem', 'Full access'],
      ['ci-readonly', 'Read-only'],
      ['legacy', 'Full access'],
    ]);
  });
});

describe('Expose > API Keys token dialog (#269)', () => {
  it('stays open on a backdrop click and closes with Close', async () => {
    const { container, api } = await renderPage('/expose');
    await click(api, within(container).getByRole('button', { name: '+ Create New Key' }));
    await type(within(container).getByPlaceholderText(/laptop-kasemo/), 'bot');
    await click(api, within(container).getByRole('button', { name: 'Generate Key' }));
    expect(pageText(container)).toMatch(/Save Your Token/);

    const tokenOverlay = [...container.querySelectorAll('.modal-backdrop')]
      .find((o) => /Save Your Token/.test(o.textContent));
    await click(api, tokenOverlay);
    expect(pageText(container)).toMatch(/Save Your Token/);

    await click(api, within(container).getByRole('button', { name: 'Close' }));
    expect(pageText(container)).not.toMatch(/Save Your Token/);
  });
});
