// Monitor > LLM traces (#682): why there is no list, prompts that stay hidden
// until asked for, rows with values missing, and a slow answer to an old filter.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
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

// Type a name filter and let the pause before the request pass (fake timers).
const filterName = async (api, container, value, opts) => {
  await act(async () => {
    fireEvent.change(within(container).getByLabelText('Filter by exact name'), { target: { value } });
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(TRACE_FILTER_DEBOUNCE_MS); });
  await settle(api, opts);
};

// Fields of a trace of Langfuse 2.95.11's GET /api/public/traces, which
// GET /api/traces passes on (see test_ui_api_shapes.py on a Langfuse upgrade):
// no model, status or token counts, and `scores` are score ids.
const trace = (id, patch = {}) => ({
  id, timestamp: '2026-11-29T10:00:00Z', name: `name-${id}`, latency: 1,
  input: `question ${id}`, output: `answer ${id}`, scores: [],
  ...patch,
});
const list = (...traces) => () => ({ available: true, traces });
// What a cell shows: without the text that is for screen readers only.
const visible = (cell) => [...cell.childNodes]
  .filter((node) => !node.classList?.contains('visually-hidden'))
  .map((node) => node.textContent)
  .join('');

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
    await filterName(api, container, 'qwen');
    expect(alerts(container).map((el) => el.textContent))
      .toEqual(['Traces unavailable: Langfuse is unreachable']);
    expect(rows(container)).toEqual([]);
    down = false;
    await filterName(api, container, 'qwen3');
    expect(alerts(container)).toEqual([]);
    expect(rows(container)).toHaveLength(4);
  });
});

it('a slow answer for an older filter does not replace the newer list', async () => {
  fakePollTimers();
  let release;
  const slow = new Promise((r) => { release = r; });
  const { container, api } = await open((req) => {
    const name = req.query.get('name');
    if (name === 'old') return slow;
    return { available: true, traces: [trace(name || 'first')] };
  });
  await filterName(api, container, 'old', { held: 1 });
  await filterName(api, container, 'new', { held: 1 });
  expect(shown(container)).toContain('name-new');
  release({ available: true, traces: [trace('old')] });
  await settle(api);
  expect(shown(container)).toContain('name-new');
  expect(shown(container)).not.toContain('name-old');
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

  it('shows time, name, latency and number of scores, and no token columns', async () => {
    const { container } = await open(list(trace('a', { scores: ['s1', 's2', 's3'] })));
    const [row] = rows(container);
    expect([...row.children].map((el) => el.classList[0]))
      .toEqual(['toggle', 'time', 'trace-name', 'latency', 'trace-scores']);
    expect(row.querySelector('.trace-name').textContent).toBe('name-a');
    expect(row.querySelector('.trace-scores').textContent).toBe('3 scores');
    expect(row.querySelector('.trace-scores').title).toBe('Scores');
  });

  it.each([
    ['one id', ['s1'], '1 score'],
    ['many ids', Array.from({ length: 120 }, (_, i) => `s${i}`), '120 scores'],
    ['no ids', [], '—'],
    ['left out', undefined, '—'],
    ['null', null, '—'],
    ['a text', 'sc', '—'],
    ['an object', { length: 2 }, '—'],
    ['a number', 2, '—'],
  ])('with its scores %s shows "%s"', async (_, scores, text) => {
    const { container, con } = await open(list(trace('a', { scores })));
    expect(visible(rows(container)[0].querySelector('.trace-scores'))).toBe(text);
    expect(con.unexpected()).toEqual([]);
  });

  it.each([
    ['null', null],
    ['left out', undefined],
    ['empty', ''],
  ])('with its name %s shows a dash', async (_, name) => {
    const { container } = await open(list(trace('a', { name })));
    const cell = rows(container)[0].querySelector('.trace-name');
    expect(visible(cell)).toBe('—');
    expect(cell.title).toBe('Name');
  });

  it('reads a missing name and no scores to a screen reader as words, not as dashes', async () => {
    const { container } = await open(list(trace('a', { name: null })));
    const row = within(section(container)).getByRole('button', { name: /no name.*no scores/ });
    expect(row).toBe(rows(container)[0]);
    for (const cell of row.querySelectorAll('.trace-name, .trace-scores')) {
      expect(cell.querySelector('[aria-hidden="true"]').textContent).toBe('—');
      expect(cell.querySelector('.visually-hidden').textContent).toMatch(/^no (name|scores)$/);
    }
  });

  it('keeps the spaces of a name, so that it can be copied exactly', async () => {
    const style = document.createElement('style');
    style.textContent = readFileSync(join(process.cwd(), 'src/components/LLMTracesSection.css'), 'utf8');
    document.head.append(style);
    try {
      const { container } = await open(list(trace('a', { name: 'eval  run  2' })));
      const cell = rows(container)[0].querySelector('.trace-name');
      expect(cell.textContent).toBe('eval  run  2');
      expect(getComputedStyle(cell).whiteSpace).toBe('pre-wrap');
      expect(getComputedStyle(cell).userSelect).toBe('text');   // the row is a button
    } finally {
      style.remove();
    }
  });

  it('shows the traces of the mock API with their names and score counts', async () => {
    const { container } = await open();
    expect(rows(container).map((row) => [
      visible(row.querySelector('.trace-name')), visible(row.querySelector('.trace-scores')),
    ])).toEqual([
      ['chat-completion', '1 score'], ['chat-completion', '—'], ['—', '—'], ['rag-answer', '3 scores'],
    ]);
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

describe('the name filter', () => {
  it('says it takes the exact name, and sends it as `name`', async () => {
    fakePollTimers();
    const { container, api } = await open(list(trace('a')));
    const input = within(container).getByRole('textbox', { name: 'Filter by exact name' });
    expect(input.placeholder).toBe('Exact name...');
    expect(input.title).toMatch(/exactly this name/);
    await filterName(api, container, 'RAG answer');
    const asked = new URLSearchParams(api.callsTo('/api/traces').at(-1).query);
    expect(asked.get('name')).toBe('RAG answer');
    expect(asked.has('model')).toBe(false);
  });

  it('takes no longer a name than the API does', async () => {
    const { container } = await open(list(trace('a')));
    const input = within(container).getByLabelText('Filter by exact name');
    expect(input.getAttribute('maxlength')).toBe('512');     // limits.MAX_SEARCH_TEXT
  });

  it('with no name filter, an empty list says nothing about names', async () => {
    fakePollTimers();
    const { container, api } = await open(list());
    const hint = () => expect(shown(container)).not.toContain('whole names');
    hint();
    await act(async () => {
      fireEvent.change(within(container).getByLabelText('Minimum latency in seconds'),
        { target: { value: '5' } });
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(TRACE_FILTER_DEBOUNCE_MS); });
    await settle(api);
    hint();
    await filterName(api, container, 'chat');
    expect(shown(container)).toContain('whole names');
    await filterName(api, container, '');
    hint();
    expect(shown(container)).toContain('No traces found');
  });

  it('with no match says that only whole names are matched', async () => {
    fakePollTimers();
    const { container, api } = await open((req) => ({
      available: true, traces: req.query.get('name') ? [] : [trace('a')],
    }));
    await filterName(api, container, 'chat');
    expect(shown(container)).toContain('No traces found. The name filter matches whole names only.');
    await filterName(api, container, '');
    expect(rows(container)).toHaveLength(1);
  });
});

describe('trace details', () => {
  it('shows nested metadata as indented JSON, not "[object Object]"', async () => {
    const metadata = {
      user: 'ci',
      request: { route: '/v1/chat', retries: 0 },
      tags: ['eval', 'nightly'],
    };
    const { container, api } = await open(list(trace('a', { metadata })));
    await click(api, rows(container)[0]);
    const details = container.querySelector('.trace-details');
    expect(details.textContent).not.toContain('[object Object]');
    expect(details.textContent).toContain('user=ci');
    const blocks = [...details.querySelectorAll('.metadata-nested')].map((el) => [
      el.querySelector('.metadata-key').textContent,
      el.querySelector('pre').textContent,
    ]);
    expect(blocks).toEqual([
      ['request:', JSON.stringify(metadata.request, null, 2)],
      ['tags:', JSON.stringify(metadata.tags, null, 2)],
    ]);
  });

  it('says on the row whether it is open, and which details it opens', async () => {
    const { container, api } = await open(list(trace('a'), trace('b')));
    const [first, second] = rows(container);
    expect(first.getAttribute('aria-expanded')).toBe('false');
    expect(first.hasAttribute('aria-controls')).toBe(false);
    await click(api, first);
    expect(first.getAttribute('aria-expanded')).toBe('true');
    const details = container.querySelector('.trace-details');
    expect(first.getAttribute('aria-controls')).toBe(details.id);
    expect(details.id).toBeTruthy();
    expect(second.getAttribute('aria-expanded')).toBe('false');
    await click(api, first);
    expect(first.getAttribute('aria-expanded')).toBe('false');
  });
});

describe('pages of traces', () => {
  const pager = (container) => within(section(container)).getByRole('navigation', { name: 'Trace pages' });
  const button = (container, name) => within(section(container)).getByRole('button', { name });
  const pagerButton = (container, name) => within(pager(container)).getByRole('button', { name });
  // aria-disabled, not disabled: a button that turns off keeps focus.
  const off = (container, name) => pagerButton(container, name).getAttribute('aria-disabled') === 'true';
  const asked = (api) => api.callsTo('/api/traces').map((c) => new URLSearchParams(c.query));
  const lastAsked = (api) => asked(api).at(-1);
  const pagesAsked = (api) => asked(api).map((q) => q.get('page'));
  const range = (container) => container.querySelector('.page-range').textContent;
  const press = async (api, el, held = 0) => {
    await act(async () => { fireEvent.click(el); });
    await settle(api, { held });
  };

  // `total` traces, answered a page at a time as GET /api/traces does.
  const paged = (total, patch = {}) => (req) => {
    const page = Number(req.query.get('page'));
    const limit = Number(req.query.get('limit'));
    const first = (page - 1) * limit;
    const traces = Array.from({ length: Math.max(0, Math.min(limit, total - first)) },
      (_, i) => trace(`p${page}-${i}`));
    return { available: true, traces, count: traces.length, total, total_is_lower_bound: false, page, ...patch };
  };

  // Answers held while `hold` is true, released by release().
  const holdable = (answer) => {
    const gate = { hold: false, waiting: [] };
    gate.answer = (req) => {
      if (!gate.hold) return answer(req);
      return new Promise((r) => gate.waiting.push(() => r(answer(req))));
    };
    gate.release = () => {
      gate.hold = false;
      gate.waiting.splice(0).forEach((go) => go());
    };
    return gate;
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
    expect(off(container, 'Previous')).toBe(true);
    expect(off(container, 'Next')).toBe(false);
    expect(range(container)).toBe(`Showing 1–${TRACES_PAGE_SIZE} of ${total} traces · page 1 of 2`);

    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    expect(lastAsked(api).get('limit')).toBe(String(TRACES_PAGE_SIZE));
    expect(rows(container)).toHaveLength(10);
    expect(shown(container)).toContain('name-p2-0');
    expect(range(container)).toBe(`Showing ${TRACES_PAGE_SIZE + 1}–${total} of ${total} traces · page 2 of 2`);
    // the last page: no Next, and a click on it asks nothing
    expect(off(container, 'Next')).toBe(true);
    expect(off(container, 'Previous')).toBe(false);
    await press(api, pagerButton(container, 'Next'));
    expect(pagesAsked(api)).toEqual(['1', '2']);

    await press(api, pagerButton(container, 'Previous'));
    expect(lastAsked(api).get('page')).toBe('1');
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(shown(container)).toContain('name-p1-0');
    expect(off(container, 'Previous')).toBe(true);
    await press(api, pagerButton(container, 'Previous'));
    expect(pagesAsked(api)).toEqual(['1', '2', '1']);
  });

  it.each([
    [3, '1–3 of 3 traces · page 1 of 1', true],
    [TRACES_PAGE_SIZE, `1–${TRACES_PAGE_SIZE} of ${TRACES_PAGE_SIZE} traces · page 1 of 1`, true],
    [TRACES_PAGE_SIZE + 1, `1–${TRACES_PAGE_SIZE} of ${TRACES_PAGE_SIZE + 1} traces · page 1 of 2`, false],
  ])('%s traces in all: "%s", Next off is %s', async (total, text, nextOff) => {
    const { container } = await open(paged(total));
    expect(range(container)).toBe(`Showing ${text}`);
    expect(off(container, 'Previous')).toBe(true);
    expect(off(container, 'Next')).toBe(nextOff);
  });

  it('a full page with a total that is a lower bound may have a next one', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE, { total_is_lower_bound: true }));
    expect(range(container)).toBe(`Showing 1–${TRACES_PAGE_SIZE} of ${TRACES_PAGE_SIZE}+ traces · page 1`);
    expect(off(container, 'Next')).toBe(false);
    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    // the API had no more after all
    expect(shown(container)).toContain('No more traces');
    expect(shown(container)).not.toContain('No traces found');
    expect(off(container, 'Next')).toBe(true);
    expect(off(container, 'Previous')).toBe(false);
  });

  it('without a total, Next follows a full page and stops after a short one', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE + 1, { total: null }));
    expect(range(container)).toBe(`Showing 1–${TRACES_PAGE_SIZE} · page 1`);
    await press(api, pagerButton(container, 'Next'));
    expect(rows(container)).toHaveLength(1);
    expect(off(container, 'Next')).toBe(true);
  });

  it('says a page is loading, keeps the list until it is in, and a double click moves one page', async () => {
    const gate = holdable(paged(250));
    const { container, api } = await open(gate.answer);
    gate.hold = true;
    const next = pagerButton(container, 'Next');
    next.focus();
    await press(api, next, 1);
    expect(range(container)).toBe('Loading page 2…');
    expect(container.querySelector('.traces-list').getAttribute('aria-busy')).toBe('true');
    expect(shown(container)).toContain('name-p1-0');
    expect(off(container, 'Next')).toBe(true);
    expect(document.activeElement).toBe(next);
    await press(api, next, 1);
    expect(pagesAsked(api)).toEqual(['1', '2']);
    gate.release();
    await settle(api);
    expect(shown(container)).toContain('name-p2-0');
    expect(container.querySelector('.traces-list').hasAttribute('aria-busy')).toBe(false);
    expect(off(container, 'Next')).toBe(false);
  });

  it('Next waits for a new filter\'s answer, not counting from the old page', async () => {
    fakePollTimers();
    const all = paged(250);
    const few = paged(5);
    const { container, api } = await open((req) => (req.query.get('name') ? few(req) : all(req)));
    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    // type a filter, and click Next before its answer (even before the pause)
    await act(async () => {
      fireEvent.change(within(container).getByLabelText('Filter by exact name'), { target: { value: 'qwen' } });
    });
    await act(async () => { fireEvent.click(pagerButton(container, 'Next')); });
    expect(asked(api)).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(TRACE_FILTER_DEBOUNCE_MS); });
    await settle(api);
    expect(pagesAsked(api)).toEqual(['1', '2', '1']);
    expect(lastAsked(api).get('name')).toBe('qwen');
    expect(rows(container)).toHaveLength(5);
    expect(shown(container)).not.toContain('No traces found');
    expect(off(container, 'Next')).toBe(true);
  });

  it('Previous then Next before the answer asks the page it came from, not the one after', async () => {
    const gate = holdable(paged(250));
    const { container, api } = await open(gate.answer);
    await press(api, pagerButton(container, 'Next'));
    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('3');
    gate.hold = true;
    await press(api, pagerButton(container, 'Previous'), 1);
    await press(api, pagerButton(container, 'Next'), 1);
    expect(pagesAsked(api)).toEqual(['1', '2', '3', '2']);
    gate.release();
    await settle(api);
    expect(shown(container)).toContain('name-p2-0');
    await press(api, pagerButton(container, 'Next'));
    expect(pagesAsked(api)).toEqual(['1', '2', '3', '2', '3']);
    expect(shown(container)).toContain('name-p3-0');
  });

  it('a page that fails to load says why as an alert, and Previous still works', async () => {
    let down = false;
    const all = paged(TRACES_PAGE_SIZE * 3);
    const { container, api } = await open((req) => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : all(req)));
    down = true;
    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    expect(alerts(container).map((el) => el.textContent))
      .toEqual(['Traces unavailable: Langfuse is unreachable']);
    expect(rows(container)).toEqual([]);
    expect(range(container)).toBe('Page 2');
    expect(off(container, 'Next')).toBe(true);
    expect(off(container, 'Previous')).toBe(false);

    down = false;
    await press(api, pagerButton(container, 'Previous'));
    expect(lastAsked(api).get('page')).toBe('1');
    expect(alerts(container)).toEqual([]);
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(off(container, 'Next')).toBe(false);
  });

  it('Retry asks a failed page 1 again, where Previous and Next are both off', async () => {
    let down = true;
    const all = paged(TRACES_PAGE_SIZE * 2);
    const { container, api } = await open((req) => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : all(req)));
    expect(shown(container)).toContain('Traces unavailable: Langfuse is unreachable');
    expect(off(container, 'Previous')).toBe(true);
    expect(off(container, 'Next')).toBe(true);

    // still down: said again, as an alert this time
    const retry = button(container, 'Retry');
    retry.focus();
    await press(api, retry);
    expect(pagesAsked(api)).toEqual(['1', '1']);
    expect(alerts(container).map((el) => el.textContent))
      .toEqual(['Traces unavailable: Langfuse is unreachable']);

    down = false;
    await press(api, button(container, 'Retry'));
    expect(pagesAsked(api)).toEqual(['1', '1', '1']);
    expect(alerts(container)).toEqual([]);
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(within(section(container)).queryByRole('button', { name: 'Retry' })).toBeNull();
    expect(off(container, 'Next')).toBe(false);
    // the Retry button went away: focus is on the heading, not <body>
    expect(document.activeElement).toBe(within(container).getByRole('heading', { name: 'LLM Traces' }));
  });

  it('a Retry that finishes leaves focus where the user moved it meanwhile', async () => {
    let down = true;
    const gate = holdable((req) => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : paged(TRACES_PAGE_SIZE * 2)(req)));
    const { container, api } = await open(gate.answer);
    down = false;
    gate.hold = true;
    const retry = button(container, 'Retry');
    retry.focus();
    await press(api, retry, 1);
    // while the page loads, the user goes to a filter box
    const filter = within(container).getByLabelText('Filter by exact name');
    filter.focus();
    gate.release();
    await settle(api);
    expect(rows(container)).toHaveLength(TRACES_PAGE_SIZE);
    expect(document.activeElement).toBe(filter);
  });

  it('Retry asks a failed later page again', async () => {
    let down = false;
    const all = paged(TRACES_PAGE_SIZE * 3);
    const { container, api } = await open((req) => (down
      ? reply(503, { detail: { message: 'Langfuse is unreachable' } })
      : all(req)));
    down = true;
    await press(api, pagerButton(container, 'Next'));
    down = false;
    await press(api, button(container, 'Retry'));
    expect(pagesAsked(api)).toEqual(['1', '2', '2']);
    expect(shown(container)).toContain('name-p2-0');
    expect(range(container)).toContain('page 2 of 3');
  });

  it('a filter change goes back to page 1', async () => {
    fakePollTimers();
    const { container, api } = await open(paged(TRACES_PAGE_SIZE * 2));
    await press(api, pagerButton(container, 'Next'));
    expect(lastAsked(api).get('page')).toBe('2');
    await filterName(api, container, 'qwen');
    expect(lastAsked(api).get('page')).toBe('1');
    expect(lastAsked(api).get('name')).toBe('qwen');
    expect(off(container, 'Previous')).toBe(true);
  });

  it('closes an opened, revealed trace when the page changes', async () => {
    const { container, api } = await open(paged(TRACES_PAGE_SIZE * 2));
    await click(api, rows(container)[0]);
    await click(api, within(container).getByRole('button', { name: 'Reveal' }));
    await press(api, pagerButton(container, 'Next'));
    await press(api, pagerButton(container, 'Previous'));
    expect(container.querySelector('.trace-details')).toBeNull();
  });
});

// A latency filter is applied by the API to the newest traces only (2000):
// searched_only_newest says how many it read when that ended the search.
describe('a search of only the newest traces', () => {
  const range = (container) => container.querySelector('.page-range').textContent;
  const off = (container, name) => within(section(container)).getByRole('button', { name })
    .getAttribute('aria-disabled') === 'true';
  const bounded = (...traces) => () => ({
    available: true, traces, count: traces.length, total: traces.length,
    total_is_lower_bound: true, searched_only_newest: 2000, page: 1,
  });

  it('with no match says that only the newest were searched, not "No traces found"', async () => {
    const { container } = await open(bounded());
    expect(shown(container)).toContain('No match in the newest 2000 traces; older traces were not searched');
    expect(shown(container)).not.toContain('No traces found');
    expect(range(container)).toBe('Showing 0 traces · only the newest 2000 traces searched');
    expect(off(container, 'Next')).toBe(true);
  });

  it('with a few matches counts them, not "10+", and says where it stopped', async () => {
    const found = Array.from({ length: 10 }, (_, i) => trace(`m${i}`, { latency: 120 }));
    const { container } = await open(bounded(...found));
    expect(rows(container)).toHaveLength(10);
    expect(range(container))
      .toBe('Showing 1–10 of 10 · page 1 of 1 · only the newest 2000 traces searched');
    expect(range(container)).not.toContain('+');
    expect(off(container, 'Next')).toBe(true);
  });
});

describe('the time of a row', () => {
  const time = (container, i) => rows(container)[i].querySelector('.time').textContent;

  it('is the time of day for a trace of today, and has the date for another day', async () => {
    // A fixed "now", so that the same day of another month or year exists.
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 5, 15, 12, 0, 0));
    const at = (year, month) => new Date(year, month, 15, 9, 30, 0).toISOString();
    const { container } = await open(list(
      trace('today', { timestamp: at(2026, 5) }),
      trace('later', { timestamp: '2030-06-01T12:00:00Z' }),
      trace('last-month', { timestamp: at(2026, 4) }),
      trace('last-year', { timestamp: at(2025, 5) }),
    ));
    expect(time(container, 0)).toBe('09:30:00');
    const other = new Date('2030-06-01T12:00:00Z');
    expect(time(container, 1))
      .toBe(`2030-06-01 ${other.toLocaleTimeString('en-US', { hour12: false })}`);
    expect(time(container, 2)).toBe('2026-05-15 09:30:00');
    expect(time(container, 3)).toBe('2025-06-15 09:30:00');
  });
});

describe('metadata that is not an object of named values', () => {
  const metadataOf = async (metadata) => {
    const { container, api, con } = await open(list(trace('a', { metadata })));
    await click(api, rows(container)[0]);
    expect(con.unexpected()).toEqual([]);
    return container.querySelector('.metadata');
  };

  it('a text is shown as that text, not split into letters', async () => {
    const cell = await metadataOf('released from job 7');
    expect(cell.textContent).toBe('released from job 7');
    expect(cell.textContent).not.toContain('0=r');
  });

  it.each([[42, '42'], [true, 'true'], [0, '0'], [false, 'false']])('a value %s is shown as it is', async (metadata, text) => {
    expect((await metadataOf(metadata)).textContent).toBe(text);
  });

  it('a list is shown as indented JSON, not as numbered entries', async () => {
    const cell = await metadataOf(['eval', { run: 7 }]);
    expect(cell.querySelector('pre').textContent).toBe(JSON.stringify(['eval', { run: 7 }], null, 2));
    expect(cell.textContent).not.toContain('0=eval');
  });
});
