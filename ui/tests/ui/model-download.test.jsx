// #361: a Hugging Face download shows its progress (bytes, percent, files, the
// file in flight) and can be cancelled from where it was started.
import { act, fireEvent, renderHook, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { answer, openDialog } from './dialogHelpers.jsx';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { DialogProvider } from '../../src/components/Dialogs';
import { useVllmDownload } from '../../src/hooks/useVllmDownload';

afterEach(() => { vi.useRealTimers(); });

const MiB = 1024 * 1024;
const running = {
  status: 'running',
  repo_id: 'Qwen/Qwen3-8B',
  local_name: 'qwen3-8b',
  new_folder: true,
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
    await answer(api, 'Cancel download');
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
    await answer(api, 'Cancel download');
    expect(within(container).getByRole('alert').textContent).toBe('No download is in progress');
    expect(buttonState(within(container).getByRole('button', { name: 'Cancel' }))).toBe('ready');
  });
});

// Cancel keeps what is downloaded, as an unfinished model that takes disk space,
// so it asks first and says so (`new_folder` in the status: whether there may be
// older files in the folder).
const GO_ON = 'Incomplete downloads, on the Installed view: Resume there carries on from what is downloaded, '
  + 'Delete removes the folder and frees the space.';
const REPLACED = 'Files already finished stay, and have replaced any old files of the same name, '
  + 'so a model that was there before may not load until the download is completed.';

describe('Resources > Models: Cancel asks first and says what is kept', () => {
  const CANCEL = '/api/models/vllm/download/cancel';
  const TITLE = 'Cancel the download of Qwen/Qwen3-8B?';

  async function open(status = running) {
    const server = backend(status);
    const view = await renderPage('/resources', { overrides: server.overrides });
    const q = within(view.container);
    const button = () => q.getByRole('button', { name: 'Cancel' });
    const ask = async () => {
      button().focus();
      await act(async () => { fireEvent.click(button()); });
      await settle(view.api);
    };
    const sent = () => view.api.callsTo(CANCEL, 'POST');
    return { ...view, q, state: server.state, button, ask, sent };
  }
  const message = () => openDialog(TITLE).querySelector('.confirm-message').textContent;

  it('says a first download keeps the files, how much, and how to go on or delete', async () => {
    const t = await open();
    await t.ask();
    expect(message()).toBe('What is downloaded into the folder qwen3-8b is kept, finished files included. '
      + `Downloaded so far: 768.0 MiB. The unfinished model is listed under ${GO_ON} `
      + 'A cancel before anything is downloaded keeps no folder, unless something else was put into it.');
    // Enter on the button that has the focus keeps the download.
    expect(document.activeElement).toBe(within(openDialog()).getByRole('button', { name: 'Keep downloading' }));
    await answer(t.api, 'Keep downloading');
    expect(t.sent()).toHaveLength(0);
    expect(document.activeElement).toBe(t.button());
  });

  it('gives no amount while nothing is downloaded yet', async () => {
    const t = await open({ ...running, phase: 'listing', bytes_done: 0, bytes_total: null, percent: null, files: [] });
    await t.ask();
    expect(message()).toMatch(/finished files included\. The unfinished model/);
    expect(message()).not.toMatch(/so far/);
  });

  it('says a folder that was there before is kept, with old files replaced', async () => {
    const t = await open({ ...running, new_folder: false });
    await t.ask();
    expect(message()).toBe('The folder qwen3-8b was there before this download. It is kept, with what this '
      + `download has written into it. Downloaded so far: 768.0 MiB. ${REPLACED} Once files are being `
      + `downloaded into the folder, it is listed under ${GO_ON}`);
  });

  it('warns of replaced files when the status does not say which it is', async () => {
    const t = await open({ ...running, new_folder: undefined });
    await t.ask();
    expect(message()).toBe('What is downloaded into the folder qwen3-8b is kept. Downloaded so far: 768.0 MiB. '
      + `${REPLACED} The unfinished model is listed under ${GO_ON}`);
  });

  it('Escape keeps downloading', async () => {
    const t = await open();
    await t.ask();
    await act(async () => { fireEvent.keyDown(openDialog(), { key: 'Escape' }); });
    await settle(t.api);
    expect(openDialog()).toBeNull();
    expect(t.sent()).toHaveLength(0);
    expect(document.activeElement).toBe(t.button());
  });

  it('asks once for two clicks in one tick', async () => {
    const t = await open();
    const button = t.button();
    await act(async () => { button.click(); button.click(); });
    await settle(t.api);
    await answer(t.api, 'Cancel download');
    expect(openDialog()).toBeNull();
    expect(t.sent()).toHaveLength(1);
  });

  it('shows Cancel as busy at once, also while the status is read again', async () => {
    fakePollTimers();
    let release;
    let hold = false;
    const server = backend(running);
    server.overrides['GET /api/models/vllm/download/status'] = () => (
      hold ? new Promise((r) => { release = r; }) : server.state.status);
    const { container, api } = await renderPage('/resources', { overrides: server.overrides });
    const button = within(container).getByRole('button', { name: 'Cancel' });
    button.focus();
    await act(async () => { fireEvent.click(button); });
    await settle(api);
    hold = true;
    await act(async () => {
      fireEvent.click(within(openDialog()).getByRole('button', { name: 'Cancel download' }));
    });
    await settle(api, { held: 1 });
    expect(api.callsTo(CANCEL, 'POST')).toHaveLength(0);
    expect(button.textContent).toBe('Cancelling…');
    expect(buttonState(button)).toBe('busy');
    expect(document.activeElement).toBe(button);
    await act(async () => { fireEvent.click(button); });
    expect(openDialog()).toBeNull();

    hold = false;
    await act(async () => { release(running); });
    await settle(api);
    expect(api.callsTo(CANCEL, 'POST')).toHaveLength(1);
  });

  it('can be asked again after Keep downloading', async () => {
    const t = await open();
    await t.ask();
    await answer(t.api, 'Keep downloading');
    await t.ask();
    await answer(t.api, 'Cancel download');
    expect(t.sent()).toHaveLength(1);
  });

  it.each([
    ['finishes', { status: 'done' }, /Download complete: qwen3-8b/],
    ['fails', { status: 'error', error: 'disk full' }, /Download failed: disk full/],
    ['is cancelled elsewhere', { status: 'cancelled' }, /Download of Qwen\/Qwen3-8B cancelled/],
  ])('closes the question when the download %s', async (_, patch, text) => {
    fakePollTimers();
    const t = await open();
    await t.ask();
    t.state.status = { ...running, current_file: null, ...patch };
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    await settle(t.api);
    expect(openDialog()).toBeNull();
    expect(pageText(t.container)).toMatch(text);
    expect(t.sent()).toHaveLength(0);
    // The button that opened it is gone with the progress box.
    expect(document.activeElement).toBe(document.getElementById('main-content'));
  });

  it('closes the question when another download has taken its place', async () => {
    fakePollTimers();
    const t = await open();
    await t.ask();
    t.state.status = { ...running, repo_id: 'org/other', local_name: 'other' };
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    await settle(t.api);
    expect(openDialog()).toBeNull();
    expect(t.sent()).toHaveLength(0);
  });

  it('sends nothing when the download had ended before the answer, unseen so far', async () => {
    const t = await open();
    await t.ask();
    t.state.status = { ...running, status: 'done', current_file: null };
    await answer(t.api, 'Cancel download');
    expect(t.sent()).toHaveLength(0);
    expect(t.q.queryByRole('alert')).toBeNull();
    expect(pageText(t.container)).toMatch(/Download complete: qwen3-8b/);
  });

  it('knows about the folder before the first status poll of its own download', async () => {
    fakePollTimers();
    let release;
    let hold = false;
    const server = backend({});
    server.overrides['GET /api/models/vllm/download/status'] = () => (
      hold ? new Promise((r) => { release = r; }) : server.state.status);
    server.overrides['POST /api/models/vllm/download'] = () => {
      hold = true;
      return { status: 'started', new_folder: true };
    };
    const { container, api } = await renderPage('/resources', { overrides: server.overrides });
    const q = within(container);
    await act(async () => {
      fireEvent.change(q.getByLabelText('Repo ID'), { target: { value: running.repo_id } });
      fireEvent.change(q.getByLabelText('Save as'), { target: { value: running.local_name } });
    });
    await act(async () => { fireEvent.click(q.getByRole('button', { name: 'Download' })); });
    await settle(api, { held: 1 });
    await act(async () => { fireEvent.click(q.getByRole('button', { name: 'Cancel' })); });
    await settle(api, { held: 1 });
    expect(message()).toMatch(/^What is downloaded into the folder qwen3-8b is kept, finished files included\./);
    hold = false;
    await act(async () => { release(running); });
    await settle(api);
    // The poll's answer is the same download: the question stays.
    expect(openDialog(TITLE)).toBeTruthy();
  });
});

// The button ignores a second press while cancel() runs (BusyButton); the hook does
// too, or the first question's "no" would forget the second one.
describe('useVllmDownload: cancel() called again while its question is open', () => {
  it('asks once, and still closes the question when the download ends', async () => {
    fakePollTimers();
    const server = backend(running);
    const api = createMockApi({ overrides: server.overrides });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    const { result } = renderHook(() => useVllmDownload(), { wrapper: DialogProvider });
    await settle(api);
    await act(async () => { result.current.cancel(); result.current.cancel(); });
    await settle(api);
    expect(openDialog()).toBeTruthy();
    server.state.status = { ...running, status: 'done', current_file: null };
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    await settle(api);
    expect(openDialog()).toBeNull();
  });
});

describe('Resources > Models: what a cancelled download says it left', () => {
  const LEFT_OTHER_FILES = 'The folder qwen3-8b is kept: it holds files that this download did not '
    + 'write. It is listed under Incomplete downloads, where Delete removes those files too, so move '
    + 'them out first if you want to keep them';
  const LEFT_NOT_REMOVED = 'The folder qwen3-8b could not be removed (the details are in the '
    + 'loadout-manager log); it is listed under Incomplete downloads';
  const cancelled = { ...running, status: 'cancelled', current_file: null };
  const CANCELLED = 'Download of Qwen/Qwen3-8B cancelled';

  it.each([
    ['a new folder', { unfinished: true, kept_bytes: 768 * MiB },
      `${CANCELLED}. The folder qwen3-8b (768.0 MiB) is kept as an unfinished model. It is listed under ${GO_ON}`],
    ['a folder that was there', { new_folder: false, unfinished: true, kept_bytes: 2048 * MiB },
      `${CANCELLED}. The folder qwen3-8b (2.0 GiB) is kept as an unfinished model. ${REPLACED} `
      + `It is listed under ${GO_ON}`],
    // folder_note as the API sends it (LEFT_OTHER_FILES and LEFT_NOT_REMOVED in
    // api/models.py): it says where the folder is listed, which is not said twice.
    ['a new folder kept for files put into it', { unfinished: true, kept_bytes: 0, folder_note: LEFT_OTHER_FILES },
      `${CANCELLED}. The folder qwen3-8b (0 B) is kept as an unfinished model. ${LEFT_OTHER_FILES}.`],
    ['a new folder that could not be removed', { unfinished: true, kept_bytes: 0, folder_note: LEFT_NOT_REMOVED },
      `${CANCELLED}. The folder qwen3-8b (0 B) is kept as an unfinished model. ${LEFT_NOT_REMOVED}.`],
    ['a folder that could not be sized', { unfinished: true, kept_bytes: null },
      `${CANCELLED}. The folder qwen3-8b is kept as an unfinished model. It is listed under ${GO_ON}`],
    ['nothing downloaded', { unfinished: false, kept_bytes: null },
      `${CANCELLED} before anything was downloaded, so no folder was kept.`],
    ['a folder nothing was written to', { new_folder: false, unfinished: false, kept_bytes: null },
      `${CANCELLED} before anything was written; the folder qwen3-8b is as it was.`],
    ['a status that does not say', {}, `${CANCELLED}.`],
  ])('for %s', async (_, patch, text) => {
    const { overrides } = backend({ ...cancelled, ...patch });
    const { container } = await renderPage('/resources', { overrides });
    expect(within(container).getByText(text)).toBeTruthy();
  });
});

describe('Resources > Models: an unfinished model', () => {
  const half = { name: 'qwen3-8b', repo_id: 'Qwen/Qwen3-8B', size_gb: 0.8 };
  const local = () => ({
    models: [], not_ready: [], slots: {}, incomplete: [half.name], incomplete_downloads: [half],
  });

  it('is listed as unfinished, carried on by a new download, and deletable', async () => {
    const { container, api } = await renderPage('/resources', {
      overrides: { 'GET /api/models/vllm/local': local },
    });
    expect(pageText(container)).toContain('These models are unfinished and cannot be loaded into a slot. '
      + 'Resume, or a new download of the same repo under the same name, carries on from the files '
      + 'already there. Until then they take disk space; Delete frees it.');
    await act(async () => {
      fireEvent.click(within(container).getByRole('button', { name: 'Delete qwen3-8b' }));
    });
    await settle(api);
    expect(openDialog('Delete qwen3-8b?').textContent).toContain('finished files included');
  });

  it('is no longer called kept once it has been deleted', async () => {
    fakePollTimers();   // no poll runs on its own: the delete has to ask
    const server = backend({ ...running, status: 'cancelled', current_file: null, unfinished: true });
    let listed = true;
    server.overrides['GET /api/models/vllm/local'] = () => (listed ? local()
      : { ...local(), incomplete: [], incomplete_downloads: [] });
    server.overrides['DELETE /api/models/vllm/incomplete/qwen3-8b'] = () => {
      listed = false;
      server.state.status = {};
      return { status: 'deleted' };
    };
    const { container, api } = await renderPage('/resources', { overrides: server.overrides });
    expect(pageText(container)).toMatch(/is kept as an unfinished model/);
    await act(async () => {
      fireEvent.click(within(container).getByRole('button', { name: 'Delete qwen3-8b' }));
    });
    await answer(api, 'Delete');
    expect(pageText(container)).not.toMatch(/is kept|Incomplete downloads/);
  });

  it('that has finished says what the backend noted about the folder', async () => {
    const note = 'Removed what an earlier try had downloaded and Qwen/Qwen3-8B no longer has: old.bin.';
    const { overrides } = backend({ ...running, status: 'done', current_file: null, notes: [note] });
    const { container } = await renderPage('/resources', { overrides });
    expect(within(container).getByText(`Download complete: qwen3-8b. ${note}`)).toBeTruthy();
  });
});

// The end of a download is said once to a screen reader: not its progress, and
// not an end that happened before the page was opened.
describe('Resources > Models: the end of a download is announced', () => {
  const ENDS = [
    ['done', { status: 'done' }, 'Download complete: qwen3-8b'],
    ['cancelled', { status: 'cancelled', unfinished: false },
      'Download of Qwen/Qwen3-8B cancelled before anything was downloaded, so no folder was kept.'],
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
