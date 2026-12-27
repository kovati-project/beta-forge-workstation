// Messages that are true for a while: "Copied" lasts its own two seconds, and a
// "Busy:" refusal in the setup wizard goes once what it named has ended.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DialogProvider } from '../../src/components/Dialogs';
import Step7Handoff from '../../src/components/setup/Step7Handoff';
import { AppProvider } from '../../src/context/AppContext';
import * as clipboard from '../../src/utils/clipboard';
import { createMockApi } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { busy, error } from '../../tools/mock-api/refusals.js';
import { captureConsole, fakePollTimers, renderPage, settle } from './helpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const press = async (name) => {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name })); });
  await advance(0);
};

describe('Expose > new API key: Copied', () => {
  async function newKey() {
    vi.spyOn(clipboard, 'copyText').mockResolvedValue(true);
    fakePollTimers();
    const view = await renderPage('/expose');
    await press('+ Create New Key');
    await act(async () => { fireEvent.change(screen.getByLabelText('Key Name'), { target: { value: 'laptop' } }); });
    await press('Generate Key');
    await settle(view.api);
    return view;
  }

  it('lasts two seconds from the latest copy, not from the first', async () => {
    await newKey();
    await press('Copy Token');
    await advance(1500);
    await press('✓ Copied');
    await advance(1000); // 2.5 s after the first copy, 1 s after the second
    expect(screen.getByRole('button', { name: '✓ Copied' })).toBeTruthy();
    await advance(1100);
    expect(screen.getByRole('button', { name: 'Copy Token' })).toBeTruthy();
  });

  it('leaves no timer behind when the page goes', async () => {
    const view = await newKey();
    const clear = vi.spyOn(window, 'clearTimeout');
    const set = vi.spyOn(window, 'setTimeout');
    await press('Copy Token');
    const call = set.mock.calls.findIndex(([, ms]) => ms === 2000);
    const timer = set.mock.results[call].value;
    view.unmount();
    expect(clear).toHaveBeenCalledWith(timer);
  });
});

describe('Setup step 7: a Busy refusal', () => {
  // `live`: what /status says; change it between polls.
  async function refused(live, reason, refusal = busy) {
    fakePollTimers();
    const api = createMockApi({
      overrides: {
        'GET /status': () => ({ ...d.status(), active_profile: null, ...live }),
        'POST /activate/my-coder-pair': () => { live.afterRefusal?.(); return refusal(reason); },
      },
    });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    captureConsole();
    render(<AppProvider><DialogProvider><Step7Handoff profile="my-coder-pair" /></DialogProvider></AppProvider>);
    await settle(api);
    await press('Start my-coder-pair');
    await settle(api);
    return api;
  }
  const said = () => document.getElementById('handoff-start-reason').textContent;

  it('reads the status at once, and says what is running', async () => {
    const live = { switching: false };
    live.afterRefusal = () => { live.switching = true; };
    const api = await refused(live, 'Profile switch already in progress');
    // No timer was advanced to the next poll.
    expect(api.calls.filter((c) => c.path === '/status').length).toBeGreaterThan(2);
    expect(said()).toBe('Start is unavailable while a loadout is being switched or stopped.');
  });

  it('is gone once that switch has ended', async () => {
    const live = { switching: false };
    live.afterRefusal = () => { live.switching = true; };
    await refused(live, 'Profile switch already in progress');
    live.switching = false;
    await advance(5000);
    expect(said()).toBe('');
    expect(screen.getByRole('button', { name: 'Start my-coder-pair' }).getAttribute('aria-disabled')).toBeNull();
  });

  it('leaves an error that is no refusal, when a switch ends', async () => {
    const live = { switching: false };
    live.afterRefusal = () => { live.switching = true; };
    await refused(live, 'compose failed', (text) => error(500, text));
    await advance(5000);
    expect(said()).toMatch(/being switched/);
    live.switching = false;
    await advance(5000);
    expect(said()).toBe('');
    expect(screen.getByRole('alert').textContent).toContain('compose failed');
  });

  it('stays while no switch has been seen: something else is running', async () => {
    await refused({ switching: false }, 'A secret rotation is in progress');
    await advance(10000);
    expect(said()).toBe('Busy: A secret rotation is in progress');
  });

  it('is gone when the chosen loadout turns out to be active', async () => {
    const live = { switching: false };
    live.afterRefusal = () => { live.active_profile = 'my-coder-pair'; };
    await refused(live, 'Profile switch already in progress');
    expect(screen.queryByRole('button', { name: 'Start my-coder-pair' })).toBeNull();
    expect(said()).toBe('');
  });
});
