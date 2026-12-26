// Register answers with a warning, and Load only repoints a slot link: the Models
// page says both.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import * as data from '../../tools/mock-api/data.js';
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
const NEXT = /is used the next time a loadout with/;
const RUNNING = /is running and keeps the model it started with until it restarts/;

describe('Load', () => {
  it('says when the slot is used if its server is not running', async () => {
    const { api } = await renderPage(ROUTE);
    await load(api, 'pair-b');
    expect(status(NEXT).textContent).toBe(
      'Pair B is now set to qwen3.8-27b. It is used the next time a loadout with vllm-pair-b is activated.');
    expect(status(RUNNING)).toBeUndefined();
  });

  it('says a running server keeps its model, until Restart Service is pressed', async () => {
    const { api } = await renderPage(ROUTE);
    await load(api, '4gpu', 'huihui-qwen3-coder');
    expect(status(RUNNING).textContent).toBe(
      '4-GPU is now set to huihui-qwen3-coder. vllm-4gpu is running and keeps the model it started with '
      + 'until it restarts. To switch it now, press Restart Service under Active Slots.');
    await click(api, screen.getAllByTitle('Restart vllm-4gpu')[0]);
    await answer(api, 'Restart');
    expect(status(RUNNING)).toBeUndefined();
  });

  it('does not claim a stopped service is running', async () => {
    const services = data.services();
    services['vllm-4gpu'].status = 'stopped';
    const { api } = await renderPage(ROUTE, { overrides: { 'GET /api/services': () => services } });
    await load(api, '4gpu');
    expect(status(RUNNING)).toBeUndefined();
    expect(status(NEXT)).toBeTruthy();
  });

  it('asks about what the slot is set to, not what it serves', async () => {
    const { api } = await renderPage(ROUTE);
    await click(api, button('Load huihui-qwen3-coder'));
    expect(openDialog().textContent).toContain('Pair A is set to qwen3.8-27b. Replace it with huihui-qwen3-coder?');
    await answer(api, 'Cancel');
    expect(status(NEXT)).toBeUndefined();
  });
});
