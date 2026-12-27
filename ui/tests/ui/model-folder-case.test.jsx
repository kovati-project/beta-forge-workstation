// A suggested folder name that is already there in other upper and lower case is the
// same model: the download goes into that folder, from the repo form and from Browse,
// instead of putting a second copy beside it.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { vllmLocal } from '../../tools/mock-api/data.js';
import { matchFolderCase } from '../../src/utils/models';

const DOWNLOAD = '/api/models/vllm/download';
const LOCAL = 'GET /api/models/vllm/local';

const finished = (name) => ({ name, size_gb: 1, registered_from: null, warning: null });
const list = ({ models = [], incomplete = [], notReady = [] }) => () => ({
  ...vllmLocal(),
  models: models.map((m) => (typeof m === 'string' ? finished(m) : m)),
  incomplete,
  incomplete_downloads: incomplete.map((name) => ({ name, repo_id: 'Qwen/Qwen3-8B', size_gb: 1 })),
  not_ready: notReady.map((name) => ({ name, size_gb: 0, reason: 'No model weights' })),
});

async function open(local) {
  const view = await renderPage('/resources', { overrides: { [LOCAL]: local } });
  const q = within(view.container);
  const click = async (el) => {
    await act(async () => { fireEvent.click(el); });
    await settle(view.api);
  };
  const type = async (label, value) => {
    await act(async () => { fireEvent.change(q.getByLabelText(label), { target: { value } }); });
  };
  const posts = () => view.api.callsTo(DOWNLOAD, 'POST').map((c) => c.body);
  return { ...view, q, click, type, posts };
}

// Both ways to start a download. The form suggests the repo's own spelling
// (Qwen3-8B), Browse the lower-case one (qwen3-8b): the folder has the other.
const PATHS = {
  'the repo form': {
    suggested: 'Qwen3-8B',
    other: 'qwen3-8b',
    start: async (t) => {
      await t.type('Repo ID', 'Qwen/Qwen3-8B');
      await t.click(t.q.getByRole('button', { name: 'Download' }));
    },
  },
  'Browse Hugging Face': {
    suggested: 'qwen3-8b',
    other: 'Qwen3-8B',
    start: async (t) => {
      await t.click(t.q.getByRole('tab', { name: 'Browse Hugging Face' }));
      await t.click(t.q.getByRole('button', { name: 'Search' }));
      await t.click(t.q.getByRole('button', { name: 'Download for vLLM' }));
    },
  },
};

describe.each(Object.entries(PATHS))('%s: a folder that differs only in case', (_, path) => {
  const { suggested, other } = path;

  it.each([
    ['a finished model', { models: [other] }],
    ['a folder without weights', { notReady: [other] }],
  ])('asks before replacing %s, and downloads into it', async (__, folders) => {
    const t = await open(list(folders));
    await path.start(t);
    expect(t.posts()).toEqual([]);
    await t.click(within(screen.getByRole('dialog', { name: `Replace ${other}?` }))
      .getByRole('button', { name: 'Replace' }));
    expect(t.posts()).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: other, overwrite: true }]);
  });

  it('resumes an unfinished download there', async () => {
    const t = await open(list({ incomplete: [other] }));
    await path.start(t);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: other, overwrite: false }]);
  });

  it('keeps the suggested name beside a registered (linked) model', async () => {
    const linked = { ...finished(other), registered_from: '/data/checkpoints/run/final' };
    const t = await open(list({ models: [linked] }));
    await path.start(t);
    expect(t.posts()).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: suggested, overwrite: false }]);
  });

  it('keeps the suggested name when the list cannot be read', async () => {
    const t = await open(() => reply(500, { detail: 'no' }));
    await path.start(t);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: suggested, overwrite: false }]);
  });
});

describe('a name typed by hand', () => {
  it('is used as typed beside a folder in another case', async () => {
    const t = await open(list({ models: ['qwen3-8b'] }));
    await t.type('Repo ID', 'Qwen/Qwen3-8B');
    await t.type('Save as', 'QWEN3-8b');
    await t.click(t.q.getByRole('button', { name: 'Download' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual([{ repo_id: 'Qwen/Qwen3-8B', local_name: 'QWEN3-8b', overwrite: false }]);
  });

  it('is a suggestion again once it was emptied and filled from the repo id', async () => {
    const t = await open(list({ models: ['qwen3-8b'] }));
    await t.type('Save as', 'mine');
    await t.type('Save as', '');
    await t.type('Repo ID', 'Qwen/Qwen3-8B');
    await t.click(t.q.getByRole('button', { name: 'Download' }));
    expect(screen.getByRole('dialog', { name: 'Replace qwen3-8b?' })).toBeTruthy();
  });
});

// The hook outlives the tabs: what one has started, the other cannot start again.
describe('switching tabs while the model list is read for a start', () => {
  it.each(Object.keys(PATHS))('from %s: the other is busy, and one download is sent', async (from) => {
    let release;
    let hold = false;
    const t = await open(() => (hold ? new Promise((r) => { release = r; }) : list({})()));
    const press = async (el) => {
      await act(async () => { fireEvent.click(el); });
      await settle(t.api, { held: 1 });
    };
    const toTab = async (name) => {
      await act(async () => { fireEvent.click(t.q.getByRole('tab', { name })); });
    };
    await t.type('Repo ID', 'Qwen/Qwen3-8B');
    if (from === 'the repo form') {
      hold = true;
      await press(t.q.getByRole('button', { name: 'Download' }));
      hold = false;                          // the other tab's own reads answer
      await toTab('Browse Hugging Face');
      await press(t.q.getByRole('button', { name: 'Search' }));
      const other = t.q.getByRole('button', { name: 'Download for vLLM' });
      expect(buttonState(other)).toBe('disabled');
      await press(other);
    } else {
      await t.click(t.q.getByRole('tab', { name: 'Browse Hugging Face' }));
      await t.click(t.q.getByRole('button', { name: 'Search' }));
      hold = true;
      await press(t.q.getByRole('button', { name: 'Download for vLLM' }));
      hold = false;
      await toTab('Installed');
      await settle(t.api, { held: 1 });
      // The form is mounted anew and empty; filled in, it is still busy.
      await t.type('Repo ID', 'org/other');
      const other = t.q.getByRole('button', { name: 'Starting…' });
      expect(buttonState(other)).toBe('busy');
      await press(other);
    }
    expect(t.posts()).toEqual([]);
    await act(async () => { release(list({})()); });
    await settle(t.api);
    expect(t.posts()).toHaveLength(1);
    expect(t.posts()[0].repo_id).toBe('Qwen/Qwen3-8B');
  });
});

describe('matchFolderCase', () => {
  const answer = (...names) => ({ models: names.map(finished) });

  it.each([
    ['the lower-case folder', ['QWEN3-8B', 'Qwen3-8B', 'qwen3-8b'], 'qwen3-8b'],
    ['else the one spelled as the repo', ['QWEN3-8B', 'Qwen3-8B'], 'Qwen3-8B'],
    ['else any', ['QWEN3-8B'], 'QWEN3-8B'],
    ['the name itself when there is none', ['qwen3-8b-fp8'], 'qwen3-8B'],
  ])('takes %s', (_, names, want) => {
    expect(matchFolderCase('qwen3-8B', ' Qwen/Qwen3-8B ', answer(...names))).toBe(want);
  });

  it('keeps the name without a list', () => {
    expect(matchFolderCase('Qwen3-8B', 'Qwen/Qwen3-8B', null)).toBe('Qwen3-8B');
  });
});
