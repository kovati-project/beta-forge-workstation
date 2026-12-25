// #398: a download asks before it replaces a model, partial downloads are listed
// with Resume and Delete, a double click sends one request, and the status poll
// follows the shared poll rules (#287).
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked, openDialog } from './dialogHelpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const setVisibility = (state) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
};

afterEach(() => {
  vi.useRealTimers();
  delete document.visibilityState;   // back to jsdom's own getter
});

const DOWNLOAD = '/api/models/vllm/download';
const bodies = (api) => api.callsTo(DOWNLOAD, 'POST').map((c) => c.body);

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

// Fill the "Download by repo id" form and press its Download button.
async function downloadByRepo(api, container, repo, name) {
  const view = within(container);
  await act(async () => {
    fireEvent.change(view.getByLabelText('Repo ID'), { target: { value: repo } });
  });
  if (name !== undefined) {
    await act(async () => {
      fireEvent.change(view.getByLabelText('Save as'), { target: { value: name } });
    });
  }
  await click(api, view.getByRole('button', { name: 'Download' }));
}

// A promise the test resolves when it wants the mock to answer.
function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

describe('Models > downloading over an existing name (#398)', () => {
  it('asks before replacing an installed model, names the slots serving it, and sends nothing when declined', async () => {
    const { container, api } = await renderPage('/resources');
    // Save as defaults to the repo's last segment: qwen3.8-27b is installed and
    // served by Pair A and 4-GPU.
    await downloadByRepo(api, container, 'unsloth/qwen3.8-27b');
    const dialog = openDialog();
    expect(dialog.textContent).toMatch(/Replace qwen3\.8-27b\?/);
    expect(dialog.textContent).toMatch(/Pair A and 4-GPU are serving it/);
    await confirmIfAsked(api, { yes: false });
    expect(api.callsTo(DOWNLOAD, 'POST')).toHaveLength(0);
  });

  it('sends overwrite: true only after the user confirms', async () => {
    const { container, api } = await renderPage('/resources');
    await downloadByRepo(api, container, 'unsloth/huihui-qwen3-coder');
    expect(openDialog().textContent).toMatch(/huihui-qwen3-coder is already installed/);
    await confirmIfAsked(api);
    expect(bodies(api)).toEqual([
      { repo_id: 'unsloth/huihui-qwen3-coder', local_name: 'huihui-qwen3-coder', overwrite: true }]);
  });

  it('downloads a new name without asking and without overwrite', async () => {
    const { container, api } = await renderPage('/resources');
    await downloadByRepo(api, container, 'Qwen/Qwen3-8B', 'qwen3-8b');
    expect(openDialog()).toBeNull();
    expect(bodies(api)).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: 'qwen3-8b' }]);
  });

  it('asks before downloading another repo into an incomplete download', async () => {
    const { container, api } = await renderPage('/resources');
    await downloadByRepo(api, container, 'unsloth/Llama-3.3-70B', 'llama-3.3-70b');
    const text = openDialog().textContent;
    expect(text).toMatch(/Replace the incomplete llama-3\.3-70b\?/);
    expect(text).toMatch(/incomplete download of meta-llama\/Llama-3\.3-70B-Instruct/);
    await confirmIfAsked(api);
    // A partial directory needs no overwrite: the backend resumes into it.
    expect(bodies(api)).toEqual([{ repo_id: 'unsloth/Llama-3.3-70B', local_name: 'llama-3.3-70b' }]);
  });

  it('checks the name in the Hugging Face browser too', async () => {
    const { container, api } = await renderPage('/resources', {
      overrides: {
        'GET /api/models/hf/search': () => ({ query: 'q', task: null, count: 1, results: [{
          id: 'unsloth/Qwen3.8-27B', repo_id: 'unsloth/Qwen3.8-27B', downloads: 1, likes: 1,
          tags: [], gated: false, gguf: false, suggested_name: 'qwen3.8-27b' }] }),
      },
    });
    await click(api, within(container).getByRole('tab', { name: 'Browse Hugging Face' }));
    await click(api, within(container).getByRole('button', { name: 'Search' }));
    await click(api, within(container).getByRole('button', { name: 'Download for vLLM' }));
    expect(openDialog().textContent).toMatch(/Pair A and 4-GPU are serving it/);
    await confirmIfAsked(api, { yes: false });
    expect(api.callsTo(DOWNLOAD, 'POST')).toHaveLength(0);
  });

  it('asks when the backend refuses with model_exists (installed after the check)', async () => {
    let n = 0;
    const { container, api } = await renderPage('/resources', {
      overrides: {
        [`POST ${DOWNLOAD}`]: (r) => {
          n += 1;
          if (!r.body?.overwrite) {
            return reply(409, { detail: { message: 'fresh already exists in the vLLM model directory and is served by pair-b', code: 'model_exists', slots: ['pair-b'] } });
          }
          return { status: 'started' };
        },
      },
    });
    await downloadByRepo(api, container, 'a/fresh', 'fresh');
    expect(openDialog().textContent).toMatch(/served by pair-b/);
    await confirmIfAsked(api);
    expect(n).toBe(2);
    expect(bodies(api).map((b) => b.overwrite)).toEqual([undefined, true]);
  });

  it('shows the backend refusal through the shared error helper, string or {message} detail', async () => {
    const { container, api } = await renderPage('/resources', {
      overrides: { [`POST ${DOWNLOAD}`]: () => reply(409, { detail: { message: 'A download is already in progress' } }) },
    });
    await downloadByRepo(api, container, 'a/b', 'b');
    expect(within(container).getByRole('alert').textContent).toBe('A download is already in progress');
  });
});

describe('Models > incomplete downloads (#398)', () => {
  const row = (container, name) => [...within(container).getByRole('table', { name: 'Incomplete downloads' })
    .querySelectorAll('tbody tr')].find((r) => r.textContent.includes(name));

  it('lists them with their repo and size', async () => {
    const { container } = await renderPage('/resources');
    const r = row(container, 'llama-3.3-70b');
    expect(r.textContent).toMatch(/from meta-llama\/Llama-3\.3-70B-Instruct/);
    expect(r.textContent).toMatch(/41\.3 GB/);
  });

  it('Resume downloads the same repo under the same name without asking', async () => {
    const { container, api } = await renderPage('/resources');
    await click(api, within(container).getByRole('button', { name: 'Resume llama-3.3-70b' }));
    expect(openDialog()).toBeNull();
    expect(bodies(api)).toEqual([
      { repo_id: 'meta-llama/Llama-3.3-70B-Instruct', local_name: 'llama-3.3-70b' }]);
  });

  it('Resume with an unknown repo fills in the name and leaves the repo to the user', async () => {
    const { container, api } = await renderPage('/resources', {
      overrides: {
        'GET /api/models/vllm/local': () => ({ models: [], slots: {}, incomplete: ['old-dl'] }),
      },
    });
    expect(row(container, 'old-dl').textContent).toMatch(/repo unknown/);
    await click(api, within(container).getByRole('button', { name: 'Resume old-dl' }));
    expect(api.callsTo(DOWNLOAD, 'POST')).toHaveLength(0);
    expect(within(container).getByLabelText('Save as').value).toBe('old-dl');
    expect(document.activeElement).toBe(within(container).getByLabelText('Repo ID'));
  });

  it('Delete asks first and deletes nothing when declined', async () => {
    const { container, api } = await renderPage('/resources');
    await click(api, within(container).getByRole('button', { name: 'Delete llama-3.3-70b' }));
    expect(openDialog().textContent).toMatch(/Delete llama-3\.3-70b\?.*41\.3 GB/s);
    await confirmIfAsked(api, { yes: false });
    expect(api.calls.filter((c) => c.method === 'DELETE')).toHaveLength(0);
  });

  it('Delete removes it once confirmed and reloads the list', async () => {
    let gone = false;
    const { container, api } = await renderPage('/resources', {
      overrides: {
        'DELETE /api/models/vllm/download/incomplete/llama-3.3-70b': () => {
          gone = true;
          return { status: 'deleted', name: 'llama-3.3-70b' };
        },
        'GET /api/models/vllm/local': () => (gone
          ? { models: [], slots: {}, incomplete: [], incomplete_downloads: [] }
          : { models: [], slots: {}, incomplete: ['llama-3.3-70b'],
            incomplete_downloads: [{ name: 'llama-3.3-70b', repo_id: 'a/b', size_gb: 1 }] }),
      },
    });
    await click(api, within(container).getByRole('button', { name: 'Delete llama-3.3-70b' }));
    await confirmIfAsked(api);
    expect(api.callsTo('/api/models/vllm/download/incomplete/llama-3.3-70b', 'DELETE')).toHaveLength(1);
    expect(within(container).queryByRole('table', { name: 'Incomplete downloads' })).toBeNull();
  });

  it('shows why a delete was refused', async () => {
    const { container, api } = await renderPage('/resources', {
      overrides: {
        'DELETE /api/models/vllm/download/incomplete/llama-3.3-70b': () =>
          reply(409, { detail: { message: 'llama-3.3-70b is served by pair-a; load another model there first' } }),
      },
    });
    await click(api, within(container).getByRole('button', { name: 'Delete llama-3.3-70b' }));
    await confirmIfAsked(api);
    expect(pageText(container)).toMatch(/Delete failed: llama-3\.3-70b: llama-3\.3-70b is served by pair-a/);
  });
});

describe('Models > double submit (#398)', () => {
  it('a double click sends one POST, and every Download button is disabled while it is pending', async () => {
    const gate = deferred();
    let started = false;
    const { container, api } = await renderPage('/resources', {
      overrides: {
        [`POST ${DOWNLOAD}`]: () => gate.promise.then((r) => { started = true; return r; }),
        'GET /api/models/vllm/download/status': () => (started
          ? { status: 'running', repo_id: 'Qwen/Qwen3-8B', local_name: 'Qwen3-8B', files: [] } : {}),
      },
    });
    const view = within(container);
    await act(async () => {
      fireEvent.change(view.getByLabelText('Repo ID'), { target: { value: 'Qwen/Qwen3-8B' } });
    });
    const button = view.getByRole('button', { name: 'Download' });
    await act(async () => {
      fireEvent.click(button);
      fireEvent.click(button);
    });
    await settle(api, { limitMs: 300 });
    expect(api.callsTo(DOWNLOAD, 'POST')).toHaveLength(1);
    expect(view.getByRole('button', { name: 'Starting…' }).disabled).toBe(true);
    expect(view.getByRole('button', { name: 'Resume llama-3.3-70b' }).disabled).toBe(true);

    await act(async () => { gate.resolve({ status: 'started' }); });
    await settle(api);
    expect(api.callsTo(DOWNLOAD, 'POST')).toHaveLength(1);
    expect(view.getByTestId('download-progress')).toBeTruthy();
  });
});

describe('Models > download status poll (#398)', () => {
  const running = { status: 'running', repo_id: 'Qwen/Qwen3-8B', local_name: 'qwen3-8b',
    phase: 'downloading', bytes_done: 1, bytes_total: 2, percent: 50, files: [] };
  const STATUS = '/api/models/vllm/download/status';

  it('has one status request in flight at a time', async () => {
    fakePollTimers();
    let n = 0;
    let slow = null;
    const { api } = await renderPage('/resources', {
      overrides: {
        [`GET ${STATUS}`]: () => {
          n += 1;
          if (n === 3) {
            slow = deferred();
            return slow.promise;
          }
          return running;
        },
      },
    });
    // Mount reads the status once, and the poll starts with one at once.
    expect(n).toBe(2);
    await act(async () => { vi.advanceTimersByTime(2100); });
    expect(slow).not.toBeNull();
    // The slow request holds the loop: no second request while it is out.
    await act(async () => { vi.advanceTimersByTime(10000); });
    expect(n).toBe(3);
    await act(async () => { slow.resolve(running); });
    await act(async () => { vi.advanceTimersByTime(2100); });
    await settle(api);
    expect(n).toBe(4);
  });

  it('does not poll while the tab is hidden, and polls at once when it is shown', async () => {
    fakePollTimers();
    const { api } = await renderPage('/resources', {
      overrides: { [`GET ${STATUS}`]: () => running },
    });
    setVisibility('hidden');
    const hidden = api.callsTo(STATUS).length;
    await act(async () => { vi.advanceTimersByTime(20000); });
    expect(api.callsTo(STATUS).length).toBe(hidden);
    await act(async () => { setVisibility('visible'); });
    await settle(api);
    expect(api.callsTo(STATUS).length).toBe(hidden + 1);
  });

  it('a cancel answer that arrives after the poll saw "cancelled" does not bring back "Cancelling"', async () => {
    fakePollTimers();
    const state = { status: running };
    const gate = deferred();
    const { container, api } = await renderPage('/resources', {
      overrides: {
        [`GET ${STATUS}`]: () => state.status,
        'POST /api/models/vllm/download/cancel': () => gate.promise,
      },
    });
    await act(async () => {
      fireEvent.click(within(container).getByRole('button', { name: 'Cancel' }));
    });
    // The worker finishes the cancel before the cancel request answers.
    state.status = { ...running, status: 'cancelled' };
    await act(async () => { vi.advanceTimersByTime(2100); });
    await settle(api, { limitMs: 300 });
    expect(pageText(container)).toMatch(/Download of Qwen\/Qwen3-8B cancelled/);

    await act(async () => { gate.resolve({ status: 'cancelling' }); });
    await settle(api);
    expect(pageText(container)).toMatch(/Download of Qwen\/Qwen3-8B cancelled/);
    expect(pageText(container)).not.toMatch(/Cancelling/);
  });
});
