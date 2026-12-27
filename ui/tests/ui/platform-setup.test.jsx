// Settings > Platform Setup: "Re-run First-Boot Wizard" asks first, says what it does, resets
// the completion marker through the backend and opens the wizard.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked, openDialog } from './dialogHelpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const rerun = (container) => within(container).getByRole('button', { name: /Re-run First-Boot Wizard/ });

describe('Re-run First-Boot Wizard', () => {
  it('does nothing when the confirmation is declined', async () => {
    const native = vi.spyOn(window, 'confirm');
    const { container, api } = await renderPage('/settings');
    await act(async () => { fireEvent.click(rerun(container)); });
    await settle(api);
    expect(await confirmIfAsked(api, { yes: false })).toBe('Re-open the first-boot wizard?');
    expect(native).not.toHaveBeenCalled();
    expect(api.callsTo('/api/setup/completion-flag')).toEqual([]);
    expect(window.location.hash).toBe('#/settings');
    native.mockRestore();
  });

  it('says exactly what it does, deletes the marker once and opens the wizard', async () => {
    // after the reset the backend reports the wizard as not run
    let reset = false;
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'DELETE /api/setup/completion-flag': () => { reset = true; return { status: 'deleted' }; },
        'GET /api/setup/status': () => ({ complete: !reset, source: reset ? 'reset' : 'flag', flag_path: '/data/loadout-manager/.kovati-setup-complete' }),
      },
    });
    await act(async () => { fireEvent.click(rerun(container)); });
    await settle(api);

    const message = openDialog('Re-open the first-boot wizard?').textContent;
    expect(message).toMatch(/only deletes the setup completion marker/);
    expect(message).toMatch(/does not delete or change any secret, configuration file, data or running service/);
    expect(message).toMatch(/only generates secrets that are missing/);
    expect(message).toMatch(/keeps the saved Caddy choice \(CADDY_ENABLED; on when none is saved\) unless you change it/);
    expect(message).toMatch(/pulls the images/);
    await confirmIfAsked(api);

    const deletes = api.callsTo('/api/setup/completion-flag', 'DELETE');
    expect(deletes).toHaveLength(1);
    expect(window.location.hash).toBe('#/setup');
    expect(pageText(container)).toMatch(/Step 1: Hardware Detection/);
  });

  it('shows the backend error and stays on Settings when the reset is refused', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'DELETE /api/setup/completion-flag': () => reply(403, { detail: 'Admin role required' }) },
    });
    await act(async () => { fireEvent.click(rerun(container)); });
    await settle(api);
    await confirmIfAsked(api);
    expect(pageText(container)).toMatch(/Unavailable: wizard reset.*Admin role required/);
    expect(window.location.hash).toBe('#/settings');
    // can be tried again
    expect(rerun(container).disabled).toBe(false);
  });
});
