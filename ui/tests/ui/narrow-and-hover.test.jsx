// Nothing cut off on a phone, and nothing that only a pointer over it can tell.
// jsdom does no layout: checked here are the markup the stacking rules reach
// (StackedAlerts.css, itself in tests/narrowLayout.test.mjs) and the rules that
// let long words wrap.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { style } from '../cssRules.mjs';
import * as d from '../../tools/mock-api/data.js';

const all = (root, selector) => [...root.querySelectorAll(selector)];

describe.each([
  ['Monitor containers', '/monitor', '.containers-table', ['Restarts', 'Memory', 'CPU', 'OOM']],
  ['Settings stack', '/settings', '.stack-table', ['Image', 'Digest']],
  ['Settings configuration', '/settings', '.config-table', []],
])('%s table', (_, route, selector, labelled) => {
  it('stacks on phones, naming the role of each part and the column of each value', async () => {
    const { container } = await renderPage(route);
    const table = container.querySelector(selector);
    expect(table.matches('table.stacked-alerts[role="table"]')).toBe(true);
    for (const [tag, role] of [['thead', 'rowgroup'], ['tbody', 'rowgroup'], ['tr', 'row'], ['th', 'columnheader'], ['td', 'cell']]) {
      const parts = all(table, tag);
      expect(parts.length, tag).toBeGreaterThan(0);
      expect(parts.map((el) => el.getAttribute('role')), tag).toEqual(parts.map(() => role));
    }
    const headers = all(table, 'thead th').map((th) => th.textContent);
    for (const row of all(table, 'tbody tr')) {
      const cells = all(row, 'td');
      expect(cells.map((td) => td.dataset.label).filter(Boolean)).toEqual(labelled);
      expect(cells[0].classList.contains('stacked-title')).toBe(true);
      cells.forEach((td, i) => { if (td.dataset.label) expect(td.dataset.label).toBe(headers[i]); });
    }
  });
});

// jsdom is given no stylesheet, and another table on the page may bring this one:
// read from the source.
it('the configuration table imports the stylesheet that stacks it', () => {
  const source = readFileSync(join(process.cwd(), 'src/components/ConfigSection.jsx'), 'utf8');
  expect(source).toMatch(/^import '\.\/StackedAlerts\.css';$/m);
});

describe('long words', () => {
  it('a container name in Hotspots wraps, so it needs no tooltip', async () => {
    const css = style('components/Hotspots.css', '.hs-container-name', '320');
    expect([css['overflow-wrap'], css['white-space'], css['text-overflow']]).toEqual(['anywhere', undefined, undefined]);
    const { container } = await renderPage('/monitor');
    const names = all(container, '.hs-container-name');
    expect(names.length).toBeGreaterThan(0);
    expect(names.filter((el) => el.hasAttribute('title'))).toEqual([]);
  });

  it('the hardware cards of the setup wizard are never wider than the step', () => {
    const css = style('components/setup/Step1Hardware.css', '.hardware-summary', '320');
    expect(css['grid-template-columns']).toBe('repeat(auto-fit, minmax(min(250px, 100%), 1fr))');
  });

  it('the Authentik address wraps inside its Admin tile', () => {
    for (const size of ['320', '1280']) {
      expect(style('components/AdminPanel.css', '.status-detail', size)['overflow-wrap']).toBe('anywhere');
    }
  });
});

describe('Monitor > Traces: when a trace ran', () => {
  it('gives the date in the opened row, not only in the tooltip of the time', async () => {
    const trace = { id: 't1', name: 'chat', timestamp: '2026-10-03T09:30:00Z', latency: 1 };
    const { container, api } = await renderPage('/monitor/traces', {
      overrides: { 'GET /api/traces': () => ({ ...d.traces(), traces: [trace] }) },
    });
    await act(async () => { fireEvent.click(container.querySelector('.trace-row')); });
    await settle(api);
    const rows = all(container, '.trace-details .detail-row').map((row) => row.textContent);
    expect(rows.at(-1)).toBe(`Time:${new Date(trace.timestamp).toLocaleString()}`);
  });

  it('has no time row for a trace without one', async () => {
    const { container, api } = await renderPage('/monitor/traces', {
      overrides: { 'GET /api/traces': () => ({ ...d.traces(), traces: [{ id: 't1', latency: 1 }] }) },
    });
    await act(async () => { fireEvent.click(container.querySelector('.trace-row')); });
    await settle(api);
    expect(all(container, '.trace-details .detail-label').map((el) => el.textContent)).not.toContain('Time:');
  });
});
