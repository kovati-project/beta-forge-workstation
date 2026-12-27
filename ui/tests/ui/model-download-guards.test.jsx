// #398: no silent overwrite of a model, incomplete downloads can be resumed or
// deleted, one POST per double click, and the status poll follows the shared
// poll rules.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { vllmLocal } from '../../tools/mock-api/data.js';

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
});

const DOWNLOAD = '/api/models/vllm/download';
const STATUS = '/api/models/vllm/download/status';

const running = (name) => ({
  status: 'running', repo_id: 'org/new', local_name: name, phase: 'listing',
  bytes_done: 0, bytes_total: null, percent: null, files: [],
});

const withIncomplete = (...items) => ({
  ...vllmLocal(),
  incomplete: items.map((d) => d.name),
  incomplete_downloads: items,
});

async function open(overrides = {}) {
  const view = await renderPage('/resources', { overrides });
  const q = within(view.container);
  const click = async (el) => {
    await act(async () => { fireEvent.click(el); });
    await settle(view.api);
  };
  const fill = async (repo, name) => {
    await act(async () => {
      fireEvent.change(q.getByLabelText('Repo ID'), { target: { value: repo } });
    });
    await act(async () => {
      fireEvent.change(q.getByLabelText('Save as'), { target: { value: name } });
    });
  };
  const button = (name) => q.getByRole('button', { name });
  const posts = () => view.api.callsTo(DOWNLOAD, 'POST');
  return { ...view, q, click, fill, button, posts };
}

describe('downloading under the name of an existing model', () => {
  it('asks first, naming the slots that serve it, and Cancel sends nothing', async () => {
    const t = await open();
    await t.fill('other/repo', 'qwen3.8-27b');
    await t.click(t.button('Download'));
    const dialog = screen.getByRole('dialog', { name: 'Replace qwen3.8-27b?' });
    expect(dialog.textContent).toMatch(/Pair A and 4-GPU serves it/);
    await t.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(t.posts()).toHaveLength(0);
    expect(buttonState(t.button('Download'))).toBe('ready');
  });

  it('sends overwrite: true once confirmed', async () => {
    const t = await open();
    await t.fill('other/repo', 'qwen3.8-27b');
    await t.click(t.button('Download'));
    await t.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Replace' }));
    expect(t.posts().map((c) => c.body)).toEqual([
      { repo_id: 'other/repo', local_name: 'qwen3.8-27b', overwrite: true },
    ]);
  });

  it('does not ask for a new name, and does not send overwrite', async () => {
    const t = await open();
    await t.fill('other/repo', 'brand-new');
    await t.click(t.button('Download'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()[0].body.overwrite).toBe(false);
  });

  it('asks from Browse Hugging Face too', async () => {
    const t = await open({
      'GET /api/models/vllm/local': () => ({
        ...vllmLocal(), models: [{ name: 'qwen3-8b', size_gb: 1, registered_from: null }],
      }),
    });
    await t.click(t.q.getByRole('tab', { name: 'Browse Hugging Face' }));
    await t.click(t.button('Search'));
    await t.click(t.button('Download for vLLM'));
    expect(screen.getByRole('dialog', { name: 'Replace qwen3-8b?' })).toBeTruthy();
    expect(t.posts()).toHaveLength(0);
  });

  it('leaves a registered name to the backend, which refuses it', async () => {
    const t = await open({
      'POST /api/models/vllm/download': () =>
        reply(409, { detail: 'run-6-final is already a link; pick another name' }),
    });
    await t.fill('other/repo', 'run-6-final');
    await t.click(t.button('Download'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.q.getByRole('alert').textContent).toMatch(/already a link/);
  });
});

// A folder without weights (what a GGUF-only repo used to leave) is listed apart.
describe('a model folder without weights', () => {
  const left = { name: 'left-behind', size_gb: 0, reason: 'No model weights that vLLM can load are in this folder' };
  const local = () => ({ ...vllmLocal(), not_ready: [left] });

  it('is listed as not ready, with the reason and no Load button', async () => {
    const t = await open({ 'GET /api/models/vllm/local': local });
    const row = t.q.getByRole('cell', { name: /^left-behind/ }).closest('tr');
    expect(row.textContent).toContain(left.reason);
    expect(pageText(t.container)).toMatch(/Not ready for vLLM/);
    expect(t.q.queryByRole('button', { name: 'Load left-behind' })).toBeNull();
  });

  it('is downloaded into only after the same question as a model', async () => {
    const t = await open({ 'GET /api/models/vllm/local': local });
    await t.fill('org/new', 'left-behind');
    await t.click(t.button('Download'));
    expect(t.posts()).toHaveLength(0);
    await t.click(within(screen.getByRole('dialog', { name: 'Replace left-behind?' }))
      .getByRole('button', { name: 'Replace' }));
    expect(t.posts()[0].body.overwrite).toBe(true);
  });
});

describe('double submit', () => {
  it('sends one POST and disables every Download button while it starts', async () => {
    let release;
    const t = await open({
      'POST /api/models/vllm/download': () => new Promise((r) => { release = r; }),
    });
    await t.fill('org/new', 'new');
    const btn = t.button('Download');
    await act(async () => {
      fireEvent.click(btn);
      fireEvent.click(btn);
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 100)); });
    expect(t.posts()).toHaveLength(1);
    expect(buttonState(t.button('Starting…'))).toBe('busy');
    await act(async () => { release({ status: 'started' }); });
    await settle(t.api);
    expect(t.q.queryByRole('alert')).toBeNull();
    expect(buttonState(t.button('Downloading…'))).toBe('busy');
  });
});

describe('incomplete downloads', () => {
  const half = { name: 'half', repo_id: 'org/half', size_gb: 12.3 };

  it('are listed with their repo and can be resumed under the same name', async () => {
    const t = await open({ 'GET /api/models/vllm/local': () => withIncomplete(half) });
    expect(pageText(t.container)).toMatch(/Incomplete downloads/);
    expect(pageText(t.container)).toMatch(/from org\/half/);
    await t.click(t.button('Resume half'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()[0].body).toEqual({ repo_id: 'org/half', local_name: 'half', overwrite: false });
    // while it downloads it has a progress box, not a row
    expect(t.q.queryByRole('button', { name: 'Resume half' })).toBeNull();
  });

  it('are not listed while they are the running download', async () => {
    const t = await open({
      'GET /api/models/vllm/local': () => withIncomplete(half),
      [`GET ${STATUS}`]: () => running('half'),
    });
    expect(pageText(t.container)).not.toMatch(/Incomplete downloads/);
  });

  it('are deleted only after a confirmation', async () => {
    let items = [half];
    const t = await open({
      'GET /api/models/vllm/local': () => withIncomplete(...items),
      'DELETE /api/models/vllm/incomplete/half': () => { items = []; return { status: 'deleted' }; },
    });
    const sent = () => t.api.callsTo('/api/models/vllm/incomplete/half', 'DELETE');
    await t.click(t.button('Delete half'));
    const dialog = screen.getByRole('dialog', { name: 'Delete half?' });
    await t.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(sent()).toHaveLength(0);

    await t.click(t.button('Delete half'));
    await t.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    expect(sent()).toHaveLength(1);
    expect(pageText(t.container)).not.toMatch(/Incomplete downloads/);
  });

  it('show why a delete was refused', async () => {
    const t = await open({
      'GET /api/models/vllm/local': () => withIncomplete(half),
      'DELETE /api/models/vllm/incomplete/half': () =>
        reply(409, { detail: 'vllm-huihui serves half; stop it first' }),
    });
    await t.click(t.button('Delete half'));
    await t.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    expect(t.q.getByRole('alert').textContent).toBe('Delete failed: half: vllm-huihui serves half; stop it first');
  });

  it('cannot be deleted while a slot points at them, or resumed without a repo', async () => {
    const t = await open({
      'GET /api/models/vllm/local': () => ({
        ...withIncomplete({ name: 'served', repo_id: null, size_gb: 1 }),
        slots: { 'pair-a': 'served', 'pair-b': null, '4gpu': null },
      }),
    });
    expect(t.button('Delete served').disabled).toBe(true);
    expect(t.button('Resume served').disabled).toBe(true);
    expect(pageText(t.container)).toMatch(/Pair A points at it/);
  });
});

describe('the status poll', () => {
  const tick = async (api, ms = 2100) => {
    await act(async () => { vi.advanceTimersByTime(ms); });
    await settle(api);
  };

  it('asks once when nothing is downloading', async () => {
    fakePollTimers();
    const t = await open();
    await tick(t.api, 10000);
    expect(t.api.callsTo(STATUS, 'GET')).toHaveLength(1);
  });

  it('stops while the tab is hidden', async () => {
    fakePollTimers();
    const t = await open({ [`GET ${STATUS}`]: () => running('new') });
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    const before = t.api.callsTo(STATUS, 'GET').length;
    await tick(t.api, 10000);
    expect(t.api.callsTo(STATUS, 'GET')).toHaveLength(before);
  });

  it('has one request in flight at a time', async () => {
    fakePollTimers();
    let first = true;
    const t = await open({
      [`GET ${STATUS}`]: () => {
        if (first) { first = false; return running('new'); }
        return new Promise(() => {});
      },
    });
    const before = t.api.callsTo(STATUS, 'GET').length;
    await act(async () => { vi.advanceTimersByTime(10000); });
    expect(t.api.callsTo(STATUS, 'GET').length - before).toBeLessThanOrEqual(1);
  });

  it('a late answer to Cancel does not bring back "Cancelling" after the end', async () => {
    fakePollTimers();
    let status = running('new');
    let release;
    const t = await open({
      [`GET ${STATUS}`]: () => status,
      'POST /api/models/vllm/download/cancel': () => new Promise((r) => { release = r; }),
    });
    await act(async () => { fireEvent.click(t.button('Cancel')); });
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel download' }));
    });
    await settle(t.api, { held: 1 });
    status = { ...status, status: 'cancelled' };
    await act(async () => { vi.advanceTimersByTime(2100); });
    await act(async () => { await new Promise((r) => setTimeout(r, 100)); });
    expect(pageText(t.container)).toMatch(/Download of org\/new cancelled/);
    await act(async () => { release({ status: 'cancelling' }); });
    await act(async () => { await new Promise((r) => setTimeout(r, 100)); });
    expect(pageText(t.container)).not.toMatch(/Cancelling/);
    expect(pageText(t.container)).toMatch(/Download of org\/new cancelled/);
  });
});
