// A save over a loadout that changed since the editor was filled is refused (409,
// code "changed"): the editor keeps what was typed and offers the current one.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { loadouts } from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';
import { SAVE_TIMEOUT_MS } from '../../src/utils/saveLimit.js';
import { buttonState, fakePollTimers, hangingApi, renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';

const NAME = 'my-coder-pair';
const VERSION = loadouts()[NAME].version;
const CHANGED = `'${NAME}' has been changed since it was opened, so nothing was saved`;

const button = (name) => screen.getByRole('button', { name });
const queryButton = (name) => screen.queryByRole('button', { name });
const click = async (el) => { await act(async () => { el.focus(); fireEvent.click(el); }); };
const type = async (label, value) => {
  await act(async () => { fireEvent.change(screen.getByLabelText(label), { target: { value } }); });
};
const field = (label) => screen.getByLabelText(label);
const editor = () => screen.queryByRole('dialog');
const checked = () => [...document.querySelectorAll('.le-service input:checked')]
  .map((el) => el.closest('label').textContent.split(' ')[0]);
const listReads = (api) => api.calls.filter((c) => c.method === 'GET' && c.path === '/loadouts').length;
const puts = (api) => api.callsTo(`/loadouts/${NAME}`, 'PUT');

// The loadout as the other tab left it, once `other.saved` is set.
function otherTab() {
  const other = { saved: null };
  const list = () => {
    const all = loadouts();
    if (other.saved === 'deleted') delete all[NAME];
    else if (other.saved) Object.assign(all[NAME], other.saved);
    return all;
  };
  return { other, list };
}

const theirs = {
  description: 'Changed in the other tab', services: ['vllm-4gpu'], vram_required_gb: 80,
  accent: 'purple', version: 'the-newer-one',
};

// The editor of the custom loadout, with a description typed into it.
async function edited({ overrides = {}, typed = 'what I typed' } = {}) {
  const { other, list } = otherTab();
  const view = await renderPage('/loadout', {
    overrides: {
      'GET /loadouts': list,
      // as the API: refused for any version but the stored one
      [`PUT /loadouts/${NAME}`]: (req) => (req.body.version === (other.saved?.version ?? VERSION)
        ? { name: NAME } : error(409, CHANGED, { code: 'changed' })),
      ...overrides,
    },
  });
  await click(button('Edit'));
  await settle(view.api);
  await type('Description', typed);
  return { ...view, other };
}

const save = async (api) => {
  await click(button('Save'));
  await settle(api);
};
const load = async (api) => {
  await click(button('Load current version'));
  await settle(api);
};

describe('LoadoutEditor and a loadout changed elsewhere', () => {
  it('sends the version of the loadout it was filled from', async () => {
    const { api } = await edited();
    await save(api);
    expect(puts(api)[0].body.version).toBe(VERSION);
    expect(editor()).toBeNull();
  });

  it('sends the version the mock API accepts', async () => {
    const { api } = await renderPage('/loadout');
    await click(button('Edit'));
    await settle(api);
    await save(api);
    expect(editor()).toBeNull();
  });

  it('says that nothing was saved, keeps what was typed and offers the current one', async () => {
    const { api, other } = await edited();
    other.saved = theirs;
    await save(api);
    expect(screen.getByRole('alert').textContent)
      .toBe(`${CHANGED}. What you typed is still here; Load current version replaces it.`);
    expect(screen.getByRole('alert').className).toBe('le-error');
    expect(field('Description').value).toBe('what I typed');
    expect(field('VRAM required (GiB)').value).toBe('44');
    expect(buttonState(button('Save'))).toBe('ready');
    expect(document.activeElement).toBe(button('Save'));
    const offer = button('Load current version');
    expect(document.getElementById(offer.getAttribute('aria-describedby')).textContent)
      .toBe('Replaces what you typed.');
    // Saving again does not get round it.
    await save(api);
    expect(screen.getByRole('alert').textContent).toContain(CHANGED);
    expect(puts(api)).toHaveLength(2);
  });

  it('loads the current one on request, gives the focus to it and saves over it', async () => {
    const { api, other } = await edited();
    other.saved = theirs;
    await save(api);
    await load(api);
    expect(field('Description').value).toBe(theirs.description);
    expect(field('VRAM required (GiB)').value).toBe('80');
    expect(field('Accent').value).toBe('purple');
    expect(checked()).toEqual(['vllm-4gpu']);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(queryButton('Load current version')).toBeNull();
    expect(document.activeElement).toBe(field('Description'));
    expect([...document.querySelectorAll('[role="dialog"] [role="status"]')].map((n) => n.textContent))
      .toContain(`Loaded the current version of ${NAME}.`);
    await save(api);
    expect(puts(api).at(-1).body.version).toBe('the-newer-one');
    expect(editor()).toBeNull();
  });

  it('reads the list again when the form is closed instead', async () => {
    const { api, other } = await edited();
    other.saved = theirs;
    await save(api);
    const before = listReads(api);
    await click(button('Cancel'));
    await settle(api);
    expect(editor()).toBeNull();
    expect(listReads(api)).toBeGreaterThan(before);
  });

  it('locks the form while the current one is read', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { other, list } = otherTab();
    let hold = false;
    const view = await edited({
      overrides: {
        'GET /loadouts': () => (hold ? wait.then(list) : list()),
        [`PUT /loadouts/${NAME}`]: () => error(409, CHANGED, { code: 'changed' }),
      },
    });
    const { api } = view;
    other.saved = theirs;
    await save(api);
    hold = true;
    await click(button('Load current version'));
    await settle(api, { held: 1 });
    expect(buttonState(button('Loading…'))).toBe('busy');
    expect(document.activeElement).toBe(button('Loading…'));
    expect(field('Description').readOnly).toBe(true);
    expect(field('VRAM required (GiB)').readOnly).toBe(true);
    expect(field('Accent').disabled).toBe(true);
    expect([...document.querySelectorAll('.le-service input')].every((el) => el.disabled)).toBe(true);
    expect(buttonState(button('Save'))).toBe('disabled');
    expect(buttonState(button('Cancel'))).toBe('ready');
    await act(async () => { release(); });
    await settle(api);
    expect(field('Description').readOnly).toBe(false);
  });

  it('keeps what was typed and the offer when the current one cannot be read', async () => {
    let fail = false;
    const { other, list } = otherTab();
    const { api } = await edited({
      overrides: {
        'GET /loadouts': () => (fail ? error(503, 'Cannot read profiles.yaml') : list()),
        [`PUT /loadouts/${NAME}`]: () => error(409, CHANGED, { code: 'changed' }),
      },
    });
    other.saved = theirs;
    await save(api);
    fail = true;
    await load(api);
    expect(screen.getByRole('alert').textContent)
      .toBe('The current version could not be read: Cannot read profiles.yaml');
    expect(field('Description').value).toBe('what I typed');
    expect(document.activeElement).toBe(button('Load current version'));
    fail = false;
    await load(api);
    expect(field('Description').value).toBe(theirs.description);
  });

  it('gives the read up after the time limit of a save, says so and unlocks the form', async () => {
    const server = hangingApi({
      overrides: { [`PUT /loadouts/${NAME}`]: () => error(409, CHANGED, { code: 'changed' }) },
    });
    fakePollTimers();
    await renderPage('/loadout', { api: server.api });
    await click(button('Edit'));
    await settle(server.api);
    await type('Description', 'what I typed');
    await save(server.api);
    server.hang(['/loadouts']);
    await click(button('Load current version'));
    await act(async () => { await vi.advanceTimersByTimeAsync(SAVE_TIMEOUT_MS - 1000); });
    expect(buttonState(button('Loading…'))).toBe('busy');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.getByRole('alert').textContent).toBe('The current version could not be read: '
      + 'No answer from the server after 60 seconds. Nothing was changed.');
    expect(field('Description').readOnly).toBe(false);
    expect(field('Description').value).toBe('what I typed');
    expect(buttonState(button('Save'))).toBe('ready');
    expect(buttonState(button('Load current version'))).toBe('ready');
    expect(document.activeElement).toBe(button('Load current version'));
  });

  it('says so when it has been deleted by the time it is loaded', async () => {
    const { api, other } = await edited();
    other.saved = theirs;
    await save(api);
    other.saved = 'deleted';
    await load(api);
    expect(screen.getByRole('alert').textContent)
      .toBe(`${NAME} can no longer be edited: it was deleted, or it cannot be used now.`);
    expect(field('Description').value).toBe('what I typed');
    expect(queryButton('Load current version')).toBeNull();
    expect(document.activeElement).toBe(field('Description'));
  });

  it('says that a loadout deleted elsewhere was not saved', async () => {
    const { api } = await edited({
      overrides: { [`PUT /loadouts/${NAME}`]: () => error(404, `No custom loadout '${NAME}'`) },
    });
    await save(api);
    expect(screen.getByRole('alert').textContent).toBe(
      `No custom loadout '${NAME}'. It may have been deleted since this form was opened. Nothing was saved.`);
    expect(field('Description').value).toBe('what I typed');
    expect(queryButton('Load current version')).toBeNull();
    const before = listReads(api);
    await click(button('Cancel'));
    await settle(api);
    expect(listReads(api)).toBeGreaterThan(before);
  });

  it('offers nothing for a 409 that is not about the version', async () => {
    const said = `'${NAME}' is active or a switch is running; stop it before changing it`;
    const { api } = await edited({ overrides: { [`PUT /loadouts/${NAME}`]: () => error(409, said) } });
    await save(api);
    expect(screen.getByRole('alert').textContent).toBe(said);
    expect(queryButton('Load current version')).toBeNull();
  });

  it('says that the change may be its own earlier save that got no answer', async () => {
    let tries = 0;
    const { api } = await edited({
      overrides: {
        [`PUT /loadouts/${NAME}`]: () => {
          tries += 1;
          if (tries === 1) throw new TypeError('Failed to fetch');
          return error(409, CHANGED, { code: 'changed' });
        },
      },
    });
    await save(api);
    await save(api);
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toBe(`${CHANGED}. An earlier save from this form got no answer and may `
      + 'have made that change; Load current version shows what is saved.');
    expect(alert.className).toBe('le-error le-unconfirmed');
    await load(api);
    // Loaded: a change after this is someone else's again.
    await save(api);
    expect(screen.getByRole('alert').textContent).toContain('What you typed is still here');
  });

  it('says a refusal in a notice when the page was left during the save', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const { api } = await edited({
      overrides: { [`PUT /loadouts/${NAME}`]: () => wait.then(() => error(409, CHANGED, { code: 'changed' })) },
    });
    await click(button('Save'));
    await settle(api, { held: 1 });
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    await act(async () => { release(); });
    await settle(api);
    expect(notices()).toEqual([`Error saving loadout "${NAME}": ${CHANGED}`]);
  });
});
