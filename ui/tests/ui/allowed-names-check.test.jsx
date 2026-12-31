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

describe('a change the check refuses', () => {
  it.each(['LOADOUT_ALLOWED_HOSTS', 'LOADOUT_ALLOWED_ORIGINS'])(
    '%s shows the server\'s reason at the field, which points to it', async (key) => {
      const { container, api } = await renderPage('/settings', {
        overrides: { 'GET /api/config': config, [`PATCH /api/config/${key}`]: () => error(409, REFUSED) },
      });
      const section = container.querySelector('.config-section');
      const row = () => within(section).getByText(key).closest('tr');
      await click(api, within(row()).getByRole('button', { name: 'Edit' }));
      const input = within(row()).getByRole('textbox', { name: `New value for ${key}` });
      await act(async () => { fireEvent.change(input, { target: { value: 'other.example.test' } }); });
      await click(api, within(row()).getByRole('button', { name: 'Save' }));
      const alert = within(section).getByRole('alert');
      expect(alert.textContent).toBe(`Failed to save ${key}: ${REFUSED}`);
      expect(row().contains(alert)).toBe(true);
      expect(input.getAttribute('aria-describedby')).toBe(alert.id);
      expect(input.value).toBe('other.example.test');
    });
});
