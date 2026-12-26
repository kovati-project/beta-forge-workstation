// A failed request says what the API said (detail.message), not only its status.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { operationsAPI } from '../../src/utils/operationsAPI';
import { voiceAPI } from '../../src/utils/voiceAPI';
import { getContainerMetrics, getGPUHistory, getSystemHistory, getTraces } from '../../src/utils/monitorAPI';
import { pageText, renderPage, settle } from './helpers.jsx';
import { error, reply } from '../../tools/mock-api/index.js';

const MESSAGE = 'Internal server error; see the loadout-manager log';
const answer = (status, body) => {
  globalThis.fetch = async () => ({
    ok: false,
    status,
    json: async () => {
      if (body === undefined) throw new Error('not json');
      return body;
    },
  });
};

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

const thrown = (call) => call().then(() => 'no error', (e) => e.message);
const reason = (call) => call().then((r) => r.reason);

// [name, the call, how its failure reads, without and with the API's message]
const CASES = [
  ['health', () => thrown(operationsAPI.getHealth), 'Health: 500', MESSAGE],
  ['diagnostics', () => thrown(operationsAPI.runDiagnostics), 'Diagnostics: 500', MESSAGE],
  ['voice status', () => thrown(voiceAPI.getStatus), 'Status: 500', `Status: 500: ${MESSAGE}`],
  ['GPU history', () => reason(() => getGPUHistory('1h')), 'History request failed (HTTP 500)', MESSAGE],
  ['host history', () => reason(() => getSystemHistory('1h')), 'History request failed (HTTP 500)', MESSAGE],
  ['container metrics', () => reason(getContainerMetrics), 'Container metrics request failed (HTTP 500)', MESSAGE],
  ['traces', () => reason(getTraces), 'Traces request failed (HTTP 500)',
    `Traces request failed (HTTP 500): ${MESSAGE}`],
];

describe('a 500 answer', () => {
  it.each(CASES)('%s: says the API\'s message, or its own text without one', async (_, call, bare, said) => {
    answer(500, { detail: { message: MESSAGE } });
    expect(await call()).toBe(said);
    answer(500);
    expect(await call()).toBe(bare);
  });
});

it('voice status: a 503 that names no service says why', async () => {
  answer(503, { detail: { message: 'Access settings are unavailable' } });
  await expect(voiceAPI.getStatus()).rejects.toThrow('Status: 503: Access settings are unavailable');
});

it('voice status: only a 503 is read as the state of each service', async () => {
  answer(500, { detail: { message: 'boom', whisper: 'ready', piper: 'ready' } });
  await expect(voiceAPI.getStatus()).rejects.toThrow('Status: 500: boom');
});

it('the pages show it', async () => {
  const boom = () => error(500, MESSAGE);
  const ops = await renderPage('/operations', {
    overrides: { 'GET /api/operations/health': boom, 'GET /api/operations/diagnostics': boom },
  });
  expect(pageText(ops.container)).toContain(MESSAGE);
  await act(async () => { fireEvent.click(within(ops.container).getByRole('tab', { name: 'Diagnostics' })); });
  await settle(ops.api);
  expect(pageText(ops.container)).toContain(MESSAGE);
  ops.unmount();

  const voice = await renderPage('/voice', {
    overrides: { 'GET /api/voice/status': () => reply(503, { detail: { message: 'no answer' } }) },
  });
  expect(pageText(voice.container)).toContain('Voice init failed: Status: 503: no answer');
});
