// A GPU card, a loadout card and the training GPU step show an NVLink bridge only
// when the host has both of its GPUs, as the topology diagram does.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

// GET /status of a host with these GPUs, labelled as the built-in profiles do.
const host = (indices) => ({ 'GET /status': () => ({ ...d.status(), gpus: indices.map((i) => d.status().gpus[i]) }) });

describe('Dashboard GPU cards', () => {
  const badges = async (indices) => {
    const { container } = await renderPage('/dashboard', { overrides: host(indices) });
    return [...container.querySelectorAll('.gpu-status-row .gpu-card')]
      .map((card) => card.querySelector('.gpu-card-bridge-badge')?.textContent ?? null);
  };

  it.each([
    ['two pairs on four GPUs', [0, 1, 2, 3], ['Bridge A', 'Bridge B', 'Bridge B', 'Bridge A']],
    // GPU 0 carries "Bridge A" and GPU 1 "Bridge B", and neither partner exists.
    ['none without a partner', [0, 1], [null, null]],
    ['one pair', [0, 3], ['Bridge A', 'Bridge A']],
    ['the pair that is whole', [0, 1, 2], [null, 'Bridge B', 'Bridge B']],
  ])('%s', async (_, indices, expected) => {
    expect(await badges(indices)).toEqual(expected);
  });
});

describe('Loadout cards', () => {
  const bridges = async (indices) => {
    const { container } = await renderPage('/loadout', { overrides: host(indices) });
    const card = [...container.querySelectorAll('.profile-card')]
      .find((el) => el.querySelector('.profile-name').textContent === 'inference-4gpu');
    return card.querySelector('.mini-bridge-indicator')?.textContent ?? null;
  };

  it('names both bridges on four GPUs', async () => {
    expect(await bridges([0, 1, 2, 3])).toMatch(/^Bridge A \+ Bridge B/);
  });

  it('names only the bridge whose GPUs the host has', async () => {
    expect(await bridges([0, 1, 2])).toMatch(/^Bridge B/);
  });

  it('names none when no pair is whole', async () => {
    expect(await bridges([0, 1])).toBeNull();
  });
});

describe('Training > GPU assignment', () => {
  const line = async (indices) => {
    const { container, api } = await renderPage('/training', {
      overrides: {
        ...host(indices),
        'GET /api/storage/list': () => ({ path: '/x', files: [{ name: 'train.jsonl', size: 100, is_dir: false }] }),
        'GET /api/storage/preview': () => ({ path: '/x', lines: ['{}'], total_lines: 1 }),
      },
    });
    const click = async (name) => {
      await act(async () => { fireEvent.click(within(container).getByRole('button', { name })); });
      await settle(api);
    };
    await click(/Text Model/);
    await click('train.jsonl');
    await click(/^Next/);
    // One that fits two GPUs: a model too large for them blocks the step.
    await act(async () => {
      fireEvent.change(within(container).getByLabelText('Base model'), { target: { value: 'qwen2.5-7b-instruct' } });
    });
    await click(/^Next/);
    await click(/^Next/);
    expect(within(container).getByRole('heading', { name: 'GPU ASSIGNMENT' })).toBeTruthy();
    return container.querySelector('.text-lora-gpu .bridge-line')?.textContent ?? null;
  };

  it('draws the bridges of four GPUs', async () => {
    expect(await line([0, 1, 2, 3])).toBe('Bridge A ━━━━━ Bridge B ━━━━━');
  });

  it('draws none to a GPU the host does not have', async () => {
    expect(await line([0, 1])).toBeNull();
  });
});
