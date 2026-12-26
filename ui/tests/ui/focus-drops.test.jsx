// Actions that take the pressed control off the page must not drop the keyboard
// focus to <body>: the configuration editor, the setup wizard's steps and a
// storage item. Never on page load, and not once the user has moved elsewhere.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked } from './dialogHelpers.jsx';
import { error, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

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

describe('Setup wizard: buttons that go away', () => {
  const STATUS = 'GET /api/setup/status';
  const incomplete = () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' });
  const boom = () => error(500, 'boom');
  const open = async (step, overrides = {}, data = {}) => {
    sessionStorage.setItem('setup_step', String(step));
    sessionStorage.setItem('setup_data', JSON.stringify(data));
    const view = await renderPage('/setup', { overrides: { [STATUS]: incomplete, ...overrides } });
    return { ...view, q: within(view.container) };
  };
  const onHeading = (heading) => {
    expect(document.activeElement.tagName).toBe('H2');
    expect(document.activeElement.textContent).toMatch(heading);
  };

  it.each([
    ['Hardware: Retry', 0, /^Retry$/, /^Step 1/, { 'POST /api/setup/probe': boom }],
    ['Secrets: Retry', 2, /^Retry$/, /^Step 3/, { 'POST /api/setup/generate-secrets': boom }],
    ['Network: Continue', 3, /^Continue/, /^Step 4/, {}],
    ['Provision: Retry pull', 4, /^Retry pull$/, /^Step 5/,
      { 'POST /api/setup/provision': () => sse(['\u2717 1 of 12 stacks failed to pull: compose.inference.yml']) }],
    ['Provision: Pull again', 4, /^Pull again$/, /^Step 5/, {}],
    ['Validate: Re-run after a failure', 5, /^Re-run checks$/, /^Step 6/,
      { 'POST /api/setup/validate': () => sse(['\u2717 Validation failed: 1 of 5 checks failed']) }],
    ['Validate: Re-run after a pass', 5, /^Re-run checks$/, /^Step 6/, {}],
  ])('%s keeps the focus in the step', async (_, step, button, heading, overrides) => {
    const { api, q } = await open(step, overrides);
    expect(document.activeElement).toBe(document.body);
    await click(api, q.getByRole('button', { name: button }));
    onHeading(heading);
  });

  it('Network: Continue follows to the result, unless the focus has left the step', async () => {
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    const moved = await open(3, {
      'POST /api/setup/network': async () => { await held; return { caddy_enabled: true, wireguard_pubkey: 'key' }; },
    });
    const back = moved.q.getByRole('button', { name: /Back: Secrets/ });
    await act(async () => { fireEvent.click(moved.q.getByRole('button', { name: /^Continue/ })); });
    back.focus();
    await act(async () => { release(); });
    await settle(moved.api);
    expect(moved.q.getByRole('button', { name: /Next: Provision/ })).toBeTruthy();
    expect(document.activeElement).toBe(back);
    moved.unmount();

    const stayed = await open(3);
    await click(stayed.api, stayed.q.getByRole('button', { name: /^Continue/ }));
    onHeading(/^Step 4/);
  });

  it('Complete: Retry keeps the focus on the heading', async () => {
    let down = true;
    const { api, q } = await open(6, { 'POST /api/setup/complete': () => (down ? boom() : { status: 'complete' }) });
    expect(document.activeElement).toBe(document.body);
    down = false;
    await click(api, q.getByRole('button', { name: /^Retry$/ }));
    onHeading(/Setup is complete/);
  });

  it('Complete: starting the chosen loadout ends on its section, not on load', async () => {
    let active = 'inference-pair-a';
    const overrides = {
      'GET /status': () => ({ ...d.status(), active_profile: active }),
      'POST /activate/inference-pair-a': () => { active = 'inference-pair-a'; return { status: 'activated' }; },
    };
    const data = { profile: 'inference-pair-a' };
    const already = await open(6, overrides, data);
    expect(already.q.queryByRole('button', { name: /^Start/ })).toBeNull();
    expect(document.activeElement).toBe(document.body);
    already.unmount();

    active = null;
    const { api, q } = await open(6, overrides, data);
    await click(api, q.getByRole('button', { name: 'Start inference-pair-a' }));
    await confirmIfAsked(api);
    expect(q.queryByRole('button', { name: /^Start/ })).toBeNull();
    expect(document.activeElement.textContent).toBe('Loadout');
  });

  it('status error: Retry ends on the step, or on the new Retry', async () => {
    let down = true;
    const { api, container } = await renderPage('/setup', {
      overrides: { [STATUS]: () => (down ? boom() : incomplete()) },
    });
    const q = within(container);
    const retry = () => q.getByRole('button', { name: 'Retry' });
    expect(document.activeElement).toBe(document.body);
    await click(api, retry());
    expect(document.activeElement).toBe(retry());
    down = false;
    await click(api, retry());
    onHeading(/^Step 1/);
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
