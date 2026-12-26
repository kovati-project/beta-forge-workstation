// Monitor > Alerts on a phone: each alert stacks (StackedAlerts.css). jsdom does
// no layout; what can be checked here is that the markup is what those rules
// reach, and that the tables keep their meaning when `display` changes.
// The rules themselves are checked in tests/narrowLayout.test.mjs.
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';
import { rules } from '../cssRules.mjs';
import * as d from '../../tools/mock-api/data.js';

const TABLES = ['.active-alerts-table', '.alerts-table'];

// Both tables, the active one with an alert taken from the history.
const render = () => renderPage('/monitor/alerts', {
  overrides: { 'GET /api/alerts': () => [{ ...d.alerts()[0], source: 'history', last_seen: null }, d.alerts()[1]] },
});

const all = (root, selector) => [...root.querySelectorAll(selector)];

describe('alert tables that stack on phones', () => {
  it('name the role of every part, which a changed display would otherwise drop', async () => {
    const { container } = await render();
    for (const selector of TABLES) {
      const table = container.querySelector(selector);
      expect(table.getAttribute('role'), selector).toBe('table');
      for (const [tag, role] of [['thead', 'rowgroup'], ['tbody', 'rowgroup'], ['tr', 'row'], ['th', 'columnheader'], ['td', 'cell']]) {
        const parts = all(table, tag);
        expect(parts.length, `${tag} in ${selector}`).toBeGreaterThan(0);
        expect(parts.map((el) => el.getAttribute('role')), `${tag} in ${selector}`).toEqual(parts.map(() => role));
      }
    }
  });

  it('label a value with the name of its column', async () => {
    const { container } = await render();
    for (const [selector, labelled] of [[TABLES[0], ['Since', 'Instance']], [TABLES[1], ['Fired', 'Duration']]]) {
      const headers = all(container, `${selector} thead th`).map((th) => th.textContent);
      for (const row of all(container, `${selector} tbody tr`)) {
        const cells = all(row, 'td');
        expect(cells.map((td) => td.dataset.label).filter(Boolean), selector).toEqual(labelled);
        cells.forEach((td, i) => {
          if (td.dataset.label) expect(td.dataset.label).toBe(headers[i]);
        });
      }
    }
  });

  it('are what the stacking rules select', async () => {
    const { container } = await render();
    const selectors = rules('components/StackedAlerts.css').map((r) => r.selector.replace('::before', ''));
    expect(selectors.length).toBeGreaterThan(0);
    for (const table of TABLES) {
      const element = container.querySelector(table);
      for (const selector of selectors) {
        expect(element.matches(selector) || element.querySelector(selector) !== null, `${selector} in ${table}`).toBe(true);
      }
    }
    // The panel of the active alerts is the one that scrolls a table wider than it.
    expect(container.querySelector(':where(.panel-body):has(> .active-alerts-table)')).not.toBeNull();
  });
});
