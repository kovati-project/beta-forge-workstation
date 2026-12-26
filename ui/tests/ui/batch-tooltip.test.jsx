// The BATCH badge says how each training container is really started: a
// training loadout does it, the Training page cannot (the API answers 501).
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

const row = () => ({
  status: 'exited', status_detail: null, port: null, image: 'img:1',
  uptime_seconds: null, compose_file: 'compose.training.yml', gpus: [], log_only_reason: null,
});

describe('BATCH badge tooltip', () => {
  it('names the loadout that starts each batch service', async () => {
    const { container } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({ axolotl: row(), unsloth: row() }) },
    });
    const title = (name) => container.querySelector(`#svc-${name} .service-badge-batch`).getAttribute('title');
    expect(title('axolotl')).toBe(
      'No toggle: activate the training-lora-text loadout (Loadout page). It starts a run with the AXOLOTL_CONFIG file.',
    );
    expect(title('unsloth')).toBe(
      'No toggle: activate the training-unsloth loadout (Loadout page), then train in Unsloth Studio.',
    );
  });
});
