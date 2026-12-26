// "Load to Slot" on the Models page starts on the slot the active loadout serves
// from: loading into another one changes nothing for the person who pressed Load.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { STATUS_POLL_MS } from '../../src/hooks/useGpuStatus';
import * as d from '../../tools/mock-api/data.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, openDialog } from './dialogHelpers.jsx';

const ROUTE = '/resources';
const MODEL = 'huihui-qwen3-coder';
const slotList = (model = MODEL) => screen.getByLabelText(`Slot to load ${model} into`);
const shown = () => screen.getAllByLabelText(/^Slot to load /).map((s) => s.value);

// /status says these services are the active loadout's; `run()` changes them.
const running = (...services) => {
  let now = services;
  return {
    run: (...next) => { now = next; },
    overrides: { 'GET /status': () => ({ ...d.status(), running_services: now }) },
  };
};
const nextPoll = async (api) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(STATUS_POLL_MS); });
  await settle(api);
};
const pick = async (slot, model) => {
  await act(async () => { fireEvent.change(slotList(model), { target: { value: slot } }); });
};
const pressLoad = async (api) => {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: `Load ${MODEL}` })); });
  await settle(api);
};
const sent = (api) => api.callsTo('/api/models/vllm/activate', 'POST').map((c) => c.body);

describe('Load to Slot: the preselected slot', () => {
  it.each([
    ['vllm-4gpu', ['vllm-4gpu', 'vllm-embed'], '4gpu'],
    ['vllm-pair-a', ['vllm-pair-a', 'vllm-embed'], 'pair-a'],
    ['vllm-pair-b', ['comfyui', 'vllm-pair-b'], 'pair-b'],
    ['both pairs: the first listed', ['vllm-pair-b', 'vllm-pair-a'], 'pair-a'],
    ['no loadout active: the default one\'s', [], '4gpu'],
    ['servers that use no slot: the default one\'s', ['vllm-huihui', 'vllm-embed'], '4gpu'],
  ])('%s', async (_, services, slot) => {
    const { api } = await renderPage(ROUTE, running(...services));
    expect(shown().length).toBeGreaterThan(1);
    expect(new Set(shown())).toEqual(new Set([slot]));

    await pressLoad(api);
    await confirmIfAsked(api);
    expect(sent(api)).toEqual([{ slot, model: MODEL }]);
  });

  it('follows the status when it answers after the list', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { api } = await renderPage(ROUTE, {
      wait: false,
      overrides: { 'GET /status': () => wait.then(() => ({ ...d.status(), running_services: ['vllm-pair-b'] })) },
    });
    await settle(api, { held: 1 });
    expect(slotList().value).toBe('4gpu');
    await act(async () => { release(); });
    await settle(api);
    expect(slotList().value).toBe('pair-b');
  });

  it('follows a switch, but not in a dropdown the user has chosen in or focused', async () => {
    fakePollTimers();
    const loadout = running('vllm-4gpu');
    const { api } = await renderPage(ROUTE, loadout);
    const [focused, , untouched] = d.vllmLocal().models.map((m) => m.name); // MODEL is the second
    await pick('pair-b');
    // Choosing the slot already shown fires no change event.
    await act(async () => { slotList(focused).focus(); });

    loadout.run('vllm-pair-a');
    await nextPoll(api);
    expect(slotList(untouched).value).toBe('pair-a');
    expect(slotList(focused).value).toBe('4gpu');
    expect(slotList().value).toBe('pair-b');

    await pressLoad(api);
    await confirmIfAsked(api);
    expect(sent(api)).toEqual([{ slot: 'pair-b', model: MODEL }]);
    expect(slotList().value).toBe('pair-b');
  });

  it('keeps the slot Load was pressed with while it asks and loads', async () => {
    fakePollTimers();
    const loadout = running('vllm-4gpu');
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { api } = await renderPage(ROUTE, {
      overrides: { ...loadout.overrides, 'POST /api/models/vllm/activate': () => wait.then(() => ({ status: 'active' })) },
    });
    await pressLoad(api);
    loadout.run('vllm-pair-a');
    await nextPoll(api);
    expect(openDialog().textContent).toContain('4-GPU is set to');
    expect(slotList().value).toBe('4gpu');

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Replace' })); });
    await settle(api, { held: 1 });
    expect(slotList().value).toBe('4gpu');
    expect(sent(api)).toEqual([{ slot: '4gpu', model: MODEL }]);

    await act(async () => { release(); });
    await settle(api);
    // The dropdown was never used, so it follows the loadout again.
    expect(slotList().value).toBe('pair-a');
  });

  it('follows the loadout again after Load is cancelled', async () => {
    fakePollTimers();
    const loadout = running('vllm-4gpu');
    const { api } = await renderPage(ROUTE, loadout);
    await pressLoad(api);
    await answer(api, 'Cancel');

    loadout.run('vllm-pair-b');
    await nextPoll(api);
    expect(slotList().value).toBe('pair-b');
    expect(sent(api)).toEqual([]);
  });
});
