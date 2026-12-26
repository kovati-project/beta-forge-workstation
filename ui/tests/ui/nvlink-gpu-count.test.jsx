// The Loadout page's NVLink diagram draws the GPUs the host has, and a bridge only
// between two of them that carry the same nvlink_bridge label.
import { act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

// The labels the built-in profiles give: a configuration, whatever the host has.
const CONFIGURED = { 0: 'Bridge A', 1: 'Bridge B', 2: 'Bridge B', 3: 'Bridge A' };

// GET /status listing these GPUs, with these labels.
const status = (indices, labels = CONFIGURED) => ({
  ...d.status(),
  gpus: indices.map((index) => ({ ...d.status().gpus[index % 4], index, nvlink_bridge: labels[index] ?? null })),
});

// A host with these GPUs; `now` can be changed between polls.
async function host(indices, labels) {
  const now = { indices, labels };
  const view = await renderPage('/loadout', { overrides: { 'GET /status': () => status(now.indices, now.labels) } });
  return { ...view, now };
}

const nextPoll = async (api) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  await settle(api);
};

const svg = (container) => container.querySelector('.nvlink-svg');
const height = (container) => Number(svg(container).getAttribute('viewBox').split(' ')[3]);
const summary = (container) => svg(container).getAttribute('aria-label');
// Each GPU box as [name, x, y].
const boxes = (container) => [...svg(container).querySelectorAll('g')].map((g) => {
  const rect = g.querySelector('.gpu-box');
  return [g.querySelector('.gpu-label').textContent, Number(rect.getAttribute('x')), Number(rect.getAttribute('y'))];
});
// Each bridge line as [y, in use], and the names written on them.
const lines = (container) => [...svg(container).querySelectorAll('.bridge-line')]
  .map((l) => [Number(l.getAttribute('y1')), l.classList.contains('bridge-active')]);
const bridges = (container) => [...svg(container).querySelectorAll('.bridge-label')].map((el) => el.textContent);
const box = (container, index) => [...svg(container).querySelectorAll('g')]
  .find((g) => g.querySelector('.gpu-label').textContent === `GPU ${index}`);
const words = (g) => [...g.querySelectorAll('text')].map((el) => el.textContent).join(' ');
// The GPUs the description goes through, in its order.
const described = (container) => [...summary(container).matchAll(/GPU (\d+):/g)].map((m) => Number(m[1]));

describe('Loadout > NVLink topology on any number of GPUs', () => {
  it('draws one GPU, without a bridge', async () => {
    const { container } = await host([0]);
    expect(boxes(container)).toEqual([['GPU 0', 10, 10]]);
    expect(lines(container)).toEqual([]);
    expect(bridges(container)).toEqual([]);
    expect(height(container)).toBe(90);
    expect(summary(container)).toMatch(/^NVLink topology\. GPU 0: inference, [^;]*°C\.$/);
  });

  // GPU 0 carries "Bridge A" and GPU 1 "Bridge B", and neither partner exists.
  it('draws two GPUs side by side, and no bridge to a GPU the host does not have', async () => {
    const { container } = await host([0, 1]);
    expect(boxes(container)).toEqual([['GPU 0', 10, 10], ['GPU 1', 270, 10]]);
    expect(lines(container)).toEqual([]);
    expect(bridges(container)).toEqual([]);
    expect(height(container)).toBe(90);
    expect(described(container)).toEqual([0, 1]);
    // Nothing about bridges either way: nobody measured the links.
    expect(summary(container)).not.toMatch(/Bridge|joins|no NVLink|GPU [23]/);
  });

  it('draws four GPUs as two bridged pairs: 0 with 3, 1 with 2', async () => {
    const { container } = await host([0, 1, 2, 3]);
    expect(boxes(container)).toEqual([['GPU 0', 10, 10], ['GPU 3', 270, 10], ['GPU 1', 10, 80], ['GPU 2', 270, 80]]);
    expect(lines(container)).toEqual([[38, true], [108, true]]);
    expect(bridges(container)).toEqual(['Bridge A', 'Bridge B']);
    expect(height(container)).toBe(160);
    expect(described(container)).toEqual([0, 3, 1, 2]);
    expect(summary(container)).toMatch(/\. Bridge A joins GPU 0 and 3, Bridge B joins GPU 1 and 2\.$/);
  });

  it('draws eight GPUs, those without a bridge two per row', async () => {
    const { container } = await host([0, 1, 2, 3, 4, 5, 6, 7]);
    expect(boxes(container)).toEqual([
      ['GPU 0', 10, 10], ['GPU 3', 270, 10], ['GPU 1', 10, 80], ['GPU 2', 270, 80],
      ['GPU 4', 10, 150], ['GPU 5', 270, 150], ['GPU 6', 10, 220], ['GPU 7', 270, 220],
    ]);
    expect(lines(container)).toEqual([[38, true], [108, true]]);
    expect(height(container)).toBe(300);
    expect(described(container)).toEqual([0, 3, 1, 2, 4, 5, 6, 7]);
    expect(summary(container)).toMatch(/Bridge A joins GPU 0 and 3, Bridge B joins GPU 1 and 2\.$/);
  });

  it('takes the pairs from the labels, not from the indices', async () => {
    const { container } = await host([1, 4, 5, 9], { 5: 'Bridge A', 9: 'Bridge A' });
    expect(boxes(container)).toEqual([['GPU 5', 10, 10], ['GPU 9', 270, 10], ['GPU 1', 10, 80], ['GPU 4', 270, 80]]);
    expect(lines(container)).toEqual([[38, true]]);
    expect(summary(container)).toMatch(/°C\. Bridge A joins GPU 5 and 9\.$/);
  });
});

describe('Loadout > NVLink topology when a GPU drops out', () => {
  it('keeps its box and its bridge, which is then not shown in use', async () => {
    fakePollTimers();
    const { container, api, now } = await host([0, 1, 2, 3]);
    now.indices = [0, 1, 2];
    await nextPoll(api);
    expect(boxes(container)).toEqual([['GPU 0', 10, 10], ['GPU 3', 270, 10], ['GPU 1', 10, 80], ['GPU 2', 270, 80]]);
    const gone = box(container, 3);
    expect(words(gone)).toBe('GPU 3 reported earlier, not now no reading');
    expect(gone.getAttribute('class')).toBe('nvl-tone--idle');
    expect(gone.querySelector('.gpu-vram-bar')).toBeNull();
    // GPU 0 still has its VRAM in use, but the other end has no reading.
    expect(lines(container)).toEqual([[38, false], [108, true]]);
    expect(bridges(container)).toEqual(['Bridge A', 'Bridge B']);
    expect(summary(container)).toMatch(/GPU 3: no reading, reported earlier, not now;/);
    expect(summary(container)).toMatch(/Bridge A joins GPU 0 and 3/);

    now.indices = [0, 1, 2, 3];
    await nextPoll(api);
    expect(words(box(container, 3))).not.toMatch(/no reading/);
    expect(lines(container)).toEqual([[38, true], [108, true]]);
  });

  it('keeps a GPU without a bridge in its place', async () => {
    fakePollTimers();
    const { container, api, now } = await host([0, 1, 2, 3, 4, 5]);
    now.indices = [0, 1, 2, 3, 5];
    await nextPoll(api);
    expect(boxes(container).slice(4)).toEqual([['GPU 4', 10, 150], ['GPU 5', 270, 150]]);
    expect(words(box(container, 4))).toMatch(/reported earlier, not now no reading/);
    expect(height(container)).toBe(230);
  });

  // The profiles file can change while a GPU is away; its last label is then old.
  it('drops the bridge when the GPU that is left no longer carries its label', async () => {
    fakePollTimers();
    const { container, api, now } = await host([0, 3]);
    expect(lines(container)).toHaveLength(1);
    now.indices = [0];
    now.labels = {};
    await nextPoll(api);
    expect(boxes(container).map(([name]) => name)).toEqual(['GPU 0', 'GPU 3']);
    expect(lines(container)).toEqual([]);
    expect(summary(container)).not.toMatch(/Bridge|joins/);
  });
});
