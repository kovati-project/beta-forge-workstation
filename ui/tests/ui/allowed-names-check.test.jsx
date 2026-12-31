// Settings > Configuration: the API's check that this page stays reachable before
// saving LOADOUT_ALLOWED_HOSTS or LOADOUT_ALLOWED_ORIGINS is shown at the field.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const REFUSED = 'The check that this page stays reachable did not pass.';

const entry = (key) => ({
  key, category: 'System', description: `about ${key}`, sensitive: false,
  value_set: false, current_value: '', affects: [],
});
const config = () => ({ config: [...d.config().config, entry('LOADOUT_ALLOWED_HOSTS'), entry('LOADOUT_ALLOWED_ORIGINS')] });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const type = async (input, value) => {
  await act(async () => { fireEvent.change(input, { target: { value } }); });
};

// Edits `key` to another value and saves it, against a server answering `status`.
async function saveRefused(key, status) {
  const { container, api } = await renderPage('/settings', {
    overrides: { 'GET /api/config': config, [`PATCH /api/config/${key}`]: () => error(status, REFUSED) },
  });
  const section = container.querySelector('.config-section');
  const row = () => within(section).getByText(key).closest('tr');
  await click(api, within(row()).getByRole('button', { name: 'Edit' }));
  const input = within(row()).getByRole('textbox', { name: `New value for ${key}` });
  await type(input, 'other.example.test');
  await click(api, within(row()).getByRole('button', { name: 'Save' }));
  return { section, row, input };
}

describe('a change the check refuses', () => {
  it.each(['LOADOUT_ALLOWED_HOSTS', 'LOADOUT_ALLOWED_ORIGINS'])(
    '%s shows the server\'s reason at the field, which points to it', async (key) => {
      const { section, row, input } = await saveRefused(key, 409);
      const alert = within(section).getByRole('alert');
      expect(alert.textContent).toBe(`Failed to save ${key}: ${REFUSED}`);
      expect(row().contains(alert)).toBe(true);
      expect(input.getAttribute('aria-describedby')).toBe(alert.id);
      expect(input.value).toBe('other.example.test');
    });

  it.each(['LOADOUT_ALLOWED_HOSTS', 'LOADOUT_ALLOWED_ORIGINS'])(
    '%s drops the reason once the value is changed', async (key) => {
      const { section, input } = await saveRefused(key, 409);
      await type(input, 'another.example.test');
      expect(within(section).queryByRole('alert')).toBeNull();
      expect(input.hasAttribute('aria-describedby')).toBe(false);
      expect(input.hasAttribute('aria-invalid')).toBe(false);
    });

  it('keeps a message about a save that may have taken effect while the value is changed', async () => {
    const key = 'LOADOUT_ALLOWED_HOSTS';
    const { section, input } = await saveRefused(key, 500);
    await type(input, 'another.example.test');
    expect(within(section).getByRole('alert').textContent).toBe(`${key} may not have been saved: ${REFUSED}`);
  });
});
