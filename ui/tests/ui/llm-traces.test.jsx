// Monitor > LLM traces (#682): why there is no list, prompts that stay hidden
// until asked for, rows with values missing, and a slow answer to an old filter.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { TRACE_FILTER_DEBOUNCE_MS, TRACES_PAGE_SIZE } from '../../src/components/LLMTracesSection';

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

const trace = (id, patch = {}) => ({
  id, timestamp: '2026-11-29T10:00:00Z', model: `model-${id}`, latency: 1,
  input: `question ${id}`, output: `answer ${id}`,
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

describe('pages of traces', () => {
  const pager = (container) => within(section(container)).getByRole('navigation', { name: 'Trace pages' });
  const button = (container, name) => within(pager(container)).getByRole('button', { name });
  const asked = (api) => api.callsTo('/api/traces').map((c) => new URLSearchParams(c.query));
  const lastAsked = (api) => asked(api).at(-1);

  // `total` traces, answered a page at a time as GET /api/traces does.
  const paged = (total, patch = {}) => (req) => {
    const page = Number(req.query.get('page'));
    const limit = Number(req.query.get('limit'));
    const first = (page - 1) * limit;
    const traces = Array.from({ length: Math.max(0, Math.min(limit, total - first)) },
      (_, i) => trace(`p${page}-${i}`));
    return { available: true, traces, count: traces.length, total, total_is_lower_bound: false, page, ...patch };
  };

  it('asks for page 1 with a limit the API accepts', async () => {
    const { api } = await open(paged(3));
    expect(lastAsked(api).get('page')).toBe('1');
    const limit = Number(lastAsked(api).get('limit'));
    expect(limit).toBe(TRACES_PAGE_SIZE);
    expect(limit).toBeGreaterThanOrEqual(1);
    expect(limit).toBeLessThanOrEqual(500);
  });

  it('Next loads page 2 and Previous goes back to page 1', async () => {
    const total = TRACES_PAGE_SIZE + 10;
    const { container, api } = await open(paged(total));
    expect(button(container, 'Previous').disabled).toBe(true);
    expect(button(container, 'Next').disabled).toBe(false);
    expect(shown(container)).toContain(`Showing 1–${TRACES_PAGE_SIZE} of ${total} traces · page 1 of 2`);

    await click(api, button(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    expect(lastAsked(api).get('limit')).toBe(String(TRACES_PAGE_SIZE));
    expect(rows(container)).toHaveLength(10);
    expect(shown(container)).toContain('model-p2-0');
    expect(shown(container)).toContain(`Showing ${TRACES_PAGE_SIZE + 1}–${total} of ${total} traces · page 2 of 2`);
    // the last page: no Next
    expect(button(container, 'Next').disabled).toBe(true);
    expect(button(container, 'Previous').disabled).toBe(false);

    await click(api, button(container, 'Previous'));
    expect(lastAsked(api).get('page')).toBe('1');
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(shown(container)).toContain('model-p1-0');
    expect(button(container, 'Previous').disabled).toBe(true);
  });

  it('a single page has both buttons disabled', async () => {
    const { container } = await open(paged(3));
    expect(button(container, 'Previous').disabled).toBe(true);
    expect(button(container, 'Next').disabled).toBe(true);
    expect(shown(container)).toContain('Showing 1–3 of 3 traces · page 1 of 1');
  });

  it('a full page with a total that is a lower bound may have a next one', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE, { total_is_lower_bound: true }));
    expect(shown(container)).toContain(`of ${TRACES_PAGE_SIZE}+ traces · page 1`);
    expect(button(container, 'Next').disabled).toBe(false);
    await click(api, button(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    // the API had no more after all
    expect(shown(container)).toContain('No traces found');
    expect(button(container, 'Next').disabled).toBe(true);
    expect(button(container, 'Previous').disabled).toBe(false);
  });

  it('without a total, Next follows a full page and stops after a short one', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE + 1, { total: null }));
    expect(shown(container)).toContain(`Showing 1–${TRACES_PAGE_SIZE} · page 1`);
    await click(api, button(container, 'Next'));
    expect(rows(container)).toHaveLength(1);
    expect(button(container, 'Next').disabled).toBe(true);
  });

  it('a page that fails to load says why as an alert, and Previous still works', async () => {
    let down = false;
    const all = paged(TRACES_PAGE_SIZE * 3);
    const { container, api } = await open((req) => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : all(req)));
    down = true;
    await click(api, button(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    expect(alerts(container).map((el) => el.textContent))
      .toEqual(['Traces unavailable: Langfuse is unreachable']);
    expect(rows(container)).toEqual([]);
    expect(shown(container)).toContain('Page 2');
    expect(button(container, 'Next').disabled).toBe(true);
    expect(button(container, 'Previous').disabled).toBe(false);

    down = false;
    await click(api, button(container, 'Previous'));
    expect(lastAsked(api).get('page')).toBe('1');
    expect(alerts(container)).toEqual([]);
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(button(container, 'Next').disabled).toBe(false);
  });

  it('a filter change goes back to page 1', async () => {
    fakePollTimers();
    const { container, api } = await open(paged(TRACES_PAGE_SIZE * 2));
    await click(api, button(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    await filterModel(api, container, 'qwen');
    expect(lastAsked(api).get('page')).toBe('1');
    expect(lastAsked(api).get('model')).toBe('qwen');
    expect(button(container, 'Previous').disabled).toBe(true);
  });

  it('closes an opened, revealed trace when the page changes', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE * 2));
    await click(api, rows(container)[0]);
    await click(api, within(container).getByRole('button', { name: 'Reveal' }));
    await click(api, button(container, 'Next'));
    await click(api, button(container, 'Previous'));
    expect(container.querySelector('.trace-details')).toBeNull();
  });
});
