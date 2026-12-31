// Settings > Configuration: a value the API saved but not exactly as typed is said
// in the row it was saved in.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const KEY = 'SOME_NAME';
const NOTE = `${KEY} was saved, but not exactly as typed: quotes or spaces around a value, `
  + 'and anything after a closing quote, are not kept.';

const entry = (key) => ({
  key, category: 'System', description: `about ${key}`, sensitive: false,
  value_set: true, current_value: 'before', affects: [],
});
const config = () => ({ config: [...d.config().config, entry(KEY), entry('OTHER_NAME')] });
const saved = (note) => () => reply(200, { status: 'updated', key: KEY, affects: [], services: [], ...(note && { note }) });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

async function page(patch) {
  const { container, api } = await renderPage('/settings', {
    overrides: { 'GET /api/config': config, [`PATCH /api/config/${KEY}`]: patch },
  });
  const section = () => container.querySelector('.config-section');
  const row = (key = KEY) => within(section()).getByText(key).closest('tr');
  const save = async (value) => {
    await click(api, within(row()).getByRole('button', { name: /^(Edit|Saved)$/ }));
    await act(async () => {
      fireEvent.change(within(row()).getByRole('textbox'), { target: { value } });
    });
    await click(api, within(row()).getByRole('button', { name: 'Save' }));
  };
  return { api, row, save, section };
}

describe('a value saved but not as typed', () => {
  it('is said in its row, as a status', async () => {
    const { row, save } = await page(saved(NOTE));
    await save("'other'");
    const note = await within(row()).findByText(NOTE);
    expect(note.getAttribute('role')).toBe('status');
    expect(notices()).toEqual([]);
  });

  it('is not said any more once a row is edited again', async () => {
    const { api, row, save, section } = await page(saved(NOTE));
    await save("'other'");
    await within(row()).findByText(NOTE);
    await click(api, within(row('OTHER_NAME')).getByRole('button', { name: 'Edit' }));
    expect(within(section()).queryByText(NOTE)).toBeNull();
  });

  it('is nothing when the answer has no note', async () => {
    const { row, save } = await page(saved());
    await save('other');
    expect(within(row()).queryByRole('status')).toBeNull();
  });

  it('is told app-wide when the page was left before the answer', async () => {
    let release;
    const { api, row } = await page(() => new Promise((resolve) => { release = resolve; }));
    await click(api, within(row()).getByRole('button', { name: 'Edit' }));
    await act(async () => { fireEvent.change(within(row()).getByRole('textbox'), { target: { value: "'x'" } }); });
    await act(async () => { fireEvent.click(within(row()).getByRole('button', { name: 'Save' })); });
    await settle(api, { held: 1 });
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    await act(async () => { release(saved(NOTE)()); });
    await settle(api);
    expect(notices()).toEqual([NOTE]);
  });
});
