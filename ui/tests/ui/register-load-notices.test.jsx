// Register answers with a warning, and Load only repoints a slot link: the Models
// page says both.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { error } from '../../tools/mock-api/index.js';
import { renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, openDialog } from './dialogHelpers.jsx';

const click = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const button = (name) => screen.getByRole('button', { name });
const status = (text) => [...document.querySelectorAll('[role="status"]')].find((n) => text.test(n.textContent));
const noticesOf = (kind) => [...document.querySelectorAll(`.notice-${kind} .notice-text`)].map((n) => n.textContent);

const ROUTE = '/resources';
const WARNED = /^Registered "run-7-final"\. vLLM cannot load this model: .*mount only \/data\/models\/vllm/;

describe('Register', () => {
  it('shows the warning of a success until Rescan', async () => {
    const { api } = await renderPage(ROUTE);
    await click(api, button('Register'));
    expect(status(WARNED)).toBeTruthy();
    expect(noticesOf('warning')).toEqual([]);
    await click(api, button('Rescan'));
    expect(status(WARNED)).toBeUndefined();
  });

  it('says it in a notice to a user who has left', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { api } = await renderPage(ROUTE, {
      overrides: { 'POST /api/models/local/register': () => wait.then(() => ({ status: 'registered', warning: 'no mount' })) },
    });
    await act(async () => { fireEvent.click(button('Register')); });
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    expect(noticesOf('warning')).toEqual([]);
    await act(async () => { release(); });
    await settle(api);
    expect(noticesOf('warning')).toEqual(['Registered "run-7-final". no mount']);
  });
});

const load = async (api, slot, model = 'qwen3.8-27b') => {
  await act(async () => {
    fireEvent.change(screen.getByLabelText(`Slot to load ${model} into`), { target: { value: slot } });
  });
  await click(api, button(`Load ${model}`));
  await confirmIfAsked(api);
};
const EXPLAINED = 'A vLLM server that is already running keeps its model until it restarts; one that '
  + 'is not running reads the slot when it starts. To restart a running one, use Restart Service '
  + 'under Active Slots, or stop its loadout and activate it again. The model name clients ask '
  + 'for does not change: each server keeps the one set in docker/compose.inference.yml. At '
  + 'https://ai.local/v1, kovati-chat also reaches the active loadout\'s chat model.';
const WAS_SET = / was set to /;
const lines = () => [...(status(WAS_SET)?.children ?? [])].map((n) => n.textContent);
const restart = async (api, service) => {
  await click(api, screen.getByTitle(`Restart ${service}`));
  await answer(api, 'Restart');
  // handleRestart waits a second between the stop and the start
  await act(async () => { await new Promise((r) => setTimeout(r, 1100)); });
  await settle(api);
};
const PAIR_A = 'Pair A was set to huihui-qwen3-coder.';
const FOUR = '4-GPU was set to huihui-qwen3-coder.';
const loadBoth = async (api) => {
  await load(api, '4gpu', 'huihui-qwen3-coder');
  await load(api, 'pair-a', 'huihui-qwen3-coder');
};

describe('Load', () => {
  it('keeps a line for each slot, and says once when a server uses it', async () => {
    const { api } = await renderPage(ROUTE);
    await loadBoth(api);
    expect(lines()).toEqual([PAIR_A, FOUR, EXPLAINED]);
    await load(api, '4gpu');
    expect(lines()).toEqual([PAIR_A, '4-GPU was set to qwen3.8-27b.', EXPLAINED]);
  });

  it('keeps the line when a restart fails', async () => {
    const { api } = await renderPage(ROUTE, {
      overrides: { 'POST /api/services/vllm-4gpu/start': () => error(500, 'exited') },
    });
    await loadBoth(api);
    await restart(api, 'vllm-4gpu');
    expect(api.calls.some((c) => c.path === '/api/services/vllm-4gpu/start')).toBe(true);
    expect(lines()).toEqual([PAIR_A, FOUR, EXPLAINED]);
  });

  it('removes the line of a slot once its restart has succeeded', async () => {
    const { api } = await renderPage(ROUTE);
    await loadBoth(api);
    await restart(api, 'vllm-4gpu');
    expect(lines()).toEqual([PAIR_A, EXPLAINED]);
  });

  it('leaves the lines when a later Load fails', async () => {
    let fail = false;
    const { api } = await renderPage(ROUTE, {
      overrides: { 'POST /api/models/vllm/activate': () => (fail ? error(500, 'no') : { status: 'active' }) },
    });
    await loadBoth(api);
    fail = true;
    await load(api, '4gpu');
    expect(screen.getByRole('alert').textContent).toContain('Load failed');
    expect(lines()).toEqual([PAIR_A, FOUR, EXPLAINED]);
  });

  it('asks about what the slot is set to, not what it serves', async () => {
    const { api } = await renderPage(ROUTE);
    await click(api, button('Load huihui-qwen3-coder'));
    expect(openDialog().textContent).toContain('Pair A is set to qwen3.8-27b. Replace it with huihui-qwen3-coder?');
    await answer(api, 'Cancel');
    expect(status(WAS_SET)).toBeUndefined();
  });
});
