// #286: the shared Modal (Escape, focus trap, labelled, no backdrop close), the
// confirm dialog and notices that replace window.confirm/alert, copy with a
// plain-HTTP fallback, in-flight guards, and the app's landmarks.
import { useState } from 'react';
import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Modal } from '../../src/components/Modal';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const button = (root, name) => within(root).getByRole('button', { name });

afterEach(() => { vi.restoreAllMocks(); });

describe('Modal', () => {
  function Harness({ onClose = () => {} }) {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button onClick={() => setOpen(true)}>Open</button>
        {open && (
          <Modal title="Edit thing" onClose={() => { onClose(); setOpen(false); }}>
            <input aria-label="Name" />
            <button>Save</button>
          </Modal>
        )}
      </>
    );
  }

  it('is a labelled modal dialog that takes focus and gives it back', () => {
    const { getByRole, queryByRole } = render(<Harness />);
    const opener = getByRole('button', { name: 'Open' });
    opener.focus();
    fireEvent.click(opener);
    const dialog = getByRole('dialog', { name: 'Edit thing' });
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(document.activeElement).toBe(within(dialog).getByLabelText('Name'));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('keeps Tab inside the dialog', () => {
    const { getByRole } = render(<Harness />);
    fireEvent.click(getByRole('button', { name: 'Open' }));
    const dialog = getByRole('dialog');
    const save = within(dialog).getByRole('button', { name: 'Save' });
    const name = within(dialog).getByLabelText('Name');
    save.focus();
    fireEvent.keyDown(save, { key: 'Tab' });
    expect(document.activeElement).toBe(name);
    fireEvent.keyDown(name, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(save);
  });

  it('does not close on a backdrop click', () => {
    const onClose = vi.fn();
    const { getByRole } = render(<Harness onClose={onClose} />);
    fireEvent.click(getByRole('button', { name: 'Open' }));
    const backdrop = getByRole('dialog').parentElement;
    fireEvent.mouseDown(backdrop);
    fireEvent.click(backdrop);
    expect(onClose).not.toHaveBeenCalled();
    expect(getByRole('dialog')).toBeTruthy();
  });

  // A press in jsdom moves no focus, so this looks at what keeps it: the default is prevented.
  it('keeps the focus on a backdrop press, and leaves presses inside alone', () => {
    const { getByRole } = render(<Harness />);
    fireEvent.click(getByRole('button', { name: 'Open' }));
    const dialog = getByRole('dialog');
    expect(fireEvent.mouseDown(dialog.parentElement)).toBe(false);
    expect(fireEvent.mouseDown(dialog)).toBe(true);
    expect(fireEvent.mouseDown(within(dialog).getByLabelText('Name'))).toBe(true);
  });

  it('still takes Tab and Escape once the focus fell to the page', () => {
    const onClose = vi.fn();
    const { getByRole, queryByRole } = render(<Harness onClose={onClose} />);
    fireEvent.click(getByRole('button', { name: 'Open' }));
    const name = within(getByRole('dialog')).getByLabelText('Name');
    name.blur();
    expect(document.activeElement).toBe(document.body);
    fireEvent.keyDown(document.body, { key: 'Tab' });
    expect(document.activeElement).toBe(name);
    name.blur();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(queryByRole('dialog')).toBeNull();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('gives such an Escape to the top dialog only, and handles a key once', () => {
    const [outer, inner] = [vi.fn(), vi.fn()];
    const { getByRole } = render(
      <>
        <Modal title="Outer" onClose={outer}><button>A</button></Modal>
        <Modal title="Inner" onClose={inner}><button>B</button></Modal>
      </>,
    );
    document.activeElement.blur();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(inner).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(getByRole('button', { name: 'B' }), { key: 'Escape' });
    expect(inner).toHaveBeenCalledTimes(2);
    expect(outer).not.toHaveBeenCalled();
  });

  it('asks the current onClose, not the first one, once the focus fell to the page', () => {
    const [first, now] = [vi.fn(), vi.fn()];
    const { rerender } = render(<Modal title="Edit" onClose={first}><button>A</button></Modal>);
    rerender(<Modal title="Edit" onClose={now}><button>A</button></Modal>);
    document.activeElement.blur();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(first).not.toHaveBeenCalled();
    expect(now).toHaveBeenCalledTimes(1);
  });

  it('leaves keys pressed on another control alone', () => {
    const onClose = vi.fn();
    const { getByRole } = render(
      <>
        <button>Dismiss notice</button>
        <Modal title="Edit" onClose={onClose}><button>A</button></Modal>
      </>,
    );
    fireEvent.keyDown(getByRole('button', { name: 'Dismiss notice' }), { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('confirm dialog in place of window.confirm', () => {
  it('asks in the page, naming the secret, and does nothing on Cancel', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/settings');
    const row = [...container.querySelectorAll('tr')].find((tr) => tr.textContent.includes('LANGFUSE_DB_PASSWORD'));
    await click(api, within(row).getByRole('button', { name: 'Rotate' }));
    const dialog = within(document.body).getByRole('dialog', { name: 'Rotate LANGFUSE_DB_PASSWORD?' });
    expect(dialog.textContent).toMatch(/recreated/);
    await click(api, button(dialog, 'Cancel'));
    expect(within(document.body).queryByRole('dialog')).toBeNull();
    expect(api.callsTo('/api/secrets/LANGFUSE_DB_PASSWORD/rotate', 'POST')).toHaveLength(0);
    expect(native).not.toHaveBeenCalled();

    await click(api, within(row).getByRole('button', { name: 'Rotate' }));
    await click(api, button(within(document.body).getByRole('dialog'), 'Rotate'));
    expect(api.callsTo('/api/secrets/LANGFUSE_DB_PASSWORD/rotate', 'POST')).toHaveLength(1);
  });
});

describe('vector collection delete', () => {
  const openDelete = async () => {
    const page = await renderPage('/resources?tab=vectors');
    await click(page.api, button(page.container, 'Delete docs'));
    return { ...page, dialog: within(document.body).getByRole('dialog', { name: 'Delete collection docs?' }) };
  };

  it('icon buttons have names, and the dialog survives a backdrop click but not Escape', async () => {
    const { container, api, dialog } = await openDelete();
    expect(button(container, 'Delete docs')).toBeTruthy();
    fireEvent.mouseDown(dialog.parentElement);
    expect(within(document.body).getByRole('dialog')).toBe(dialog);
    await act(async () => { fireEvent.keyDown(dialog, { key: 'Escape' }); });
    expect(within(document.body).queryByRole('dialog')).toBeNull();
    expect(api.callsTo('/api/vectors/collections/docs', 'DELETE')).toHaveLength(0);
  });

  it('sends one DELETE for a double click', async () => {
    const { api, dialog } = await openDelete();
    await act(async () => {
      fireEvent.change(within(dialog).getByRole('textbox', { name: 'Collection name' }), { target: { value: 'docs' } });
    });
    const del = button(dialog, 'Delete');
    await act(async () => { fireEvent.click(del); fireEvent.click(del); });
    await settle(api);
    expect(api.callsTo('/api/vectors/collections/docs', 'DELETE')).toHaveLength(1);
    expect(within(document.body).queryByRole('dialog')).toBeNull();
  });
});

describe('copy on plain HTTP', () => {
  it('falls back to execCommand when navigator.clipboard is missing', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => true);
    const { container, api } = await renderPage('/expose');
    await click(api, button(container, 'Copy LAN base URL'));
    expect(document.execCommand).toHaveBeenCalledWith('copy');
    expect(pageText(container)).toMatch(/✓ copied/);
  });

  it('says so when the copy fails instead of claiming success', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => false);
    const { container, api } = await renderPage('/expose');
    await click(api, button(container, 'Copy LAN base URL'));
    expect(pageText(container)).not.toMatch(/✓ copied/);
    expect(pageText(document.body)).toMatch(/Could not copy https:\/\/ai\.local\/v1/);
  });
});

// The "copied" mark is up for two seconds from the last copy.
describe('the "copied" mark on Expose', () => {
  const COPIED_MS = 2000;
  const wait = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
  const open = async () => {
    fakePollTimers();
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => true);
    const view = await renderPage('/expose');
    const lan = button(view.container, 'Copy LAN base URL');
    const embed = button(view.container, 'Copy vllm-embed URL');
    const marked = () => [...view.container.querySelectorAll('.copy-btn')]
      .filter((b) => b.textContent === '✓ copied').map((b) => b.getAttribute('aria-label'));
    return { ...view, lan, embed, marked };
  };
  // Spies first: restoring one of a fake timer after useRealTimers() would put the fake back.
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

  it('is not cleared by the timer of an earlier copy', async () => {
    const { api, lan, embed, marked } = await open();
    await click(api, lan);
    await wait(1500);
    await click(api, embed);
    await wait(1000); // past the end of the first copy's two seconds
    expect(marked()).toEqual(['Copy vllm-embed URL']);
    await wait(COPIED_MS);
    expect(marked()).toEqual([]);
  });

  it('starts over when the same URL is copied again', async () => {
    const { api, lan, marked } = await open();
    await click(api, lan);
    await wait(1500);
    await click(api, lan);
    await wait(1000);
    expect(marked()).toEqual(['Copy LAN base URL']);
    await wait(COPIED_MS);
    expect(marked()).toEqual([]);
  });

  it('leaves no timer behind when the page is left', async () => {
    const { api, lan } = await open();
    const set = vi.spyOn(globalThis, 'setTimeout');
    const clear = vi.spyOn(globalThis, 'clearTimeout');
    await click(api, lan);
    const at = set.mock.calls.findIndex(([, ms]) => ms === COPIED_MS);
    expect(at).toBeGreaterThanOrEqual(0);
    const timer = set.mock.results[at].value;
    expect(clear.mock.calls.map(([id]) => id)).not.toContain(timer);
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api);
    expect(clear.mock.calls.map(([id]) => id)).toContain(timer);
  });
});

describe('MCP Test', () => {
  it('sends one test for a double click', async () => {
    const { container, api } = await renderPage('/expose');
    const card = [...container.querySelectorAll('.mcp-card')].find((c) => c.textContent.includes('mcp-filesystem'));
    const test = button(card, 'Test');
    await act(async () => { fireEvent.click(test); fireEvent.click(test); });
    await settle(api);
    expect(api.callsTo('/api/mcp/test', 'POST')).toHaveLength(1);
  });
});

describe('landmarks', () => {
  it('has a primary nav, a main region and a skip link to it', async () => {
    const { container } = await renderPage('/dashboard');
    const nav = within(container).getByRole('navigation', { name: 'Primary' });
    expect(within(nav).getByRole('link', { name: /Dashboard/ }).getAttribute('aria-current')).toBe('page');
    const main = within(container).getByRole('main');
    expect(main.id).toBe('main-content');
    const skip = within(container).getByRole('link', { name: 'Skip to content' });
    fireEvent.click(skip);
    expect(document.activeElement).toBe(main);
    expect(window.location.hash).toBe('#/dashboard');
  });
});

describe('service card controls', () => {
  it('the start/stop switch and the details button have names and state', async () => {
    const { container, api } = await renderPage('/tools');
    const sw = within(container).getByRole('switch', { name: 'vllm-pair-a running' });
    expect(sw.getAttribute('type')).toBe('checkbox');
    const details = within(container).getByRole('button', { name: 'vllm-4gpu details' });
    expect(details.getAttribute('aria-expanded')).toBe('false');
    await click(api, details);
    expect(details.getAttribute('aria-expanded')).toBe('true');
  });
});

// ---- #286 follow-up: the files other PRs had open when #342 was written ----

// A response held until release(): the request stays in flight meanwhile.
function gate(body = {}) {
  let release;
  const promise = new Promise((r) => { release = () => r(body); });
  return { handler: () => promise, release };
}
// Click without waiting for the API to go quiet (a gated request never would).
const press = async (el) => { await act(async () => { fireEvent.click(el); }); };
const dialogNamed = (name) => within(document.body).getByRole('dialog', { name });

describe('Admin deletes', () => {
  it('asks in the page, names the user, and sends one DELETE while it runs', async () => {
    const native = vi.spyOn(window, 'confirm');
    const held = gate({ status: 'deleted' });
    const { container, api } = await renderPage('/admin', { overrides: { 'DELETE /api/admin/users/2': held.handler } });
    await click(api, within(container).getByRole('tab', { name: /^Users/ }));
    const del = button(container, 'Delete user guest');

    await press(del);
    await press(button(dialogNamed('Delete user "guest"?'), 'Cancel'));
    expect(api.callsTo('/api/admin/users/2', 'DELETE')).toHaveLength(0);

    await press(del);
    await press(button(dialogNamed('Delete user "guest"?'), 'Delete'));
    expect(buttonState(del)).toBe('busy');
    await press(del);                       // busy: nothing happens
    expect(within(document.body).queryByRole('dialog')).toBeNull();
    held.release();
    await settle(api);
    expect(api.callsTo('/api/admin/users/2', 'DELETE')).toHaveLength(1);
    expect(native).not.toHaveBeenCalled();
    expect(within(container).queryByRole('button', { name: 'Delete user guest' })).toBeNull();
  });

  it('asks before deleting an API key', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/admin');
    await click(api, within(container).getByRole('tab', { name: /^API Keys/ }));
    await click(api, button(container, 'Revoke API key legacy'));
    await click(api, button(dialogNamed('Revoke API key "legacy"?'), 'Revoke'));
    expect(api.callsTo('/api/keys/legacy', 'DELETE')).toHaveLength(1);
    expect(native).not.toHaveBeenCalled();
  });
});

describe('Settings > Backups delete', () => {
  it('names the backup, and the button is busy while the DELETE runs', async () => {
    const native = vi.spyOn(window, 'confirm');
    const held = gate({ status: 'deleted' });
    const id = '20261128-060000';
    const { container, api } = await renderPage('/settings', { overrides: { [`DELETE /api/backup/${id}`]: held.handler } });
    const del = button(container, 'Delete backup from 2026-11-28 06:00');
    await press(del);
    await press(button(dialogNamed('Delete the backup from 2026-11-28 06:00?'), 'Delete'));
    expect(buttonState(del)).toBe('busy');
    expect(del.textContent).toBe('Deleting…');
    held.release();
    await settle(api);
    expect(api.callsTo(`/api/backup/${id}`, 'DELETE')).toHaveLength(1);
    expect(native).not.toHaveBeenCalled();
  });

});

describe('Settings > Stack rollback', () => {
  it('asks, then sends one rollback while it runs', async () => {
    const held = gate({ service: 'prometheus', image: 'prom/prometheus:v3.14.0', image_id: 'sha256:cccccccccccc3333', verified: true });
    const { container, api } = await renderPage('/settings', { overrides: { 'POST /api/stack/rollback/prometheus': held.handler } });
    const rb = button(container, 'Roll back prometheus');
    await press(rb);
    await press(button(dialogNamed('Roll back prometheus?'), 'Roll back'));
    expect(buttonState(rb)).toBe('busy');
    held.release();
    await settle(api);
    expect(api.callsTo('/api/stack/rollback/prometheus', 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/prometheus rolled back to prom\/prometheus:v3\.14\.0/);
  });
});

describe('Expose > API Keys dialogs', () => {
  const openCreate = async (opts) => {
    const view = await renderPage('/expose', opts);
    await click(view.api, button(view.container, '+ Create New Key'));
    return { ...view, dialog: dialogNamed('Create New API Key') };
  };

  it('the create dialog is a labelled modal: fields have labels, Escape closes, a backdrop click does not', async () => {
    const { dialog } = await openCreate();
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(within(dialog).getByLabelText('Key Name').tagName).toBe('INPUT');
    expect(within(dialog).getByLabelText('Scope').tagName).toBe('SELECT');
    expect(document.activeElement).toBe(within(dialog).getByLabelText('Key Name'));
    fireEvent.mouseDown(dialog.parentElement);
    expect(dialogNamed('Create New API Key')).toBe(dialog);
    await act(async () => { fireEvent.keyDown(dialog, { key: 'Escape' }); });
    expect(within(document.body).queryByRole('dialog')).toBeNull();
  });

  it('the token dialog survives Escape, and a failed copy says so', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => false);
    const { dialog, api } = await openCreate();
    await act(async () => { fireEvent.change(within(dialog).getByLabelText('Key Name'), { target: { value: 'bot' } }); });
    await click(api, button(dialog, 'Generate Key'));
    const token = dialogNamed('⚠ Save Your Token');
    await act(async () => { fireEvent.keyDown(token, { key: 'Escape' }); });
    expect(dialogNamed('⚠ Save Your Token')).toBe(token);
    await click(api, button(token, 'Copy Token'));
    expect(document.execCommand).toHaveBeenCalledWith('copy');
    expect(within(token).getByRole('alert').textContent).toMatch(/Could not copy/);
    expect(within(token).queryByRole('button', { name: '✓ Copied' })).toBeNull();
  });

  it('copies the token over plain HTTP with the fallback', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => true);
    const { dialog, api } = await openCreate();
    await act(async () => { fireEvent.change(within(dialog).getByLabelText('Key Name'), { target: { value: 'bot' } }); });
    await click(api, button(dialog, 'Generate Key'));
    await click(api, button(dialogNamed('⚠ Save Your Token'), 'Copy Token'));
    expect(button(dialogNamed('⚠ Save Your Token'), '✓ Copied')).toBeTruthy();
  });

  it('Generate sends one request for a double click', async () => {
    const { dialog, api } = await openCreate();
    await act(async () => { fireEvent.change(within(dialog).getByLabelText('Key Name'), { target: { value: 'bot' } }); });
    const gen = button(dialog, 'Generate Key');
    await act(async () => { fireEvent.click(gen); fireEvent.click(gen); });
    await settle(api);
    expect(api.callsTo('/api/keys/generate', 'POST')).toHaveLength(1);
  });

  it('asks in the page before revoking', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/expose');
    const revoke = within(container).getAllByRole('button', { name: /^Revoke API key / })[0];
    const name = revoke.getAttribute('aria-label').replace('Revoke API key ', '');
    await click(api, revoke);
    await click(api, button(dialogNamed(`Revoke API key "${name}"?`), 'Cancel'));
    expect(api.callsTo(`/api/keys/${name}`, 'DELETE')).toHaveLength(0);
    expect(native).not.toHaveBeenCalled();
  });
});

describe('Resources > Models', () => {
  it('a refused restart shows the readable detail in a notice, not an alert', async () => {
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const detail = [{ loc: ['body', 'service'], msg: 'belongs to another loadout' }];
    const overrides = {};
    for (const svc of ['vllm-pair-a', 'vllm-pair-b', 'vllm-4gpu']) {
      overrides[`POST /api/services/${svc}/stop`] = () => reply(409, { detail });
    }
    const { container, api } = await renderPage('/resources?tab=models', { overrides });
    const restart = within(container).getAllByRole('button', { name: 'Restart Service' })[0];
    const svc = restart.getAttribute('title').replace('Restart ', '');
    await click(api, restart);
    await click(api, button(dialogNamed(`Restart ${svc}?`), 'Restart'));
    // #288 shows it next to the slots (role="alert"), where it stays.
    expect(pageText(container)).toContain(`Restart of ${svc} failed: stop failed: service: belongs to another loadout`);
    expect(alert).not.toHaveBeenCalled();
  });

  it('labels the download fields and the Hugging Face search', async () => {
    const { container, api } = await renderPage('/resources?tab=models');
    expect(within(container).getByLabelText('Repo ID').tagName).toBe('INPUT');
    expect(within(container).getByLabelText('Save as').tagName).toBe('INPUT');
    await click(api, within(container).getByRole('tab', { name: 'Browse Hugging Face' }));
    expect(within(container).getByRole('textbox', { name: 'Search Hugging Face' })).toBeTruthy();
  });
});

describe('Resources > Storage collections', () => {
  // Opening the detail itself is not checked here: on main the Resources page
  // resets ?detail= straight away; #346 (#287) fixes that.
  it('each clickable row has a real button for keyboard and screen-reader users', async () => {
    const { container } = await renderPage('/resources?tab=storage');
    const rows = [...container.querySelectorAll('.collection-row')];
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      const name = row.querySelector('td').textContent;
      const open = within(row).getByRole('button', { name: `Open ${name}` });
      expect(open.getAttribute('type')).toBe('button');
    }
  });
});

describe('Loadout > custom loadout delete', () => {
  it('asks in the page and shows a refused delete as a notice', async () => {
    const native = vi.spyOn(window, 'confirm');
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'DELETE /loadouts/my-coder-pair': () => reply(409, { detail: 'in use' }) },
    });
    const del = within(container).getAllByRole('button', { name: 'Delete' })
      .find((b) => b.closest('.profile-custom-actions') && !b.disabled);
    await click(api, del);
    await click(api, button(dialogNamed('Delete custom loadout "my-coder-pair"?'), 'Delete'));
    expect(api.callsTo('/loadouts/my-coder-pair', 'DELETE')).toHaveLength(1);
    expect(notices().some((n) => /^Could not delete: .*in use/.test(n))).toBe(true);
    expect(native).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
  });
});

describe('Loadout assistant double clicks', () => {
  it('Test and Save in the config editor send one request each', async () => {
    const { container, api } = await renderPage('/loadout');
    await click(api, button(container, 'Configs'));
    await act(async () => { fireEvent.change(within(container).getByLabelText('Edit config'), { target: { value: 'claude' } }); });
    await settle(api);
    const editor = within(container.querySelector('.la-settings'));
    const test = editor.getByRole('button', { name: 'Test' });
    await act(async () => { fireEvent.click(test); fireEvent.click(test); });
    await settle(api);
    expect(api.callsTo('/api/assistant/configs/claude/test', 'POST')).toHaveLength(1);
    const save = editor.getByRole('button', { name: 'Save' });
    await act(async () => { fireEvent.click(save); fireEvent.click(save); });
    await settle(api);
    expect(api.callsTo('/api/assistant/configs/claude', 'PUT')).toHaveLength(1);
  });

  it('a proposal\'s Confirm runs once for a double click', async () => {
    const { container, api } = await renderPage('/loadout');
    await act(async () => {
      fireEvent.change(within(container).getByPlaceholderText(/Ask about or change loadouts/), { target: { value: 'switch to pair a' } });
    });
    await click(api, button(container, 'Send'));
    const yes = button(container, 'Confirm');
    await act(async () => { fireEvent.click(yes); fireEvent.click(yes); });
    await settle(api);
    expect(api.callsTo('/api/assistant/confirm', 'POST')).toHaveLength(1);
  });
});

describe('Text LoRA dataset picker', () => {
  it('each file is a button, and a validation error detail is readable', async () => {
    const { TextLoRAWorkflow } = await import('../../src/components/TextLoRAWorkflow');
    const { AppProvider } = await import('../../src/context/AppContext');
    const { createMockApi } = await import('../../tools/mock-api/index.js');
    const api = createMockApi({
      overrides: { 'GET /api/storage/preview': () => reply(422, { detail: [{ loc: ['query', 'n'], msg: 'too large' }] }) },
    });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    const { container } = render(<AppProvider><TextLoRAWorkflow onBack={() => {}} /></AppProvider>);
    await settle(api);
    const pick = within(container).getByRole('button', { name: 'train.jsonl' });
    expect(pick.getAttribute('aria-pressed')).toBe('false');
    await click(api, pick);
    expect(pick.getAttribute('aria-pressed')).toBe('true');
    expect(within(container).getByRole('alert').textContent).toBe('Failed to load preview: n: too large');
  });
});
