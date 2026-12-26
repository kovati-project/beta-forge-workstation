// Actions that take the pressed control off the page must not drop the keyboard
// focus to <body>: the configuration editor, the setup wizard's steps and a
// storage item. Never on page load, and not once the user has moved elsewhere.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';

const click = async (api, el) => {
  el.focus();
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
// Resolves to false when the handler cancelled the key's own action.
const key = async (api, el, name) => {
  let notCancelled;
  await act(async () => { notCancelled = fireEvent.keyDown(el, { key: name }); });
  await settle(api);
  return notCancelled;
};

describe('Settings > Configuration: closing the editor', () => {
  // `held.wait` set: the next save waits for it.
  async function open() {
    const held = { wait: null };
    const view = await renderPage('/settings', {
      overrides: {
        'PATCH /api/config/WORKSTATION_HOST': async () => {
          await held.wait;
          return { status: 'updated', key: 'WORKSTATION_HOST', affects: [], services: [] };
        },
      },
    });
    const section = () => view.container.querySelector('.config-section');
    const row = (name) => within(section()).getByText(name).closest('tr');
    const editButton = (name) => row(name).querySelector('.edit-btn');
    const edit = async (name) => {
      await click(view.api, editButton(name));
      const field = within(section()).getByLabelText(`New value for ${name}`);
      expect(document.activeElement).toBe(field);
      return field;
    };
    const type = (field, value) => act(async () => { fireEvent.change(field, { target: { value } }); });
    return { ...view, held, section, editButton, edit, type };
  }

  it.each([
    ['Escape', (t, field) => key(t.api, field, 'Escape')],
    ['Cancel', (t) => click(t.api, within(t.section()).getByRole('button', { name: 'Cancel' }))],
  ])('with %s puts the focus on the row\'s Edit button', async (_, close) => {
    const t = await open();
    expect(document.activeElement).toBe(document.body);
    await close(t, await t.edit('WORKSTATION_HOST'));
    expect(document.activeElement).toBe(t.editButton('WORKSTATION_HOST'));
  });

  it('by saving with Enter does the same, unless the focus has moved on', async () => {
    const t = await open();
    let release;
    t.held.wait = new Promise((resolve) => { release = resolve; });
    let field = await t.edit('WORKSTATION_HOST');
    await t.type(field, 'box.local');
    await act(async () => { fireEvent.keyDown(field, { key: 'Enter' }); });
    const refresh = within(t.section()).getByRole('button', { name: 'Refresh configuration' });
    refresh.focus();
    await act(async () => { release(); });
    await settle(t.api);
    expect(t.section().querySelector('.config-input')).toBeNull();
    expect(document.activeElement).toBe(refresh);

    t.held.wait = null;
    field = await t.edit('WORKSTATION_HOST');
    await t.type(field, 'box2.local');
    await key(t.api, field, 'Enter');
    expect(document.activeElement).toBe(t.editButton('WORKSTATION_HOST'));
  });

  // In a browser the key press that opens the question would go on to click the
  // button the question has just focused (Cancel); jsdom only shows the cancelling.
  it('Enter that asks first cancels the key press, and ends on the Edit button', async () => {
    const t = await open();
    const field = await t.edit('HF_TOKEN');
    await t.type(field, 'hf_new');
    expect(await key(t.api, field, 'Enter')).toBe(false);
    await answer(t.api, 'Save');
    expect(t.api.callsTo('/api/config/HF_TOKEN', 'PATCH')).toHaveLength(1);
    expect(document.activeElement).toBe(t.editButton('HF_TOKEN'));
  });
});

describe('Setup wizard: Next and Back', () => {
  it('put the focus on the new step\'s heading, not on page load', async () => {
    const { container, api } = await renderPage('/setup', {
      overrides: {
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
      },
    });
    const q = within(container);
    expect(document.activeElement).toBe(document.body);
    for (const [button, heading] of [
      [/Next: Loadout/, /^Step 2/],
      [/Next: Secrets/, /^Step 3/],
      [/Back: Loadout/, /^Step 2/],
      [/Back: Hardware/, /^Step 1/],
    ]) {
      await click(api, q.getByRole('button', { name: button }));
      expect(document.activeElement.tagName).toBe('H2');
      expect(document.activeElement.textContent).toMatch(heading);
    }
  });
});

describe('Setup wizard: the last Next', () => {
  it('keeps the focus on the heading once setup is marked complete', async () => {
    sessionStorage.setItem('setup_step', '5');
    sessionStorage.setItem('setup_data', JSON.stringify({ validated: true }));
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    const { container, api } = await renderPage('/setup', {
      overrides: {
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
        'POST /api/setup/complete': async () => { await held; return { complete: true }; },
      },
    });
    const next = within(container).getByRole('button', { name: /Next: Complete/ });
    next.focus();
    await act(async () => { fireEvent.click(next); });
    await settle(api, { held: 1 });
    expect(document.activeElement.textContent).toMatch(/Finishing setup/);
    await act(async () => { release(); });
    await settle(api);
    expect(document.activeElement.tagName).toBe('H2');
    expect(document.activeElement.textContent).toMatch(/Setup is complete/);
  });
});

describe('Resources > Storage: opening an item and going back', () => {
  const back = (container) => within(container).getByRole('button', { name: '← Storage' });

  it('moves the focus to the item\'s name, then back to the button that opened it', async () => {
    const { container, api } = await renderPage('/resources?tab=storage');
    expect(document.activeElement).toBe(document.body);
    const buttons = within(container).getAllByRole('button', { name: /^Open / });
    const last = buttons[buttons.length - 1];
    const label = last.getAttribute('aria-label');
    await click(api, last);
    expect(document.activeElement.tagName).toBe('H2');
    expect(label).toBe(`Open ${document.activeElement.textContent}`);
    await click(api, back(container));
    expect(document.activeElement).toBe(within(container).getByRole('button', { name: label }));
  });

  it('leaves a page opened on an item alone, and Back from there finds the button', async () => {
    const { container, api } = await renderPage('/resources?tab=storage&detail=minio:datasets');
    expect(document.activeElement).toBe(document.body);
    await click(api, back(container));
    expect(document.activeElement).toBe(within(container).getByRole('button', { name: 'Open datasets' }));
  });

  it('leaves the focus where it is when it is elsewhere', async () => {
    const { container, api } = await renderPage('/resources?tab=storage');
    const tab = within(container).getByRole('tab', { name: 'Storage' });
    tab.focus();
    await act(async () => { window.location.hash = '#/resources?tab=storage&detail=minio:datasets'; });
    await settle(api);
    expect(container.querySelector('.storage-detail')).not.toBeNull();
    expect(document.activeElement).toBe(tab);
  });
});
