// The BATCH badge and the Training page notice say how training is really
// started: stop the active loadout (an incompatible one makes /activate answer
// 409), then activate a training loadout. The Training page cannot (501).
import { describe, expect, it } from 'vitest';
import { TRAINING_UNSUPPORTED_NOTICE } from '../../src/utils/trainingAPI';
import { renderPage } from './helpers.jsx';

const row = () => ({
  status: 'exited', status_detail: null, port: null, image: 'img:1',
  uptime_seconds: null, compose_file: 'compose.training.yml', gpus: [], log_only_reason: null,
});

describe('BATCH badge tooltip', () => {
  it('names the loadout that starts each batch service, after a stop', async () => {
    const { container } = await renderPage('/tools', {
      overrides: { 'GET /api/services': () => ({ axolotl: row(), unsloth: row() }) },
    });
    const title = (name) => container.querySelector(`#svc-${name} .service-badge-batch`).getAttribute('title');
    expect(title('axolotl')).toBe(
      'No toggle: stop the active loadout, then activate training-lora-text. The run starts at once (AXOLOTL_CONFIG).',
    );
    expect(title('unsloth')).toBe(
      'No toggle: stop the active loadout, then activate training-unsloth and train in Unsloth Studio.',
    );
  });
});

describe('Training page notice', () => {
  it('says to stop the active loadout before activating a training one', () => {
    expect(TRAINING_UNSUPPORTED_NOTICE).toBe(
      'Training jobs are not supported from the UI yet. To train, stop the active loadout (Stop All on the '
      + 'Dashboard, or activate idle), then activate one on the Loadout page: training-lora-text starts an '
      + 'Axolotl run with AXOLOTL_CONFIG at once; with training-lora-image or training-unsloth, train in the '
      + 'Kohya or Unsloth Studio web UI.',
    );
  });
});
