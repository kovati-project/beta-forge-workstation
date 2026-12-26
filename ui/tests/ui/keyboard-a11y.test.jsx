// Keyboard and screen-reader audit (ui-a11y): tab sets are ARIA tablists, focus
// does not fall to <body> when a dialog's opener goes away, unlabelled fields
// have names, the Help task cards act like buttons, and every removed focus
// outline is replaced.
import { useState } from 'react';
import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Modal } from '../../src/components/Modal';
import { TabList, TabPanel } from '../../src/components/TabList';
import { pageText, renderPage, settle } from './helpers.jsx';
import { vectorCollections } from '../../tools/mock-api/data.js';
import { reply } from '../../tools/mock-api/index.js';
import { OPENER_WATCH_MS } from '../../src/utils/focus';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const key = async (api, el, k) => {
  await act(async () => { fireEvent.keyDown(el, { key: k }); });
  await settle(api);
};

afterEach(() => { vi.restoreAllMocks(); });

// What a tablist promises: one selected tab, the only one in the Tab order,
// controlling a panel that is labelled by it.
function expectTablist(list, selectedName) {
  const tabs = within(list).getAllByRole('tab');
  const selected = tabs.filter((t) => t.getAttribute('aria-selected') === 'true');
  expect(selected).toHaveLength(1);
  expect(selected[0].textContent).toMatch(selectedName);
  expect(tabs.map((t) => t.tabIndex)).toEqual(tabs.map((t) => (t === selected[0] ? 0 : -1)));
  const panel = document.getElementById(selected[0].getAttribute('aria-controls'));
  expect(panel?.getAttribute('role')).toBe('tabpanel');
  expect(panel.getAttribute('aria-labelledby')).toBe(selected[0].id);
  return { tabs, selected: selected[0], panel };
}

describe('TabList', () => {
  function Harness() {
    const [tab, setTab] = useState('a');
    return (
      <>
        <TabList idBase="t" label="Letters" active={tab} onChange={setTab}
                 tabs={[{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }, { id: 'c', label: 'C' }]} />
        <TabPanel idBase="t" id={tab}>panel {tab}</TabPanel>
      </>
    );
  }

  it('moves and selects with the arrow keys, Home and End, wrapping at the ends', () => {
    const { getByRole } = render(<Harness />);
    const list = getByRole('tablist', { name: 'Letters' });
    const tab = (name) => within(list).getByRole('tab', { name });
    const press = (k) => act(() => { fireEvent.keyDown(document.activeElement, { key: k }); });
    tab('A').focus();

    press('ArrowRight');
    expect(document.activeElement).toBe(tab('B'));
    expect(getByRole('tabpanel', { name: 'B' }).textContent).toBe('panel b');
    press('End');
    expect(document.activeElement).toBe(tab('C'));
    press('ArrowRight');
    expect(document.activeElement).toBe(tab('A'));
    press('ArrowLeft');
    expect(document.activeElement).toBe(tab('C'));
    press('Home');
    expect(document.activeElement).toBe(tab('A'));
    expectTablist(list, 'A');
  });

  it('takes the keys it uses from the page, and leaves browser shortcuts alone', () => {
    const { getByRole } = render(<Harness />);
    const a = within(getByRole('tablist', { name: 'Letters' })).getByRole('tab', { name: 'A' });
    a.focus();
    // Alt+Left is Back; Ctrl+Home, Meta+arrows belong to the browser too (review of #662).
    for (const init of [{ key: 'ArrowLeft', altKey: true }, { key: 'ArrowRight', altKey: true },
      { key: 'ArrowRight', metaKey: true }, { key: 'End', ctrlKey: true }, { key: 'Home', ctrlKey: true }]) {
      const ev = new KeyboardEvent('keydown', { ...init, bubbles: true, cancelable: true });
      act(() => { a.dispatchEvent(ev); });
      expect(ev.defaultPrevented, JSON.stringify(init)).toBe(false);
      expect(document.activeElement).toBe(a);
      expectTablist(getByRole('tablist'), 'A');
    }
    // A plain arrow is the tablist's, so the page does not scroll.
    const plain = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true });
    act(() => { a.dispatchEvent(plain); });
    expect(plain.defaultPrevented).toBe(true);
    expectTablist(getByRole('tablist'), 'B');
  });

  it('only the selected tab names a panel, and the panel is a Tab stop', () => {
    const { getByRole } = render(<Harness />);
    const tabs = within(getByRole('tablist')).getAllByRole('tab');
    expect(tabs.map((t) => t.hasAttribute('aria-controls'))).toEqual([true, false, false]);
    expect(getByRole('tabpanel').tabIndex).toBe(0);
  });
});

describe('page tab sets are tablists', () => {
  it('Admin: the selected tab is announced, and the arrow keys switch sections', async () => {
    const { container, api } = await renderPage('/admin');
    const list = within(container).getByRole('tablist', { name: 'Admin sections' });
    const { selected } = expectTablist(list, 'Overview');
    selected.focus();
    await key(api, selected, 'ArrowRight');
    const { panel } = expectTablist(list, /^Users/);
    expect(document.activeElement).toBe(within(list).getByRole('tab', { name: /^Users/ }));
    expect(within(panel).getByRole('heading', { name: 'User Management' })).toBeTruthy();
  });

  it('Operations: the same, with End going to Logs', async () => {
    const { container, api } = await renderPage('/operations');
    const list = within(container).getByRole('tablist', { name: 'Operations sections' });
    const { selected } = expectTablist(list, 'Health');
    selected.focus();
    await key(api, selected, 'End');
    expectTablist(list, 'Logs');
  });

  it('Resources: the tab follows ?tab=, and an arrow key changes it', async () => {
    const { container, api } = await renderPage('/resources?tab=vectors');
    const list = within(container).getByRole('tablist', { name: 'Resource types' });
    const { selected } = expectTablist(list, 'Vectors');
    selected.focus();
    await key(api, selected, 'ArrowRight');
    expectTablist(list, 'Storage');
    expect(window.location.hash).toMatch(/tab=storage/);
  });

  it('Resources > Models: Installed and Browse Hugging Face are a working tablist', async () => {
    const { container, api } = await renderPage('/resources');
    const list = within(container).getByRole('tablist', { name: 'Models' });
    const { selected } = expectTablist(list, 'Installed');
    selected.focus();
    await key(api, selected, 'ArrowRight');
    const { panel } = expectTablist(list, 'Browse Hugging Face');
    expect(within(panel).getByRole('textbox', { name: 'Search Hugging Face' })).toBeTruthy();
  });
});

describe('focus after a dialog whose opener goes away', () => {
  function Page({ removeOnClose = false }) {
    const [open, setOpen] = useState(false);
    const [opener, setOpener] = useState(true);
    return (
      <main id="main-content" tabIndex={-1}>
        {opener && <button type="button" onClick={() => setOpen(true)}>Delete row</button>}
        <button type="button" onClick={() => setOpener(false)}>Remove opener</button>
        {open && (
          <Modal title="Delete?" onClose={() => { setOpen(false); if (removeOnClose) setOpener(false); }}>
            <button type="button">OK</button>
          </Modal>
        )}
      </main>
    );
  }
  const main = () => document.getElementById('main-content');

  it('goes back to the opener when it is still there', () => {
    const { getByRole } = render(<Page />);
    const opener = getByRole('button', { name: 'Delete row' });
    opener.focus();
    fireEvent.click(opener);
    act(() => { fireEvent.keyDown(getByRole('dialog'), { key: 'Escape' }); });
    expect(document.activeElement).toBe(opener);
  });

  it('goes to the main region when the opener was removed with the dialog', () => {
    const { getByRole } = render(<Page removeOnClose />);
    const opener = getByRole('button', { name: 'Delete row' });
    opener.focus();
    fireEvent.click(opener);
    act(() => { fireEvent.keyDown(getByRole('dialog'), { key: 'Escape' }); });
    expect(opener.isConnected).toBe(false);
    expect(document.activeElement).toBe(main());
  });

  it('goes to the main region when the opener is removed after the dialog closed', async () => {
    const { getByRole } = render(<Page />);
    const opener = getByRole('button', { name: 'Delete row' });
    opener.focus();
    fireEvent.click(opener);
    act(() => { fireEvent.keyDown(getByRole('dialog'), { key: 'Escape' }); });
    expect(document.activeElement).toBe(opener);
    // The confirmed request finishes and the list is read again without the row.
    await act(async () => { opener.remove(); await Promise.resolve(); });
    expect(document.activeElement).toBe(main());
  });

  it('leaves focus alone once the user has moved on', async () => {
    const { getByRole } = render(<Page />);
    const opener = getByRole('button', { name: 'Delete row' });
    opener.focus();
    fireEvent.click(opener);
    act(() => { fireEvent.keyDown(getByRole('dialog'), { key: 'Escape' }); });
    const other = getByRole('button', { name: 'Remove opener' });
    other.focus();
    await act(async () => { opener.remove(); await Promise.resolve(); });
    expect(document.activeElement).toBe(other);
  });

  it('Resources > Vectors: deleting a collection does not drop focus to the page body', async () => {
    let deleted = false;
    const { container, api } = await renderPage('/resources?tab=vectors', {
      overrides: {
        'GET /api/vectors/collections': () => (deleted
          ? { collections: vectorCollections().collections.filter((c) => c.name !== 'docs') }
          : vectorCollections()),
        'DELETE /api/vectors/collections/docs': () => { deleted = true; return { status: 'deleted', collection: 'docs' }; },
      },
    });
    const opener = within(container).getByRole('button', { name: 'Delete docs' });
    opener.focus();
    await click(api, opener);
    const dialog = within(document.body).getByRole('dialog', { name: 'Delete collection docs?' });
    await act(async () => {
      fireEvent.change(within(dialog).getByRole('textbox', { name: 'Collection name' }), { target: { value: 'docs' } });
    });
    await click(api, within(dialog).getByRole('button', { name: 'Delete' }));
    expect(within(container).queryByRole('button', { name: 'Delete docs' })).toBeNull();
    expect(document.activeElement).toBe(container.querySelector('#main-content'));
  });
});

describe('fields that had no name', () => {
  it('Loadout assistant: the message box', async () => {
    const { container } = await renderPage('/loadout');
    expect(within(container).getByRole('textbox', { name: 'Message to the loadout assistant' })).toBeTruthy();
  });

  it('Voice: the voice picker', async () => {
    const { container } = await renderPage('/voice');
    expect(within(container).getByRole('combobox', { name: 'Voice' })).toBeTruthy();
  });
});

describe('Help', () => {
  it('the section list says which section is shown', async () => {
    const { container, api } = await renderPage('/help');
    const nav = within(container).getByRole('navigation', { name: 'Help sections' });
    expect(within(nav).getByRole('button', { name: 'Common Tasks' }).getAttribute('aria-current')).toBe('page');
    await click(api, within(nav).getByRole('button', { name: 'Voice' }));
    expect(within(nav).getByRole('button', { name: 'Voice' }).getAttribute('aria-current')).toBe('page');
    expect(within(nav).getByRole('button', { name: 'Common Tasks' }).hasAttribute('aria-current')).toBe(false);
  });

  it('a task card opens on Space as well as Enter, like a button', async () => {
    const { container, api } = await renderPage('/help');
    const card = container.querySelector('.help-task-card');
    expect(card.getAttribute('role')).toBe('button');
    const before = pageText(container.querySelector('.help-content') || container);
    const space = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
    await act(async () => { card.dispatchEvent(space); });
    await settle(api);
    expect(space.defaultPrevented, 'Space must not scroll the page').toBe(true);
    expect(window.location.hash).not.toMatch(/#\/help\/?$/);
    expect(pageText(container.querySelector('.help-content') || container)).not.toBe(before);
  });
});

describe('focus after an Admin revoke (review of #662)', () => {
  // The Revoke button is disabled (useInFlight) while the confirmed request runs,
  // so it cannot take focus back when the dialog closes.
  async function revoke(overrides) {
    const view = await renderPage('/admin/keys', { overrides });
    const opener = within(view.container).getByRole('button', { name: 'Revoke API key ci-readonly' });
    opener.focus();
    await click(view.api, opener);
    const dialog = within(document.body).getByRole('dialog', { name: 'Revoke API key "ci-readonly"?' });
    await click(view.api, within(dialog).getByRole('button', { name: 'Revoke' }));
    return { ...view, opener };
  }

  it('a revoked key\'s row is gone: focus goes to the main region, not <body>', async () => {
    const { container, api, opener } = await revoke();
    expect(api.callsTo('/api/keys/ci-readonly', 'DELETE')).toHaveLength(1);
    expect(opener.isConnected).toBe(false);
    expect(document.activeElement.id).toBe('main-content');
    expect(document.activeElement).toBe(container.querySelector('#main-content'));
  });

  it('a failed revoke gives focus back to the Revoke button once it is enabled again', async () => {
    const { container, opener } = await revoke({ 'DELETE /api/keys/ci-readonly': () => reply(500, { detail: 'boom' }) });
    expect(pageText(container)).toMatch(/Revoke key failed/);
    expect(opener.isConnected).toBe(true);
    expect(opener.disabled).toBe(false);
    expect(document.activeElement).toBe(opener);
  });
});

describe('the focus watch ends when the user moves on', () => {
  function Page() {
    const [open, setOpen] = useState(false);
    return (
      <main id="main-content" tabIndex={-1}>
        <p>plain text</p>
        <button type="button" onClick={() => setOpen(true)}>Delete row</button>
        {open && <Modal title="Delete?" onClose={() => setOpen(false)}><button type="button">OK</button></Modal>}
      </main>
    );
  }
  const openAndClose = (getByRole) => {
    const opener = getByRole('button', { name: 'Delete row' });
    opener.focus();
    fireEvent.click(opener);
    act(() => { fireEvent.keyDown(getByRole('dialog'), { key: 'Escape' }); });
    expect(document.activeElement).toBe(opener);
    return opener;
  };

  it('a click on text that takes no focus ends it', async () => {
    const { getByRole, getByText } = render(<Page />);
    const opener = openAndClose(getByRole);
    fireEvent.pointerDown(getByText('plain text'));
    act(() => { opener.blur(); });
    await act(async () => { opener.remove(); await Promise.resolve(); });
    expect(document.activeElement).toBe(document.body);
  });

  it('ends after OPENER_WATCH_MS', async () => {
    vi.useFakeTimers();
    try {
      const { getByRole } = render(<Page />);
      const opener = openAndClose(getByRole);
      act(() => { vi.advanceTimersByTime(OPENER_WATCH_MS + 1); });
      await act(async () => { opener.remove(); await Promise.resolve(); });
      expect(document.activeElement).toBe(document.body);
    } finally {
      vi.useRealTimers();
    }
  });
});
