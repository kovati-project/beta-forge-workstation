// Monitor > LLM traces (#682): why there is no list, prompts that stay hidden
// until asked for, rows with values missing, and a slow answer to an old filter.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { TRACE_FILTER_DEBOUNCE_MS } from '../../src/components/LLMTracesSection';

afterEach(() => { vi.useRealTimers(); });

const TRACES = 'GET /api/traces';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const open = (answer) => renderPage('/monitor/traces', answer ? { overrides: { [TRACES]: answer } } : {});
const section = (container) => container.querySelector('.llm-traces-section');
const shown = (container) => section(container).textContent.replace(/\s+/g, ' ');
const rows = (container) => [...container.querySelectorAll('.trace-row')];
const alerts = (container) => within(section(container)).queryAllByRole('alert');

// Type a model filter and let the pause before the request pass (fake timers).
const filterModel = async (api, container, value, opts) => {
  await act(async () => {
    fireEvent.change(within(container).getByLabelText('Filter by model'), { target: { value } });
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(TRACE_FILTER_DEBOUNCE_MS); });
  await settle(api, opts);
};

// The text is under both names, so that these tests do not depend on which the
// section reads (see the expected failure at the end).
const trace = (id, patch = {}) => ({
  id, time: '10:00:00', model: `model-${id}`, latency: 1,
  prompt: `question ${id}`, input: `question ${id}`,
  completion: `answer ${id}`, output: `answer ${id}`,
  ...patch,
});
const list = (...traces) => () => ({ available: true, traces });

describe('no list of traces', () => {
  it.each([
    ['503, with the API\'s reason', () => reply(503, { detail: { message: 'Langfuse API keys are not configured' } }),
      'Traces unavailable: Langfuse API keys are not configured'],
    ['401', () => reply(401, { detail: { message: 'Authentication required' } }),
      'Traces unavailable: Sign in required to read traces (HTTP 401)'],
    ['500', () => reply(500, { detail: { message: 'Internal server error' } }),
      'Traces unavailable: Traces request failed (HTTP 500)'],
    ['502', () => reply(502, { detail: 'Langfuse returned 500' }),
      'Traces unavailable: Traces request failed (HTTP 502)'],
    ['no connection', () => { throw new TypeError('Failed to fetch'); },
      'Traces unavailable: Traces request failed'],
  ])('%s is said as such on the page, not as "No traces found"', async (_, answer, message) => {
    const { container } = await open(answer);
    expect(shown(container)).toContain(message);
    expect(shown(container)).not.toContain('No traces found');
    // opening the tab is not an action: page content, not an alert
    expect(alerts(container)).toEqual([]);
  });

  it('an empty answer is "No traces found"', async () => {
    const { container } = await open(list());
    expect(shown(container)).toContain('No traces found');
    expect(shown(container)).toContain('Showing 0 traces');
    expect(shown(container)).not.toContain('unavailable');
  });

  it('when a filter change finds Langfuse gone it is an alert, until an answer comes back', async () => {
    fakePollTimers();
    let down = false;
    const { container, api } = await open(() => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : d.traces()));
    down = true;
    await filterModel(api, container, 'qwen');
    expect(alerts(container).map((el) => el.textContent))
      .toEqual(['Traces unavailable: Langfuse is unreachable']);
    expect(rows(container)).toEqual([]);
    down = false;
    await filterModel(api, container, 'qwen3');
    expect(alerts(container)).toEqual([]);
    expect(rows(container)).toHaveLength(4);
  });
});

it('a slow answer for an older filter does not replace the newer list', async () => {
  fakePollTimers();
  let release;
  const slow = new Promise((r) => { release = r; });
  const { container, api } = await open((req) => {
    const model = req.query.get('model');
    if (model === 'old') return slow;
    return { available: true, traces: [trace(model || 'first')] };
  });
  await filterModel(api, container, 'old', { held: 1 });
  await filterModel(api, container, 'new', { held: 1 });
  expect(shown(container)).toContain('model-new');
  release({ available: true, traces: [trace('old')] });
  await settle(api);
  expect(shown(container)).toContain('model-new');
  expect(shown(container)).not.toContain('model-old');
});

describe('prompts and completions', () => {
  const hidden = (container) => {
    expect(container.textContent).not.toMatch(/question|answer/);
  };
  const button = (container, name) => within(container).getByRole('button', { name });

  it('stay out of the page until Reveal, and Redact takes them out again', async () => {
    const { container, api } = await open(list(trace('a')));
    hidden(container);
    await click(api, rows(container)[0]);
    hidden(container);
    await click(api, button(container, 'Reveal'));
    expect(container.textContent).toContain('question a');
    expect(container.textContent).toContain('answer a');
    await click(api, button(container, 'Redact'));
    hidden(container);
  });

  it('revealing one trace does not reveal the next one opened', async () => {
    const { container, api } = await open(list(trace('a'), trace('b')));
    await click(api, rows(container)[0]);
    await click(api, button(container, 'Reveal'));
    await click(api, rows(container)[1]);
    hidden(container);
    expect(button(container, 'Reveal')).toBeTruthy();
  });
});

describe('a trace row', () => {
  it.each([
    [1.5, '1.50s', 'latency-cyan'],
    [2, '2.00s', 'latency-amber'],
    [5, '5.00s', 'latency-red'],
    [7.25, '7.25s ⚠', 'latency-red'],
    [0, '0.00s', 'latency-cyan'],
  ])('shows a latency of %s as %s', async (latency, text, colour) => {
    const { container } = await open(list(trace('a', { latency })));
    const cell = container.querySelector('.latency');
    expect(cell.textContent).toBe(text);
    expect(cell.classList.contains(colour)).toBe(true);
  });

  it.each([
    ['left out', undefined],
    ['null', null],
  ])('with its latency %s shows a dash, and the other rows still show', async (_, latency) => {
    const { container, con } = await open(list(trace('a', { latency }), trace('b')));
    expect(rows(container)).toHaveLength(2);
    const cell = rows(container)[0].querySelector('.latency');
    expect(cell.textContent).toBe('—');
    expect(cell.className).toBe('latency');
    expect(con.unexpected()).toEqual([]);
  });

  it('shows token counts and a score, or dashes for those not reported', async () => {
    const { container } = await open(list(
      trace('a', { prompt_tokens: 1200, completion_tokens: 0, score: 0.8 }),
      trace('b'),
    ));
    const cells = (row) => [...row.querySelectorAll('.tokens, .score')].map((el) => el.textContent);
    expect(cells(rows(container)[0])).toEqual([`${(1200).toLocaleString()} in`, '0 out', '0.8']);
    expect(cells(rows(container)[1])).toEqual(['— in', '— out', '—']);
  });

  it('lists the metadata it has when opened, and closes again', async () => {
    const { container, api } = await open(list(
      trace('a', { metadata: { user: 'ci', session: 's-1' } }),
      trace('b'),
    ));
    await click(api, rows(container)[0]);
    expect(container.querySelector('.trace-details').textContent).toContain('user=ci · session=s-1');
    await click(api, rows(container)[1]);
    expect(container.querySelector('.trace-details').textContent).not.toContain('Metadata');
    await click(api, rows(container)[1]);
    expect(container.querySelector('.trace-details')).toBeNull();
  });
});

// GET /api/traces hands on Langfuse's own trace objects (api/traces.py), which
// call these `timestamp`, `input` and `output`, as the mock API does. The section
// reads `time`, `prompt` and `completion`, so the time column is empty and Reveal
// shows nothing. Model and token counts are not in Langfuse's trace list at all.
it.fails('KNOWN BUG: shows the input and output of a trace as the API sends it', async () => {
  const { container, api } = await open();
  await click(api, rows(container)[0]);
  await click(api, within(container).getByRole('button', { name: 'Reveal' }));
  expect(container.textContent).toContain(d.traces().traces[0].input);
});
