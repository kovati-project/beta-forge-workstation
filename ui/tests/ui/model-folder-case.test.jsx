// A suggested folder name that is already there in other upper and lower case is the
// same model: the download goes into that folder, from the repo form and from Browse,
// instead of putting a second copy beside it. The check is made right before the
// download, on a fresh read of the list (the form's suggestion from the list the
// page loaded is in model-download-guards.test.jsx).
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { vllmLocal } from '../../tools/mock-api/data.js';
import { deriveLocalName, matchFolderCase } from '../../src/utils/models';

const DOWNLOAD = '/api/models/vllm/download';
const LOCAL = 'GET /api/models/vllm/local';
const REPO = 'Qwen/Qwen3-8B';
const SUGGESTED = 'qwen3-8b';   // what both the form and Browse suggest
const OTHER = 'Qwen3-8B';       // the folder, with capitals

const finished = (name) => ({ name, size_gb: 1, registered_from: null, warning: null });
const linked = (name) => ({ ...finished(name), registered_from: '/data/checkpoints/run/final' });
const list = ({ models = [], incomplete = [], notReady = [] } = {}) => () => ({
  ...vllmLocal(),
  models: models.map((m) => (typeof m === 'string' ? finished(m) : m)),
  incomplete,
  incomplete_downloads: incomplete.map((name) => ({ name, repo_id: REPO, size_gb: 1 })),
  not_ready: notReady.map((name) => ({ name, size_gb: 0, reason: 'No model weights' })),
});

// `serve` changes what the list answers from then on: the page keeps what it read.
async function open(first = list()) {
  let answer = first;
  const view = await renderPage('/resources', { overrides: { [LOCAL]: () => answer() } });
  const q = within(view.container);
  const serve = (next) => { answer = next; };
  const click = async (el) => {
    await act(async () => { fireEvent.click(el); });
    await settle(view.api);
  };
  const type = async (label, value) => {
    await act(async () => { fireEvent.change(q.getByLabelText(label), { target: { value } }); });
  };
  const posts = () => view.api.callsTo(DOWNLOAD, 'POST').map((c) => c.body);
  return { ...view, q, serve, click, type, posts };
}

// Both ways to start a download; `later` is what the list says at that moment.
const PATHS = {
  'the repo form': async (t, later) => {
    await t.type('Repo ID', REPO);
    expect(t.q.getByLabelText('Save as').value).toBe(SUGGESTED);
    t.serve(later);
    await t.click(t.q.getByRole('button', { name: 'Download' }));
  },
  'Browse Hugging Face': async (t, later) => {
    await t.click(t.q.getByRole('tab', { name: 'Browse Hugging Face' }));
    await t.click(t.q.getByRole('button', { name: 'Search' }));
    t.serve(later);
    await t.click(t.q.getByRole('button', { name: 'Download for vLLM' }));
  },
};

describe.each(Object.entries(PATHS))('%s: a folder that differs only in case', (_, start) => {
  const sent = (name, overwrite) => [{ repo_id: REPO, local_name: name, overwrite }];

  it.each([
    ['a finished model', { models: [OTHER] }],
    ['a folder without weights', { notReady: [OTHER] }],
  ])('asks before replacing %s, and downloads into it', async (__, folders) => {
    const t = await open();
    await start(t, list(folders));
    expect(t.posts()).toEqual([]);
    await t.click(within(screen.getByRole('dialog', { name: `Replace ${OTHER}?` }))
      .getByRole('button', { name: 'Replace' }));
    expect(t.posts()).toEqual(sent(OTHER, true));
  });

  it('resumes an unfinished download there', async () => {
    const t = await open();
    await start(t, list({ incomplete: [OTHER] }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual(sent(OTHER, false));
  });

  it('keeps the suggested name beside a registered (linked) model', async () => {
    const t = await open();
    await start(t, list({ models: [linked(OTHER)] }));
    expect(t.posts()).toEqual(sent(SUGGESTED, false));
  });

  it('keeps the suggested name when the list cannot be read', async () => {
    const t = await open();
    await start(t, () => reply(500, { detail: 'no' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual(sent(SUGGESTED, false));
  });
});

// The form's suggestion uses the same matching as the check before the download.
describe('the name the form suggests', () => {
  it.each([
    ['that of a folder without weights', { notReady: [OTHER] }, OTHER],
    ['not that of a registered (linked) model', { models: [linked(OTHER)] }, SUGGESTED],
  ])('is %s', async (_, folders, want) => {
    const t = await open(list(folders));
    await t.type('Repo ID', REPO);
    expect(t.q.getByLabelText('Save as').value).toBe(want);
  });
});

describe('a name typed by hand', () => {
  it('is used as typed beside a folder in another case', async () => {
    const t = await open();
    await t.type('Repo ID', REPO);
    await t.type('Save as', 'QWEN3-8b');
    t.serve(list({ models: [OTHER] }));
    await t.click(t.q.getByRole('button', { name: 'Download' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toEqual([{ repo_id: REPO, local_name: 'QWEN3-8b', overwrite: false }]);
  });

  it('is a suggestion again once it was emptied and filled from the repo id', async () => {
    const t = await open();
    await t.type('Save as', 'mine');
    await t.type('Save as', '');
    await t.type('Repo ID', REPO);
    t.serve(list({ models: [OTHER] }));
    await t.click(t.q.getByRole('button', { name: 'Download' }));
    expect(screen.getByRole('dialog', { name: `Replace ${OTHER}?` })).toBeTruthy();
  });
});

// The hook outlives the tabs: what one has started, the other cannot start again.
describe('switching tabs while the model list is read for a start', () => {
  it.each(Object.keys(PATHS))('from %s: the other is busy, and one download is sent', async (from) => {
    let release;
    const held = () => new Promise((r) => { release = r; });
    const t = await open();
    const press = async (el) => {
      await act(async () => { fireEvent.click(el); });
      await settle(t.api, { held: 1 });
    };
    const toTab = async (name) => {
      await act(async () => { fireEvent.click(t.q.getByRole('tab', { name })); });
    };
    await t.type('Repo ID', REPO);
    if (from === 'the repo form') {
      t.serve(held);
      await press(t.q.getByRole('button', { name: 'Download' }));
      t.serve(list());                       // the other tab's own reads answer
      await toTab('Browse Hugging Face');
      await press(t.q.getByRole('button', { name: 'Search' }));
      const other = t.q.getByRole('button', { name: 'Download for vLLM' });
      expect(buttonState(other)).toBe('disabled');
      await press(other);
    } else {
      await t.click(t.q.getByRole('tab', { name: 'Browse Hugging Face' }));
      await t.click(t.q.getByRole('button', { name: 'Search' }));
      t.serve(held);
      await press(t.q.getByRole('button', { name: 'Download for vLLM' }));
      t.serve(list());
      await toTab('Installed');
      await settle(t.api, { held: 1 });
      // The form is mounted anew and empty; filled in, it is still busy.
      await t.type('Repo ID', 'org/other');
      const other = t.q.getByRole('button', { name: 'Starting…' });
      expect(buttonState(other)).toBe('busy');
      await press(other);
    }
    expect(t.posts()).toEqual([]);
    await act(async () => { release(list()()); });
    await settle(t.api);
    expect(t.posts()).toHaveLength(1);
    expect(t.posts()[0].repo_id).toBe(REPO);
  });
});

describe('the matching', () => {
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
    expect(matchFolderCase('Qwen3-8B', REPO, null)).toBe('Qwen3-8B');
  });

  it('is what the suggested name uses, over all three kinds of folder', () => {
    for (const kind of ['models', 'notReady', 'incomplete']) {
      expect(deriveLocalName(` ${REPO} `, list({ [kind]: [OTHER] })())).toBe(OTHER);
    }
    expect(deriveLocalName(REPO)).toBe(SUGGESTED);
  });
});
