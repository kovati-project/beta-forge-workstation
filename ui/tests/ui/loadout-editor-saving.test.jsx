// A running save keeps the loadout editor open, so that its outcome is seen; one
// that fails after the user left the page is said in a notice.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { loadouts } from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';

const button = (name) => screen.getByRole('button', { name });
const click = async (el) => { await act(async () => { el.focus(); fireEvent.click(el); }); };
const type = async (label, value) => {
  await act(async () => { fireEvent.change(screen.getByLabelText(label), { target: { value } }); });
};
const escape = async () => {
  await act(async () => { fireEvent.keyDown(document.activeElement, { key: 'Escape' }); });
};
const editor = () => screen.queryByRole('dialog');
const posts = (api) => api.calls.filter((c) => c.method === 'POST' && c.path === '/loadouts');
const listReads = (api) => api.calls.filter((c) => c.method === 'GET' && c.path === '/loadouts').length;

// A filled-in new loadout whose save is answered when the test says so; an Error
// answer is a lost connection.
async function saving(answer, { clicks = 1 } = {}) {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  const view = await renderPage('/loadout', {
    overrides: {
      'POST /loadouts': () => wait.then(() => {
        if (answer instanceof Error) throw answer;
        return answer;
      }),
    },
  });
  const { api } = view;
  await click(button('+ New loadout'));
  await settle(api);
  await type('Name', 'my-new');
  await type('Description', 'two models');
  await click(document.querySelector('.le-service input'));
  const save = button('Save');
  // All in one tick: the button has not rendered its busy state in between.
  await act(async () => {
    save.focus();
    for (let i = 0; i < clicks; i += 1) fireEvent.click(save);
  });
  await settle(api, { held: 1 });
  const finish = async () => {
    await act(async () => { release(); });
    await settle(api);
  };
  return { ...view, finish };
}

const failed = () => error(500, 'disk is full');

describe('LoadoutEditor while saving', () => {
  it('stays open on Escape, Cancel and a click outside', async () => {
    await saving(failed());
    expect(buttonState(button('Saving…'))).toBe('busy');
    expect(buttonState(button('Cancel'))).toBe('disabled');
    await escape();
    await click(button('Cancel'));
    await act(async () => { fireEvent.mouseDown(document.querySelector('.loadout-editor-backdrop')); });
    expect(editor()).toBeTruthy();
  });

  it('locks the fields, so nothing typed then is silently dropped', async () => {
    await saving(failed());
    for (const label of ['Name', 'Description', 'VRAM required (GiB)']) {
      expect(screen.getByLabelText(label).readOnly, label).toBe(true);
    }
    expect(screen.getByLabelText('Accent').disabled).toBe(true);
    expect([...document.querySelectorAll('.le-service input')].every((el) => el.disabled)).toBe(true);
  });

  it('keeps the form and its input after a failure, and can then be closed', async () => {
    const { finish } = await saving(failed());
    await escape();
    await finish();
    expect(screen.getByRole('alert').textContent).toBe('disk is full');
    expect(screen.getByLabelText('Name').value).toBe('my-new');
    expect(screen.getByLabelText('Name').readOnly).toBe(false);
    expect(screen.getByLabelText('Description').value).toBe('two models');
    expect(document.querySelector('.le-service input').checked).toBe(true);
    expect(notices()).toEqual([]);
    expect(buttonState(button('Save'))).toBe('ready');
    await escape();
    expect(editor()).toBeNull();
    expect(document.activeElement).toBe(button('+ New loadout'));
  });

  it('closes on success, rereads the list and gives the focus back', async () => {
    const { api, finish } = await saving({ name: 'my-new', created: true });
    const before = listReads(api);
    await finish();
    expect(editor()).toBeNull();
    expect(listReads(api)).toBeGreaterThan(before);
    expect(document.activeElement).toBe(button('+ New loadout'));
  });

  it('sends one request for two clicks in one tick', async () => {
    const { api } = await saving(failed(), { clicks: 2 });
    expect(posts(api)).toHaveLength(1);
  });
});

describe('LoadoutEditor save still running when the page is left', () => {
  const leave = async (api) => {
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    expect(editor()).toBeNull();
  };

  it.each([
    ['a refusal', failed(), 'Error saving loadout "my-new": disk is full'],
    ['a lost connection', new TypeError('Failed to fetch'),
      'Error saving loadout "my-new": Failed to fetch. It may or may not have been done.'],
  ])('says %s in a notice', async (_what, answer, said) => {
    const { api, finish } = await saving(answer);
    await leave(api);
    await finish();
    expect(notices()).toEqual([said]);
  });

  it('adds no notice for a success', async () => {
    const { api, con, finish } = await saving({ name: 'my-new', created: true });
    await leave(api);
    await finish();
    expect(notices()).toEqual([]);
    expect(con.unexpected()).toEqual([]);
  });
});

// incompatible_with entries written into custom-profiles.yaml by hand: the form
// has no field for them and must hand them back.
describe('LoadoutEditor and hand-written incompatibilities', () => {
  const sentOnSave = async (declared) => {
    const listed = loadouts();
    listed['my-coder-pair'].declared_incompatible_with = declared;
    const { api } = await renderPage('/loadout', { overrides: { 'GET /loadouts': () => listed } });
    await click(button('Edit'));
    await settle(api);
    await type('VRAM required (GiB)', '40');
    await click(button('Save'));
    await settle(api);
    const [put] = api.callsTo('/loadouts/my-coder-pair', 'PUT');
    return put.body;
  };

  it('sends them back unchanged', async () => {
    const body = await sentOnSave(['idle', 'dual-stack']);
    expect(body.incompatible_with).toEqual(['idle', 'dual-stack']);
    expect(body.vram_required_gb).toBe(40);
  });

  it('sends no list when there are none, so the stored one is left alone', async () => {
    expect(await sentOnSave([])).not.toHaveProperty('incompatible_with');
  });
});
