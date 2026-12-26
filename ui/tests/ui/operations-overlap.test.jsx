// Operations > Maintenance: an image update and the diagnostics can overlap. The
// end of one must not make the other's button look idle.
import { act, fireEvent, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const held = (value) => {
  let release;
  const wait = new Promise((resolve) => { release = () => resolve(value()); });
  return { wait, release };
};
const button = (name) => screen.getByRole('button', { name });

it.each(['diagnostics', 'update'])('the %s ending first leaves the other running', async (first) => {
  const update = held(() => sse(['Update complete']));
  let diagnostics = null; // the page's own first load is answered
  const { api } = await renderPage('/operations', {
    overrides: {
      'POST /api/stack/update': () => update.wait,
      'GET /api/operations/diagnostics': () => diagnostics?.wait ?? d.opsDiagnostics(),
    },
  });
  const click = async (el, open) => {
    await act(async () => { fireEvent.click(el); });
    await settle(api, { held: open });
  };
  const maintenance = (open) => click(screen.getByRole('tab', { name: 'Maintenance' }), open);

  await maintenance(0);
  await click(button('Update Images'), 0);
  await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: 'Update Images' }).at(-1)); });
  await settle(api, { held: 1 });
  expect(buttonState(button('Updating...'))).toBe('busy');

  diagnostics = held(d.opsDiagnostics);
  await click(button('Run Diagnostics'), 2);
  await maintenance(2);
  expect(buttonState(button('Updating...'))).toBe('busy');
  expect(buttonState(button('Running...'))).toBe('busy');

  const [ended, running, idle, busy] = first === 'update'
    ? [update, diagnostics, 'Update Images', 'Running...']
    : [diagnostics, update, 'Run Diagnostics', 'Updating...'];
  await act(async () => { ended.release(); });
  await settle(api, { held: 1 });
  expect(buttonState(button(idle))).toBe('ready');
  expect(buttonState(button(busy))).toBe('busy');

  await act(async () => { running.release(); });
  await settle(api);
  expect(buttonState(button('Update Images'))).toBe('ready');
  expect(buttonState(button('Run Diagnostics'))).toBe('ready');
});
