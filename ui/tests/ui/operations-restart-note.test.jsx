// Operations > Restart on a database restarts the container without recreating it;
// the API says so in `note`, and the page has to show it.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

const NOTE = 'It holds a database, so it was not recreated.';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Operations > Restart', () => {
  it('shows the note of a restart that did not recreate the container', async () => {
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'POST /api/operations/restart-service': () => ({
          service: 'caddy', current_status: 'running', note: NOTE,
        }),
      },
    });
    const tab = [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(api, tab);
    const restart = [...container.querySelectorAll('.btn-restart')].find((b) => !b.disabled);
    await click(api, restart);
    await confirmIfAsked(api);
    expect(pageText(container)).toContain(`caddy restarted (running). ${NOTE}`);
  });

  // The active loadout's Activate button is disabled, so "activate a loadout" is not enough.
  it('says on a GPU service to stop the active loadout before activating it again', async () => {
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'GET /api/operations/services': () => ({
          available: true,
          services: [{ name: 'kohya', container: 'kohya', status: 'running', port: null, gpu: true }],
        }),
      },
    });
    const tab = [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(api, tab);
    const restart = container.querySelector('.btn-restart');
    expect(restart.disabled).toBe(true);
    expect(restart.title).toContain('If the active one does, stop it and activate it again');
  });
});
