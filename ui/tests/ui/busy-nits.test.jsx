// Follow-ups to the "Busy:" notices (#544): the warning notice itself (stays,
// does not stack, has its own live region), the banners' roles, and the screens
// that send a profile switch, a stop, a secret rotation or a config save, which
// the backend now refuses with code "busy" too.
import { act, fireEvent, render, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DialogProvider } from '../../src/components/Dialogs';
import { INFO_MS, useDialogs } from '../../src/hooks/useDialogs';
import { busyText } from '../../src/utils/apiErrors';
import { confirmAssistantAction } from '../../src/utils/loadoutAPI';
import { setupAPI } from '../../src/utils/setupAPI';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, notices, typeInDialog } from './dialogHelpers.jsx';

const SWITCHING = 'Profile switch already in progress';
const ROTATING = 'a secret rotation is already in progress; retry when it finishes';
const refuse = (message) => () => reply(409, { detail: { message, code: 'busy' } });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const warnings = () => [...document.querySelectorAll('.notice-warning .notice-text')].map((n) => n.textContent);

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('a warning notice', () => {
  const show = () => {
    let notify;
    function Grab() {
      ({ notify } = useDialogs());
      return null;
    }
    render(<DialogProvider><Grab /></DialogProvider>);
    return (message, kind) => act(() => { notify(message, { kind }); });
  };

  it('stays until it is dismissed, while an info notice fades', () => {
    fakePollTimers();
    const say = show();
    say('saved', 'info');
    say('wait', 'warning');
    act(() => { vi.advanceTimersByTime(INFO_MS * 3); });
    expect(notices()).toEqual(['wait']);
    fireEvent.click(within(document.body).getByRole('button', { name: 'Dismiss notice' }));
    expect(notices()).toEqual([]);
  });

  it('replaces an identical one instead of stacking', () => {
    const say = show();
    say('Busy: a', 'warning');
    const first = document.querySelector('.notice-warning');
    say('Busy: b', 'warning');
    say('Busy: a', 'warning');
    expect(warnings()).toEqual(['Busy: b', 'Busy: a']);
    // a new element, so the live region announces it again
    expect(first.isConnected).toBe(false);
  });

  it('leaves repeated errors and infos as they are', () => {
    const say = show();
    say('x', 'error');
    say('x', 'error');
    say('y', 'info');
    say('y', 'info');
    expect(notices()).toEqual(['x', 'x', 'y', 'y']);
  });

  it('is in a polite region of its own, with no role that would announce it twice', () => {
    const say = show();
    say('wait', 'warning');
    const el = document.querySelector('.notice-warning');
    expect(el.getAttribute('role')).toBeNull();
    expect(el.parentElement.dataset.kind).toBe('warning');
    expect(el.parentElement.getAttribute('aria-live')).toBe('polite');
    expect(document.querySelector('[data-kind="info"]').textContent).toBe('');
  });
});

describe('a switch, stop, rotation or save refused as busy', () => {
  const expectWarning = (text) => {
    expect(warnings()).toEqual([`Busy: ${text}`]);
    expect(document.querySelector('.notice-error')).toBeNull();
  };

  it('is a warning for Activate', async () => {
    const mock = createMockApi();
    const api = {
      get calls() { return mock.calls; },
      get inflight() { return mock.inflight; },
      fetch: async (url, init) => (init?.method === 'POST' && String(url).startsWith('/activate/')
        ? Response.json({ detail: { message: SWITCHING, code: 'busy' } }, { status: 409 })
        : mock.fetch(url, init)),
    };
    const { container } = await renderPage('/loadout', { api });
    const activate = [...container.querySelectorAll('.profile-grid button')]
      .find((b) => !b.disabled && /activate/i.test(b.textContent));
    await click(api, activate);
    await confirmIfAsked(api);
    expectWarning(SWITCHING);
  });

  it('is a warning for Stop all', async () => {
    const { container, api } = await renderPage('/', {
      overrides: { 'POST /stop': refuse('Profile switch in progress') },
    });
    await click(api, within(container).getByRole('button', { name: /stop all/i }));
    await confirmIfAsked(api);
    expectWarning('Profile switch in progress');
  });

  it('is amber for a secret rotation', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate': refuse(ROTATING) },
    });
    const rotate = within(container).getAllByRole('button', { name: 'Rotate' }).find((b) => !b.disabled);
    await click(api, rotate);
    await confirmIfAsked(api);
    const section = container.querySelector('.secrets-section');
    expect(section.querySelector('[role="status"] .warning-banner').textContent).toBe(`Busy: ${ROTATING}`);
    expect(section.querySelector('.error-banner')).toBeNull();
  });

  it('is amber for Rotate All', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/secrets/rotate-all': refuse(ROTATING) },
    });
    await click(api, within(container).getByRole('button', { name: 'Rotate All Secrets' }));
    await typeInDialog('rotate all');
    await confirmIfAsked(api);
    expect(container.querySelector('.secrets-section .warning-banner').textContent).toBe(`Busy: ${ROTATING}`);
  });

  it('is amber for a config save', async () => {
    const message = 'a profile switch is in progress; retry when it finishes';
    const { container, api } = await renderPage('/settings', {
      overrides: { 'PATCH /api/config/HF_TOKEN': refuse(message) },
    });
    const section = () => container.querySelector('.config-section');
    await click(api, within(section()).getAllByRole('button', { name: /edit|set/i })[0]);
    const input = section().querySelector('input');
    fireEvent.change(input, { target: { value: 'fake-value' } });
    await click(api, within(section()).getByRole('button', { name: /save/i }));
    await confirmIfAsked(api);
    expect(section().querySelector('.warning-banner[role="status"]').textContent).toBe(`Busy: ${message}`);
    expect(section().querySelector('.error-banner')).toBeNull();
  });

  it('is amber for a config save that a secret rotation keeps out', async () => {
    const message = 'A secret rotation is in progress; retry when it finishes';
    const { container, api } = await renderPage('/settings', {
      overrides: { 'PATCH /api/config/HF_TOKEN': refuse(message) },
    });
    const section = () => container.querySelector('.config-section');
    await click(api, within(section()).getAllByRole('button', { name: /edit|set/i })[0]);
    fireEvent.change(section().querySelector('input'), { target: { value: 'fake-value' } });
    await click(api, within(section()).getByRole('button', { name: /save/i }));
    await confirmIfAsked(api);
    expect(section().querySelector('.warning-banner[role="status"]').textContent).toBe(`Busy: ${message}`);
    expect(section().querySelector('.error-banner')).toBeNull();
  });

  it('is amber for a rollback that a secret rotation keeps out', async () => {
    const message = 'A secret rotation is in progress; retry when it finishes';
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/stack/rollback/prometheus': refuse(message) },
    });
    await click(api, within(container).getByRole('button', { name: 'Roll back prometheus' }));
    await answer(api, 'Roll back');
    const section = container.querySelector('.stack-section');
    expect(section.querySelector('.warning-banner').textContent).toContain('Busy: ');
    expect(section.querySelector('.warning-banner').textContent).toContain(message);
    expect(section.querySelector('.error-banner')).toBeNull();
  });

  it('is amber for an Operations restart that a secret rotation keeps out', async () => {
    const message = 'A secret rotation is in progress; retry when it finishes';
    const { container, api } = await renderPage('/operations', {
      overrides: { 'POST /api/operations/restart-service': refuse(message) },
    });
    await click(api, within(container).getByRole('tab', { name: /^Services/ }));
    await click(api, [...container.querySelectorAll('.btn-restart')].find((b) => !b.disabled));
    await answer(api, 'Restart');
    const banner = container.querySelector('.notice-banner.warn').textContent;
    expect(banner).toContain('Busy: ');
    expect(banner).toContain(message);
    expect(container.querySelector('.notice-banner.fail, .error-banner')).toBeNull();
  });

  it.each([
    ['a switch', 'ERROR: a profile switch is in progress; try again when it finishes'],
    ['a secret rotation', 'ERROR: A secret rotation is in progress; try again when it finishes'],
  ])('is amber for an Update Images that %s keeps out', async (_, line) => {
    const mock = createMockApi();
    const api = {
      get calls() { return mock.calls; },
      get inflight() { return mock.inflight; },
      fetch: async (url, init) => (init?.method === 'POST' && String(url) === '/api/stack/update'
        ? new Response(`data: ${line}\n\n`, { headers: { 'Content-Type': 'text/event-stream' } })
        : mock.fetch(url, init)),
    };
    const { container } = await renderPage('/settings', { api });
    await click(api, within(container).getByRole('button', { name: 'Update Images' }));
    await answer(api, 'Update Images');
    expect(container.querySelector('.stack-section .warning-banner').textContent).toBe(`Busy: ${line.slice(7)}`);
    expect(container.querySelector('.stack-section .error-banner')).toBeNull();
  });
});

describe('Operations banners', () => {
  const openMaintenance = async (overrides) => {
    const view = await renderPage('/operations', { overrides });
    await click(view.api, within(view.container).getByRole('tab', { name: 'Maintenance' }));
    await click(view.api, within(view.container).getByRole('button', { name: 'Update Images' }));
    await answer(view.api, 'Update Images');
    return view;
  };

  it('announces a busy refusal as a status', async () => {
    const { container } = await openMaintenance({ 'POST /api/stack/update': refuse('wait your turn') });
    expect(container.querySelector('.notice-banner.warn').getAttribute('role')).toBe('status');
  });

  it('announces a failure as an alert', async () => {
    const { container } = await openMaintenance({
      'POST /api/stack/update': () => reply(500, { detail: { message: 'broken' } }),
    });
    expect(container.querySelector('.ops-header .error-banner').getAttribute('role')).toBe('alert');
  });
});

// The setup wizard and the loadout assistant show these in their own places.
describe('the other callers of activate and stop', () => {
  it.each([
    ['the setup wizard', () => setupAPI.activateProfile('inference-pair-a')],
    ['an assistant proposal', () => confirmAssistantAction('p1')],
  ])('%s keeps the code of a refusal', async (_, send) => {
    globalThis.fetch = async () => Response.json({ detail: { message: SWITCHING, code: 'busy' } }, { status: 409 });
    const error = await send().catch((e) => e);
    expect(busyText(error)).toBe(`Busy: ${SWITCHING}`);
  });
});
