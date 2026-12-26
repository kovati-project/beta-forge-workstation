// Dangerous actions ask in the app's dialog first (Rotate All with a typed
// confirmation, deleting an assistant config), and API key times are local.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { answer, openDialog, typeInDialog } from './dialogHelpers.jsx';
import { SecretsSection } from '../../src/components/SecretsSection';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const key = async (api, el, name, opts = {}) => {
  await act(async () => { fireEvent.keyDown(el, { key: name, ...opts }); });
  await settle(api);
};
const writes = (api) => api.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}${c.query}`);

describe('Settings > Secrets: Rotate All', () => {
  async function ask() {
    const view = await renderPage('/settings');
    const browserPrompt = vi.spyOn(window, 'prompt');
    const opener = screen.getByRole('button', { name: 'Rotate All Secrets' });
    opener.focus();
    await click(view.api, opener);
    const dialog = () => openDialog('Rotate 2 secrets?');
    const inside = (role, name) => within(dialog()).getByRole(role, { name });
    return {
      ...view, opener, browserPrompt, dialog,
      field: () => inside('textbox', 'Type "rotate all" to confirm'),
      confirmButton: () => inside('button', 'Rotate All'),
      cancelButton: () => inside('button', 'Cancel'),
      hint: () => within(dialog()).getByRole('status').textContent,
    };
  }

  it('asks in one dialog that starts on the empty field, with the confirm button disabled', async () => {
    const v = await ask();
    expect(v.dialog().textContent).toMatch(/running ones restart, stopped ones stay stopped/);
    expect(document.activeElement).toBe(v.field());
    // Focus starts below the consequences, so they are read out with the title.
    expect(document.getElementById(v.dialog().getAttribute('aria-describedby')).textContent)
      .toMatch(/old container logs are lost/);
    expect(v.field().value).toBe('');
    expect(v.confirmButton().disabled).toBe(true);
    expect(v.hint()).toBe('');
    expect(v.browserPrompt).not.toHaveBeenCalled();
    expect(writes(v.api)).toEqual([]);
  });

  it.each(['rotate a;', 'Rotate All', 'rotate all ', 'yes'])(
    'explains %j and sends nothing, by Enter or by the button', async (text) => {
      const v = await ask();
      await typeInDialog(text);
      expect(v.hint()).toBe('Does not match yet: type "rotate all" exactly.');
      expect(v.field().getAttribute('aria-invalid')).toBe('true');
      expect(v.field().getAttribute('aria-describedby')).toBe(within(v.dialog()).getByRole('status').id);
      expect(v.confirmButton().disabled).toBe(true);
      await key(v.api, v.field(), 'Enter');
      await click(v.api, v.confirmButton());
      expect(v.dialog()).toBeTruthy();
      expect(writes(v.api)).toEqual([]);
    });

  it('does not call words still being typed wrong, until Enter', async () => {
    const v = await ask();
    await typeInDialog('rotate al');
    expect(v.hint()).toBe('');
    expect(v.field().getAttribute('aria-invalid')).toBe('false');
    expect(v.confirmButton().disabled).toBe(true);
    await key(v.api, v.field(), 'Enter');
    expect(v.hint()).toBe('Does not match yet: type "rotate all" exactly.');
    expect(writes(v.api)).toEqual([]);
  });

  it('explains Enter on the empty field', async () => {
    const v = await ask();
    await key(v.api, v.field(), 'Enter');
    expect(v.hint()).toBe('Does not match yet: type "rotate all" exactly.');
    expect(writes(v.api)).toEqual([]);
  });

  it.each([
    ['Cancel', (v) => click(v.api, v.cancelButton())],
    ['Escape', (v) => key(v.api, v.field(), 'Escape')],
  ])('%s after typing the words sends nothing, returns focus and forgets the text', async (_, dismiss) => {
    const v = await ask();
    await typeInDialog('rotate all');
    await dismiss(v);
    expect(openDialog()).toBeNull();
    expect(document.activeElement).toBe(v.opener);
    expect(writes(v.api)).toEqual([]);

    await click(v.api, v.opener);
    expect(v.field().value).toBe('');
    expect(v.confirmButton().disabled).toBe(true);
    expect(v.hint()).toBe('');
  });

  it('forgets a failed Enter between uses', async () => {
    const v = await ask();
    await key(v.api, v.field(), 'Enter');
    await click(v.api, v.cancelButton());
    await click(v.api, v.opener);
    expect(v.hint()).toBe('');
  });

  it.each([
    ['the button', (v) => click(v.api, v.confirmButton())],
    ['Enter', (v) => key(v.api, v.field(), 'Enter')],
  ])('sends the one request, with no body, on %s once the words match', async (_, submit) => {
    const v = await ask();
    await typeInDialog('rotate all');
    expect(v.hint()).toBe('');
    expect(v.confirmButton().disabled).toBe(false);
    await submit(v);
    expect(openDialog()).toBeNull();
    expect(writes(v.api)).toEqual(['POST /api/secrets/rotate-all']);
    expect(v.api.callsTo('/api/secrets/rotate-all')[0].body).toBeUndefined();
    expect(document.activeElement).toBe(v.opener);
  });

  it('keeps Tab inside the dialog', async () => {
    const v = await ask();
    // disabled confirm button: Cancel is the last stop
    v.cancelButton().focus();
    await key(v.api, v.cancelButton(), 'Tab');
    expect(document.activeElement).toBe(v.field());
    await typeInDialog('rotate all');
    await key(v.api, v.field(), 'Tab', { shiftKey: true });
    expect(document.activeElement).toBe(v.confirmButton());
  });

  it('asks for the words without the dialog provider too', async () => {
    const fetched = vi.fn(async () => new Response(JSON.stringify(
      { secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] })));
    vi.stubGlobal('fetch', fetched);
    const prompted = vi.spyOn(window, 'prompt').mockReturnValue('rotate al');
    render(<SecretsSection />);
    const button = await screen.findByRole('button', { name: 'Rotate All Secrets' });
    await act(async () => { fireEvent.click(button); });
    expect(prompted.mock.calls[0][0]).toMatch(/Type "rotate all" to confirm/);
    expect(fetched.mock.calls.map(([url]) => url)).toEqual(['/api/secrets']);
    vi.unstubAllGlobals();
  });
});

describe('Assistant config: Delete asks first', () => {
  async function ask(name) {
    const view = await renderPage('/loadout');
    await click(view.api, screen.getByRole('button', { name: 'Configs' }));
    const picker = screen.getByLabelText('Edit config');
    await act(async () => { fireEvent.change(picker, { target: { value: name } }); });
    await settle(view.api);
    const editor = () => view.container.querySelector('.la-settings');
    const opener = within(editor()).getByRole('button', { name: 'Delete' });
    opener.focus();
    await click(view.api, opener);
    return { ...view, opener, picker, dialog: () => openDialog(`Delete assistant config "${name}"?`) };
  }

  it('names the config and says that its stored key is lost', async () => {
    const v = await ask('claude');
    expect(v.dialog().textContent).toMatch(/provider, model and connection settings, and its stored API key, are removed\. This cannot be undone\./);
    expect(v.dialog().textContent).not.toMatch(/sk-ant-mock/);
    expect(writes(v.api)).toEqual([]);
  });

  it('does not mention a key for a config that has none', async () => {
    const view = await renderPage('/loadout');
    await click(view.api, screen.getByRole('button', { name: 'Configs' }));
    await act(async () => { fireEvent.change(screen.getByLabelText('Edit config'), { target: { value: '__new__' } }); });
    await act(async () => { fireEvent.change(screen.getByLabelText('Config name'), { target: { value: 'spare' } }); });
    await click(view.api, screen.getByRole('button', { name: 'Create' }));
    await click(view.api, within(view.container.querySelector('.la-settings')).getByRole('button', { name: 'Delete' }));
    expect(openDialog('Delete assistant config "spare"?').textContent).not.toMatch(/API key/);
  });

  it.each([
    ['Cancel', async (v) => { await answer(v.api, 'Cancel'); }],
    ['Escape', (v) => key(v.api, v.dialog().querySelector('button'), 'Escape')],
  ])('%s deletes nothing and returns focus', async (_, dismiss) => {
    const v = await ask('claude');
    await dismiss(v);
    expect(openDialog()).toBeNull();
    expect(writes(v.api)).toEqual([]);
    expect(v.picker.value).toBe('claude');
    expect(document.activeElement).toBe(v.opener);
  });
});

describe('API key times', () => {
  beforeEach(() => { vi.stubEnv('TZ', 'America/New_York'); });

  it('are shown in local time, and as a dash when missing or unreadable', async () => {
    expect(new Date(2026, 10, 10).getTimezoneOffset()).toBe(300); // the zone is in force
    const local = new Date(2026, 10, 10, 7, 0, 0).toLocaleString();
    const row = (name, created, last_used) => ({ name, created, last_used, scope: 'admin' });
    const { container } = await renderPage('/expose', {
      overrides: { 'GET /api/keys': () => ({ keys: [
        row('utc', '2026-11-10T12:00:00Z', '2026-11-10T12:00:00Z'),
        row('offset', '2026-11-10T12:00:00+00:00', '2026-11-10T14:00:00+02:00'),
        row('bare', '2026-11-10T07:00:00', null),
        row('broken', 'unknown', 'not a date'),
      ] }) },
    });
    const times = [...container.querySelectorAll('.keys-table tbody tr')]
      .map((tr) => [...tr.cells].slice(2, 4).map((td) => td.textContent));
    expect(times).toEqual([[local, local], [local, local], [local, '—'], ['—', '—']]);
    expect(pageText(container)).not.toMatch(/Invalid Date|2026-11-10T/);
  });
});
