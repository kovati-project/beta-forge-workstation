// The active loadout's start: /status health says when its containers run but its
// services are not all healthy, and the Dashboard banner says so.
import { describe, expect, it } from 'vitest';
import { status } from '../../tools/mock-api/data.js';
import { renderPage } from './helpers.jsx';

const banner = async (health) => {
  const { container } = await renderPage('/dashboard', {
    overrides: { 'GET /status': () => ({ ...status(), health }) },
  });
  return container.querySelector('.loadout-health');
};

describe('the active loadout\'s health', () => {
  it.each([
    ['waiting', 'Started, not healthy yet: vllm-4gpu, vllm-embed'],
    ['not_healthy', 'Keeps restarting or has exited: vllm-4gpu, vllm-embed'],
    ['unknown', 'Started, but Docker did not say whether this is healthy: vllm-4gpu, vllm-embed'],
    ['job_finished', 'Training job finished: vllm-4gpu, vllm-embed'],
    ['job_stopped', 'Training job stopped: vllm-4gpu, vllm-embed'],
    ['job_failed', 'Training job failed or was killed: vllm-4gpu, vllm-embed'],
  ])('says %s in one sentence', async (state, text) => {
    const line = await banner({ state, services: ['vllm-4gpu', 'vllm-embed'] });
    expect(line.textContent).toBe(text);
  });

  it('says nothing when there is nothing to report', async () => {
    expect(await banner(null)).toBeNull();
  });
});
