// The GPU views show the GPUs the API reports, not four: a host with two has no
// GPU 2 or 3 without a reading, and a GPU that stops being reported stays visible.
import { act, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { Hotspots } from '../../src/components/Hotspots';

afterEach(() => { vi.useRealTimers(); });

const never = () => new Promise(() => {});

// GET /status listing these GPUs.
const status = (indices) => ({ ...d.status(), gpus: indices.map((index) => ({ ...d.status().gpus[0], index })) });
const noTelemetry = () => d.statusNoTelemetry();

// GET /api/metrics/gpu with a reading for each of these GPUs.
const READING = { vram_used_gb: 10, vram_total_gb: 24, utilization: 50, temp: 60, power_w: 100, power_limit_w: 230, active: true };
const NO_READING = { vram_used_gb: null, vram_total_gb: null, utilization: null, temp: null, power_w: null, power_limit_w: null, active: false };
const metrics = (indices, over = {}) => ({ available: true,
  ...Object.fromEntries(indices.map((i) => [`GPU${i}`, over[i] || READING])) });

// A host with these GPUs; `now` can be changed between polls.
function host(indices) {
  const now = { indices, down: false };
  return {
    now,
    overrides: {
      'GET /status': () => (now.down ? noTelemetry() : status(now.indices)),
      'GET /api/metrics/gpu': () => (now.down ? d.metricsGpuNvmlDown() : metrics(now.indices)),
    },
  };
}

const later = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};

const names = (container, selector) => [...container.querySelectorAll(selector)].map((el) => el.textContent);
// The Monitor's GPU tiles and Hotspots rows: [name, what it shows].
const tiles = (container) => [...container.querySelectorAll('.mt-tile')]
  .map((t) => [t.querySelector('.mt-tile-title').textContent, t.textContent])
  .filter(([title]) => /^GPU/.test(title));
const rows = (container) => [...container.querySelectorAll('.hs-gpu')]
  .map((r) => [r.querySelector('.hs-gpu-name').textContent, r.textContent]);
const first = (pairs) => pairs.map(([name]) => name);

describe('Monitor', () => {
  it.each([
    ['two GPUs', [0, 1]],
    ['four GPUs', [0, 1, 2, 3]],
    ['indices with gaps', [1, 5, 12]],
    ['eight GPUs', [0, 1, 2, 3, 4, 5, 6, 7]],
  ])('shows a tile and a row for each GPU: %s', async (_, indices) => {
    const { container } = await renderPage('/monitor', { overrides: host(indices).overrides });
    const want = indices.map((i) => `GPU ${i}`);
    expect(first(tiles(container))).toEqual(want);
    expect(first(rows(container))).toEqual(want);
    expect(pageText(container)).not.toMatch(/no reading/);
  });

  it('keeps a GPU without a reading, as "no reading"', async () => {
    const { container } = await renderPage('/monitor', {
      overrides: { ...host([0, 1]).overrides, 'GET /api/metrics/gpu': () => metrics([0, 1], { 1: NO_READING }) },
    });
    expect(tiles(container)).toEqual([['GPU 0', expect.stringContaining('50%')], ['GPU 1', 'GPU 1no reading']]);
    expect(rows(container)).toEqual([['GPU 0', expect.stringContaining('60°C')], ['GPU 1', 'GPU 1no reading']]);
  });

  it('names no GPU before anything has answered', async () => {
    const { container } = await renderPage('/monitor', {
      overrides: { 'GET /status': never, 'GET /api/metrics/gpu': never }, wait: false,
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 200)); });
    expect(tiles(container)).toEqual([['GPUs', 'GPUsLoading...']]);
    expect(rows(container)).toEqual([]);
    expect(pageText(container)).toMatch(/Loading GPU telemetry/);
  });

  it('holds the places of the GPUs /status has listed until the readings arrive', async () => {
    const { container, api } = await renderPage('/monitor', {
      overrides: { ...host([0, 1]).overrides, 'GET /api/metrics/gpu': never }, wait: false,
    });
    await settle(api, { held: 1 });
    expect(tiles(container)).toEqual([['GPU 0', 'GPU 0Loading...'], ['GPU 1', 'GPU 1Loading...']]);
    expect(rows(container)).toEqual([['GPU 0', 'GPU 0Loading...'], ['GPU 1', 'GPU 1Loading...']]);
  });

  it.each([
    // the API's own answer then has four empty slots, whatever the host has
    ['NVML cannot be read', () => d.metricsGpuNvmlDown(), /driver and library versions do not match/],
    ['the request fails', () => { throw new TypeError('Failed to fetch'); }, /Could not reach \/api\/metrics\/gpu/],
  ])('says so, and names no GPU, when %s', async (_, answer, why) => {
    const { container } = await renderPage('/monitor', {
      overrides: { 'GET /status': noTelemetry, 'GET /api/metrics/gpu': answer },
    });
    expect(tiles(container)).toEqual([['GPUs', expect.stringMatching(why)]]);
    expect(rows(container)).toEqual([]);
    expect(pageText(container)).toMatch(/Unavailable: GPU telemetry/);
    for (const part of ['.hs', '.mt']) expect(pageText(container.querySelector(part)), part).not.toMatch(/GPU [0-9]/);
  });

  it('keeps a GPU that is no longer reported', async () => {
    fakePollTimers();
    const box = host([0, 1, 2]);
    const { container, api } = await renderPage('/monitor', { overrides: box.overrides });
    box.now.indices = [0, 2];
    await later(api, 5000);
    const gone = 'no reading: reported earlier, not now';
    expect(first(tiles(container))).toEqual(['GPU 0', 'GPU 1', 'GPU 2']);
    expect(tiles(container)[1][1]).toBe('GPU 1no readingreported earlier, not now');
    expect(first(rows(container))).toEqual(['GPU 0', 'GPU 1', 'GPU 2']);
    expect(rows(container)[1][1]).toBe(`GPU 1${gone}`);
  });

  it('takes the GPUs of the answer when /status has listed none', () => {
    const { container } = render(<Hotspots system={null} containers={null} gpu={metrics([10, 2])} />);
    expect(first(rows(container))).toEqual(['GPU 2', 'GPU 10']);
  });
});

describe('Dashboard GPU cards', () => {
  const cards = (container) => names(container, '.gpu-status-row .gpu-card-label');

  it('are one per GPU', async () => {
    const { container } = await renderPage('/dashboard', { overrides: host([1, 5]).overrides });
    expect(cards(container)).toEqual([expect.stringMatching(/^GPU 1 /), expect.stringMatching(/^GPU 5 /)]);
  });

  it.each([
    ['NVML cannot be read', noTelemetry],
    ['/status fails', () => { throw new TypeError('Failed to fetch'); }],
  ])('are one card naming no GPU when %s from the start', async (_, answer) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': answer } });
    expect(cards(container)).toEqual(['GPU']);
    expect(pageText(container.querySelector('.gpu-status-row'))).toMatch(/Telemetry unavailable/);
  });

  it('keep a GPU that is no longer reported, and then all of them when NVML goes', async () => {
    fakePollTimers();
    const box = host([0, 1]);
    const { container, api } = await renderPage('/dashboard', { overrides: box.overrides });
    box.now.indices = [0];
    await later(api, 3000);
    expect(cards(container)).toEqual([expect.stringMatching(/^GPU 0 /), 'GPU 1']);
    const gone = container.querySelectorAll('.gpu-status-row .gpu-card')[1];
    expect(gone.textContent).toMatch(/No reading: this GPU was reported earlier/);
    expect(gone.getAttribute('role')).toBe('status');

    box.now.down = true;
    await later(api, 3000);
    expect(cards(container)).toEqual(['GPU 0', 'GPU 1']);
    expect(container.querySelectorAll('.gpu-status-row [role="status"]')).toHaveLength(1);
  });
});

describe('Loadout cards', () => {
  const loadout = (gpus) => ({ description: '', services: [], exclusive_gpus: gpus, vram_required_gb: 24 * gpus.length });
  const LOADOUTS = () => ({
    'on-both': loadout(['0', '1']),
    'on-four': loadout(['0', '1', '2', '3']),
    'on-three': loadout(['3']),
    'cpu-only': loadout([]),
  });
  // [box, claimed / absent] of the card of loadout `name`, and its VRAM line.
  const card = (container, name) => {
    const el = [...container.querySelectorAll('.profile-grid .profile-card')]
      .find((c) => c.querySelector('.profile-name')?.textContent === name);
    return {
      boxes: [...el.querySelectorAll('.mini-gpu-box')].map((b) => [Number(b.textContent),
        ['claimed', 'absent'].filter((c) => b.classList.contains(c)).join(' ')]),
      vram: el.querySelector('.vram-check').textContent,
    };
  };

  it('have a box per GPU of the host, and mark those a loadout names beyond them', async () => {
    const { container } = await renderPage('/loadout', {
      overrides: { ...host([0, 1]).overrides, 'GET /loadouts': LOADOUTS },
    });
    expect(card(container, 'on-both').boxes).toEqual([[0, 'claimed'], [1, 'claimed']]);
    expect(card(container, 'on-both').vram).toMatch(/GiB avail/);
    expect(card(container, 'on-four').boxes)
      .toEqual([[0, 'claimed'], [1, 'claimed'], [2, 'claimed absent'], [3, 'claimed absent']]);
    expect(card(container, 'on-four').vram).toBe('~96 GiB · GPUs 2, 3 not found✗');
    expect(card(container, 'on-three').boxes).toEqual([[0, ''], [1, ''], [3, 'claimed absent']]);
    expect(card(container, 'on-three').vram).toBe('~24 GiB · GPU 3 not found✗');
    expect(card(container, 'cpu-only').boxes).toEqual([[0, ''], [1, '']]);
  });

  // The free figure of an empty host is below the card size a loadout names, yet
  // the switch accepts it: the card gives the numbers and leaves the verdict out.
  it.each([
    ['less', 48, 1],
    ['more', 10, 0],
  ])('compare nothing when %s is needed than is free', async (_, required, used) => {
    const { container } = await renderPage('/loadout', {
      overrides: {
        ...host([0, 1]).overrides,
        'GET /status': () => {
          const status = d.status();
          status.gpus = status.gpus.slice(0, 2).map((g, index) => (
            { ...g, index, vram_total_gb: 24, vram_used_gb: used / 2 }));
          return status;
        },
        'GET /loadouts': () => ({ 'on-both': { ...loadout(['0', '1']), vram_required_gb: required } }),
      },
    });
    const line = container.querySelector('.profile-grid .vram-check');
    expect(line.textContent).toBe(`~${required} GiB · ${48 - used} GiB avail`);
    expect(line.className).toBe('vram-check');
  });

  it('follow indices with gaps', async () => {
    const { container } = await renderPage('/loadout', {
      overrides: { ...host([1, 5]).overrides, 'GET /loadouts': LOADOUTS },
    });
    expect(card(container, 'cpu-only').boxes).toEqual([[1, ''], [5, '']]);
    expect(card(container, 'on-three').boxes).toEqual([[1, ''], [3, 'claimed absent'], [5, '']]);
  });

  it.each([
    ['before /status answers', never, 1],
    ['when NVML cannot be read', noTelemetry, 0],
  ])('show only what a loadout names, and nothing as missing, %s', async (_, answer, held) => {
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /status': answer, 'GET /loadouts': LOADOUTS }, wait: false,
    });
    await settle(api, { held });
    expect(card(container, 'on-three').boxes).toEqual([[3, 'claimed']]);
    expect(card(container, 'on-three').vram).toMatch(/free VRAM unknown/);
    expect(card(container, 'cpu-only').boxes).toEqual([]);
  });

  it('keep the box of a GPU that is no longer reported', async () => {
    fakePollTimers();
    const box = host([0, 1]);
    const { container, api } = await renderPage('/loadout', {
      overrides: { ...box.overrides, 'GET /loadouts': LOADOUTS },
    });
    box.now.indices = [0];
    await later(api, 3000);
    expect(card(container, 'on-both').boxes).toEqual([[0, 'claimed'], [1, 'claimed']]);
    expect(card(container, 'on-both').vram).toMatch(/free VRAM unknown/);
  });
});
