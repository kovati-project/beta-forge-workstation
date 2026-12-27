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

// A start the status then reports, as the backend's does.
function starts(name, post = () => ({ status: 'started', new_folder: true })) {
  let status = {};
  return {
    [`GET ${STATUS}`]: () => status,
    [`POST ${DOWNLOAD}`]: async (req) => {
      const answer = await post(req);
      status = running(name);
      return answer;
    },
  };
}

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

describe('the name suggested for a repo id', () => {
  const REPO = 'Qwen/Qwen2.5-32B-Instruct';
  const onDisk = (names, incomplete = []) => () => ({
    ...withIncomplete(...incomplete),
    models: names.map((name) => ({ name, size_gb: 1, registered_from: null })),
  });
  const enterRepo = async (t, repo = REPO) => {
    await act(async () => {
      fireEvent.change(t.q.getByLabelText('Repo ID'), { target: { value: repo } });
    });
  };
  const saveAs = (t) => t.q.getByLabelText('Save as').value;

  // The training wizard names the folder so.
  it('is in lower case', async () => {
    const t = await open();
    await enterRepo(t);
    expect(saveAs(t)).toBe('qwen2.5-32b-instruct');
    await t.click(t.button('Download'));
    expect(t.posts()[0].body.local_name).toBe('qwen2.5-32b-instruct');
  });

  it('is that of a folder already there with capitals, so the download asks first', async () => {
    const t = await open({ 'GET /api/models/vllm/local': onDisk(['Qwen2.5-32B-Instruct']) });
    await enterRepo(t);
    expect(saveAs(t)).toBe('Qwen2.5-32B-Instruct');
    await t.click(t.button('Download'));
    expect(screen.getByRole('dialog', { name: 'Replace Qwen2.5-32B-Instruct?' })).toBeTruthy();
    expect(t.posts()).toHaveLength(0);
  });

  it('is that of an unfinished download with capitals, which is then resumed', async () => {
    const part = { name: 'Qwen2.5-32B-Instruct', repo_id: REPO, size_gb: 1 };
    const t = await open({ 'GET /api/models/vllm/local': onDisk([], [part]) });
    await enterRepo(t);
    expect(saveAs(t)).toBe('Qwen2.5-32B-Instruct');
  });

  it('prefers the lower-case folder when there is one of each', async () => {
    const t = await open({
      'GET /api/models/vllm/local': onDisk(['Qwen2.5-32B-Instruct', 'qwen2.5-32b-instruct']),
    });
    await enterRepo(t);
    expect(saveAs(t)).toBe('qwen2.5-32b-instruct');
  });

  it('ignores spaces around the repo id', async () => {
    const t = await open({ 'GET /api/models/vllm/local': onDisk(['Qwen2.5-32B-Instruct']) });
    await enterRepo(t, `  ${REPO}  `);
    expect(saveAs(t)).toBe('Qwen2.5-32B-Instruct');
  });

  it.each([
    ['the lower-case one', ['QWEN2.5-32B-INSTRUCT', 'Qwen2.5-32B-Instruct', 'qwen2.5-32b-instruct'], 'qwen2.5-32b-instruct'],
    ['else the one spelled as the repo', ['QWEN2.5-32B-INSTRUCT', 'Qwen2.5-32B-Instruct'], 'Qwen2.5-32B-Instruct'],
  ])('of folders that differ only in case takes %s', async (_, names, want) => {
    const t = await open({ 'GET /api/models/vllm/local': onDisk(names) });
    await enterRepo(t);
    expect(saveAs(t)).toBe(want);
  });

  it('follows the model list when that arrives after the repo id', async () => {
    let release;
    const view = await renderPage('/resources', {
      overrides: { 'GET /api/models/vllm/local': () => new Promise((r) => { release = r; }) },
      wait: false,
    });
    await settle(view.api, { held: 1 });
    const t = { q: within(view.container) };
    await enterRepo(t);
    expect(saveAs(t)).toBe('qwen2.5-32b-instruct');
    await act(async () => { release(onDisk(['Qwen2.5-32B-Instruct'])()); });
    await settle(view.api);
    expect(saveAs(t)).toBe('Qwen2.5-32B-Instruct');
  });

  it('leaves a typed name alone, and follows again once that is emptied', async () => {
    const t = await open({ 'GET /api/models/vllm/local': onDisk(['Qwen2.5-32B-Instruct']) });
    await t.fill(REPO, 'qwen2.5-32b-instruct');
    await enterRepo(t, 'org/Other-7B');
    expect(saveAs(t)).toBe('qwen2.5-32b-instruct');
    await act(async () => {
      fireEvent.change(t.q.getByLabelText('Save as'), { target: { value: '' } });
    });
    expect(saveAs(t)).toBe('');
    await enterRepo(t, 'org/Third-7B');
    expect(saveAs(t)).toBe('third-7b');
  });
});

describe('double submit', () => {
  it('sends one POST and disables every Download button while it starts', async () => {
    let release;
    const t = await open(starts('new', () => new Promise((r) => { release = r; })));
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
    const t = await open({ 'GET /api/models/vllm/local': () => withIncomplete(half), ...starts('half') });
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

  const asks = (t) => t.api.callsTo(STATUS, 'GET').length;
  const lists = (t) => t.api.callsTo('/api/models/vllm/local', 'GET').length;

  it('asks only every 10 s while nothing is downloading, and reloads nothing', async () => {
    fakePollTimers();
    const t = await open();
    const listed = lists(t);
    await tick(t.api, 8000);
    expect(asks(t)).toBe(1);
    await tick(t.api, 2100);
    expect(asks(t)).toBe(2);
    await tick(t.api, 10000);
    expect(asks(t)).toBe(3);
    expect(lists(t)).toBe(listed);
  });

  it('shows a download started in another tab, then follows it to its end', async () => {
    fakePollTimers();
    let status = {};
    const t = await open({ [`GET ${STATUS}`]: () => status });
    status = running('new');
    await tick(t.api, 10100);
    expect(t.q.getByTestId('download-progress').textContent).toMatch(/org\/new/);
    expect(t.button('Downloading…')).toBeTruthy();
    const before = asks(t);
    await tick(t.api);                        // every 2 s again
    expect(asks(t)).toBe(before + 1);

    const listed = lists(t);
    status = { ...status, status: 'done' };
    await tick(t.api);
    expect(pageText(t.container)).toMatch(/Download complete: new/);
    expect(lists(t)).toBe(listed + 1);
  });

  it('reloads the lists for a download that came and went between two polls', async () => {
    fakePollTimers();
    let status = {};
    const t = await open({ [`GET ${STATUS}`]: () => status });
    const listed = lists(t);
    status = { ...running('new'), status: 'done' };
    await tick(t.api, 10100);
    expect(pageText(t.container)).toMatch(/Download complete: new/);
    expect(lists(t)).toBe(listed + 1);
    await tick(t.api, 10100);                 // once
    expect(lists(t)).toBe(listed + 1);
  });

  it('asks at once when the window gets the focus again', async () => {
    fakePollTimers();
    let status = {};
    const t = await open({ [`GET ${STATUS}`]: () => status });
    status = running('new');
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    await settle(t.api);
    expect(t.q.getByTestId('download-progress')).toBeTruthy();
  });

  it('asks nothing while hidden and at once when shown again', async () => {
    fakePollTimers();
    let status = {};
    let shown = 'visible';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => shown });
    const t = await open({ [`GET ${STATUS}`]: () => status });
    const turn = async (to) => {
      shown = to;
      await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
      await settle(t.api);
    };
    await turn('hidden');
    const before = asks(t);
    status = running('new');
    await tick(t.api, 30000);
    expect(asks(t)).toBe(before);
    await turn('visible');
    expect(asks(t)).toBe(before + 1);
    expect(t.q.getByTestId('download-progress')).toBeTruthy();
  });

  it('shows its own download at once, not at the next idle poll', async () => {
    fakePollTimers();
    const t = await open(starts('new', () => ({ status: 'started', new_folder: true })));
    await t.fill('org/new', 'new');
    await t.click(t.button('Download'));
    expect(t.q.getByTestId('download-progress').textContent).toMatch(/Listing files/);
  });

  it('shows the download that a refused start ran into', async () => {
    fakePollTimers();
    let status = {};
    const t = await open({
      [`GET ${STATUS}`]: () => status,
      [`POST ${DOWNLOAD}`]: () => {
        status = running('theirs');
        return reply(409, { detail: 'A download is already in progress' });
      },
    });
    await t.fill('org/new', 'new');
    await t.click(t.button('Download'));
    expect(t.q.getByRole('alert').textContent).toBe('A download is already in progress');
    expect(t.q.getByTestId('download-progress').textContent).toMatch(/theirs/);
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
