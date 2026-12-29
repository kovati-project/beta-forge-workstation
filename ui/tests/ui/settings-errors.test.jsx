// Settings and the setup wizard when a change to secrets or configuration fails,
// or a result cannot be read: the reason is shown and nothing is claimed.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { answer, typeInDialog } from './dialogHelpers.jsx';
import { error, sse } from '../../tools/mock-api/index.js';
import { config } from '../../tools/mock-api/data.js';

const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
function gate() {
  let release;
  const promise = new Promise((resolve) => { release = resolve; });
  return { handler: () => promise, release };
}

const secrets = (container) => container.querySelector('.secrets-section');
const rotateButton = (container, key) => within([...secrets(container).querySelectorAll('tbody tr')]
  .find((tr) => tr.querySelector('.key-name')?.textContent === key))
  .getByRole('button', { name: /Rotat/ });

describe('Settings > Secrets', () => {
  it('shows why the list could not be read, not "No secrets found"', async () => {
    const { container } = await renderPage('/settings', {
      overrides: { 'GET /api/secrets': () => error(503, 'The stack\'s .env file was not found') },
    });
    expect(within(secrets(container)).getByRole('alert').textContent)
      .toBe('Could not load secrets: The stack\'s .env file was not found');
    expect(secrets(container).textContent).not.toMatch(/No secrets found/);
    expect(within(secrets(container)).getByRole('button', { name: 'Rotate All Secrets' }).disabled).toBe(true);
  });

  it('a failed rotation holds every rotate button, then says why and frees them', async () => {
    const held = gate();
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate': held.handler },
    });
    const all = () => within(secrets(container)).getByRole('button', { name: /Rotat(e|ing) [Aa]ll/ });
    await click(api, rotateButton(container, 'LANGFUSE_DB_PASSWORD'));
    await act(async () => {
      fireEvent.click(within(within(document.body).getByRole('dialog')).getByRole('button', { name: 'Rotate' }));
    });
    await settle(api, { held: 1 });
    expect(rotateButton(container, 'LANGFUSE_DB_PASSWORD').textContent).toMatch(/Rotating/);
    expect(rotateButton(container, 'MCP_AUTH_TOKEN').disabled).toBe(true);
    expect(all().disabled).toBe(true);

    await act(async () => { held.release(error(502, 'ALTER ROLE failed; nothing was changed')); });
    await settle(api);
    expect(within(secrets(container)).getByRole('alert').textContent)
      .toBe('Failed to rotate LANGFUSE_DB_PASSWORD: ALTER ROLE failed; nothing was changed');
    expect(rotateButton(container, 'LANGFUSE_DB_PASSWORD').textContent).toBe('Rotate');
    expect(rotateButton(container, 'MCP_AUTH_TOKEN').disabled).toBe(false);
    expect(all().disabled).toBe(false);
  });

  it('Rotate All names what was not rotated and what was not recreated', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'POST /api/secrets/rotate-all': () => ({
          status: 'partial',
          failed: [{ key: 'MCP_AUTH_TOKEN' }],
          services: [
            { service: 'langfuse', status: 'error', detail: 'compose up timed out' },
            { service: 'postgres', status: 'recreated' },
          ],
        }),
      },
    });
    await click(api, within(secrets(container)).getByRole('button', { name: 'Rotate All Secrets' }));
    await typeInDialog('rotate all');
    await answer(api, 'Rotate All');
    expect(within(secrets(container)).getByRole('alert').textContent).toBe(
      'Rotation incomplete (not rotated: MCP_AUTH_TOKEN; recreate failed: langfuse; langfuse: compose up timed out).');
  });

  it('Rotate All says why each key was not rotated, an uncertain outcome included', async () => {
    // ROTATION_UNCERTAIN and ROTATION_FAILED in api/secrets.py
    const uncertain = 'Secret rotation failed and the outcome is uncertain for a database role: its '
      + 'new password may have been set, or may still be. The old password was set again and '
      + 'docker/.env was not changed. Once the database answers, check that services can log in, '
      + 'or rotate again (the loadout-manager log names the role; see '
      + 'docs/runbooks/rotate-postgres-passwords.md, Rollback)';
    const other = 'Secret rotation failed; see the loadout-manager log for the reason';
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'POST /api/secrets/rotate-all': () => ({
          status: 'partial',
          failed: [
            { key: 'LANGFUSE_DB_PASSWORD', detail: uncertain },
            { key: 'MCP_AUTH_TOKEN', detail: other },
          ],
          services: [],
        }),
      },
    });
    await click(api, within(secrets(container)).getByRole('button', { name: 'Rotate All Secrets' }));
    await typeInDialog('rotate all');
    await answer(api, 'Rotate All');
    expect(within(secrets(container)).getByRole('alert').textContent).toBe(
      'Rotation incomplete (not rotated: MCP_AUTH_TOKEN; outcome uncertain: LANGFUSE_DB_PASSWORD; '
      + `LANGFUSE_DB_PASSWORD: ${uncertain}; MCP_AUTH_TOKEN: ${other}).`);
  });

  it('Rotate All says a reason that several keys share only once', async () => {
    const shared = 'A write of docker/.env did not finish, so it may be cut short or empty';
    const own = 'Secret rotation failed; see the loadout-manager log for the reason';
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'POST /api/secrets/rotate-all': () => ({
          status: 'partial',
          failed: [
            { key: 'LANGFUSE_DB_PASSWORD', detail: shared },
            { key: 'MCP_AUTH_TOKEN', detail: own },
            { key: 'WEBUI_SECRET_KEY', detail: shared },
          ],
          services: [],
        }),
      },
    });
    await click(api, within(secrets(container)).getByRole('button', { name: 'Rotate All Secrets' }));
    await typeInDialog('rotate all');
    await answer(api, 'Rotate All');
    expect(within(secrets(container)).getByRole('alert').textContent).toBe(
      'Rotation incomplete (not rotated: LANGFUSE_DB_PASSWORD, MCP_AUTH_TOKEN, WEBUI_SECRET_KEY; '
      + `LANGFUSE_DB_PASSWORD, WEBUI_SECRET_KEY: ${shared}; MCP_AUTH_TOKEN: ${own}).`);
  });
});

describe('Settings > Configuration', () => {
  const section = (container) => container.querySelector('.config-section');

  async function edit(overrides, key, value) {
    const view = await renderPage('/settings', { overrides });
    const row = () => [...section(view.container).querySelectorAll('tr')]
      .find((tr) => tr.querySelector('.config-key')?.textContent === key);
    await click(view.api, within(row()).getByRole('button', { name: 'Edit' }));
    const input = () => within(row()).getByRole('textbox', { name: `New value for ${key}` });
    await act(async () => { fireEvent.change(input(), { target: { value } }); });
    return { ...view, row, input };
  }

  it('a refused save keeps the editor and the typed value, and says why', async () => {
    const { container, api, row, input } = await edit(
      { 'PATCH /api/config/WORKSTATION_HOST': () => error(400, 'Not a host name') },
      'WORKSTATION_HOST', 'bad host');
    await click(api, within(row()).getByRole('button', { name: 'Save' }));

    expect(within(section(container)).getByRole('alert').textContent)
      .toBe('Failed to save WORKSTATION_HOST: Not a host name');
    expect(input().value).toBe('bad host');
    expect(buttonState(within(row()).getByRole('button', { name: 'Save' }))).toBe('ready');
  });

  const failedSave = async (status, message, {
    shown = `Failed to save WORKSTATION_HOST: ${message}`,
    handler = () => error(status, message),
  } = {}) => {
    const view = await edit({ 'PATCH /api/config/WORKSTATION_HOST': handler }, 'WORKSTATION_HOST', 'box.local');
    await click(view.api, within(view.row()).getByRole('button', { name: 'Save' }));
    const alert = () => within(section(view.container)).queryByRole('alert');
    expect(alert().textContent).toBe(shown);
    return { ...view, alert };
  };
  const leave = {
    Cancel: ({ row }) => fireEvent.click(within(row()).getByRole('button', { name: 'Cancel' })),
    Escape: ({ input }) => fireEvent.keyDown(input(), { key: 'Escape' }),
  };

  it.each(Object.keys(leave))('%s takes a refused save\'s message with the edit', async (how) => {
    const view = await failedSave(400, 'Not a host name');
    await act(async () => { leave[how](view); });
    expect(within(view.row()).queryByRole('textbox')).toBeNull();
    expect(view.alert()).toBeNull();
  });

  const SAID = 'WORKSTATION_HOST was saved to docker/.env but not applied: x: error';
  const unsure = (why) => `WORKSTATION_HOST may not have been saved: ${why}`;
  it.each([
    ['a 502 that says it saved', 502, SAID, { shown: SAID }],
    ['another 502', 502, 'Bad gateway', { shown: unsure('Bad gateway') }],
    ['a 500', 500, 'Internal Server Error', { shown: unsure('Internal Server Error') }],
    ['a 504', 504, 'Gateway timeout', { shown: unsure('Gateway timeout') }],
    ['no answer', undefined, 'Failed to fetch', {
      shown: unsure('Failed to fetch'),
      handler: () => Promise.reject(new TypeError('Failed to fetch')),
    }],
  ])('after %s the message outlives Cancel and a new edit', async (_, status, message, options) => {
    const view = await failedSave(status, message, options);
    await act(async () => { leave.Cancel(view); });
    expect(view.alert()).not.toBeNull();
    await click(view.api, within(view.row()).getByRole('button', { name: 'Edit' }));
    expect(view.alert()).not.toBeNull();
    await act(async () => { leave.Escape(view); });
    expect(view.alert().textContent).toBe(options.shown);
  });

  it.each(Object.keys(leave))('%s takes the busy refusal with the edit', async (how) => {
    const view = await edit(
      { 'PATCH /api/config/WORKSTATION_HOST': () => error(409, 'a profile switch is in progress', { code: 'busy' }) },
      'WORKSTATION_HOST', 'box.local');
    await click(view.api, within(view.row()).getByRole('button', { name: 'Save' }));
    const banner = () => section(view.container).querySelector('.warning-banner')?.textContent ?? '';
    expect(banner()).toMatch(/profile switch/);
    await act(async () => { leave[how](view); });
    expect(banner()).toBe('');
  });

  it('the "Saved" of one row is not cut short by the timer of the row before', async () => {
    const { api, row } = await edit({}, 'WORKSTATION_HOST', 'box.local');
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      const save = async () => {
        await act(async () => { fireEvent.click(within(row()).getByRole('button', { name: 'Save' })); });
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      };
      await save();
      expect(within(row()).getByRole('button', { name: 'Saved' })).toBeTruthy();
      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      const other = () => [...document.querySelectorAll('.config-entry')]
        .find((tr) => tr.querySelector('.config-key').textContent === 'LANGFUSE_PUBLIC_KEY');
      await act(async () => { fireEvent.click(within(other()).getByRole('button', { name: 'Edit' })); });
      await act(async () => {
        fireEvent.change(within(other()).getByRole('textbox'), { target: { value: 'pk' } });
      });
      await act(async () => { fireEvent.click(within(other()).getByRole('button', { name: 'Save' })); });
      const dialog = within(document.body).queryByRole('dialog');
      await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Save' })); });
      await act(async () => { await vi.advanceTimersByTimeAsync(600); });
      expect(within(other()).getByRole('button', { name: 'Saved' })).toBeTruthy();
    } finally {
      vi.useRealTimers();
      await settle(api);
    }
  });

  it('keys do nothing while a save runs, like the buttons', async () => {
    const held = gate();
    const { api, row, input } = await edit(
      { 'PATCH /api/config/WORKSTATION_HOST': held.handler }, 'WORKSTATION_HOST', 'box.local');
    await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }); });
    await settle(api, { held: 1 });
    expect(buttonState(within(row()).getByRole('button', { name: 'Saving...' }))).toBe('busy');

    await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }); });
    await act(async () => { fireEvent.keyDown(input(), { key: 'Escape' }); });
    await settle(api, { held: 1 });
    expect(api.callsTo('/api/config/WORKSTATION_HOST', 'PATCH')).toHaveLength(1);
    expect(within(row()).getByRole('button', { name: 'Saving...' })).toBeTruthy();

    await act(async () => { held.release({ status: 'updated' }); });
    await settle(api);
    expect(within(row()).queryByRole('textbox')).toBeNull();
  });

  it('no other row can be edited until the list is reloaded after a save', async () => {
    const reload = gate();
    let saved = false;
    const { container, api, row } = await edit({
      'PATCH /api/config/WORKSTATION_HOST': () => { saved = true; return { status: 'updated' }; },
      'GET /api/config': () => (saved ? reload.handler() : config()),
    }, 'WORKSTATION_HOST', 'box.local');
    await act(async () => { fireEvent.click(within(row()).getByRole('button', { name: 'Save' })); });
    await settle(api, { held: 1 });
    const others = () => within(section(container)).getAllByRole('button', { name: 'Edit' });
    expect(others().every((b) => b.disabled)).toBe(true);

    await act(async () => { reload.release(config()); });
    await settle(api);
    expect(others().some((b) => buttonState(b) === 'ready')).toBe(true);
  });
});

describe('Setup wizard > Validate', () => {
  const atValidate = () => {
    sessionStorage.setItem('setup_step', '5');
    sessionStorage.setItem('setup_data', JSON.stringify({ profile: 'inference-huihui-fp8-dual', provisioned: true }));
  };
  const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };

  it.each([
    ['a check fails',
      () => sse(['✓ Secrets', '✗ postgres: not running', 'Progress: 1/2', '✗ Validation failed']),
      /✗ postgres: not running/],
    ['the request is refused', () => error(500, 'Docker is not available'), /✗ Error: Docker is not available/],
  ])('does not let the wizard go on when %s, and can run again', async (_, failing, shown) => {
    atValidate();
    let handler = failing;
    const { container, api } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/validate': () => handler() },
    });
    expect(pageText(container)).toMatch(shown);
    expect(within(container).queryByRole('button', { name: /Next: Complete/ })).toBeNull();
    expect(JSON.parse(sessionStorage.getItem('setup_data')).validated).toBe(false);

    handler = () => sse(['✓ Secrets', 'Progress: 1/1', '✓ Validation complete']);
    await click(api, within(container).getByRole('button', { name: 'Re-run checks' }));
    expect(within(container).getByRole('button', { name: /Next: Complete/ })).toBeTruthy();
    expect(pageText(container)).not.toMatch(shown);
  });
});
