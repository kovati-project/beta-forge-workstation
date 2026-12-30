// One GPU that cannot be read, or one sensor, does not hide the others: the API
// lists it in gpu_telemetry.unreadable, and sends null for a sensor it cannot read.
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { GpuCard } from '../../src/components/GpuCard';
import { appReducer, initialState } from '../../src/context/appReducer';

const LOST = 'a GPU is lost (NVMLError_GpuIsLost, NVML code 15); see the loadout-manager log';

const status = (change = (g) => g) => ({ ...d.status(), gpus: d.status().gpus.map(change) });
// GPU 2 cannot be read, from the first answer on.
const lostStatus = () => ({
  ...d.status(),
  gpus: d.status().gpus.filter((g) => g.index !== 2),
  gpu_telemetry: { available: true, error: null, unreadable: [{ index: 2, error: LOST, nvlink_bridge: 'Bridge B' }] },
});
const READING = { vram_used_gb: 1, vram_total_gb: 24, utilization: 3, temp: 40, power_w: 20, power_limit_w: 230, active: false };
const EMPTY = { vram_used_gb: null, vram_total_gb: null, utilization: null, temp: null, power_w: null, power_limit_w: null, active: false };
const metrics = (two) => ({ available: true, GPU0: READING, GPU1: READING, GPU2: two, GPU3: READING });

describe('a GPU that cannot be read', () => {
  const overrides = { 'GET /status': lostStatus, 'GET /api/metrics/gpu': () => metrics({ ...EMPTY, error: LOST }) };

  it('has a card with the reason between the others', async () => {
    const { container } = await renderPage('/dashboard', { overrides });
    const cards = [...container.querySelectorAll('.gpu-status-row .gpu-card')];
    expect(cards.map((c) => c.querySelector('.gpu-card-label').textContent.slice(0, 5)))
      .toEqual(['GPU 0', 'GPU 1', 'GPU 2', 'GPU 3']);
    expect(cards[2].textContent).toContain(LOST);
    expect(cards[3].textContent).toContain('GiB');
  });

  it('is counted in the sidebar', async () => {
    const { container } = await renderPage('/dashboard', { overrides });
    expect(pageText(container.querySelector('.sidebar'))).toMatch(/3 of 4 GPUs · 72 GiB/);
  });

  it('has its tile and its row with the reason on the Monitor page', async () => {
    const { container } = await renderPage('/monitor', { overrides });
    const tile = [...container.querySelectorAll('.mt-tile')].find((t) => t.textContent.startsWith('GPU 2'));
    expect(tile.textContent).toBe(`GPU 2no reading${LOST}`);
    expect(container.querySelectorAll('.hs-gpu')[2].textContent).toBe(`GPU 2no reading: ${LOST}`);
    expect(container.querySelectorAll('.hs-gpu')[3].textContent).toContain('40°C');
  });

  it('is known from the first answer on', () => {
    const state = appReducer(initialState, { type: 'SET_GPU_STATUS', payload: lostStatus() });
    expect(state.knownGpus).toEqual([0, 1, 2, 3]);
    expect(state.gpuBridges[2]).toBe('Bridge B');
  });
});

describe('a sensor that cannot be read', () => {
  it('shows a dash on the card, in no colour', () => {
    const gpu = { ...d.status().gpus[0], temp_c: null, utilization_pct: null };
    const { container } = render(<GpuCard gpu={gpu} />);
    const values = [...container.querySelectorAll('.gpu-card-metric-value')];
    expect(values.map((v) => v.textContent).slice(1, 3)).toEqual(['—%', '—°C']);
    expect(values[2].style.color).toBe('var(--text)');
  });

  it('keeps the rest of the row and the tile on the Monitor page', async () => {
    const { container } = await renderPage('/monitor', { overrides: {
      'GET /status': () => status(), 'GET /api/metrics/gpu': () => metrics({ ...READING, temp: null, utilization: null }),
    } });
    const row = container.querySelectorAll('.hs-gpu')[2];
    expect(row.textContent).toMatch(/—°C.*—%.*1\.0 \/ 24 GiB/);
    const tile = [...container.querySelectorAll('.mt-tile')].find((t) => t.textContent.startsWith('GPU 2'));
    expect(tile.textContent).toBe('GPU 2—%load unknown · 1.0 / 24 GiB');
  });
});
