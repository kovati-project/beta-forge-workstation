// Resources > Vectors, a delete that is not a plain success or refusal. When it is
// not known whether it happened (detail.outcome_unknown, api/vectors.py) the page
// says so and reads the list again; a 404 is a collection that was already gone.
// The delete is never sent again by itself, and a typed name confirms one attempt.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { error, reply } from '../../tools/mock-api/index.js';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { openDialog } from './dialogHelpers.jsx';

const LIST = 'GET /api/vectors/collections';
const REMOVE = '/api/vectors/collections/docs';
const SAID = 'Qdrant answered HTTP 500; the collection may or may not have been deleted';
const unknown = (status = 502) => error(status, SAID, { outcome_unknown: true });
const NOT_CONFIRMED = `Not confirmed, deleting collection docs: ${SAID}`;
const STILL = 'Collection docs is still listed. The delete may still go through, or you can try it again.';
const GONE = 'Collection docs is gone: it is no longer in the list.';
const ALREADY = 'Collection docs was already gone: there was nothing left to delete.';
const REFUSED = 'Qdrant refused the delete (HTTP 400); see the loadout-manager log';
// Certainly not deleted: [what, the API's status and reason].
const NOT_DELETED = [['refused', 502, REFUSED], ['never sent', 503, 'Qdrant unavailable']];

const listOf = (...names) => ({ collections: names.map((name) => ({ name, count: 1, dimension: 4 })) });
const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

const rows = () => [...document.querySelectorAll('.vectors-table td.collection-name')].map((td) => td.textContent);
const said = (kind) => [...document.querySelectorAll(`[data-kind="${kind}"] .notice-text`)].map((n) => n.textContent);
const stale = () => document.querySelector('.stale-list')?.textContent ?? '';
const dialog = () => openDialog('Delete collection docs?');
const field = () => within(dialog()).getByRole('textbox', { name: 'Collection name' });
const remove = () => within(dialog()).getByRole('button', { name: /^Delet/ });

const click = async (api, el, { held = 0 } = {}) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api, { held });
};
const type = async (value) => {
  await act(async () => { fireEvent.change(field(), { target: { value } }); });
};
const enter = async (api) => {
  await act(async () => { fireEvent.keyDown(field(), { key: 'Enter' }); });
  await settle(api);
};

// Opening and cancelling the dialog of the other collection: how many reads that made.
async function readsOnCancel(api, reads) {
  const before = reads();
  await click(api, screen.getByRole('button', { name: 'Delete code' }));
  await click(api, screen.getByRole('button', { name: 'Cancel' }));
  return reads() - before;
}

// The page with `server.list` as the collections and `server.answer` for the delete
// of docs; then the delete is confirmed.
async function deleteDocs(server, { held = 0 } = {}) {
  const view = await renderPage('/resources?tab=vectors', {
    overrides: {
      [LIST]: () => (typeof server.list === 'function' ? server.list() : server.list),
      [`DELETE ${REMOVE}`]: () => server.answer(),
    },
  });
  await click(view.api, screen.getByRole('button', { name: 'Delete docs' }));
  await type('docs');
  await click(view.api, remove(), { held });
  const sent = () => view.api.callsTo(REMOVE, 'DELETE').length;
  const reads = () => view.api.callsTo('/api/vectors/collections', 'GET').length;
  return { ...view, sent, reads };
}

// A delete that removes docs (`gone`) or not, and then answers `answer`.
const serverAnswering = (answer, { gone = false } = {}) => {
  const server = {
    list: listOf('docs', 'code'),
    answer: () => {
      if (gone) server.list = listOf('code');
      return answer;
    },
  };
  return server;
};

describe('Resources > Vectors: a delete that is not confirmed', () => {
  it.each([502, 503])('(HTTP %s) says so, and that the collection is gone when the list shows it', async (status) => {
    const { api, sent, reads } = await deleteDocs(serverAnswering(unknown(status), { gone: true }));
    expect(said('warning')).toEqual([NOT_CONFIRMED, GONE]);
    expect(said('error')).toEqual([]);
    expect(rows()).toEqual(['code']);
    expect(dialog()).toBeNull();
    // the row and its button are gone, so the focus goes to the page
    expect(document.activeElement.id).toBe('main-content');
    expect(sent()).toBe(1);
    expect(reads()).toBe(2);
    // nothing is left to read for when another dialog is closed
    expect(await readsOnCancel(api, reads)).toBe(0);
  });

  it('says that the collection is still listed, and wants the name typed again', async () => {
    const server = serverAnswering(unknown());
    const { api, sent } = await deleteDocs(server);
    expect(said('warning')).toEqual([NOT_CONFIRMED, STILL]);
    expect(said('error')).toEqual([]);
    expect(rows()).toEqual(['docs', 'code']);
    // A collection made again under the name is not deleted by what was typed before.
    expect(field().value).toBe('');
    expect(buttonState(remove())).toBe('disabled');
    expect(document.activeElement).toBe(field());
    await enter(api);
    expect(sent()).toBe(1);

    server.answer = () => ({ status: 'deleted', collection: 'docs' });
    server.list = listOf('code');
    await type('docs');
    await click(api, remove());
    expect(sent()).toBe(2);
    expect(dialog()).toBeNull();
    expect(rows()).toEqual(['code']);
  });

  it('keeps the rows when the list cannot be read, and says what a later read finds', async () => {
    const server = serverAnswering(unknown());
    server.answer = () => {
      server.list = reply(503, { detail: 'Qdrant unavailable' });
      return unknown();
    };
    const { api, sent } = await deleteDocs(server);
    expect(said('warning')).toEqual([NOT_CONFIRMED]);
    expect(stale()).toContain('Could not reload the vector collections (Qdrant unavailable)');
    expect(rows()).toEqual(['docs', 'code']);
    expect(dialog()).toBeTruthy();
    expect(field().value).toBe('');

    server.list = listOf('code');
    await click(api, within(dialog()).getByRole('button', { name: 'Cancel' }));
    expect(rows()).toEqual(['code']);
    expect(said('warning')).toEqual([NOT_CONFIRMED, GONE]);
    expect(sent()).toBe(1);
    // Said once: a later read does not bring a dismissed notice back.
    const dismiss = screen.getAllByRole('button', { name: 'Dismiss notice' }).at(-1);
    await act(async () => { fireEvent.click(dismiss); });
    await click(api, screen.getByRole('button', { name: 'Refresh vector collections' }));
    expect(said('warning')).toEqual([NOT_CONFIRMED]);
  });

  it.each([
    ['finds it gone', error(404, 'Collection docs not found'), [ALREADY]],
    ['deletes it', { status: 'deleted', collection: 'docs' }, []],
  ])('a second try that %s leaves nothing else to say', async (_what, second, info) => {
    const server = serverAnswering(unknown());
    const slow = deferred();
    server.answer = () => {
      server.list = () => slow.promise;     // the read after the first try is held
      return unknown();
    };
    const { api, sent, reads } = await deleteDocs(server, { held: 1 });
    server.answer = () => {
      server.list = listOf('code');
      return second;
    };
    await type('docs');
    await click(api, remove(), { held: 1 });
    slow.resolve(listOf('docs', 'code'));
    await settle(api);
    expect(sent()).toBe(2);
    expect(said('warning')).toEqual([NOT_CONFIRMED]);
    expect(said('info')).toEqual(info);
    expect(rows()).toEqual(['code']);
    expect(await readsOnCancel(api, reads)).toBe(0);
  });

  it.each(NOT_DELETED)('a second try that is %s does not lose what became of the first',
    async (_what, status, why) => {
      const server = serverAnswering(unknown());
      const slow = deferred();
      server.answer = () => {
        server.list = () => slow.promise;     // the read after the first try is held
        return unknown();
      };
      const { api, sent } = await deleteDocs(server, { held: 1 });
      server.answer = () => error(status, why);
      await type('docs');
      await click(api, remove(), { held: 2 });  // and the one after the second
      slow.resolve(listOf('code'));             // the first delete went through
      await settle(api);
      expect(said('error')).toEqual([`Delete of docs failed: ${why}`]);
      expect(said('warning')).toEqual([NOT_CONFIRMED, GONE]);
      expect(dialog()).toBeNull();
      expect(rows()).toEqual(['code']);
      expect(sent()).toBe(2);
    });

  it('a list that arrives during a second try leaves the dialog to that try', async () => {
    const server = serverAnswering(unknown());
    const slow = deferred();
    server.answer = () => {
      server.list = () => slow.promise;
      return unknown();
    };
    const { api } = await deleteDocs(server, { held: 1 });
    const second = deferred();
    server.answer = () => second.promise;
    await type('docs');
    await click(api, remove(), { held: 2 });
    server.list = listOf('code');
    slow.resolve(listOf('code'));
    await settle(api, { held: 1 });
    // Closed now, the next dialog opened would show this request as its own.
    expect(dialog()).toBeTruthy();
    expect(buttonState(remove())).toBe('busy');
    expect(said('warning')).toEqual([NOT_CONFIRMED]);

    second.resolve(error(502, REFUSED));
    await settle(api);
    expect(said('error')).toEqual([`Delete of docs failed: ${REFUSED}`]);
    expect(said('warning')).toEqual([NOT_CONFIRMED, GONE]);
    expect(dialog()).toBeNull();
    expect(rows()).toEqual(['code']);
  });
});

describe('Resources > Vectors: a delete of a collection that is already gone', () => {
  it('closes the dialog, reads the list and says so, not that it failed', async () => {
    const { sent, reads } = await deleteDocs(
      serverAnswering(error(404, 'Collection docs not found'), { gone: true }));
    expect(said('info')).toEqual([ALREADY]);
    expect(said('error')).toEqual([]);
    expect(said('warning')).toEqual([]);
    expect(dialog()).toBeNull();
    expect(rows()).toEqual(['code']);
    expect(document.activeElement.id).toBe('main-content');
    expect(sent()).toBe(1);
    expect(reads()).toBe(2);
  });

  it('is not said for a 404 that is not the API\'s', async () => {
    const { reads } = await deleteDocs(serverAnswering(reply(404)));
    expect(said('error')).toEqual(['Delete of docs failed: Failed to delete collection (HTTP 404)']);
    expect(dialog()).toBeTruthy();
    expect(rows()).toEqual(['docs', 'code']);
    expect(reads()).toBe(1);
  });
});

describe('Resources > Vectors: a refused delete', () => {
  it('stays an error, with the row and the dialog, and no read', async () => {
    const { reads, sent } = await deleteDocs(serverAnswering(error(502, REFUSED)));
    expect(said('error')).toEqual([`Delete of docs failed: ${REFUSED}`]);
    expect(said('warning')).toEqual([]);
    expect(field().value).toBe('');
    expect(buttonState(remove())).toBe('disabled');
    expect(document.activeElement).toBe(field());
    expect(rows()).toEqual(['docs', 'code']);
    expect(sent()).toBe(1);
    expect(reads()).toBe(1);
  });

  it.each(NOT_DELETED)('(%s) sends nothing more until the name is typed again', async (_what, status, why) => {
    const { api, sent } = await deleteDocs(serverAnswering(error(status, why)));
    await enter(api);
    await click(api, remove());
    expect(sent()).toBe(1);
    await type('docs');
    await click(api, remove());
    expect(sent()).toBe(2);
  });
});
