/* global URL -- Node global; the ESLint config only defines browser globals for js/jsx */
// WCAG 2.x AA contrast of the colours the UI uses: 4.5:1 for text (the UI has no
// large text worth a second limit), 3:1 for the edge of a field and the focus ring.
// The pairs are read from the CSS, so a new one is checked without listing it here.
// Disabled controls are exempt. Not seen: `opacity`, and a tint inherited from an
// ancestor's rule (list such a stack in STACKS).

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = fileURLToPath(new URL('../src', import.meta.url));
const read = (ext) => readdirSync(SRC, { recursive: true }).filter((f) => ext.test(f))
  .map((f) => readFileSync(join(SRC, f), 'utf8').replace(/\/\*[\s\S]*?\*\//g, ''));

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
  ['--text3', '--surface', '--amber-dim'],             // .info-label in the VRAM warning row
  ['--bg', '--surface2', '--amber-a80'],               // .btn-update:hover
];

// every rule as { selector, decls }, one per selector of a list
const rules = read(/\.css$/).flatMap((css) => [...css.matchAll(/([^{};]+)\{([^{}]*)\}/g)])
  .flatMap(([, selectors, body]) => {
    const decls = Object.fromEntries([...body.matchAll(/([\w-]+)\s*:\s*([^;]+)/g)].map((d) => [d[1], d[2].trim()]));
    // commas inside :where(...) do not separate selectors
    return selectors.trim().split(/,(?![^(]*\))/).map((s) => ({ selector: s.trim().replace(/\s+/g, ' '), decls }));
  });
const token = (value) => /^var\((--[\w-]+)\)( !important)?$/.exec(value ?? '')?.[1];

test('text colours are readable on the background and every surface', () => {
  const failures = [];
  for (const text of TEXT) for (const bg of SURFACES) check(failures, text, [bg], 4.5);
  for (const [text, ...layers] of STACKS) check(failures, text, layers, 4.5);
  assert.deepEqual(failures, []);
});

test('every colour/background pair in the CSS is readable', () => {
  const bySelector = new Map();
  const failures = [];
  for (const { selector, decls } of rules) {
    const seen = bySelector.get(selector) ?? {};
    if (decls.color) {
      seen.color = token(decls.color);
      if (!seen.color && decls.color !== 'inherit' && selector !== '::placeholder') {
        failures.push(`${selector}: color ${decls.color} is not a token`);
      }
    }
    seen.bg = token(decls['background-color'] ?? decls.background) ?? seen.bg;
    bySelector.set(selector, seen);
  }
  for (const [selector, own] of bySelector) {
    // a :hover rule that changes one of the two keeps the other from the resting rule
    const resting = selector.replace(/:not\([^)]*\)|:(hover|active|focus-visible|focus)/g, '');
    if (/disabled/.test(resting)) continue;
    const text = own.color ?? bySelector.get(resting)?.color;
    const bg = own.bg ?? bySelector.get(resting)?.bg;
    if (!text) continue;
    if (!bg) {
      if (!TEXT.includes(text)) failures.push(`${selector}: ${text} text needs its background in the same rule`);
    } else if (tokens[bg][3] === 1) check(failures, text, [bg], 4.5, selector);
    else for (const base of ['--bg', '--surface2']) check(failures, text, [base, bg], 4.5, selector);
  }
  for (const source of read(/\.jsx$/)) {
    for (const [, name] of source.matchAll(/\bcolor:\s*'var\((--[\w-]+)\)'/g)) {
      if (!TEXT.includes(name)) failures.push(`inline style: ${name} is not a text colour`);
    }
  }
  assert.deepEqual(failures, []);
});

test('field edges, the focus ring and placeholders are visible', () => {
  const failures = [];
  for (const bg of ['--bg', '--surface', '--surface2']) {
    for (const edge of ['--border-control', '--cyan']) check(failures, edge, [bg], 3);
  }
  const controlClasses = new Set(read(/\.jsx$/).flatMap((jsx) => [...jsx.matchAll(
    /<(?:input|select|textarea)\b[^>]*?className=["'{`]+([\w -]+)/g)]).flatMap((m) => m[1].split(' ')));
  for (const { selector, decls } of rules) {
    const last = selector.split(/[\s>+~]+/).pop();
    const isControl = /^(input|select|textarea)(?![\w-])/.test(last)
      || [...last.matchAll(/\.([\w-]+)/g)].some((c) => controlClasses.has(c[1]));
    if (!isControl) continue;
    for (const [prop, value] of Object.entries(decls)) {
      if (prop.startsWith('border') && /var\(--border2?\b(?!-)/.test(value)) {
        failures.push(`${selector}: ${prop} is under 3:1, use --border-control`);
      }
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
