// A Refresh or Retry button must not throw a keyboard user back to the top of the
// page: a disabled button loses the focus, so while it loads it is aria-disabled
// and does nothing. jsdom keeps the focus on a disabled button, so these also
// check `disabled` itself.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { RefreshButton } from '../../src/components/RefreshButton';
import { reply, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { style } from '../cssRules.mjs';
import { renderPage, settle } from './helpers.jsx';

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

// Two clicks before React has rendered the first one's state.
const twice = (el) => act(async () => { el.click(); el.click(); });

const expectBusy = (el) => {
  expect(el.getAttribute('aria-disabled')).toBe('true');
  expect(el.disabled).toBe(false);
  expect(document.activeElement).toBe(el);
};
const expectIdle = (el) => {
  expect(el.hasAttribute('aria-disabled')).toBe(false);
  expect(el.disabled).toBe(false);
  expect(document.activeElement).toBe(el);
};

describe('RefreshButton', () => {
  it.each([
    [false, 'Refresh', 'Refreshing…'],
    [true, 'Retry', 'Retrying…'],
  ])('keeps the focus and ignores clicks while it loads (retry: %s)', async (retry, idle, busy) => {
    const load = deferred();
    const onClick = vi.fn(() => load.promise);
    const props = { onClick, retry, what: 'things' };
    const { rerender } = render(<RefreshButton {...props} />);
    const button = screen.getByRole('button', { name: `${idle} things` });
    button.focus();

    await twice(button);
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(<RefreshButton {...props} refreshing />);
    expect(button.textContent).toBe(busy);
    expectBusy(button);
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);

    await act(async () => { load.resolve(); });
    rerender(<RefreshButton {...props} />);
    expect(button.textContent).toBe(idle);
    expectIdle(button);
    await act(async () => { fireEvent.click(button); });
    expect(onClick).toHaveBeenCalledTimes(2);
  });

  it('does nothing while another action has it disabled, and stays focusable', () => {
    const onClick = vi.fn();
    render(<RefreshButton onClick={onClick} disabled />);
    const button = screen.getByRole('button', { name: 'Refresh' });
    button.focus();
    fireEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
    expectBusy(button);
  });
});

// Opens `route`, then holds every later answer of `endpoint` until release().
async function openHeld(route, endpoint, answer, overrides = {}) {
  const held = { wait: null };
  const view = await renderPage(route, {
    overrides: {
      ...overrides,
      [endpoint]: (req) => (held.wait ? held.wait.promise.then(() => answer(req)) : answer(req)),
    },
  });
  return Object.assign(view, {
    hold: () => { held.wait = deferred(); },
    release: async () => {
      held.wait.resolve();
      held.wait = null;
      await settle(view.api);
    },
  });
}

// Without `disabled` the browser no longer greys a button out by itself.
it.each([
  ['components/Btn.css', '.btn'],
  ['components/OperationsPanel.css', '.btn-action'],
  ['components/BackupsSection.css', '.retry-btn'],
  ['components/BackupsSection.css', '.delete-btn'],
  ['components/StackManagementSection.css', '.rollback-btn'],
])('%s: a button that does nothing for now looks it', (file, button) => {
  const busy = style(file, `${button}[aria-disabled="true"]`, '1280');
  expect(Number(busy.opacity)).toBeLessThan(1);
  expect(busy.cursor).toBe('not-allowed');
});

describe('Refresh and Retry on the pages', () => {
  it.each([
    ['Operations', '/operations', 'GET /api/operations/health', d.opsHealth, 'Refresh', 'Refreshing...'],
    ['Admin', '/admin', 'GET /api/admin/users', d.adminUsers, 'Refresh admin data', 'Refreshing…'],
    ['Storage', '/resources?tab=storage', 'GET /api/storage/summary', d.storageSummary, 'Refresh storage', 'Refreshing…'],
  ])('%s: focus stays, and a second click sends no request', async (_page, route, endpoint, data, name, busy) => {
    const t = await openHeld(route, endpoint, () => data());
    const [method, path] = endpoint.split(' ');
    const button = screen.getByRole('button', { name });
    button.focus();
    const before = t.api.callsTo(path, method).length;

    t.hold();
    await twice(button);
    await settle(t.api, { held: 1 });
    expect(button.textContent).toBe(busy);
    expect(button.getAttribute('aria-busy')).toBe('true');
    expectBusy(button);
    await act(async () => { fireEvent.click(button); });
    await settle(t.api, { held: 1 });
    expect(t.api.callsTo(path, method)).toHaveLength(before + 1);

    await t.release();
    expectIdle(button);
  });

  it('Storage: Retry keeps the focus, and a second click sends no request', async () => {
    let down = true;
    const t = await openHeld('/resources?tab=storage', 'GET /api/storage/summary',
      () => (down ? reply(500, { detail: 'backend down' }) : d.storageSummary()));
    const button = screen.getByRole('button', { name: 'Retry storage' });
    button.focus();
    const before = t.api.callsTo('/api/storage/summary').length;

    down = false;
    t.hold();
    await twice(button);
    await settle(t.api, { held: 1 });
    expect(button.textContent).toBe('Retrying…');
    expectBusy(button);
    await act(async () => { fireEvent.click(button); });
    await settle(t.api, { held: 1 });
    expect(t.api.callsTo('/api/storage/summary')).toHaveLength(before + 1);

    await t.release();
    expect(button.textContent).toBe('Refresh');
    expectIdle(button);
  });

  it('Settings > Backups: Retry keeps the focus while the backup runs and starts no second one', async () => {
    const t = await openHeld('/settings', 'POST /api/backup/run', () => sse(['✓ Backup complete']));
    const section = t.container.querySelector('.backups-section');
    const button = within(section).getByRole('button', { name: 'Retry' });
    button.focus();
    t.hold();
    await act(async () => { fireEvent.click(button); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Run backup' })); });
    await settle(t.api, { held: 1 });
    expectBusy(button);

    await act(async () => { fireEvent.click(button); });
    await settle(t.api, { held: 1 });
    expect(screen.queryByRole('button', { name: 'Run backup' })).toBeNull();
    expect(t.api.callsTo('/api/backup/run', 'POST')).toHaveLength(1);

    await t.release();
    expectIdle(button);
  });
});
