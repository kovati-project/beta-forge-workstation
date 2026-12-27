// The wizard keeps its step and data in sessionStorage so a reload resumes. That state must not
// outlive a finished wizard (it holds the generated secrets) nor leak into a re-run.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };
const seed = (step) => {
  sessionStorage.setItem('setup_step', String(step));
  sessionStorage.setItem('setup_data', JSON.stringify({ secrets: { LANGFUSE_DB_PASSWORD: 'plaintext-secret' }, profile: 'x' }));
};

describe('wizard state in sessionStorage', () => {
  it('"Re-run First-Boot Wizard" starts at step 1 and does not mark the wizard complete again', async () => {
    seed(6); // a tab that ran the wizard to the last step
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    // after the reset the backend reports the wizard as not run
    let reset = false;
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'DELETE /api/setup/completion-flag': () => { reset = true; return { status: 'deleted' }; },
        'GET /api/setup/status': () => ({ complete: !reset, source: reset ? 'reset' : 'flag', flag_path: '/data/loadout-manager/.kovati-setup-complete' }),
      },
    });
    await act(async () => {
      fireEvent.click(within(container).getByRole('button', { name: /Re-run First-Boot Wizard/ }));
    });
    await settle(api);
    await confirmIfAsked(api);   // the in-page confirm (#286)
    expect(pageText(container)).toMatch(/Step 1: Hardware Detection/);
    expect(pageText(container)).not.toMatch(/Setup is complete/);
    expect(api.callsTo('/api/setup/complete')).toEqual([]);
    expect(sessionStorage.getItem('setup_step')).toBeNull();
    // nothing of the earlier run is left (the new run's own step 1 result may be stored)
    expect(sessionStorage.getItem('setup_data') || '').not.toMatch(/plaintext-secret/);
    expect(JSON.parse(sessionStorage.getItem('setup_data') || '{}').profile).toBeUndefined();
    confirm.mockRestore();
  });

  it('a finished wizard leaves nothing in sessionStorage (no plaintext secrets)', async () => {
    seed(6); // resumed on the last step
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    expect(pageText(container)).toMatch(/Setup is complete/);
    expect(api.callsTo('/api/setup/complete', 'POST')).toHaveLength(1);
    expect(sessionStorage.getItem('setup_step')).toBeNull();
    expect(sessionStorage.getItem('setup_data')).toBeNull();
  });

  it('keeps the state when marking complete fails (the wizard is not done)', async () => {
    seed(6);
    await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/complete': () => reply(500, { detail: 'flag not writable' }) },
    });
    expect(sessionStorage.getItem('setup_step')).toBe('6');
  });
});

describe('Step 3 when secret generation fails', () => {
  it('shows the error with a Retry instead of crashing, and Retry works', async () => {
    seed(2);
    sessionStorage.setItem('setup_data', '{}');
    let failing = true;
    const api = createMockApi({
      overrides: {
        ...incomplete,
        'POST /api/setup/generate-secrets': () => (failing ? reply(500, { detail: 'docker/.env is read-only' }) : d.setupSecrets()),
      },
    });
    const { container } = await renderPage('/setup', { api });
    expect(container.querySelector('.step-error').textContent).toMatch(/Secret generation failed: docker\/\.env is read-only/);
    expect(pageText(container)).not.toMatch(/Next: Network/);
    failing = false;
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Retry' })); });
    await settle(api);
    expect(pageText(container)).toMatch(/1 new secrets were generated/);
    expect(pageText(container)).toMatch(/Next: Network/);
  });
});
