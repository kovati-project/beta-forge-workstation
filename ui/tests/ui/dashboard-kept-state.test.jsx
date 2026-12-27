// What the Dashboard knows from before: the activity feed comes back filled, and
// the GPU placeholders are as many as the GPUs last seen.
import { act } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { GPU_COUNT_STORAGE_KEY, loadGpuCount, saveGpuCount } from '../../src/utils/gpus';

const never = () => new Promise(() => {});

const goTo = async (api, route, options) => {
  await act(async () => { window.location.hash = `#${route}`; });
  await settle(api, options);
};

describe('Dashboard > activity, after visiting another page', () => {
  it('shows the last answer at once, while the next one is on its way', async () => {
    let answer = () => d.activity();
    const { container, api } = await renderPage('/dashboard', { overrides: { 'GET /api/activity': () => answer() } });
    const items = () => [...container.querySelectorAll('.activity-item')].map((el) => el.textContent);
    const before = items();
    expect(before.length).toBeGreaterThan(0);

    await goTo(api, '/help');
    answer = never;
    await goTo(api, '/dashboard', { held: 1 });
    expect(items()).toEqual(before);
    expect(container.querySelector('.activity-feed').textContent).not.toMatch(/Loading activity/);
  });

  it('says again that the last read failed, until one succeeds', async () => {
    let answer = () => d.activity();
    const { container, api } = await renderPage('/dashboard', { overrides: { 'GET /api/activity': () => answer() } });
    const warned = () => container.querySelector('.activity-error') !== null;
    await goTo(api, '/help');
    answer = () => error(500, 'no');
    await goTo(api, '/dashboard');
    expect(warned()).toBe(true);
    await goTo(api, '/help');
    answer = never;
    await goTo(api, '/dashboard', { held: 1 });
    expect(container.querySelectorAll('.activity-item').length).toBeGreaterThan(0);
    expect(warned()).toBe(true);
    await goTo(api, '/help', { held: 1 });
    answer = () => d.activity();
    await goTo(api, '/dashboard', { held: 1 });
    expect(warned()).toBe(false);
  });
});

describe('Dashboard > GPU placeholders before the first /status answer', () => {
  const skeletons = async (stored) => {
    if (stored !== null) window.localStorage.setItem(GPU_COUNT_STORAGE_KEY, stored);
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': never }, wait: false });
    return container.querySelectorAll('.gpu-status-row .gpu-card.skeleton').length;
  };

  it.each([
    ['as many as the GPUs last seen', '2', 2],
    ['also for more than four', '8', 8],
    ['4 when none has been seen', null, 4],
    ['4 for a stored value that is no count', 'many', 4],
    ['4 for 0', '0', 4],
    ['4 for an absurd count', '100000', 4],
  ])('%s', async (_, stored, expected) => {
    expect(await skeletons(stored)).toBe(expected);
  });

  it('remembers the count of the GPUs /status lists', async () => {
    const two = { ...d.status(), gpus: d.status().gpus.slice(0, 2) };
    await renderPage('/dashboard', { overrides: { 'GET /status': () => two } });
    expect(window.localStorage.getItem(GPU_COUNT_STORAGE_KEY)).toBe('2');
  });

  it('keeps the old count when the GPUs cannot be read', async () => {
    window.localStorage.setItem(GPU_COUNT_STORAGE_KEY, '2');
    await renderPage('/dashboard', { overrides: { 'GET /status': () => d.statusNoTelemetry() } });
    expect(window.localStorage.getItem(GPU_COUNT_STORAGE_KEY)).toBe('2');
  });

  it('does without a storage that is missing or throws', () => {
    const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('quota'); } };
    for (const storage of [undefined, broken]) {
      expect(loadGpuCount(storage)).toBeNull();
      expect(() => saveGpuCount(storage, 2)).not.toThrow();
    }
  });
});
