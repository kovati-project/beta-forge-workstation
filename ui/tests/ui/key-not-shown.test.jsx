// An API key is shown once. One that is made after the user left the page works,
// but nobody has seen it: that must be said, without showing the key.
import { act, fireEvent, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const KEY = 'kov_not_a_real_key';
const NOT_SHOWN = 'API key "ci" was created after you left its page, so it was not shown. '
  + 'It works, but its value cannot be shown again: refresh the key list, revoke it and create a new one.';
const press = (name) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label) => fireEvent.change(screen.getByLabelText(label), { target: { value: 'ci' } });

const PAGES = [
  ['Admin', '/admin/keys', () => { fill('Key name'); press('Generate'); }, 'Could not generate API key ci: disk full'],
  ['Expose', '/expose', openExpose, 'Failed to create key: disk full'],
];

function openExpose() {
  press('+ Create New Key');
  fill('Key Name');
  press('Generate Key');
}

async function generating(path, start) {
  let release;
  const { container, api } = await renderPage(path, {
    overrides: { 'POST /api/keys/generate': () => new Promise((resolve) => { release = resolve; }) },
  });
  start();
  await settle(api, { held: 1 });
  return {
    container,
    leave: async () => {
      await act(async () => { window.location.hash = '#/help'; });
      await settle(api, { held: 1 });
    },
    finish: async (body) => {
      await act(async () => { release(body); });
      await settle(api);
    },
  };
}
const created = { name: 'ci', key: KEY, created: '2026-11-29T11:00:00Z' };

it.each(PAGES)('%s: a key made after leaving is named in a warning, its value is not', async (_, path, start) => {
  const { leave, finish } = await generating(path, start);
  await leave();
  await finish(created);
  expect(notices()).toEqual([NOT_SHOWN]);
  expect(document.querySelector('.notice-warning')).toBeTruthy(); // stays until it is dismissed
  expect(document.body.textContent).not.toContain(KEY);
});

it.each(PAGES)('%s: a refusal after leaving is said once', async (_, path, start, message) => {
  const { leave, finish } = await generating(path, start);
  await leave();
  await finish(error(500, 'disk full'));
  expect(notices()).toEqual([message]);
});

it.each(PAGES)('%s: on the page itself the key is shown, without a notice', async (_, path, start) => {
  const { finish } = await generating(path, start);
  await finish(created);
  expect(document.body.textContent).toContain(KEY);
  expect(notices()).toEqual([]);
});
