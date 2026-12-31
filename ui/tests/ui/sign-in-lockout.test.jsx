// Settings > Configuration and sign-in: a change that turns sign-in on asks first,
// the server's refusal is shown at the field, and in appliance mode an admin can
// still set the mode back.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { answer, openDialog } from './dialogHelpers.jsx';
import { error } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const REFUSED = 'Turning sign-in on is refused while no one could get in as admin: there is no admin API key.';

const entry = (key, value) => ({
  key, category: 'System', description: `about ${key}`, sensitive: false,
  value_set: Boolean(value), current_value: value, affects: [],
});
const config = (auth, mode) => () => ({
  config: [...d.config().config, entry('KOVATI_OS_MODE', mode), entry('LOADOUT_REQUIRE_AUTH', auth)],
});

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const section = (container) => container.querySelector('.config-section');
const writes = (api) => api.calls.filter((c) => c.method === 'PATCH').map((c) => `${c.path} ${JSON.stringify(c.body)}`);

// Open Settings, edit `key` to `value`.
async function edit(key, value, { auth = 'false', mode = 'workstation', overrides = {}, ...options } = {}) {
  const view = await renderPage('/settings', {
    ...options, overrides: { 'GET /api/config': config(auth, mode), ...overrides },
  });
  const row = () => within(section(view.container)).getByText(key).closest('tr');
  await click(view.api, within(row()).getByRole('button', { name: 'Edit' }));
  const input = () => within(row()).getByRole('textbox', { name: `New value for ${key}` });
  await act(async () => { fireEvent.change(input(), { target: { value } }); });
  const save = () => click(view.api, within(row()).getByRole('button', { name: 'Save' }));
  return { ...view, row, input, save };
}

describe('turning sign-in on asks first', () => {
  it.each([
    ['LOADOUT_REQUIRE_AUTH', 'true'], ['LOADOUT_REQUIRE_AUTH', ' Yes '], ['LOADOUT_REQUIRE_AUTH', '1'],
    ['KOVATI_OS_MODE', 'appliance'],
  ])('%s = %j says how this page is reached then, and Cancel sends nothing', async (key, value) => {
    const view = await edit(key, value);
    await view.save();
    const dialog = openDialog(`Save ${key}?`);
    expect(dialog.textContent).toMatch(/sign in through https:\/\/ai\.local\/loadout\//);
    expect(dialog.textContent).toMatch(/API key/);
    expect(writes(view.api)).toEqual([]);
    await answer(view.api, 'Cancel');
    expect(writes(view.api)).toEqual([]);
    expect(view.input().value).toBe(value);
  });

  it('saves once confirmed', async () => {
    const view = await edit('LOADOUT_REQUIRE_AUTH', 'true');
    await view.save();
    await answer(view.api, 'Save');
    expect(writes(view.api)).toEqual(['/api/config/LOADOUT_REQUIRE_AUTH {"value":"true"}']);
  });

  it('asks on Enter too', async () => {
    const view = await edit('KOVATI_OS_MODE', 'appliance');
    await act(async () => { fireEvent.keyDown(view.input(), { key: 'Enter' }); });
    await settle(view.api);
    expect(openDialog('Save KOVATI_OS_MODE?')).toBeTruthy();
    expect(writes(view.api)).toEqual([]);
  });

  it.each([
    ['LOADOUT_REQUIRE_AUTH', 'false', {}],
    ['LOADOUT_REQUIRE_AUTH', '', { auth: 'true' }],
    ['LOADOUT_REQUIRE_AUTH', 'true', { auth: 'true' }],
    ['LOADOUT_REQUIRE_AUTH', 'on', { auth: '1' }],
    ['KOVATI_OS_MODE', 'workstation', {}],
    ['KOVATI_OS_MODE', 'appliance', { mode: 'appliance' }],
    ['WORKSTATION_HOST', 'true', {}],
  ])('%s = %j that turns nothing on is saved without a question', async (key, value, saved) => {
    const view = await edit(key, value, saved);
    await view.save();
    expect(openDialog()).toBeNull();
    expect(writes(view.api)).toHaveLength(1);
  });
});

describe('a refused change', () => {
  const refused = () => edit('LOADOUT_REQUIRE_AUTH', 'true', {
    overrides: { 'PATCH /api/config/LOADOUT_REQUIRE_AUTH': () => error(409, REFUSED) },
  });

  it('shows the server\'s reason at the field, which points to it', async () => {
    const view = await refused();
    await view.save();
    await answer(view.api, 'Save');
    const alert = within(section(view.container)).getByRole('alert');
    expect(alert.textContent).toBe(`Failed to save LOADOUT_REQUIRE_AUTH: ${REFUSED}`);
    expect(view.row().contains(alert)).toBe(true);
    expect(view.input().getAttribute('aria-describedby')).toBe(alert.id);
    expect(view.input().getAttribute('aria-invalid')).toBe('true');
    expect(view.input().value).toBe('true');
  });

  it('takes the reason away with the edit', async () => {
    const view = await refused();
    await view.save();
    await answer(view.api, 'Save');
    await click(view.api, within(view.row()).getByRole('button', { name: 'Cancel' }));
    expect(within(section(view.container)).queryByRole('alert')).toBeNull();
  });

  it('keeps a save that may have happened above the table', async () => {
    const view = await edit('LOADOUT_REQUIRE_AUTH', 'true', {
      overrides: { 'PATCH /api/config/LOADOUT_REQUIRE_AUTH': () => error(500, 'boom') },
    });
    await view.save();
    await answer(view.api, 'Save');
    const alert = within(section(view.container)).getByRole('alert');
    expect(alert.textContent).toBe('LOADOUT_REQUIRE_AUTH may not have been saved: boom');
    expect(view.row().contains(alert)).toBe(false);
  });
});

describe('appliance mode', () => {
  const status = () => ({ ...d.status(), system_mode: 'appliance' });
  const open = (options = {}) => renderPage('/settings', {
    ...options,
    overrides: { 'GET /status': status, 'GET /api/config': config('false', 'appliance'), ...options.overrides },
  });
  const managed = /Configuration managed by administrator\. Contact your administrator to update settings\./;

  it('lets an admin set the mode back, and nothing else', async () => {
    const { container, api } = await open();
    const rows = [...section(container).querySelectorAll('.config-key')].map((c) => c.textContent);
    expect(rows).toEqual(['KOVATI_OS_MODE']);
    expect(pageText(section(container))).toMatch(/As an admin you can change the system mode here/);
    const row = () => within(section(container)).getByText('KOVATI_OS_MODE').closest('tr');
    await click(api, within(row()).getByRole('button', { name: 'Edit' }));
    await act(async () => {
      fireEvent.change(within(row()).getByRole('textbox'), { target: { value: 'workstation' } });
    });
    await click(api, within(row()).getByRole('button', { name: 'Save' }));
    expect(openDialog()).toBeNull();
    expect(writes(api)).toEqual(['/api/config/KOVATI_OS_MODE {"value":"workstation"}']);
  });

  it('shows others only what it showed before', async () => {
    const { container, api } = await renderPage('/settings', { mock: { role: 'user' }, overrides: { 'GET /status': status } });
    expect(api.callsTo('/api/config', 'GET').length).toBeGreaterThan(0);
    expect(pageText(section(container))).toMatch(managed);
    expect(section(container).textContent).not.toMatch(/KOVATI_OS_MODE|Admin only/);
    expect(within(section(container)).queryAllByRole('button')).toEqual([]);
  });

  it('offers nothing when an older server has no such setting', async () => {
    const { container } = await open({ overrides: { 'GET /api/config': () => d.config() } });
    expect(pageText(section(container))).toMatch(managed);
    expect(within(section(container)).queryAllByRole('button')).toEqual([]);
  });

  it.each([
    [401, 'Authentication required'],
    [503, 'docker/.env cannot be read'],
  ])('says why the settings could not be read (%s), and reads them again on Refresh', async (status, why) => {
    let fail = true;
    const { container, api } = await open({
      overrides: { 'GET /api/config': () => (fail ? error(status, why) : config('false', 'appliance')()) },
    });
    expect(pageText(section(container))).toContain(why);
    expect(pageText(section(container))).not.toMatch(managed);
    fail = false;
    await click(api, within(section(container)).getByRole('button', { name: 'Refresh configuration' }));
    const rows = [...section(container).querySelectorAll('.config-key')].map((c) => c.textContent);
    expect(rows).toEqual(['KOVATI_OS_MODE']);
  });

  it('still says a save may not have happened when the settings cannot be read after it', async () => {
    let lost = false;
    const { container, api } = await open({
      overrides: {
        'PATCH /api/config/KOVATI_OS_MODE': () => { lost = true; return error(500, 'boom'); },
        'GET /api/config': () => (lost ? error(500, 'boom') : config('false', 'appliance')()),
      },
    });
    const row = () => within(section(container)).getByText('KOVATI_OS_MODE').closest('tr');
    await click(api, within(row()).getByRole('button', { name: 'Edit' }));
    await click(api, within(row()).getByRole('button', { name: 'Save' }));
    await click(api, screen.getByRole('button', { name: 'Refresh configuration' }));
    expect(within(section(container)).getAllByRole('alert').map((a) => a.textContent))
      .toContain('KOVATI_OS_MODE may not have been saved: boom');
    expect(pageText(section(container))).toMatch(/Unavailable: configuration/);
  });
});
