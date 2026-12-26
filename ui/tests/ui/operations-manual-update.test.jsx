// Operations > Image Update lists the databases it does not recreate, as Settings does.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';
import { sse } from '../../tools/mock-api/index.js';

const PG = 'postgres holds a database, so it was not recreated: run X';
const QD = 'qdrant holds a database, so it was not recreated: run Y';
const manual = (text) => `Manual update needed: ${text}`;

async function open(...results) {
  const { container, api } = await renderPage('/operations', {
    overrides: { 'POST /api/stack/update': () => sse(results.shift()) },
  });
  const click = async (el) => { await act(async () => { fireEvent.click(el); }); await settle(api); };
  await click(screen.getByRole('tab', { name: 'Maintenance' }));
  const update = async () => {
    await click(screen.getByRole('button', { name: 'Update Images' }));
    await answer(api, 'Update Images');
  };
  const banner = () => container.querySelector('.warning-banner[role="alert"]');
  const listed = () => (banner() ? within(banner()).getAllByRole('listitem').map((li) => li.textContent) : []);
  const restart = async () => {
    await click(screen.getByRole('tab', { name: /^Services/ }));
    await click(screen.getAllByRole('button', { name: 'Restart' }).find((b) => !b.disabled));
    await answer(api, 'Restart');
  };
  return { container, update, listed, restart };
}

it.each([
  ['a successful', 'Update complete', 'Image update complete.'],
  ['a failed', 'Update finished with errors: grafana', 'Update finished with errors: grafana'],
])('%s update lists them, each once, next to its result', async (_, last, result) => {
  const { container, update, listed } = await open(['pulling', manual(PG), manual(QD), last]);
  await update();
  expect(listed()).toEqual([PG, QD]);
  expect(container.textContent).toContain(result);
  expect(notices()).toEqual([]);
});

it('they stay when a service is restarted afterwards', async () => {
  const { container, update, listed, restart } = await open([manual(PG), 'Update complete']);
  await update();
  await restart();
  expect(container.textContent).toMatch(/restarted \(running\)/);
  expect(listed()).toEqual([PG]);
});

it('the next update starts with an empty list', async () => {
  const { update, listed } = await open([manual(PG), 'Update complete'], ['Update complete']);
  await update();
  expect(listed()).toEqual([PG]);
  await update();
  expect(listed()).toEqual([]);
});
