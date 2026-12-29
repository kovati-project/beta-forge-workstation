// The Loadout page says how its actions ended: why a loadout switch failed (as the
// Dashboard does), and a custom loadout's Delete is sent once, keeps the focus
// while it runs and leaves it somewhere sensible.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, notices, openDialog } from './dialogHelpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
// The next /status poll (at most 3 s away).
const nextPoll = async (api) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
  await settle(api);
};
// An answer the test gives later: the request stays in flight until release().
function gate() {
  let release;
  const promise = new Promise((resolve) => { release = resolve; });
  return { handler: () => promise, release };
}
const card = (container, name) => [...container.querySelectorAll('.profile-card')]
  .find((c) => c.querySelector('.profile-name')?.textContent.startsWith(name)) ?? null;
const cardButton = (container, name, button) => within(card(container, name)).getByRole('button', { name: button });

// /status with the fields in `now` over the default answer; a test changes them.
function statusOf(initial = {}) {
  const now = { ...initial };
  return { now, handler: (req) => ({ ...d.status({ now: req.now }), ...now }) };
}

const FAILED = "Switch to 'my-coder-pair' failed: vllm-huihui-coder did not become healthy. "
  + "'inference-4gpu' is running again; see the loadout-manager log";
const failures = (container) => [...container.querySelectorAll('.loadout-error')];

async function activate(api, container, name) {
  await click(api, cardButton(container, name, 'Activate'));
  await answer(api, 'Switch');
}

describe('Loadout page: a failed switch', () => {
  it('says why once the switch has ended, as the Dashboard does', async () => {
    fakePollTimers();
    const status = statusOf();
    const { container, api } = await renderPage('/loadout', { overrides: { 'GET /status': status.handler } });
    expect(failures(container)).toHaveLength(0);

    await activate(api, container, 'my-coder-pair');
    status.now.switching = true;
    await nextPoll(api);
    expect(container.querySelector('.switching-banner')).not.toBeNull();
    expect(failures(container)).toHaveLength(0);

    Object.assign(status.now, { switching: false, last_error: FAILED, last_error_at: 100 });
    await nextPoll(api);
    expect(container.querySelector('.switching-banner')).toBeNull();
    expect(failures(container).map((e) => [e.textContent, e.getAttribute('role')]))
      .toEqual([[`⚠ ${FAILED}`, 'alert']]);
    // Once on the page: neither a notice nor another alert repeats it.
    expect(notices()).toEqual([]);
    expect(within(container).getAllByRole('alert')).toHaveLength(1);

    // The app opened afresh: the failure is there already, so no alert.
    const dashboard = await renderPage('/dashboard', { overrides: { 'GET /status': status.handler } });
    expect(failures(dashboard.container).map((e) => e.outerHTML))
      .toEqual([`<div class="loadout-error">⚠ ${FAILED}</div>`]);
  });

  it('does not show the previous failure during a new switch, before /status reports it', async () => {
    fakePollTimers();
    const status = statusOf({ last_error: FAILED });
    const { container, api } = await renderPage('/loadout', { overrides: { 'GET /status': status.handler } });
    expect(failures(container)).toHaveLength(1);

    // /status still answers switching false with the old error: a poll from before the POST.
    await activate(api, container, 'my-coder-pair');
    expect(container.querySelector('.switching-banner')).not.toBeNull();
    expect(failures(container)).toHaveLength(0);

    Object.assign(status.now, { switching: true, last_error: null });
    await nextPoll(api);
    status.now.switching = false;
    await nextPoll(api);
    expect(container.querySelector('.switching-banner')).toBeNull();
    expect(failures(container)).toHaveLength(0);
  });

  it('leaves an older failure where it is when an activation is refused, so it is not read out again', async () => {
    const status = statusOf({ last_error: FAILED, last_error_at: 100 });
    const { container, api } = await renderPage('/loadout', {
      overrides: {
        'GET /status': status.handler,
        'POST /activate/my-coder-pair': () => error(409, 'Not enough free VRAM'),
      },
    });
    const [shown] = failures(container);

    await activate(api, container, 'my-coder-pair');
    expect(notices()).toEqual(['Failed to activate loadout: Not enough free VRAM']);
    expect(failures(container)).toHaveLength(1);
    expect(failures(container)[0]).toBe(shown);
    // Only the notice is new; what was there when the page opened has no role.
    expect(shown.getAttribute('role')).toBeNull();
  });

  // The Dashboard banner says only "unavailable" then; the page does the same.
  it('drops it, as the Dashboard does, while /status fails and no loadout is active', async () => {
    fakePollTimers();
    let down = false;
    const status = statusOf({ active_profile: null, running_services: [], last_error: FAILED });
    const overrides = { 'GET /status': (req) => (down ? error(503, 'Docker is not reachable') : status.handler(req)) };
    for (const route of ['/loadout', '/dashboard']) {
      down = false;
      const { container, api, unmount } = await renderPage(route, { overrides });
      expect(failures(container), route).toHaveLength(1);
      down = true;
      await nextPoll(api);
      expect(failures(container), route).toHaveLength(0);
      unmount();
    }
  });
});

describe('Loadout page: deleting a custom loadout', () => {
  const NAME = 'my-coder-pair';
  // GET /loadouts without the loadout once `gone` is set.
  function loadoutList() {
    const list = { gone: false, held: null };
    list.handler = async () => {
      await list.held?.handler();
      const all = d.loadouts();
      if (list.gone) delete all[NAME];
      return all;
    };
    return list;
  }

  async function startDelete(del) {
    const list = loadoutList();
    const view = await renderPage('/loadout', {
      overrides: { 'GET /loadouts': list.handler, [`DELETE /loadouts/${NAME}`]: del },
    });
    const button = () => cardButton(view.container, NAME, /^(Delete|Deleting…)$/);
    const sent = () => view.api.callsTo(`/loadouts/${NAME}`, 'DELETE').length;
    button().focus();
    return { ...view, list, button, sent };
  }
  const confirmDelete = async (api, opts) => {
    const dialog = openDialog(`Delete custom loadout "${NAME}"?`);
    await click(api, within(dialog).getByRole('button', { name: 'Delete' }), opts);
  };
  const expectBusy = ({ api, button, sent }) => async () => {
    expect(button().textContent).toBe('Deleting…');
    expect(buttonState(button())).toBe('busy');
    expect(button().getAttribute('aria-busy')).toBe('true');
    expect(document.activeElement).toBe(button());
    await click(api, button(), { held: 1 });
    expect(openDialog()).toBeNull();
    expect(sent()).toBe(1);
  };

  it('sends one DELETE, stays busy with the focus until the new list is here, then focuses the page', async () => {
    const del = gate();
    const view = await startDelete(del.handler);
    const { container, api, list, button } = view;
    await click(api, button());
    await confirmDelete(api, { held: 1 });
    await expectBusy(view)();

    // Deleted, but the list without it has not arrived: still nothing to press.
    list.gone = true;
    list.held = gate();
    await act(async () => { del.release({ name: NAME, deleted: true }); });
    await settle(api, { held: 1 });
    await expectBusy(view)();

    await act(async () => { list.held.release(); });
    await settle(api);
    expect(card(container, NAME)).toBeNull();
    expect(document.activeElement).toBe(document.getElementById('main-content'));
    expect(notices()).toEqual([]);
  });

  it('says why a delete failed, keeps the focus on Delete and can send it again', async () => {
    const del = gate();
    const view = await startDelete(del.handler);
    const { api, button, sent } = view;
    await click(api, button());
    await confirmDelete(api, { held: 1 });
    expect(buttonState(button())).toBe('busy');
    await act(async () => { del.release(error(500, 'the loadout file is not writable')); });
    await settle(api);

    expect(notices()).toEqual(['Could not delete: the loadout file is not writable']);
    expect(button().textContent).toBe('Delete');
    expect(buttonState(button())).toBe('ready');
    expect(document.activeElement).toBe(button());

    await click(api, button());
    expect(openDialog(`Delete custom loadout "${NAME}"?`)).not.toBeNull();
    expect(sent()).toBe(1);
  });
});
