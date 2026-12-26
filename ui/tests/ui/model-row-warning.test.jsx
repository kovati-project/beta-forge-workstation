// A model the vLLM containers cannot see carries a `warning` in both model lists:
// the row says so, and Load is off, since activate answers 409 for it.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { NOT_MOUNTED, vllmLocal } from '../../tools/mock-api/data.js';
import { renderPage, settle } from './helpers.jsx';

const ROUTE = '/resources';
const SHORT = 'vLLM cannot load this model';
const sections = () => [...document.querySelectorAll('.vllm-section')];
const rowOf = (section, name) => [...section.querySelectorAll('tbody tr')]
  .find((r) => r.querySelector('.model-name').firstChild.textContent === name);
const loadButton = (name) => screen.getByRole('button', { name: `Load ${name}` });
const described = (el) => document.getElementById(el.getAttribute('aria-describedby'))?.textContent;
const times = (section, text) => section.textContent.split(text).length - 1;
const row = (name, warning) => ({ name, size_gb: 1, registered_from: '/data/checkpoints/x', warning });

describe('a model vLLM cannot load', () => {
  it('is marked in both lists, with the full text once per list', async () => {
    await renderPage(ROUTE);
    const [vllm, local] = sections();
    expect(rowOf(vllm, 'run-6-final').textContent).toContain(`${SHORT} (see above)`);
    expect(rowOf(vllm, 'qwen3.8-27b').textContent).not.toContain(SHORT);
    expect(rowOf(local, 'run-7-final').textContent).toContain(`${SHORT} (see above)`);
    expect(rowOf(local, 'run-6-final').textContent).toContain(`${SHORT} (see above)`);
    expect(times(vllm, NOT_MOUNTED)).toBe(1);
    expect(times(local, NOT_MOUNTED)).toBe(1);
  });

  it('cannot be loaded, and Load says why', async () => {
    await renderPage(ROUTE);
    expect(loadButton('run-6-final').disabled).toBe(true);
    expect(described(loadButton('run-6-final'))).toBe(NOT_MOUNTED);
    expect(loadButton('qwen3.8-27b').disabled).toBe(false);
    expect(loadButton('qwen3.8-27b').hasAttribute('aria-describedby')).toBe(false);
  });

  it('is refused by the mock API as by the real one', async () => {
    const { api } = await renderPage(ROUTE);
    const res = await api.fetch('/api/models/vllm/activate', {
      method: 'POST', body: JSON.stringify({ slot: 'pair-a', model: 'run-6-final' }),
    });
    expect([res.status, (await res.json()).detail.message]).toEqual([409, NOT_MOUNTED]);
  });

  it('numbers the notes when the texts differ', async () => {
    await renderPage(ROUTE, {
      overrides: {
        'GET /api/models/vllm/local': () => ({ ...vllmLocal(), models: [row('a', 'first'), row('b', 'second'), row('c', 'first')] }),
      },
    });
    const [vllm] = sections();
    expect([...vllm.querySelectorAll('.warning-banner')].map((n) => n.textContent))
      .toEqual(['Note 1: first', 'Note 2: second']);
    expect(rowOf(vllm, 'b').textContent).toContain('(note 2 above)');
    expect(rowOf(vllm, 'c').textContent).toContain('(note 1 above)');
    expect(described(loadButton('b'))).toBe('Note 2: second');
  });

  it('can be loaded after its folder was moved and Rescan pressed, without a reload', async () => {
    let models = [row('mine', NOT_MOUNTED)];
    const { api } = await renderPage(ROUTE, {
      overrides: { 'GET /api/models/vllm/local': () => ({ ...vllmLocal(), models }) },
    });
    expect(loadButton('mine').disabled).toBe(true);
    models = [row('mine')];
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Rescan' })); });
    await settle(api);
    expect(loadButton('mine').disabled).toBe(false);
    expect(sections()[0].textContent).not.toContain(SHORT);
  });

  it('has the text once after Register, in Register\'s answer', async () => {
    const { api } = await renderPage(ROUTE);
    const [, local] = sections();
    await act(async () => { fireEvent.click(within(local).getByRole('button', { name: 'Register' })); });
    await settle(api);
    expect(times(local, NOT_MOUNTED)).toBe(1);
    expect(local.querySelector('.warning-banner').textContent).toBe(`Registered "run-7-final". ${NOT_MOUNTED}`);
    await act(async () => { fireEvent.click(within(local).getByRole('button', { name: 'Rescan' })); });
    await settle(api);
    expect(local.querySelector('.warning-banner').textContent).toBe(NOT_MOUNTED);
  });
});
