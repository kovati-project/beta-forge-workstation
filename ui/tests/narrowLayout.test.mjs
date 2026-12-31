// What keeps the pages usable on phones and tablets is CSS only, and jsdom does
// no layout: check what the rules give at each window size. Each one below was
// something that could not be reached or read. `npm run screenshots` with
// WIDTHS=360,601,768,1024 shows the layout itself.
import assert from 'node:assert/strict';
import { readdirSync } from 'node:fs';
import { test } from 'node:test';

import { SRC, atLeast, matchesQuery, rules, style, viewport } from './cssRules.mjs';

const SCROLLS = ['auto', 'scroll'];
const WRAPS = ['wrap', 'wrap-reverse'];
const DESKTOP = ['1280x800', '1440x900', '1920x1080'];

test('the media query reader knows the ways to write one', () => {
  const window = viewport('800x360');
  for (const query of ['(max-width:800px)', 'screen and (max-width: 50rem)', 'only screen and (width <= 800px)',
    '(400px <= width <= 800px)', '(max-width: 600px), (max-height: 500px)', '(orientation: landscape)', 'not print']) {
    assert.ok(matchesQuery(query, window), query);
  }
  for (const query of ['(max-width: 799px)', '(width < 800px)', 'print', 'screen and (min-height: 500px)',
    '(prefers-reduced-motion: reduce)']) {
    assert.ok(!matchesQuery(query, window), query);
  }
  assert.throws(() => matchesQuery('(hover: none)', window), /cannot read/);
});

test('buttons, fields and switches are at least 24x24 px on phones and tablets', () => {
  for (const size of ['360', '768x1024', '1024x768']) {
    const window = viewport(size);
    const applying = rules('tokens.css').filter((r) => r.selector.startsWith(':where(')
      && r.queries.every((q) => matchesQuery(q, window)));
    const reaches = (what, property) => applying.some((r) => r.selector.includes(what) && atLeast(r.decls[property], 24));
    for (const what of ['button', 'select', 'textarea', 'input:not(', 'input[type="checkbox"]', 'input[type="radio"]']) {
      assert.ok(reaches(what, 'min-height'), `min-height of ${what} at ${size}`);
    }
    assert.ok(reaches('button', 'min-width'), `min-width of button at ${size}`);
  }
});

test('a panel scrolls a table that is wider than it, and nothing clips it again', () => {
  for (const size of ['360', '601', '1024x768']) {
    assert.ok(SCROLLS.includes(style('components/Panel.css', '.panel-body', size)['overflow-x']), size);
  }
  const clipping = readdirSync(SRC, { recursive: true }).filter((f) => f.endsWith('.css'))
    .flatMap((f) => rules(f).filter((r) => /\.panel-body$/.test(r.selector)
      && ['hidden', 'clip'].includes(r.decls['overflow-x'])).map((r) => `${f}: ${r.selector}`));
  assert.deepEqual(clipping, []);
});

test('tab strips scroll or wrap: the last tab of five or six is off a phone screen', () => {
  for (const [file, strip] of [
    ['components/ResourcesTabs.css', '.resources-tabs'],
    ['pages/Monitor.css', '.monitor-tabs'],
    ['components/AdminPanel.css', '.admin-tabs'],
    ['components/OperationsPanel.css', '.ops-tabs'],
  ]) {
    const given = style(file, strip, '360');
    // Admin's tabs may also stand under each other on a phone.
    assert.ok(SCROLLS.includes(given['overflow-x']) || WRAPS.includes(given['flex-wrap']), strip);
  }
});

// "View alerts" (14 and 12 px high) and "Open ↗" (13 px) were hard to hit on a
// phone. An inline link ignores min-height, so it needs a box of its own too.
test('these small links are at least 24 px high on phones and tablets, and unchanged on a desktop', () => {
  const links = [
    ['components/AlertSummary.css', '.alert-summary-link'],
    ['components/MonitorTiles.css', '.mt-link'],
    ['components/AuthSection.css', '.open-link'],
  ];
  for (const [file, link] of links) {
    for (const size of ['360', '390', '768x1024', '1024x768']) {
      const given = style(file, link, size);
      assert.ok(atLeast(given['min-height'], 24), `min-height of ${link} at ${size}`);
      assert.ok(given.display && given.display !== 'inline', `${link} is not inline at ${size}`);
    }
    for (const size of DESKTOP) {
      assert.equal(style(file, link, size)['min-height'], undefined, `${link} at ${size}`);
    }
  }
});

// Back and Skip beside the step left it too little room from 601 to 730 px: the
// card started left of the screen.
test('the setup wizard does not push the step off the screen', () => {
  for (const size of ['360', '390', '601', '640', '667x375', '700', '720', '740', '768x1024', '800x360', '1024x768']) {
    const row = style('components/setup/SetupWizard.css', '.setup-wizard-main', size);
    assert.ok(WRAPS.includes(row['flex-wrap']) || row['flex-direction'] === 'column',
      `Back and Skip may go under the step at ${size}`);
    const step = style('components/setup/SetupWizard.css', '.setup-step', size);
    assert.ok(['0', '0px'].includes(step['min-width']), `a long secret does not widen the step at ${size}`);
  }
});

test('the progress marks of the wizard and of the training steps fit a phone', () => {
  // A step is never narrower than its name (no `min-width: 0`), so with large text
  // the seven take a second row rather than overlap or widen the page.
  for (const size of ['320', '390', '768x1024', '1280x800']) {
    assert.ok(WRAPS.includes(style('components/setup/ProgressBar.css', '.wizard-progress-bar', size)['flex-wrap']),
      `the wizard steps wrap at ${size}`);
    assert.equal(style('components/setup/ProgressBar.css', '.wizard-progress-step', size)['min-width'], undefined,
      `a wizard step keeps its name's width at ${size}`);
  }
  assert.ok(WRAPS.includes(style('components/ProgressIndicator.css', '.progress-indicator', '390')['flex-wrap']),
    'the training steps wrap');
});

// With the tabs stacked, or on a screen a few hundred pixels high, a scroll area
// of its own under them is a few lines high.
test('Admin, Operations and Voice scroll as a whole page on phones and short screens', () => {
  const short = ['390x844', '667x375', '800x360', '932x430', '1280x400'];
  for (const [file, page, name] of [['pages/Admin.css', '.admin-page', 'admin'], ['pages/Operations.css', '.operations-page', 'ops']]) {
    for (const size of short) {
      assert.equal(style(file, `${page} .${name}-container`, size).height, 'auto', `${name} container at ${size}`);
      const content = style(file, `${page} .${name}-content`, size);
      assert.deepEqual([content['flex-grow'], content['flex-basis']], ['0', 'auto'], `${name} content at ${size}`);
    }
    for (const size of DESKTOP) {
      assert.notEqual(style(file, `${page} .${name}-container`, size).height, 'auto', `${name} at ${size}`);
    }
  }
  for (const size of short.slice(1)) {
    assert.equal(style('pages/Voice.css', '.voice-page', size).height, 'auto', `voice at ${size}`);
  }
  for (const size of DESKTOP) {
    assert.notEqual(style('pages/Voice.css', '.voice-page', size).height, 'auto', `voice at ${size}`);
  }
});

test('nothing is cut off or runs out of its box just above the phone widths', () => {
  for (const size of ['601', '640', '700', '769', '800x360']) {
    assert.notEqual(style('components/ConfigSection.css', '.config-actions', size)['white-space'], 'nowrap',
      `Save and Cancel may stack at ${size}`);
    assert.ok(['0', '0px'].includes(style('components/ConfigSection.css', '.config-input', size)['min-width']),
      `the field stays in its column at ${size}`);
    assert.ok(['pre-wrap', 'pre-line'].includes(style('pages/Help.css', 'pre.help-code', size)['white-space']),
      `example data wraps at ${size}`);
    assert.ok(['anywhere', 'break-word'].includes(style('pages/Help.css', '.help-task-card-desc', size)['overflow-wrap']),
      `a long path wraps at ${size}`);
  }
});

test('a long key or value wraps in the configuration table at any width', () => {
  for (const size of ['390', '700', '769', '1280x800']) {
    for (const part of ['.config-key', '.config-value']) {
      const css = style('components/ConfigSection.css', part, size);
      assert.deepEqual([css['overflow-wrap'], css['white-space']], ['anywhere', undefined], `${part} at ${size}`);
    }
  }
  for (const size of ['390', '768x1024']) {
    assert.equal(style('components/ConfigSection.css', '.config-desc', size)['max-width'], 'none', size);
  }
});

// Five columns in 260 to 700 px: what did not fit was off to the side, one row
// several lines high for each long value.
test('an alert is stacked, not a table row, on phones and narrow windows', () => {
  const file = 'components/StackedAlerts.css';
  const table = 'table.stacked-alerts';
  for (const size of ['320', '360', '390', '667x375', '768x1024']) {
    const row = style(file, `${table} tbody tr`, size);
    assert.equal(row.display, 'flex', size);
    assert.ok(WRAPS.includes(row['flex-wrap']), size);
    const cell = style(file, `${table} tbody td`, size);
    assert.equal(cell['white-space'], 'normal', `a time or an instance wraps at ${size}`);
    assert.equal(cell['overflow-wrap'], 'anywhere', `a long name or path wraps at ${size}`);
    assert.ok(['0', '0px'].includes(cell['min-width']), size);
    const text = style('components/AlertHistorySection.css', 'table.alerts-table td.description', size);
    assert.equal(text['white-space'], 'pre-wrap', `a description keeps its line breaks at ${size}`);
    // Hidden from sight only: a screen reader still needs the column headers.
    const head = style(file, `${table} thead`, size);
    assert.equal(head['clip-path'], 'inset(50%)', size);
    assert.notEqual(head.display, 'none', size);
  }
  for (const size of ['769', '1024x768', ...DESKTOP]) {
    for (const part of ['thead', 'tbody tr', 'tbody td']) {
      assert.deepEqual(style(file, `${table} ${part}`, size), {}, `${part} stays a table's at ${size}`);
    }
  }
});

// Above 1024px the panel clipped a table made wide by a long instance name.
test('the active alerts can be scrolled to at any width', () => {
  for (const size of ['800', '1280x800', '1920x1080']) {
    const body = style('components/ActiveAlertsList.css', ':where(.panel-body):has(> .active-alerts-table)', size);
    assert.ok(SCROLLS.includes(body['overflow-x']), size);
  }
});

// The header and each row of these two tables are grids of their own: a track
// sized by its content (`auto`, or `fr` alone) put them out of line.
test('the columns of the Admin users, API keys and auth logs tables line up', () => {
  const file = 'components/AdminPanel.css';
  for (const [selector, columns] of [
    ['.user-list', (size) => ['header', 'row'].map((part) => style(file, `.user-list .table-${part}`, size))],
    ...['.keys-table', '.logs-table'].map((table) => [table,
      (size) => ['header', 'row'].map((part) => style(file, `:where(.admin-container) ${table} .table-${part}`, size))]),
  ]) {
    for (const size of ['1200x800', ...DESKTOP]) {
      const [head, row] = columns(size).map((given) => given['grid-template-columns']);
      assert.equal(head, row, `${selector} at ${size}`);
      const tracks = row.match(/minmax\([^)]*\)|\S+/g);
      for (const track of tracks) {
        assert.match(track, /^(minmax\(0, [\d.]+fr\)|[\d.]+(px|rem))$/, `${selector} at ${size}`);
      }
    }
  }
});

// Seven columns in 230 to 900 px cut names, addresses and buttons off.
test('Admin users, API keys and auth logs are stacked where the columns do not fit', () => {
  const file = 'components/AdminPanel.css';
  // not `.logs-table` alone: Operations has a table of that class too
  for (const [table, first, last] of [
    ['.users-table', 'col-username', 'col-actions'],
    ['.admin-section .logs-table', 'col-time'],
  ]) for (const size of ['320', '360', '390', '667x375', '768x1024', '1024x768', '1199x800']) {
    const row = style(file, `${table} .table-row`, size);
    assert.equal(row.display, 'flex', `${table} at ${size}`);
    assert.ok(WRAPS.includes(row['flex-wrap']), `${table} at ${size}`);
    const cell = style(file, `${table} .table-row > span`, size);
    assert.equal(cell['overflow-wrap'], 'anywhere', `${table} at ${size}`);
    assert.ok(['0', '0px'].includes(cell['min-width']), `${table} at ${size}`);
    for (const whole of [first, last].filter(Boolean)) {
      assert.equal(style(file, `${table} .table-row > .${whole}`, size)['flex-basis'], '100%', `${whole} at ${size}`);
    }
    assert.equal(style(file, `${table} .table-header`, size)['clip-path'], 'inset(50%)', `${table} at ${size}`);
    assert.equal(style(file, `${table} .table-row > span[data-label]::before`, size).content, 'attr(data-label)', `${table} at ${size}`);
  }
  for (const table of ['.users-table', '.admin-section .logs-table']) {
    for (const size of ['1200x800', ...DESKTOP]) {
      assert.equal(style(file, `${table} .table-row`, size).display, undefined, `${table} at ${size}`);
      assert.equal(style(file, `${table} .table-header`, size)['clip-path'], undefined, `${table} at ${size}`);
    }
  }
});

// Six tabs under each other filled most of a phone screen, and one row that
// scrolled sideways showed at 390 px only a cut-off "OAuth2 App" of the three
// tabs out of sight. They wrap onto a second line instead, as on Operations.
test('the Admin tabs wrap onto a second line, not under each other', () => {
  const file = 'components/AdminPanel.css';
  for (const size of ['320', '360', '390', '600', '601', '768x1024', '1024x768']) {
    const strip = style(file, '.admin-tabs', size);
    assert.ok(WRAPS.includes(strip['flex-wrap']), size);
    assert.notEqual(strip['flex-direction'], 'column', size);
  }
});

test('the Admin forms fit a phone: fields wrap, and so does a new key', () => {
  const file = 'components/AdminPanel.css';
  assert.ok(WRAPS.includes(style(file, '.inline-form', '320')['flex-wrap']));
  assert.equal(style(file, '.key-value', '320')['overflow-wrap'], 'anywhere');
  assert.equal(style(file, '.create-form', '320')['flex-direction'], 'column');
  assert.ok(['0', '0px'].includes(style(file, '.create-form .group-fieldset', '320')['min-width']));
});
