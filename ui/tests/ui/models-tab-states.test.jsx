// Resources > Models (#682): what stays usable while the list cannot be read,
// what a reload of the list keeps, what is locked while an action runs, and what
// Browse Hugging Face shows for a result it cannot download or a search that fails.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const VLLM = '/api/models/vllm/local';
const DOWNLOAD = '/api/models/vllm/download';
const STATUS = '/api/models/vllm/download/status';

const fail = (message, status = 500) => reply(status, { detail: { message } });

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
const type = async (el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
};

// The loadout of vllm-pair-a, the first slot, is active: the API refuses to stop or
// start a GPU service outside the active loadout.
const open = (overrides = {}) => renderPage('/resources?tab=models', { overrides, mock: { activeProfile: 'inference-pair-a' } });
const button = (container, name) => within(container).getByRole('button', { name });
const repoInput = (container) => within(container).getByLabelText('Repo ID');
const nameInput = (container) => within(container).getByLabelText('Save as');
const alertTexts = (container) => within(container).queryAllByRole('alert').map((el) => el.textContent);
const register = (api, container) => click(api, within(container).getAllByRole('button', { name: 'Register' })[0]);

describe('while the model list cannot be read', () => {
  it('a model can still be downloaded by repo id', async () => {
    const { container, api } = await open({ [`GET ${VLLM}`]: () => fail('model directory unreadable') });
    expect(container.querySelector('.vllm-section').textContent).toContain('model directory unreadable');

    await type(repoInput(container), 'org/model-a');
    await click(api, button(container, 'Download'));
    // It asks first: a folder there under another spelling cannot be seen.
    await click(api, within(screen.getByRole('dialog', { name: 'Download into model-a?' }))
      .getByRole('button', { name: 'Download' }));
    expect(api.callsTo(DOWNLOAD, 'POST').map((c) => c.body))
      .toEqual([{ repo_id: 'org/model-a', local_name: 'model-a', overwrite: false }]);
  });

  it('a running download is still shown and can be cancelled', async () => {
    const { container, api } = await open({
      [`GET ${VLLM}`]: () => fail('model directory unreadable'),
      [`GET ${STATUS}`]: () => ({ status: 'running', repo_id: 'org/big', local_name: 'big', files: [] }),
      'POST /api/models/vllm/download/cancel': () => ({ status: 'cancelling' }),
    });
    const box = within(container).getByTestId('download-progress');
    expect(box.textContent).toContain('org/big');
    await click(api, within(box).getByRole('button', { name: 'Cancel' }));
    expect(api.callsTo('/api/models/vllm/download/cancel', 'POST')).toHaveLength(1);
  });
});

describe('a reload of the model list', () => {
  // Register is what reloads the list without the user leaving the tab.
  it('keeps what is typed into the download form', async () => {
    const { container, api } = await open();
    await type(repoInput(container), 'org/model-a');
    await type(nameInput(container), 'my-name');
    await register(api, container);
    expect(api.callsTo(VLLM, 'GET')).toHaveLength(2);
    expect(repoInput(container).value).toBe('org/model-a');
    expect(nameInput(container).value).toBe('my-name');
  });

  it('keeps the slot chosen for a model', async () => {
    const { container, api } = await open();
    const slot = () => within(container).getByLabelText('Slot to load huihui-qwen3-coder into');
    await type(slot(), '4gpu');
    await register(api, container);
    expect(api.callsTo(VLLM, 'GET')).toHaveLength(2);
    expect(slot().value).toBe('4gpu');
  });
});

describe('loading a model into a slot', () => {
  it('locks every Load button until the request is answered', async () => {
    const gate = deferred();
    const { container, api } = await open({ 'POST /api/models/vllm/activate': () => gate.promise });
    const loads = () => within(container).getAllByRole('button', { name: /^Load / });
    // pair-b is empty, so nothing is replaced and nothing is asked
    await type(within(container).getByLabelText('Slot to load huihui-qwen3-coder into'), 'pair-b');
    await click(api, button(container, 'Load huihui-qwen3-coder'), { held: 1 });
    expect(loads().map((b) => [buttonState(b), b.textContent])).toEqual([['disabled', 'Load'], ['busy', 'Loading…'], ['disabled', 'Load']]);
    gate.resolve({ status: 'active' });
    await settle(api);
    // run-6-final: the API would refuse it
    expect(loads().map(buttonState)).toEqual(['ready', 'ready', 'disabled']);
  });

  it('removes the last failure when the next load starts', async () => {
    let refuse = true;
    const { container, api } = await open({
      'POST /api/models/vllm/activate': () => (refuse ? fail('not enough VRAM', 409) : { status: 'active' }),
    });
    await type(within(container).getByLabelText('Slot to load huihui-qwen3-coder into'), 'pair-b');
    await click(api, button(container, 'Load huihui-qwen3-coder'));
    expect(alertTexts(container)).toEqual(['Load failed: huihui-qwen3-coder → Pair B: not enough VRAM']);
    refuse = false;
    await click(api, button(container, 'Load huihui-qwen3-coder'));
    expect(alertTexts(container)).toEqual([]);
  });
});

describe('the download-by-repo form', () => {
  it('suggests the name from the repo id until the user picks their own', async () => {
    const { container } = await open();
    await type(repoInput(container), 'org/model-a');
    expect(nameInput(container).value).toBe('model-a');
    await type(repoInput(container), 'org/model-b');
    expect(nameInput(container).value).toBe('model-b');
    await type(nameInput(container), 'kept');
    await type(repoInput(container), 'org/model-c');
    expect(nameInput(container).value).toBe('kept');
  });

  it('cannot be sent with a blank repo id or name', async () => {
    const { container } = await open();
    const download = () => button(container, 'Download');
    expect(download().disabled).toBe(true);
    await type(repoInput(container), '   ');
    await type(nameInput(container), 'name');
    expect(download().disabled).toBe(true);
    await type(repoInput(container), 'org/model');
    await type(nameInput(container), '  ');
    expect(download().disabled).toBe(true);
    await type(nameInput(container), 'name');
    expect(buttonState(download())).toBe('ready');
  });

  it('sends the repo id and name without the spaces around them', async () => {
    const { container, api } = await open();
    await type(repoInput(container), ' org/model-a ');
    await type(nameInput(container), ' model-a ');
    await click(api, button(container, 'Download'));
    expect(api.callsTo(DOWNLOAD, 'POST')[0].body)
      .toEqual({ repo_id: 'org/model-a', local_name: 'model-a', overwrite: false });
  });

  it('says why a download was refused, and drops that at the next try', async () => {
    let refuse = true;
    const { container, api } = await open({
      [`POST ${DOWNLOAD}`]: () => (refuse ? fail('not enough disk space', 507) : { status: 'started' }),
    });
    await type(repoInput(container), 'org/model-a');
    await click(api, button(container, 'Download'));
    expect(alertTexts(container)).toEqual(['not enough disk space']);
    refuse = false;
    await click(api, button(container, 'Download'));
    expect(alertTexts(container)).toEqual([]);
  });
});

describe('cancelling a download', () => {
  it('drops an earlier refusal at the next try', async () => {
    let refuse = true;
    const { container, api } = await open({
      [`GET ${STATUS}`]: () => ({ status: 'running', repo_id: 'org/big', local_name: 'big', files: [] }),
      'POST /api/models/vllm/download/cancel': () => (refuse ? fail('could not stop it') : { status: 'cancelling' }),
    });
    await click(api, button(container, 'Cancel'));
    expect(alertTexts(container)).toEqual(['could not stop it']);
    refuse = false;
    await click(api, button(container, 'Cancel'));
    expect(alertTexts(container)).toEqual([]);
  });
});

describe('a finished download', () => {
  const ended = (status) => ({ repo_id: 'org/big', local_name: 'big', ...status });

  it.each([
    ['done', { status: 'done' }, /Download complete: big/],
    ['failed', { status: 'error', error: '401 gated repo' }, /Download failed: 401 gated repo/],
  ])('says it is %s', async (_, status, expected) => {
    const { container } = await open({ [`GET ${STATUS}`]: () => ended(status) });
    expect(container.querySelector('.vllm-section').textContent).toMatch(expected);
    expect(within(container).queryByTestId('download-progress')).toBeNull();
  });
});

describe('Restart Service', () => {
  const STOP = 'POST /api/services/vllm-pair-a/stop';
  // Only slots that serve a model have a button: here Pair A and 4-GPU.
  const restarts = (container) => [...container.querySelectorAll('.restart-btn')];
  const confirmRestart = async (api, btn, opts) => {
    await click(api, btn);
    const dialog = within(document.body).getByRole('dialog');
    await click(api, within(dialog).getByRole('button', { name: 'Restart' }), opts);
  };
  // The second the UI leaves between its stop and its start.
  const startAfterStop = async (api) => {
    await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
    await settle(api);
  };

  it('is offered only for a slot that serves a model, and asks before doing anything', async () => {
    const { container, api } = await open();
    expect(restarts(container).map((b) => b.title))
      .toEqual(['Restart vllm-pair-a', 'Restart vllm-4gpu']);
    await click(api, restarts(container)[0]);
    expect(await confirmIfAsked(api, { yes: false })).toBe('Restart vllm-pair-a?');
    expect(api.calls.filter((c) => c.method === 'POST')).toEqual([]);
  });

  it('locks the other slots while one restarts', async () => {
    const gate = deferred();
    const { container, api } = await open({ [STOP]: () => gate.promise });
    await confirmRestart(api, restarts(container)[0], { held: 1 });
    expect(restarts(container).map((b) => [buttonState(b), b.textContent]))
      .toEqual([['busy', 'Restarting…'], ['disabled', 'Restart Service']]);
    gate.resolve(fail('stop refused', 409));
    await settle(api);
    expect(restarts(container).map(buttonState)).toEqual(['ready', 'ready']);
  });

  it('removes the last failure when the next restart starts', async () => {
    fakePollTimers();
    let refuse = true;
    const { container, api } = await open({
      [STOP]: () => (refuse ? fail('docker is busy stopping', 500) : { status: 'stopping' }),
    });
    await confirmRestart(api, restarts(container)[0]);
    expect(alertTexts(container))
      .toEqual(['Restart of vllm-pair-a failed: stop failed: docker is busy stopping']);
    refuse = false;
    await confirmRestart(api, restarts(container)[0]);
    await startAfterStop(api);
    expect(api.callsTo('/api/services/vllm-pair-a/start', 'POST')).toHaveLength(1);
    expect(alertTexts(container)).toEqual([]);
  });
});

describe('deleting an incomplete download', () => {
  const withIncomplete = () => ({
    ...d.vllmLocal(),
    incomplete_downloads: [{ name: 'half', repo_id: 'org/half', size_gb: 3 }],
  });
  const remove = async (api, container) => {
    await click(api, button(container, 'Delete half'));
    await confirmIfAsked(api);
  };

  it('reads the list again after a refusal, and drops the refusal at the next try', async () => {
    let refuse = true;
    const { container, api } = await open({
      [`GET ${VLLM}`]: withIncomplete,
      'DELETE /api/models/vllm/incomplete/half': () => (refuse ? fail('being downloaded', 409) : { status: 'deleted' }),
    });
    await remove(api, container);
    expect(alertTexts(container)).toEqual(['Delete failed: half: being downloaded']);
    expect(api.callsTo(VLLM, 'GET')).toHaveLength(2);
    refuse = false;
    await remove(api, container);
    expect(alertTexts(container)).toEqual([]);
  });

  it('cannot resume while another download runs', async () => {
    const { container } = await open({
      [`GET ${VLLM}`]: withIncomplete,
      [`GET ${STATUS}`]: () => ({ status: 'running', repo_id: 'org/other', local_name: 'other', files: [] }),
    });
    expect(button(container, 'Resume half').disabled).toBe(true);
  });
});

describe('Browse Hugging Face', () => {
  const result = (patch) => ({ ...d.hfSearch('qwen').results[0], ...patch });
  const results = (...list) => () => ({ results: list });
  const SEARCH = 'GET /api/models/hf/search';

  const browse = async (overrides) => {
    const view = await open(overrides);
    await click(view.api, within(view.container).getByRole('tab', { name: 'Browse Hugging Face' }));
    return view;
  };
  const search = (view) => click(view.api, button(view.container, 'Search'));
  const resultIds = (container) => [...container.querySelectorAll('.hf-result-id')].map((a) => a.textContent);

  it('offers no download for a GGUF repo, and marks a gated one', async () => {
    const view = await browse({
      [SEARCH]: results(result({ id: 'a/quant', gguf: true }), result({ id: 'a/gated', gated: true })),
    });
    await search(view);
    const [quant, gated] = view.container.querySelectorAll('.hf-result');
    expect(within(quant).queryByRole('button')).toBeNull();
    expect(quant.textContent).toContain('GGUF only');
    expect(within(gated).getByRole('button', { name: 'Download for vLLM' })).toBeTruthy();
    expect(gated.querySelector('.hf-gated').textContent).toBe('gated');
    expect(quant.querySelector('.hf-gated')).toBeNull();
  });

  it('shows a result without counts or a date without inventing them', async () => {
    const view = await browse({ [SEARCH]: results({ id: 'a/bare' }) });
    await search(view);
    const row = view.container.querySelector('.hf-result');
    expect(row.textContent).toContain('0 downloads');
    expect(row.textContent).not.toMatch(/updated|undefined|NaN|Invalid/);
  });

  it('a failed search removes the earlier results, and the next one removes the error', async () => {
    let down = false;
    const view = await browse({
      [SEARCH]: () => (down ? fail('Hugging Face is unreachable', 503) : { results: [result({ id: 'a/one' })] }),
    });
    await search(view);
    expect(resultIds(view.container)).toEqual(['a/one']);
    down = true;
    await search(view);
    expect(alertTexts(view.container)).toEqual(['Hugging Face is unreachable']);
    expect(resultIds(view.container)).toEqual([]);
    down = false;
    await search(view);
    expect(alertTexts(view.container)).toEqual([]);
    expect(resultIds(view.container)).toEqual(['a/one']);
  });

  it('says that nothing matched', async () => {
    const view = await browse({ [SEARCH]: results() });
    await search(view);
    expect(view.container.querySelector('.hf-empty').textContent).toBe('No models matched that search.');
  });

  it('searches on Enter, and not with neither a name nor a task', async () => {
    const view = await browse();
    const input = within(view.container).getByLabelText('Search Hugging Face');
    const enter = async () => {
      await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); });
      await settle(view.api);
    };
    await type(within(view.container).getByLabelText('Task'), '');
    expect(button(view.container, 'Search').disabled).toBe(true);
    await enter();
    expect(view.api.callsTo('/api/models/hf/search')).toEqual([]);
    await type(input, 'qwen');
    await enter();
    expect(view.api.callsTo('/api/models/hf/search').map((c) => c.query)).toEqual(['?limit=20&q=qwen']);
  });

  it('shows the running download there, and offers no second one', async () => {
    const view = await browse({
      [`GET ${STATUS}`]: () => ({ status: 'running', repo_id: 'org/big', local_name: 'big', files: [] }),
      [SEARCH]: results(result()),
    });
    await search(view);
    expect(within(view.container).getByTestId('download-progress').textContent).toContain('org/big');
    expect(button(view.container, 'Download for vLLM').disabled).toBe(true);
  });

  it('does not say it is downloading when the start was refused', async () => {
    const view = await browse({
      [`POST ${DOWNLOAD}`]: () => fail('a download is already running', 409),
      [SEARCH]: results(result()),
    });
    await search(view);
    await click(view.api, button(view.container, 'Download for vLLM'));
    expect(alertTexts(view.container)).toEqual(['a download is already running']);
    expect(view.container.textContent).not.toMatch(/Downloading Qwen\/Qwen3-8B for vLLM/);
  });
});
