// The traces panel shows Langfuse's fields as GET /api/traces passes them on:
// timestamp, input and output (it read time, prompt and completion, which are not
// sent, so the row had no time and Reveal showed nothing).
import { describe, expect, it } from 'vitest';
import { act, fireEvent, within } from '@testing-library/react';
import { renderPage } from './helpers.jsx';

const trace = (over) => ({
  id: 't1', timestamp: '2026-11-29T10:15:30.000Z', name: 'chat', latency: 1.5,
  input: 'What is new?', output: 'Two things.', metadata: {}, ...over,
});

async function openTrace(over) {
  const { container } = await renderPage('/monitor/traces', {
    overrides: { 'GET /api/traces': () => ({ available: true, traces: [trace(over)] }) },
  });
  const item = container.querySelector('.trace-item');
  await act(async () => { fireEvent.click(item.querySelector('.trace-row')); });
  await act(async () => { fireEvent.click(within(item).getByRole('button', { name: 'Reveal' })); });
  // Prompt and Completion (the Metadata row follows them).
  const values = [...item.querySelectorAll('.detail-value')].slice(0, 2).map((e) => e.textContent);
  return { item, values };
}

describe('LLM traces fields', () => {
  it('shows the time of the trace and, on Reveal, its input and output', async () => {
    const { item, values } = await openTrace();
    // Not today's: the row has the date as well.
    const at = new Date('2026-11-29T10:15:30.000Z');
    const day = [at.getFullYear(), at.getMonth() + 1, at.getDate()]
      .map((n) => String(n).padStart(2, '0')).join('-');
    expect(item.querySelector('.time').textContent)
      .toBe(`${day} ${at.toLocaleTimeString('en-US', { hour12: false })}`);
    expect(values).toEqual(['What is new?', 'Two things.']);
  });

  it('shows chat messages as JSON and a missing text or time as a dash', async () => {
    const messages = [{ role: 'user', content: 'hi' }];
    const { item, values } = await openTrace({ input: messages, output: null, timestamp: null });
    expect(values).toEqual([JSON.stringify(messages), '—']);
    expect(item.querySelector('.time').textContent).toBe('—');
  });

  it('a trace without a latency or with a time it cannot read still shows', async () => {
    const { item, values } = await openTrace({ latency: null, timestamp: 'garbage' });
    expect(item.querySelector('.latency').textContent).toBe('—');
    expect(item.querySelector('.time').textContent).toBe('—');
    expect(values[0]).toBe('What is new?');
  });

  it('hides a revealed prompt again when its row is closed', async () => {
    const { item } = await openTrace();
    expect(item.textContent).toContain('What is new?');
    const row = item.querySelector('.trace-row');
    await act(async () => { fireEvent.click(row); });
    await act(async () => { fireEvent.click(row); });
    expect(within(item).getByRole('button', { name: 'Reveal' })).toBeTruthy();
    expect(item.textContent).not.toContain('What is new?');
  });
});
