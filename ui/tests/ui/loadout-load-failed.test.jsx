// The Loadout page when the first GET /loadouts fails: it says why (the server's
// reason, or that the API is unreachable), that it is tried again by itself and
// how often, and offers a Retry that asks at once.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { error, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const failedBox = (container) => container.querySelector('.profile-grid-error');
const retryButton = (container) => within(failedBox(container)).getByRole('button', { name: 'Retry loadouts' });

async function open(fail) {
  fakePollTimers();
  const state = { fail };
  const view = await renderPage('/loadout', {
    overrides: { 'GET /loadouts': (req) => (state.fail ? state.fail(req) : d.loadouts()) },
  });
  return { ...view, state };
}

describe('Loadout page: the first load fails', () => {
  it('shows the reason the server gave', async () => {
    const { container } = await open(() => error(500, 'profiles.yaml could not be parsed'));
    expect(failedBox(container).textContent)
      .toMatch(/Failed to load loadouts: profiles\.yaml could not be parsed\./);
    expect(pageText(container)).not.toMatch(/unreachable/);
  });

  it('adds no second period to a reason that has one', async () => {
    const { container } = await open(() => error(500, 'profiles.yaml could not be parsed.'));
    const said = failedBox(container).querySelector('.error-message').textContent;
    expect(said).toBe('⚠ Failed to load loadouts: profiles.yaml could not be parsed.');
  });

  it('shows the status when the error answer has no reason', async () => {
    const { container } = await open(() => reply(502, 'Bad Gateway'));
    expect(failedBox(container).textContent).toMatch(/Failed to load loadouts: HTTP 502\./);
  });

  it('says the API is unreachable when there is no HTTP answer', async () => {
    const { container } = await open(() => { throw new TypeError('Failed to fetch'); });
    expect(failedBox(container).textContent).toMatch(/Failed to load loadouts: the API is unreachable\./);
    expect(failedBox(container).textContent).not.toMatch(/Failed to fetch/);
  });

  it('says that it is tried again automatically, every minute', async () => {
    const { container, api, state } = await open(() => error(500, 'boom'));
    expect(failedBox(container).textContent).toMatch(/tried again automatically every minute/);
    // And it is: a minute later the list is there without a click.
    state.fail = null;
    await act(async () => { vi.advanceTimersByTime(60000); });
    await settle(api);
    expect(failedBox(container)).toBeNull();
    expect(container.querySelectorAll('.profile-card').length).toBeGreaterThan(0);
  });

  it('Retry asks again at once, is busy meanwhile, and a list that arrives replaces the error', async () => {
    const { container, api, state } = await open(() => error(500, 'boom'));
    const asked = api.callsTo('/loadouts', 'GET').length;
    let release;
    state.fail = () => new Promise((resolve) => { release = () => resolve(d.loadouts()); });
    const button = retryButton(container);
    button.focus();
    await act(async () => { fireEvent.click(button); });
    expect(api.callsTo('/loadouts', 'GET').length).toBe(asked + 1);
    expect(buttonState(button)).toBe('busy');
    expect(button.textContent).toBe('Retrying…');
    expect(document.activeElement).toBe(button);
    // A second click while it runs asks nothing more.
    await act(async () => { fireEvent.click(button); });
    expect(api.callsTo('/loadouts', 'GET').length).toBe(asked + 1);

    state.fail = null;
    await act(async () => { release(); });
    await settle(api);
    expect(failedBox(container)).toBeNull();
    expect(container.querySelectorAll('.profile-card').length).toBeGreaterThan(0);
    // The focus is not dropped to <body> with the button.
    expect(document.activeElement.textContent).toBe('+ New loadout');
  });

  it('Retry that fails again keeps the error, with the new reason, and the focus', async () => {
    const { container, api, state } = await open(() => error(500, 'boom'));
    state.fail = () => { throw new TypeError('Failed to fetch'); };
    const button = retryButton(container);
    button.focus();
    await act(async () => { fireEvent.click(button); });
    await settle(api);
    expect(failedBox(container).textContent).toMatch(/Failed to load loadouts: the API is unreachable\./);
    expect(buttonState(retryButton(container))).toBe('ready');
    expect(document.activeElement).toBe(retryButton(container));
  });
});
