// The Operations log table takes its row class from the level the API gives a line.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { style } from './cssRules.mjs';

test('CRITICAL and FATAL rows look like ERROR rows', () => {
  const look = (level, cell = '') => style('components/OperationsPanel.css',
    `:where(.ops-container) .table-row.${level}${cell}`, '1280');
  assert.ok(look('error').background && look('error', ' .col-level').color);
  for (const level of ['critical', 'fatal']) {
    assert.deepEqual(look(level), look('error'));
    assert.deepEqual(look(level, ' .col-level'), look('error', ' .col-level'));
  }
});
