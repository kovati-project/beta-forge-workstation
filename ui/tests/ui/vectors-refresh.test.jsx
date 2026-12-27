// Resources > Vectors loads once: it has Refresh to load again, and after a
// failed load the same control is Retry. What is on screen stays there while a
// Refresh runs, and the reload after a delete is the same load, so the older of
// two answers never replaces the newer one.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { openDialog } from './dialogHelpers.jsx';

const LIST = 'GET /api/vectors/collections';
const ROUTE = '/resources?tab=vectors';

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

const listOf = (...names) => ({ collections: names.map((name) => ({ name, count: 1, dimension: 4 })) });

// An answer that fails while `state.down` is set, and counts what it is asked.
const switchable = (ok, fail = () => reply(500, { detail: 'backend down' })) => {
  const state = { down: false, calls: 0 };
  state.answer = (req) => {
    state.calls += 1;
    return state.down ? fail(req) : ok(req);
  };
  return state;
};

const tab = (container) => container.querySelector('.vectors-tab');
const button = (el, name) => within(el).getByRole('button', { name });
const names = (container) => [...tab(container).querySelectorAll('.vectors-table td.collection-name')]
  .map((td) => td.textContent);
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const deleteCollection = async (api, container, name, { held = 0 } = {}) => {
  await click(api, button(tab(container), `Delete ${name}`));
  const dialog = within(openDialog(`Delete collection ${name}?`));
  await act(async () => {
    fireEvent.change(dialog.getByRole('textbox', { name: 'Collection name' }), { target: { value: name } });
  });
  await act(async () => { fireEvent.click(dialog.getByRole('button', { name: 'Delete' })); });
  await settle(api, { held });
};

describe('Resources > Vectors: Refresh and Retry', () => {
  it('Refresh loads the list again and shows the new answer', async () => {
    let list = listOf('docs');
    const counted = switchable(() => list);
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: counted.answer } });
    expect(names(container)).toEqual(['docs']);
    const before = counted.calls;

    list = listOf('docs', 'notes');
    await click(api, button(tab(container), 'Refresh vector collections'));
    expect(counted.calls).toBe(before + 1);
    expect(names(container)).toEqual(['docs', 'notes']);
    expect(button(tab(container), 'Refresh vector collections').textContent).toBe('Refresh');
  });

  it('keeps the list on screen while a Refresh runs', async () => {
    let held = null;
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [LIST]: () => (held ? held.promise : listOf('docs')) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh vector collections')); });
    await settle(api, { held: 1 });
    const refreshing = button(tab(container), 'Refresh vector collections');
    expect(refreshing.textContent).toBe('Refreshing…');
    expect(buttonState(refreshing)).toBe('busy');
    expect(refreshing.getAttribute('aria-busy')).toBe('true');
    expect(names(container)).toEqual(['docs']);
    expect(pageText(tab(container))).not.toMatch(/Loading collections/);

    held.resolve(listOf('docs', 'notes'));
    await settle(api);
    expect(names(container)).toEqual(['docs', 'notes']);
    expect(buttonState(button(tab(container), 'Refresh vector collections'))).toBe('ready');
  });

  it('shows no Refresh while the tab first loads', async () => {
    const first = deferred();
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: () => first.promise }, wait: false });
    await settle(api, { held: 1 });
    expect(pageText(tab(container))).toMatch(/Loading collections/);
    expect(within(tab(container)).queryByRole('button', { name: /vector collections/ })).toBeNull();
    first.resolve(listOf('docs'));
    await settle(api);
    expect(button(tab(container), 'Refresh vector collections')).toBeTruthy();
  });

  it('a failed load offers Retry, and Retry recovers', async () => {
    const list = switchable(() => listOf('docs'));
    list.down = true;
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: list.answer } });
    expect(pageText(tab(container))).toMatch(/Unavailable: vector collections.*backend down/);
    expect(within(tab(container)).queryByRole('button', { name: 'Refresh vector collections' })).toBeNull();
    // On opening the tab the failure is page content, not an alert.
    expect(within(tab(container)).queryByRole('alert')).toBeNull();

    list.down = false;
    await click(api, button(tab(container), 'Retry vector collections'));
    expect(pageText(tab(container))).not.toMatch(/Unavailable: vector collections/);
    expect(names(container)).toEqual(['docs']);
    expect(button(tab(container), 'Refresh vector collections').textContent).toBe('Refresh');
  });

  it('reads Retrying… while a Retry runs', async () => {
    let held = null;
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [LIST]: () => (held ? held.promise : reply(500, { detail: 'backend down' })) },
    });
    held = deferred();
    await act(async () => { fireEvent.click(button(tab(container), 'Retry vector collections')); });
    await settle(api, { held: 1 });
    const retrying = button(tab(container), 'Retry vector collections');
    expect(retrying.textContent).toBe('Retrying…');
    expect(buttonState(retrying)).toBe('busy');
    expect(retrying.getAttribute('aria-busy')).toBe('true');
    held.resolve(listOf('docs'));
    await settle(api);
    expect(button(tab(container), 'Refresh vector collections').textContent).toBe('Refresh');
  });

  it('a Refresh that fails says so as an alert, then offers Retry', async () => {
    const list = switchable(() => listOf('docs'));
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: list.answer } });
    list.down = true;
    await click(api, button(tab(container), 'Refresh vector collections'));
    const alert = within(tab(container)).getByRole('alert');
    expect(alert.textContent).toMatch(/vector collections.*backend down/);
    expect(button(tab(container), 'Retry vector collections')).toBeTruthy();
  });

  it('announces a second identical failure again: a new element each time', async () => {
    const list = switchable(() => listOf('docs'));
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: list.answer } });
    list.down = true;
    await click(api, button(tab(container), 'Refresh vector collections'));
    const first = within(tab(container)).getByRole('alert');
    await click(api, button(tab(container), 'Retry vector collections'));
    const second = within(tab(container)).getByRole('alert');
    expect(second.textContent).toBe(first.textContent);
    expect(second).not.toBe(first);
    expect(first.isConnected).toBe(false);
  });

  it('a list that fails to load after a delete is an alert', async () => {
    const list = switchable(() => listOf('docs', 'code'));
    const { container, api } = await renderPage(ROUTE, { overrides: { [LIST]: list.answer } });
    list.down = true;
    await deleteCollection(api, container, 'docs');
    expect(within(tab(container)).getByRole('alert').textContent).toMatch(/vector collections.*backend down/);
    expect(button(tab(container), 'Retry vector collections')).toBeTruthy();
  });
});

describe('Resources > Vectors: a delete and a Refresh', () => {
  it('a slow Refresh that asked before a delete does not put the deleted collection back', async () => {
    let list = listOf('docs', 'code');
    let held = null;
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [LIST]: () => (held ? held.promise : list) },
    });
    expect(names(container)).toEqual(['docs', 'code']);

    // The Refresh asks, and its answer (from before the delete) is held.
    const slow = deferred();
    held = slow;
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh vector collections')); });
    await settle(api, { held: 1 });

    // The delete's reload asks later and answers first.
    held = null;
    list = listOf('code');
    await deleteCollection(api, container, 'docs', { held: 1 });
    expect(names(container)).toEqual(['code']);

    slow.resolve(listOf('docs', 'code'));
    await settle(api);
    expect(names(container)).toEqual(['code']);
    expect(buttonState(button(tab(container), 'Refresh vector collections'))).toBe('ready');
  });

  it('a slow Refresh that fails after a delete has reloaded does not replace the list with its failure', async () => {
    let held = null;
    let list = listOf('docs', 'code');
    const { container, api } = await renderPage(ROUTE, {
      overrides: { [LIST]: () => (held ? held.promise : list) },
    });
    const slow = deferred();
    held = slow;
    await act(async () => { fireEvent.click(button(tab(container), 'Refresh vector collections')); });
    await settle(api, { held: 1 });

    held = null;
    list = listOf('code');
    await deleteCollection(api, container, 'docs', { held: 1 });

    slow.resolve(reply(500, { detail: 'backend down' }));
    await settle(api);
    expect(names(container)).toEqual(['code']);
    expect(pageText(tab(container))).not.toMatch(/Unavailable/);
    expect(within(tab(container)).queryByRole('alert')).toBeNull();
  });
});
