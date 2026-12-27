// Step 7: while a loadout switch runs, Start looks and is announced as busy and
// says why. It used to look like any usable .btn-secondary and ignore clicks.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DialogProvider } from '../../src/components/Dialogs';
import Step7Handoff from '../../src/components/setup/Step7Handoff';
import { AppProvider } from '../../src/context/AppContext';
import { createMockApi } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { busy } from '../../tools/mock-api/refusals.js';
import { rules, style } from '../cssRules.mjs';
import { buttonState, captureConsole, fakePollTimers, settle } from './helpers.jsx';

const REASON = 'Start is unavailable while a loadout is being switched or stopped.';
const CSS = 'components/setup/SetupWizard.css';

// `live`: what /status says; change it between polls. `error` makes the read fail.
async function start(switching, live = {}, overrides = {}) {
  Object.assign(live, { active_profile: 'inference-4gpu', switching, ...live });
  const api = createMockApi({
    overrides: {
      'GET /status': () => {
        if (live.error) throw new Error('no answer');
        return { ...d.status(), ...live };
      },
      ...overrides,
    },
  });
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  render(<AppProvider><DialogProvider><Step7Handoff profile="my-coder-pair" /></DialogProvider></AppProvider>);
  await settle(api);
  return screen.getByRole('button', { name: 'Start my-coder-pair' });
}

// The next /status poll (every 2 s during a switch, else slower).
const poll = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(31000); }); };

afterEach(() => { vi.useRealTimers(); });

const describedText = (el) => document.getElementById(el.getAttribute('aria-describedby'))?.textContent;

describe('Step 7: Start during a loadout switch', () => {
  it('is busy and described by the visible reason', async () => {
    const button = await start(true);
    expect(buttonState(button)).toBe('busy');
    expect(screen.getByText(REASON).getAttribute('role')).toBe('status');
    expect(describedText(button)).toBe(REASON);
  });

  it('gives no reason when no switch runs', async () => {
    const button = await start(false);
    expect(buttonState(button)).toBe('ready');
    expect(button.getAttribute('aria-describedby')).toBeNull();
    expect(screen.queryByText(REASON)).toBeNull();
  });

  it('drops the reason when the switch has ended, or its loadout is the chosen one', async () => {
    fakePollTimers();
    const live = {};
    const button = await start(true, live);
    expect(screen.getByText(REASON)).toBeTruthy();
    live.switching = false;
    await poll();
    expect(screen.queryByText(REASON)).toBeNull();
    expect(buttonState(button)).toBe('ready');

    Object.assign(live, { switching: true, active_profile: 'my-coder-pair' });
    await poll();
    expect(screen.queryByRole('button', { name: 'Start my-coder-pair' })).toBeNull();
    expect(screen.queryByText(REASON)).toBeNull();
  });

  it('does not claim a switch while the status cannot be read', async () => {
    fakePollTimers();
    const live = {};
    const button = await start(true, live);
    live.error = true;
    await poll();
    expect(screen.getByRole('alert').textContent).toMatch(/Could not read the stack status/);
    expect(screen.queryByText(REASON)).toBeNull();
    expect(button.getAttribute('aria-describedby')).toBeNull();
  });

  it('says the switch, not an older refusal, is why Start is unavailable', async () => {
    fakePollTimers();
    const live = { active_profile: null }; // so Start asks nothing first
    const button = await start(false, live, {
      'POST /activate/my-coder-pair': () => busy('A secret rotation is in progress'),
    });
    await act(async () => { fireEvent.click(button); });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(document.getElementById('handoff-start-reason').textContent).toMatch(/secret rotation/);
    live.switching = true;
    await poll();
    expect(describedText(button)).toBe(REASON);
  });

  it('a busy or disabled .btn-secondary looks unavailable, also under the pointer', () => {
    for (const state of ['[aria-disabled="true"]', ':disabled']) {
      const look = style(CSS, `.btn-secondary${state}`, '1280');
      expect([look.opacity, look.cursor]).toEqual(['0.5', 'not-allowed']);
    }
    const hover = rules(CSS).map((r) => r.selector ?? '').filter((s) => s.includes('.btn-secondary:hover'));
    expect(hover).toEqual(['.btn-secondary:hover:not(:disabled):not([aria-disabled="true"])']);
  });
});
