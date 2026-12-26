// "Load to Slot" on the Models page starts on the slot the active loadout serves
// from: loading into another one changes nothing for the person who pressed Load.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { appReducer, initialState } from '../../src/context/appReducer';
import { STATUS_POLL_MS } from '../../src/hooks/useGpuStatus';
import * as d from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, openDialog } from './dialogHelpers.jsx';

const ROUTE = '/resources';
const MODEL = 'huihui-qwen3-coder';
const slotList = (model = MODEL) => screen.getByLabelText(`Slot to load ${model} into`);
const shown = () => screen.getAllByLabelText(/^Slot to load /).map((s) => s.value);

// /status says these services are the active loadout's; `run()` changes them.
// `switching()`: as in the middle of a switch, when the old ones are down.
const running = (...services) => {
  let now = { running_services: services, switching: false };
  return {
    run: (...next) => { now = { running_services: next, switching: false }; },
    switching: () => { now = { running_services: [], switching: true }; },
    overrides: { 'GET /status': () => ({ ...d.status(), ...now }) },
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
const loadButton = () => screen.getByRole('button', { name: `Load ${MODEL}` });
const NOT_KNOWN = 'The slot in use is not known yet. Choose a slot before you press Load.';
// Nothing preselected: the list says so, and Load waits and says why.
const expectNoSlot = () => {
  expect(new Set(shown())).toEqual(new Set(['']));
  expect(slotList().selectedOptions[0].textContent).toBe('Choose a slot');
  expect(buttonState(loadButton())).toBe('disabled');
  expect(document.getElementById(loadButton().getAttribute('aria-describedby')).textContent).toBe(NOT_KNOWN);
};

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

  it('preselects nothing until /status answers', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { api } = await renderPage(ROUTE, {
      wait: false,
      overrides: { 'GET /status': () => wait.then(() => ({ ...d.status(), running_services: ['vllm-pair-b'] })) },
    });
    await settle(api, { held: 1 });
    expectNoSlot();
    await act(async () => { release(); });
    await settle(api);
    expect(new Set(shown())).toEqual(new Set(['pair-b']));
    expect(buttonState(loadButton())).toBe('ready');
    expect(document.body.textContent).not.toContain(NOT_KNOWN);
  });

  it('preselects nothing while /status fails, and loads into the slot the user picks', async () => {
    fakePollTimers();
    let broken = true;
    const { api } = await renderPage(ROUTE, {
      overrides: { 'GET /status': () => (broken ? error(500, 'no') : d.status()) },
    });
    expectNoSlot();
    await pick('pair-b');
    expect(buttonState(loadButton())).toBe('ready');
    await pressLoad(api);
    expect(sent(api)).toEqual([{ slot: 'pair-b', model: MODEL }]);

    broken = false;
    await nextPoll(api);
    expect(shown()).toEqual(['4gpu', 'pair-b', '4gpu']);
  });

  it('preselects nothing on a page opened in the middle of a switch', async () => {
    fakePollTimers();
    const loadout = running();
    loadout.switching();
    const { api } = await renderPage(ROUTE, loadout);
    expectNoSlot();
    loadout.run('vllm-pair-b');
    await nextPoll(api);
    expect(new Set(shown())).toEqual(new Set(['pair-b']));
  });

  it.each([
    ['moves to the new slot when a switch has ended', 'vllm-pair-b', 'pair-b'],
    ['stays when a switch fails and the old loadout comes back', 'vllm-pair-a', 'pair-a'],
  ])('%s', async (_, after, slot) => {
    fakePollTimers();
    const loadout = running('vllm-pair-a');
    const { api } = await renderPage(ROUTE, loadout);

    loadout.switching();
    await nextPoll(api);
    expect(new Set(shown())).toEqual(new Set(['pair-a']));
    await pressLoad(api);
    await answer(api, 'Cancel');
    // Still so on a list that is mounted again during the switch.
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: 'Browse Hugging Face' })); });
    await settle(api);
    await act(async () => { fireEvent.click(screen.getByRole('tab', { name: 'Installed' })); });
    await settle(api);
    expect(new Set(shown())).toEqual(new Set(['pair-a']));

    loadout.run(after);
    await nextPoll(api);
    expect(new Set(shown())).toEqual(new Set([slot]));
  });

  it('does not take an answer from before a switch this page started for its end', () => {
    const answered = (state, running_services, now) => appReducer(state,
      { type: 'SET_GPU_STATUS', payload: { running_services, switching: false }, now });
    const before = answered(initialState, ['vllm-pair-a'], 0);
    const started = appReducer(before, { type: 'SWITCH_STARTED', payload: 'inference-pair-b', now: 1 });
    expect(answered(started, [], 2).settledServices).toEqual(['vllm-pair-a']);
  });

  it('follows a switch, but not in a dropdown the user has changed', async () => {
    fakePollTimers();
    const loadout = running('vllm-4gpu');
    const { api } = await renderPage(ROUTE, loadout);
    await pick('pair-b');

    loadout.run('vllm-pair-a');
    await nextPoll(api);
    expect(shown()).toEqual(['pair-a', 'pair-b', 'pair-a']);

    await pressLoad(api);
    expect(sent(api)).toEqual([{ slot: 'pair-b', model: MODEL }]);
    expect(slotList().value).toBe('pair-b');
  });

  it('follows a switch in dropdowns the user has only tabbed through', async () => {
    fakePollTimers();
    const loadout = running('vllm-4gpu');
    const { api } = await renderPage(ROUTE, loadout);
    for (const list of screen.getAllByLabelText(/^Slot to load /)) {
      await act(async () => { list.focus(); });
      await act(async () => { list.blur(); });
    }

    loadout.run('vllm-pair-a');
    await nextPoll(api);
    expect(new Set(shown())).toEqual(new Set(['pair-a']));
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
