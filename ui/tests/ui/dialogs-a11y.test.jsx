// #286: the shared Modal (Escape, focus trap, labelled, no backdrop close), the
// confirm dialog and notices that replace window.confirm/alert, copy with a
// plain-HTTP fallback, in-flight guards, and the app's landmarks.
import { useState } from 'react';
import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Modal } from '../../src/components/Modal';
import { pageText, renderPage, settle } from './helpers.jsx';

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
});

describe('confirm dialog in place of window.confirm', () => {
  it('asks in the page, naming the secret, and does nothing on Cancel', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/settings');
    const row = [...container.querySelectorAll('tr')].find((tr) => tr.textContent.includes('POSTGRES_PASSWORD'));
    await click(api, within(row).getByRole('button', { name: 'Rotate' }));
    const dialog = within(document.body).getByRole('dialog', { name: 'Rotate POSTGRES_PASSWORD?' });
    expect(dialog.textContent).toMatch(/recreated/);
    await click(api, button(dialog, 'Cancel'));
    expect(within(document.body).queryByRole('dialog')).toBeNull();
    expect(api.callsTo('/api/secrets/POSTGRES_PASSWORD/rotate', 'POST')).toHaveLength(0);
    expect(native).not.toHaveBeenCalled();

    await click(api, within(row).getByRole('button', { name: 'Rotate' }));
    await click(api, button(within(document.body).getByRole('dialog'), 'Rotate'));
    expect(api.callsTo('/api/secrets/POSTGRES_PASSWORD/rotate', 'POST')).toHaveLength(1);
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
    expect(button(container, 'Re-embed docs')).toBeTruthy();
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
    await click(api, button(container, 'Copy vllm-4gpu URL'));
    expect(document.execCommand).toHaveBeenCalledWith('copy');
    expect(pageText(container)).toMatch(/✓ copied/);
  });

  it('says so when the copy fails instead of claiming success', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = vi.fn(() => false);
    const { container, api } = await renderPage('/expose');
    await click(api, button(container, 'Copy vllm-4gpu URL'));
    expect(pageText(container)).not.toMatch(/✓ copied/);
    expect(pageText(document.body)).toMatch(/Could not copy http:\/\/[^ ]+:8002\/v1/);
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
