// A loadout is started without what the host opted out of (DISABLED_SERVICES):
// POST /activate and GET /status name the services left out, and the UI says so.
import { fireEvent, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { loadouts, status } from '../../tools/mock-api/data.js';
import { pageText, renderPage } from './helpers.jsx';

const REASON = 'label-studio is listed in DISABLED_SERVICES in docker/.env, so this host does not start it';
const SKIPPED = [{ service: 'label-studio', reason: REASON }];
const MESSAGE = "Switching to 'training-lora-image'; not starting label-studio (DISABLED_SERVICES)";

describe('Loadout with opted-out services', () => {
  it('names them on the Dashboard banner of the active loadout', async () => {
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...status(), skipped_services: SKIPPED }) },
    });
    expect(container.querySelector('.loadout-skipped').textContent).toBe(REASON);
  });

  // The API's reasons are whole sentences: nothing is put in front of them.
  it('does not repeat "not started" before a reason that says it', async () => {
    const reason = 'label-studio was not started: docker/.env cannot be read, so DISABLED_SERVICES cannot be checked';
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...status(), skipped_services: [{ service: 'label-studio', reason }] }) },
    });
    expect(container.querySelector('.loadout-skipped').textContent).toBe(reason);
  });

  it('shows no note when nothing was left out', async () => {
    const { container } = await renderPage('/dashboard');
    expect(container.querySelector('.loadout-skipped')).toBeNull();
  });

  it('says what will not be started when a loadout is activated', async () => {
    const { container } = await renderPage('/loadout', {
      overrides: {
        'GET /status': () => ({ ...status(), active_profile: null, running_services: [] }),
        'GET /loadouts': () => ({
          'training-lora-image': { ...loadouts()['image-studio'], services: ['kohya', 'label-studio'], vram_required_gb: 4 },
        }),
        'POST /activate/training-lora-image': () => ({ message: MESSAGE, status: 'switching', skipped_services: SKIPPED }),
      },
    });
    const activate = [...container.querySelectorAll('.profile-card button')]
      .find((b) => b.textContent === 'Activate');
    fireEvent.click(activate);
    await waitFor(() => expect(pageText(document.body)).toContain(MESSAGE));
  });

  // The active loadout's Activate button is disabled, so "activate it again" alone cannot be done.
  it('says to stop the loadout before activating it again after an image update', async () => {
    const { container } = await renderPage('/operations');
    fireEvent.click([...container.querySelectorAll('button')].find((b) => b.textContent === 'Maintenance'));
    await waitFor(() => expect(pageText(document.body)).toContain('stop the loadout and activate it again'));
  });
});
