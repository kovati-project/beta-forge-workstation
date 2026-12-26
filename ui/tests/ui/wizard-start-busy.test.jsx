// Step 7: while a loadout switch runs, Start looks and is announced as busy and
// says why. It used to look like any usable .btn-secondary and ignore clicks.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DialogProvider } from '../../src/components/Dialogs';
import Step7Handoff from '../../src/components/setup/Step7Handoff';
import { AppProvider } from '../../src/context/AppContext';
import { createMockApi } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { rules, style } from '../cssRules.mjs';
import { buttonState, captureConsole, settle } from './helpers.jsx';

const REASON = 'A loadout switch is running. Start is available again when it has finished.';
const CSS = 'components/setup/SetupWizard.css';

async function start(switching) {
  const api = createMockApi({
    overrides: { 'GET /status': () => ({ ...d.status(), active_profile: 'inference-4gpu', switching }) },
  });
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  render(<AppProvider><DialogProvider><Step7Handoff profile="my-coder-pair" /></DialogProvider></AppProvider>);
  await settle(api);
  return screen.getByRole('button', { name: 'Start my-coder-pair' });
}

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

  it('a busy or disabled .btn-secondary looks unavailable, also under the pointer', () => {
    for (const state of ['[aria-disabled="true"]', ':disabled']) {
      const look = style(CSS, `.btn-secondary${state}`, '1280');
      expect([look.opacity, look.cursor]).toEqual(['0.5', 'not-allowed']);
    }
    const hover = rules(CSS).map((r) => r.selector ?? '').filter((s) => s.includes('.btn-secondary:hover'));
    expect(hover).toEqual(['.btn-secondary:hover:not(:disabled):not([aria-disabled="true"])']);
  });
});
