/* global URL -- Node global; the ESLint config only defines browser globals for js/jsx */
// WCAG 2.x AA contrast of the colours the UI uses: 4.5:1 for text (the UI has no
// large text worth a second limit), 3:1 for the edge of a field and the focus ring.
// The pairs are read from the CSS, so a new one is checked without listing it here.
// Disabled controls are exempt. It can't see gradients, `opacity`, or a background
// inherited from a parent (list such a stack in STACKS).

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = fileURLToPath(new URL('../src', import.meta.url));
// comments out; the lookbehind leaves "image/*" and "http://" alone
const read = (ext) => readdirSync(SRC, { recursive: true }).filter((f) => ext.test(f))
  .map((f) => readFileSync(join(SRC, f), 'utf8').replace(/(?<![^\s{}(,;])(\/\*[\s\S]*?\*\/|\/\/.*$)/gm, ''));
const sources = read(/\.jsx$/);

// name -> [r, g, b, alpha]
const tokens = Object.fromEntries([...readFileSync(join(SRC, 'tokens.css'), 'utf8')
  .matchAll(/(--[\w-]+):\s*(#[0-9a-fA-F]{6}|rgba\([^)]*\))/g)].map(([, name, v]) => [name, v[0] === '#'
  ? [...[1, 3, 5].map((i) => parseInt(v.slice(i, i + 2), 16)), 1]
  : v.slice(5, -1).split(',').map(Number)]));

const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3]));
const luminance = (rgb) => {
  const [r, g, b] = rgb.slice(0, 3).map((v) => v / 255)
    .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};
// `layers`: token names, bottom (opaque) first
const stack = (layers) => layers.reduce((under, name) => over(tokens[name], under), [0, 0, 0]);
const check = (failures, text, layers, need, where) => {
  const bg = stack(layers);
  const ratio = contrast(over(tokens[text], bg), bg);
  if (!(ratio >= need)) failures.push(`${text} on ${layers.join(' + ')}: ${ratio.toFixed(2)}:1${where ? ` (${where})` : ''}`);
};

// Text colours that may stand on any of the surfaces.
const TEXT = ['--text', '--text2', '--text3', '--cyan', '--amber', '--purple', '--green', '--red'];
const SURFACES = ['--bg', '--bg-deep', '--surface', '--surface2', '--surface3'];
// Backgrounds made of two rules, which the CSS does not show together.
const STACKS = [
  ['--red', '--surface2', '--red-a04', '--red-a10'],   // button in a failed backup row
  ['--text2', '--surface', '--amber-dim'],             // .unavailable-reason in its box
  ['--text3', '--surface', '--amber-a10'],             // .info-label in the VRAM warning row
  ['--bg', '--surface2', '--amber-a80'],               // .btn-update:hover
];

// every rule as { selector, decls, when }, `when` being the @media it is inside
const rules = read(/\.css$/).flatMap((css) => {
  const open = [];
  const found = [];
  for (const [, chunk, brace] of css.matchAll(/([^{}]*)([{}])/g)) {
    if (brace === '{') open.push(chunk.slice(chunk.lastIndexOf(';') + 1).trim());
    else {
      const prelude = open.pop();
      if (prelude.startsWith('@')) continue;
      const decls = Object.fromEntries([...chunk.matchAll(/([\w-]+)\s*:\s*([^;]+)/g)].map((d) => [d[1], d[2].trim()]));
      // commas inside :where(...) do not separate selectors
      for (const s of prelude.split(/,(?![^(]*\))/)) {
        found.push({ selector: s.trim().replace(/\s+/g, ' '), decls, when: open.join(' ') });
      }
    }
  }
  return found;
});
const token = (value) => /^var\((--[\w-]+)\)( !important)?$/.exec(value ?? '')?.[1];
const named = (value) => /var\((--[\w-]+)\)/.exec(value)?.[1];
// inherit and friends take the colour from elsewhere
const BORROWED = /^(inherit|currentColor|transparent)( !important)?$/i;

// what a selector's rules add up to while the @media in `on` apply
const merge = (list, on) => list.filter((r) => !r.when || on.includes(r.when)).reduce((style, { decls }) => {
  if (decls.color) style.color = token(decls.color) ?? null;
  const fill = decls['background-color'] ?? decls.background;
  if (/^(none|transparent)\b/.test(fill)) style.bg = null;
  else if (fill && !fill.includes('gradient(') && named(fill)) style.bg = named(fill);
  return style;
}, {});

test('text colours are readable on the background and every surface', () => {
  const failures = [];
  for (const text of TEXT) for (const bg of SURFACES) check(failures, text, [bg], 4.5);
  for (const [text, ...layers] of STACKS) check(failures, text, layers, 4.5);
  assert.deepEqual(failures, []);
});

test('every colour/background pair in the CSS is readable', () => {
  const failures = [];
  const bySelector = new Map();
  for (const rule of rules) {
    const { selector, decls: { color } } = rule;
    bySelector.set(selector, [...(bySelector.get(selector) ?? []), rule]);
    if (color && !token(color) && !BORROWED.test(color) && selector !== '::placeholder') {
      failures.push(`${selector}: color ${color} is not a token`);
    }
  }
  for (const [selector, own] of bySelector) {
    // a :hover rule that changes one of the two keeps the other from the resting rule
    const resting = selector.replace(/:not\([^)]*\)|:(hover|active|focus-visible|focus)/g, '');
    if (/disabled/.test(resting)) continue;
    const rest = bySelector.get(resting) ?? [];
    // every mix of the @media around these rules
    const states = [...new Set([...own, ...rest].map((r) => r.when).filter(Boolean))]
      .reduce((sets, when) => [...sets, ...sets.map((set) => [...set, when])], [[]]);
    for (const on of states) {
      const mine = merge(own, on);
      const base = merge(rest, on);
      const text = 'color' in mine ? mine.color : base.color;
      const bg = 'bg' in mine ? mine.bg : base.bg;
      if (!text) continue;
      if (!bg) {
        if (!TEXT.includes(text)) failures.push(`${selector}: ${text} text needs its background in the same rule`);
      } else if (tokens[bg][3] === 1) check(failures, text, [bg], 4.5, selector);
      else for (const under of ['--bg', '--surface2']) check(failures, text, [under, bg], 4.5, selector);
    }
  }
  for (const source of sources) {
    for (const [, name] of source.matchAll(/\bcolor:\s*'var\((--[\w-]+)\)'/g)) {
      if (!TEXT.includes(name)) failures.push(`inline style: ${name} is not a text colour`);
    }
  }
  assert.deepEqual([...new Set(failures)], []);
});

// opening tags of form controls; a '>' inside braces or quotes (as in =>) does not end one
const controlTags = (jsx) => [...jsx.matchAll(/<(?:input|select|textarea)\b/g)].map(({ index }) => {
  let depth = 0;
  let quote = '';
  let end = index;
  for (; end < jsx.length; end += 1) {
    const c = jsx[end];
    if (quote) quote = c === quote ? '' : quote;
    else if ('"\'`'.includes(c)) quote = c;
    else if (c === '{') depth += 1;
    else if (c === '}') depth -= 1;
    else if (c === '>' && !depth) break;
  }
  return jsx.slice(index, end + 1);
});

test('field edges, field focus and placeholders are visible', () => {
  const failures = [];
  const controlClasses = new Set();
  for (const tag of sources.flatMap(controlTags)) {
    if (!tag.includes('className=')) continue;
    // the words inside its strings, template strings included
    const value = /\bclassName=("[^"]*"|\{(?:[^{}]|\{[^{}]*\})*\})/.exec(tag)?.[1];
    const names = value?.match(/(?<=["'`\s])[\w-]+(?=["'`\s])/g);
    if (!names) failures.push(`cannot read the class of ${tag}`);
    for (const name of names ?? []) controlClasses.add(name);
  }
  for (const field of ['input', 'select', 'textarea']) {
    const ring = rules.find((r) => r.selector === `${field}:focus-visible`)?.decls['box-shadow'];
    if (!ring?.includes('var(--cyan)')) failures.push(`${field}:focus-visible: the shared focus ring is missing`);
  }
  for (const { selector, decls } of rules) {
    const last = selector.split(/[\s>+~]+/).pop();
    const isControl = /^(input|select|textarea)(?![\w-])/.test(last)
      || [...last.matchAll(/\.([\w-]+)/g)].some((c) => controlClasses.has(c[1]));
    if (!isControl || last.includes('::') || /:disabled/.test(selector)) continue;
    for (const [prop, value] of Object.entries(decls)) {
      if (/^border(-(top|right|bottom|left))?(-color)?$/.test(prop) && named(value)) {
        for (const bg of ['--bg', '--surface', '--surface2']) check(failures, named(value), [bg], 3, selector);
      }
    }
    const shadow = decls['box-shadow'];
    if (shadow && !shadow.includes('var(--cyan)')) failures.push(`${selector}: box-shadow hides the shared focus ring`);
    if (selector.includes(':focus') && /^(none|0)\b/.test(decls.outline)
      && !`${decls.border} ${decls['border-color']} ${shadow}`.includes('var(--cyan)')) {
      failures.push(`${selector}: removes the outline and shows no cyan`);
    }
  }
  const share = rules.find((r) => r.selector === '::placeholder')?.decls.color.match(/currentColor (\d+)%/)?.[1];
  for (const bg of ['--bg', '--surface', '--surface2']) {
    const faded = over([...tokens['--text'].slice(0, 3), share / 100], tokens[bg]);
    const ratio = contrast(faded, tokens[bg]);
    if (!(ratio >= 4.5)) failures.push(`placeholder on ${bg}: ${ratio.toFixed(2)}:1`);
  }
  assert.deepEqual(failures, []);
});
