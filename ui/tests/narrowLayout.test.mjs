/* global URL -- Node global, as in cssTokens.test.mjs */
// What keeps the pages usable on phones and tablets is CSS only, and jsdom does
// no layout: check the rules themselves. Each one below was something that could
// not be reached or read on a 360 px screen. `npm run screenshots` with
// WIDTHS=360,390,768,1024 shows the layout itself.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = fileURLToPath(new URL('../src', import.meta.url));

// The selectors of a list: not split at the commas inside :where(...) or :not(...).
function splitSelectors(list) {
  const out = [''];
  let depth = 0;
  for (const c of list) {
    if (c === '(') depth += 1;
    if (c === ')') depth -= 1;
    if (c === ',' && !depth) out.push('');
    else out[out.length - 1] += c;
  }
  return out;
}

// Every rule as { selector, body, max }: `max` is the width of the max-width
// query around it, Infinity outside any query (other queries are left out).
function rules(file) {
  const css = readFileSync(join(SRC, file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const open = [];
  const found = [];
  for (const [, chunk, brace] of css.matchAll(/([^{}]*)([{}])/g)) {
    if (brace === '{') {
      open.push(chunk.slice(chunk.lastIndexOf(';') + 1).trim());
      continue;
    }
    const prelude = open.pop();
    if (prelude.startsWith('@')) continue;
    const query = open.find((p) => p.startsWith('@'));
    const max = query ? Number(/^@media \(max-width: (\d+)px\)$/.exec(query)?.[1]) : Infinity;
    for (const s of splitSelectors(prelude)) {
      found.push({ selector: s.trim().replace(/\s+/g, ' '), body: chunk, max });
    }
  }
  return found;
}

// Does a rule for `selector` that applies at `width` px declare `declaration`?
const has = (file, selector, width, declaration) => rules(file)
  .some((r) => r.selector === selector && r.max >= width && declaration.test(r.body));

test('buttons, fields and switches are at least 24x24 px on phones and tablets', () => {
  const small = rules('tokens.css').filter((r) => r.max >= 1024 && r.selector.startsWith(':where('));
  const declares = (what, declaration) => small.some((r) => r.selector.includes(what) && declaration.test(r.body));
  for (const what of ['button', 'select', 'textarea', 'input:not(', '.toggle', 'input[type="checkbox"]']) {
    assert.ok(declares(what, /min-height:\s*24px/), `min-height of ${what}`);
  }
  assert.ok(declares('button', /min-width:\s*24px/), 'min-width of button');
});

test('a panel scrolls a table that is wider than it, and nothing clips it again', () => {
  for (const width of [360, 1024]) {
    assert.ok(has('components/Panel.css', '.panel-body', width, /overflow-x:\s*auto/), `${width} px`);
  }
  const clipping = readdirSync(SRC, { recursive: true }).filter((f) => f.endsWith('.css'))
    .flatMap((f) => rules(f).filter((r) => /\.panel-body$/.test(r.selector)
      && /overflow(-x)?:\s*(hidden|clip)/.test(r.body)).map((r) => `${f}: ${r.selector}`));
  assert.deepEqual(clipping, []);
});

test('tab strips scroll sideways: the last tab of five or six is off a phone screen', () => {
  for (const [file, strip] of [
    ['components/ResourcesTabs.css', '.resources-tabs'],
    ['pages/Monitor.css', '.monitor-tabs'],
    ['components/AdminPanel.css', '.admin-tabs'],
    ['components/OperationsPanel.css', '.ops-tabs'],
  ]) {
    assert.ok(has(file, strip, 360, /overflow-x:\s*auto/), strip);
  }
});

test('the setup wizard and the training steps fit a phone', () => {
  assert.ok(has('components/setup/SetupWizard.css', '.setup-wizard-main', 390, /flex-direction:\s*column/),
    'Back and Skip go under the step, not beside it');
  assert.ok(has('components/setup/ProgressBar.css', '.wizard-progress-step', 390, /min-width:\s*0/),
    'the seven steps may be narrower than their labels would like');
  assert.ok(has('components/ProgressIndicator.css', '.progress-indicator', 390, /flex-wrap:\s*wrap/),
    'the training steps wrap');
});

test('Admin and Operations scroll as a whole page on a phone', () => {
  // With the tabs stacked, a scroll area of its own under them is a few lines high.
  for (const [file, page, name] of [['pages/Admin.css', '.admin-page', 'admin'], ['pages/Operations.css', '.operations-page', 'ops']]) {
    assert.ok(has(file, `${page} .${name}-container`, 390, /height:\s*auto/), `${name} container`);
    assert.ok(has(file, `${page} .${name}-content`, 390, /flex:\s*none/), `${name} content`);
  }
});
