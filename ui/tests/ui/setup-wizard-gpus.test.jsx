// The wizards' step bars say the current and completed steps aloud, not only by colour; the
// hardware step announces a failed detection and claims no NVLink speed the probe did not
// measure; the loadout step says which cards cannot start on the GPUs found.
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { ProgressIndicator } from '../../src/components/ProgressIndicator';
import ProgressBar from '../../src/components/setup/ProgressBar';
import Step1Hardware from '../../src/components/setup/Step1Hardware';
import Step2Profile from '../../src/components/setup/Step2Profile';

// What a screen reader reads of each step: its text without the aria-hidden parts.
const spoken = (item) => {
  const copy = item.cloneNode(true);
  copy.querySelectorAll('[aria-hidden="true"]').forEach((el) => el.remove());
  return [...copy.querySelectorAll('*')].filter((el) => !el.children.length && el.textContent)
    .map((el) => el.textContent).join(' ');
};
const steps = (name) => {
  const list = screen.getByRole('list', { name });
  expect(list.tagName).toBe('OL');
  const items = within(list).getAllByRole('listitem');
  expect([...list.children]).toEqual(items);
  return items;
};
const current = (items) => items.map((li) => li.getAttribute('aria-current'));

describe('setup wizard step bar', () => {
  it('marks the current step and says which are completed, without reading the tick', () => {
    render(<ProgressBar currentStep={2} completed={[0, 1]} />);
    const items = steps('Setup progress');
    expect(items.map(spoken)).toEqual([
      'Hardware completed', 'Loadout completed', '3 Secrets', '4 Network',
      '5 Provision', '6 Validate', '7 Complete',
    ]);
    expect(current(items)).toEqual([null, null, 'step', null, null, null, null]);
    expect(within(items[0]).getByText('completed').className).toBe('visually-hidden');
    expect(within(items[0]).getByText('✓').getAttribute('aria-hidden')).toBe('true');
  });

  it('a step gone back to is current and still completed, as it is drawn', () => {
    render(<ProgressBar currentStep={1} completed={[0, 1, 2]} />);
    const items = steps('Setup progress');
    expect(items.slice(0, 3).map(spoken)).toEqual(
      ['Hardware completed', 'Loadout completed', 'Secrets completed']);
    expect(current(items).slice(0, 3)).toEqual([null, 'step', null]);
  });
});

describe('training wizard step bar', () => {
  it('marks the current step and says which are completed', () => {
    render(<ProgressIndicator currentStep={3} totalSteps={4} stepNames={['Dataset', 'Annotation', 'Config', 'Launch']} />);
    const items = steps('Training steps');
    expect(items.map(spoken)).toEqual(
      ['1 Dataset completed', '2 Annotation completed', '3 Config', '4 Launch']);
    expect(current(items)).toEqual([null, null, 'step', null]);
    expect(within(items[0]).getByText('completed').className).toBe('visually-hidden');
  });
});

describe('hardware step', () => {
  it('shows dashes for a data disk the probe could not read', () => {
    const hardware = { ...d.setupProbe(), storage: { data_path: '/data', total_gb: null, free_gb: null } };
    const { container } = render(<Step1Hardware hardware={hardware} onData={() => {}} onComplete={() => {}} />);
    expect(container.textContent).toContain('— GiB total · — GiB free');
  });

  it('names the NVLink pairs without a speed the probe did not measure', () => {
    const { container } = render(<Step1Hardware hardware={d.setupProbe()} onData={() => {}} onComplete={() => {}} />);
    expect([...container.querySelectorAll('.nvlink-item')].map((p) => p.textContent))
      .toEqual(['GPU 0 ↔ GPU 3', 'GPU 1 ↔ GPU 2']);
    expect(container.textContent).not.toMatch(/GB\/s/);
  });

  it('announces a failed detection', async () => {
    const api = createMockApi({ overrides: { 'POST /api/setup/probe': () => reply(500, { detail: 'no driver' }) } });
    globalThis.fetch = window.fetch = api.fetch;
    render(<Step1Hardware onData={() => {}} onComplete={() => {}} />);
    await settle(api);
    expect(screen.getByRole('alert').textContent).toMatch(/GPU detection failed: .*no driver/);
  });
});

describe('loadout step', () => {
  const show = async (answer) => {
    const api = createMockApi({ overrides: { 'POST /api/setup/recommend': () => answer } });
    globalThis.fetch = window.fetch = api.fetch;
    render(<Step2Profile hardware={d.setupProbe()} onData={() => {}} onComplete={() => {}} />);
    await settle(api);
  };
  const described = (name) => {
    const id = screen.getByRole('radio', { name }).getAttribute('aria-describedby');
    return id && document.getElementById(id).textContent;
  };

  it('says on a card which GPUs it needs and were not found; the card stays selectable', async () => {
    await show({ recommended: 'idle', reason: 'x', missing_gpus: { 'inference-pair-a': [3], 'inference-4gpu': [2, 3] } });
    expect(described('NVLink Pair A')).toBe('Cannot start here: GPU 3 was not found.');
    expect(described('All 4 GPUs')).toBe('Cannot start here: GPUs 2, 3 were not found.');
    expect(described('Idle')).toBeNull();
    expect(screen.getByRole('radio', { name: 'NVLink Pair A' }).disabled).toBe(false);
    expect(screen.getAllByText(/Cannot start here/)).toHaveLength(2);
  });

  it('says on a card what memory it needs and what was found; the card stays selectable', async () => {
    await show({
      recommended: 'idle', reason: 'x', missing_gpus: { 'inference-pair-b': [2] },
      short_memory: {
        'inference-4gpu': { required_gb: 90, gpus: [0, 1, 2, 3], min_per_gpu_gb: 22, short: [{ gpu: 3, vram_gb: 8 }] },
        'inference-pair-a': { required_gb: 44, gpus: [0, 3], min_per_gpu_gb: 21.5, short: [{ gpu: 0, vram_gb: 16 }, { gpu: 3, vram_gb: 8 }] },
      },
    });
    expect(described('All 4 GPUs')).toBe(
      'Not enough GPU memory: needs at least 22 GiB on each of GPUs 0, 1, 2, 3; GPU 3 has 8 GiB.');
    expect(described('NVLink Pair A')).toBe(
      'Not enough GPU memory: needs at least 21.5 GiB on each of GPUs 0, 3; GPU 0 has 16 GiB, GPU 3 has 8 GiB.');
    expect(described('NVLink Pair B')).toBe('Cannot start here: GPU 2 was not found.');
    expect(described('Idle')).toBeNull();
    expect(screen.getByRole('radio', { name: 'All 4 GPUs' }).disabled).toBe(false);
  });
});
