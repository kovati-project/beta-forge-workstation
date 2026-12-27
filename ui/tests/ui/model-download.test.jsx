// #361: a Hugging Face download shows its progress (bytes, percent, files, the
// file in flight) and can be cancelled from where it was started.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

afterEach(() => { vi.useRealTimers(); });

const MiB = 1024 * 1024;
const running = {
  status: 'running',
  repo_id: 'Qwen/Qwen3-8B',
  local_name: 'qwen3-8b',
  phase: 'downloading',
  bytes_done: 768 * MiB,
  bytes_total: 1024 * MiB,
  percent: 75,
  files_done: 1,
  files_total: 2,
  current_file: 'model.safetensors',
  files: [
    { path: 'config.json', size: 1024, bytes_done: 1024, done: true },
    { path: 'model.safetensors', size: 1024 * MiB - 1024, bytes_done: 768 * MiB - 1024, done: false },
  ],
};

function backend(initial) {
  const state = { status: initial };
  return {
    state,
    overrides: {
      'GET /api/models/vllm/download/status': () => state.status,
      'POST /api/models/vllm/download/cancel': () => {
        state.status = { ...state.status, status: 'cancelling' };
        return { status: 'cancelling', repo_id: running.repo_id, local_name: running.local_name };
      },
    },
  };
}

describe('Resources > Models download progress and cancel (#361)', () => {
  it('shows bytes, percent, files and the file in flight', async () => {
    const { overrides } = backend(running);
    const { container } = await renderPage('/resources', { overrides });
    const box = within(container).getByTestId('download-progress');
    const text = box.textContent.replace(/\s+/g, ' ');
    expect(text).toMatch(/Downloading Qwen\/Qwen3-8B → qwen3-8b/);
    expect(text).toMatch(/768\.0 MiB of 1\.0 GiB \(75%\) · 1 of 2 files/);
    expect(text).toMatch(/model\.safetensors: 768\.0 MiB of 1024\.0 MiB/);
    const bar = within(box).getByRole('progressbar', { name: /Download progress of Qwen\/Qwen3-8B/ });
    expect(bar.getAttribute('value')).toBe('75');
    expect(bar.getAttribute('max')).toBe('100');
  });

  it('says it is listing files before the totals are known', async () => {
    const { overrides } = backend({ status: 'running', repo_id: 'a/b', local_name: 'b',
      phase: 'listing', bytes_done: 0, bytes_total: null, percent: null, files: [] });
    const { container } = await renderPage('/resources', { overrides });
    const box = within(container).getByTestId('download-progress');
    expect(box.textContent).toMatch(/Listing files…/);
    expect(within(box).getByRole('progressbar').hasAttribute('value')).toBe(false);
  });

  it('Cancel asks the backend to stop and then reports the cancelled download', async () => {
    fakePollTimers();
    const { state, overrides } = backend(running);
    const { container, api } = await renderPage('/resources', { overrides });
    const box = within(container).getByTestId('download-progress');

    await act(async () => { fireEvent.click(within(box).getByRole('button', { name: 'Cancel' })); });
    await settle(api);
    expect(api.callsTo('/api/models/vllm/download/cancel', 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/Cancelling Qwen\/Qwen3-8B/);
    const cancelling = within(container).getByRole('button', { name: 'Cancelling…' });
    expect(buttonState(cancelling)).toBe('busy');

    state.status = { ...running, status: 'cancelled', current_file: null };
    await act(async () => { vi.advanceTimersByTime(2100); });
    await settle(api);
    expect(pageText(container)).toMatch(/Download of Qwen\/Qwen3-8B cancelled/);
    expect(within(container).queryByTestId('download-progress')).toBeNull();
  });

  it('shows why a cancel was refused', async () => {
    const { overrides } = backend(running);
    overrides['POST /api/models/vllm/download/cancel'] = () =>
      reply(409, { detail: 'No download is in progress' });
    const { container, api } = await renderPage('/resources', { overrides });
    await act(async () => {
      fireEvent.click(within(container).getByRole('button', { name: 'Cancel' }));
    });
    await settle(api);
    expect(within(container).getByRole('alert').textContent).toBe('No download is in progress');
  });
});

// The end of a download is said once to a screen reader: not its progress, and
// not an end that happened before the page was opened.
describe('Resources > Models: the end of a download is announced', () => {
  const ENDS = [
    ['done', { status: 'done' }, 'Download complete: qwen3-8b'],
    ['cancelled', { status: 'cancelled' }, 'Download of Qwen/Qwen3-8B cancelled; its partial files were removed.'],
    ['failed', { status: 'error', error: 'disk full' }, 'Download failed: disk full'],
  ];
  const ending = (patch) => ({ ...running, current_file: null, ...patch });
  // What the live regions say about a download's end.
  const announced = (container) => [...container.querySelectorAll('[role="status"]')]
    .map((el) => el.textContent)
    .filter((text) => /Download (complete|failed|of )/.test(text));
  const poll = async (api) => {
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    await settle(api);
  };

  it.each(ENDS)('says it when a running download is %s, not its progress', async (_, patch, text) => {
    fakePollTimers();
    const { state, overrides } = backend(running);
    const { container, api } = await renderPage('/resources', { overrides });
    state.status = { ...running, bytes_done: 800 * MiB, percent: 78 };
    await poll(api);
    expect(pageText(container)).toMatch(/\(78%\)/);
    expect(announced(container)).toEqual([]);

    state.status = ending(patch);
    await poll(api);
    expect(announced(container)).toEqual([text]);
  });

  it.each(ENDS)('says nothing of one that was %s when the page was opened', async (_, patch, text) => {
    const { overrides } = backend(ending(patch));
    const { container } = await renderPage('/resources', { overrides });
    expect(pageText(container)).toContain(text); // shown all the same
    expect(announced(container)).toEqual([]);
  });

  it('keeps one region across Installed and Browse, so it is not said again', async () => {
    fakePollTimers();
    const { state, overrides } = backend(running);
    const { container, api } = await renderPage('/resources', { overrides });
    state.status = ending({ status: 'done' });
    await poll(api);
    const region = [...container.querySelectorAll('[role="status"]')]
      .find((el) => el.textContent === 'Download complete: qwen3-8b');
    for (const tab of ['Browse Hugging Face', 'Installed']) {
      await act(async () => { fireEvent.click(within(container).getByRole('tab', { name: tab })); });
      await settle(api);
      expect(region.isConnected).toBe(true);
      expect(announced(container)).toEqual(['Download complete: qwen3-8b']);
    }
  });

  it('says it again when the next download of the same model ends', async () => {
    fakePollTimers();
    const { state, overrides } = backend(running);
    overrides['POST /api/models/vllm/download'] = () => {
      state.status = running;
      return { status: 'started' };
    };
    const { container, api } = await renderPage('/resources', { overrides });
    state.status = ending({ status: 'done' });
    await poll(api);
    expect(announced(container)).toHaveLength(1);

    const view = within(container);
    await act(async () => {
      fireEvent.change(view.getByLabelText('Repo ID'), { target: { value: running.repo_id } });
      fireEvent.change(view.getByLabelText('Save as'), { target: { value: running.local_name } });
    });
    await act(async () => { fireEvent.click(view.getByRole('button', { name: 'Download' })); });
    await settle(api);
    expect(view.getByTestId('download-progress')).toBeTruthy();
    expect(announced(container)).toEqual([]);

    state.status = ending({ status: 'done' });
    await poll(api);
    expect(announced(container)).toEqual(['Download complete: qwen3-8b']);
  });
});
