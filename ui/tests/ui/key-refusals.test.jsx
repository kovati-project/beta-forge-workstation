// A create or revoke the API refuses is said where it was pressed: in the create
// dialog, or under the key's row.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const NOT_WRITTEN = 'The API key file could not be written, so the key was not revoked and nothing was changed. '
  + 'See the loadout-manager log.';
const NOT_CREATED = 'The API key file could not be written, so no key was created and nothing was changed. '
  + 'See the loadout-manager log.';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const revoke = async (api, name) => {
  await click(api, screen.getByRole('button', { name: `Revoke API key ${name}` }));
  await click(api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Revoke' }));
};
const alerts = () => screen.queryAllByRole('alert').map((el) => el.textContent);

// What stands right before the message: the row of the key it is about.
const PAGES = [
  ['Expose', '/expose', 'Failed to revoke key', (el) => el.closest('tr').previousElementSibling],
  ['Admin', '/admin/keys', 'Revoke key failed', (el) => el.previousElementSibling],
];

describe.each(PAGES)('%s: a refused revoke', (_, route, prefix, rowOf) => {
  async function refused() {
    let works = false;
    const { api } = await renderPage(route, {
      overrides: {
        'DELETE /api/keys/legacy': () => (works ? { status: 'deleted', name: 'legacy' } : error(500, NOT_WRITTEN)),
        'DELETE /api/keys/ci-readonly': () => ({ status: 'deleted', name: 'ci-readonly' }),
      },
    });
    await revoke(api, 'legacy');
    return { api, allow: () => { works = true; } };
  }

  it('is said under its row, and the key stays', async () => {
    await refused();
    expect(alerts()).toEqual([`${prefix}: ${NOT_WRITTEN}`]);
    expect(rowOf(screen.getByRole('alert')).textContent).toContain('legacy');
    expect(screen.getByRole('button', { name: 'Revoke API key legacy' })).toBeTruthy();
    expect(notices()).toEqual([]);
  });

  it('goes once another revoke is made', async () => {
    const { api } = await refused();
    await revoke(api, 'ci-readonly');
    expect(alerts()).toEqual([]);
  });

  it('goes once that revoke works', async () => {
    const { api, allow } = await refused();
    allow();
    await revoke(api, 'legacy');
    expect(alerts()).toEqual([]);
  });
});

it('Expose: Refresh clears a refused revoke', async () => {
  const { api } = await renderPage('/expose', {
    overrides: { 'DELETE /api/keys/legacy': () => error(500, NOT_WRITTEN) },
  });
  await revoke(api, 'legacy');
  await click(api, screen.getByRole('button', { name: 'Refresh API keys' }));
  expect(alerts()).toEqual([]);
});

it('Expose: a revoke refused after the page was left is told app-wide', async () => {
  let release;
  const { api } = await renderPage('/expose', {
    overrides: { 'DELETE /api/keys/legacy': () => new Promise((resolve) => { release = resolve; }) },
  });
  await click(api, screen.getByRole('button', { name: 'Revoke API key legacy' }));
  await act(async () => { fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Revoke' })); });
  await settle(api, { held: 1 });
  await act(async () => { window.location.hash = '#/help'; });
  await settle(api, { held: 1 });
  await act(async () => { release(error(500, NOT_WRITTEN)); });
  await settle(api);
  expect(notices()).toEqual([`Failed to revoke key: ${NOT_WRITTEN}`]);
});

describe('Expose: a refused create', () => {
  async function refused() {
    const { api } = await renderPage('/expose', {
      overrides: { 'POST /api/keys/generate': () => error(500, NOT_CREATED) },
    });
    await click(api, screen.getByRole('button', { name: '+ Create New Key' }));
    await act(async () => { fireEvent.change(screen.getByLabelText('Key Name'), { target: { value: 'ci' } }); });
    await click(api, screen.getByRole('button', { name: 'Generate Key' }));
    return { api };
  }
  const dialog = () => screen.getByRole('dialog', { name: 'Create New API Key' });

  it('is said in the dialog', async () => {
    await refused();
    expect(within(dialog()).getByRole('alert').textContent).toBe(`Failed to create key: ${NOT_CREATED}`);
    expect(notices()).toEqual([]);
  });

  it.each([['Key Name', 'other'], ['Scope', 'admin']])('goes once %s is changed', async (label, value) => {
    await refused();
    await act(async () => { fireEvent.change(screen.getByLabelText(label), { target: { value } }); });
    expect(alerts()).toEqual([]);
  });

  it('is gone when the dialog is opened again', async () => {
    const { api } = await refused();
    await click(api, within(dialog()).getByRole('button', { name: 'Cancel' }));
    await click(api, screen.getByRole('button', { name: '+ Create New Key' }));
    expect(alerts()).toEqual([]);
  });
});
