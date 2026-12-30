// Settings > Configuration: the API's check that an admin can still get in before
// saving LOADOUT_ADMIN_GROUP or LOADOUT_TRUSTED_PROXIES is shown at the field.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const REFUSED = 'The check that an admin can still get in did not pass: there is no admin API key.';

const entry = (key, value) => ({
  key, category: 'System', description: `about ${key}`, sensitive: false,
  value_set: Boolean(value), current_value: value, affects: [],
});
const config = () => ({ config: [...d.config().config, entry('LOADOUT_ADMIN_GROUP', ''), entry('LOADOUT_TRUSTED_PROXIES', '')] });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('a change the check refuses', () => {
  it.each(['LOADOUT_ADMIN_GROUP', 'LOADOUT_TRUSTED_PROXIES'])(
    '%s shows the server\'s reason at the field, which points to it', async (key) => {
      const { container, api } = await renderPage('/settings', {
        overrides: { 'GET /api/config': config, [`PATCH /api/config/${key}`]: () => error(409, REFUSED) },
      });
      const section = container.querySelector('.config-section');
      const row = () => within(section).getByText(key).closest('tr');
      await click(api, within(row()).getByRole('button', { name: 'Edit' }));
      const input = within(row()).getByRole('textbox', { name: `New value for ${key}` });
      await act(async () => { fireEvent.change(input, { target: { value: '10.9.9.9' } }); });
      await click(api, within(row()).getByRole('button', { name: 'Save' }));
      const alert = within(section).getByRole('alert');
      expect(alert.textContent).toBe(`Failed to save ${key}: ${REFUSED}`);
      expect(row().contains(alert)).toBe(true);
      expect(input.getAttribute('aria-describedby')).toBe(alert.id);
      expect(input.getAttribute('aria-invalid')).toBe('true');
      expect(input.value).toBe('10.9.9.9');
    });

  it('stays on screen when a Refresh fails while the field is still open', async () => {
    let read = config;
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/config': () => read(), 'PATCH /api/config/LOADOUT_ADMIN_GROUP': () => error(409, REFUSED) },
    });
    const section = container.querySelector('.config-section');
    const row = () => within(section).getByText('LOADOUT_ADMIN_GROUP').closest('tr');
    await click(api, within(row()).getByRole('button', { name: 'Edit' }));
    await act(async () => { fireEvent.change(within(row()).getByRole('textbox'), { target: { value: 'nobody' } }); });
    await click(api, within(row()).getByRole('button', { name: 'Save' }));
    read = () => error(503, 'the settings file cannot be read');
    await click(api, within(section).getByRole('button', { name: /Refresh/ }));
    expect(section.textContent).toContain('the settings file cannot be read');
    expect(section.textContent).toContain(REFUSED);
  });
});
