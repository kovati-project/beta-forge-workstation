/* global URL -- Node global, as in cssTokens.test.mjs */
// The bug the drawer replaced was CSS only: at 768 px the sidebar became a
// horizontal strip that clipped every link but Help. jsdom does no layout, so
// check the narrow-screen rules of shell.css themselves.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const css = readFileSync(new URL('../src/shell.css', import.meta.url), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');

// The [selector, declarations] pairs inside every `@media (max-width: 768px)` block.
function narrowRules() {
  const rules = [];
  for (const chunk of css.split('@media (max-width: 768px) {').slice(1)) {
    let rest = chunk;
    let m;
    while ((m = /^\s*([^{}]+)\{([^{}]*)\}/.exec(rest))) {
      for (const selector of m[1].split(',')) rules.push([selector.trim(), m[2]]);
      rest = rest.slice(m[0].length);
    }
  }
  return rules;
}

test('narrow screens do not lay the navigation out as a strip or hide links', () => {
  const rules = narrowRules();
  assert.ok(rules.some(([s, d]) => s === '.topbar-menu' && /display:\s*flex/.test(d)), 'menu button shown');
  assert.ok(rules.some(([s, d]) => s === '.sidebar.open' && /visibility:\s*visible/.test(d)), 'drawer shown');
  const bad = /flex-direction:\s*row|overflow(-x|-y)?:\s*(auto|hidden|scroll|clip)|display:\s*(none|flex)/;
  for (const [selector, declarations] of rules) {
    if (!/\.sidebar-(nav|section|nav-item|help)(?![\w-])/.test(selector)) continue;
    assert.doesNotMatch(declarations, bad, selector);
  }
  for (const [selector, declarations] of rules.filter(([s]) => s === '.sidebar')) {
    assert.doesNotMatch(declarations, /flex-direction:\s*row|height:\s*auto/, selector);
  }
});
