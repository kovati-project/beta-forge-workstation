// Which declarations of a stylesheet apply at a given window size, so that a test
// can ask what a rule does and not how it is written: `screen and`, `(width <= 768px)`
// or `overflow: auto` for `overflow-x: auto` mean the same to a browser. No
// specificity: ask about one selector at a time, the last declaration wins.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// Not `new URL(...)`: under jsdom that is the browser's URL, which fs refuses.
export const SRC = join(dirname(fileURLToPath(import.meta.url)), '../src');

// A list split at its own commas, not at those inside :where(...) or (...).
function splitList(list) {
  const out = [''];
  let depth = 0;
  for (const c of list) {
    if (c === '(') depth += 1;
    if (c === ')') depth -= 1;
    if (c === ',' && !depth) out.push('');
    else out[out.length - 1] += c;
  }
  return out.map((s) => s.trim().replace(/\s+/g, ' '));
}

// What the shorthands used in these stylesheets set.
function expand(property, value) {
  const words = value.split(/\s+/);
  if (property === 'overflow') return { 'overflow-x': words[0], 'overflow-y': words[1] ?? words[0] };
  if (property === 'flex-flow') {
    return {
      'flex-direction': words.find((w) => /^(row|column)/.test(w)) ?? 'row',
      'flex-wrap': words.find((w) => /wrap/.test(w)) ?? 'nowrap',
    };
  }
  if (property === 'flex') {
    const keywords = { none: '0 0 auto', auto: '1 1 auto', initial: '0 1 auto' };
    const parts = (keywords[value] ?? value).split(/\s+/);
    const numbers = parts.filter((p) => /^[\d.]+$/.test(p));
    const basis = parts.find((p) => !/^[\d.]+$/.test(p)) ?? '0%';
    return { 'flex-grow': numbers[0] ?? '1', 'flex-shrink': numbers[1] ?? '1', 'flex-basis': basis };
  }
  return { [property]: value };
}

function declarations(body) {
  const out = {};
  for (const part of body.split(';')) {
    const colon = part.indexOf(':');
    if (colon < 0) continue;
    const property = part.slice(0, colon).trim().toLowerCase();
    const value = part.slice(colon + 1).replace(/!important/, '').trim().replace(/\s+/g, ' ');
    Object.assign(out, expand(property, value));
  }
  return out;
}

// Every rule of a stylesheet under src: { selector, decls, queries }, in source order.
export function rules(file) {
  const css = readFileSync(join(SRC, file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const open = [];
  const found = [];
  for (const [, chunk, brace] of css.matchAll(/([^{}]*)([{}])/g)) {
    if (brace === '{') {
      open.push(chunk.slice(chunk.lastIndexOf(';') + 1).trim());
      continue;
    }
    const prelude = open.pop();
    if (prelude.startsWith('@') || open.some((p) => p.startsWith('@keyframes'))) continue;
    const queries = open.filter((p) => p.startsWith('@media')).map((p) => p.slice('@media'.length));
    for (const selector of splitList(prelude)) found.push({ selector, decls: declarations(chunk), queries });
  }
  return found;
}

const px = (length) => {
  const [, number, unit] = /^([\d.]+)(px|r?em)?$/.exec(length) ?? [];
  if (number === undefined) throw new Error(`a length this test cannot read: ${length}`);
  return Number(number) * (unit?.endsWith('em') ? 16 : 1);
};

// One term of a media query, in a window of `size`.
function term(text, size) {
  if (!text.startsWith('(')) {
    if (['screen', 'all', 'print'].includes(text)) return text !== 'print';
  } else {
    const inner = text.slice(1, -1).trim();
    let m = /^(min|max)-(width|height)\s*:\s*(\S+)$/.exec(inner);
    if (m) return m[1] === 'min' ? size[m[2]] >= px(m[3]) : size[m[2]] <= px(m[3]);
    m = /^orientation\s*:\s*(landscape|portrait)$/.exec(inner);
    if (m) return (size.width > size.height) === (m[1] === 'landscape');
    m = /^prefers-reduced-motion\s*(?::\s*([\w-]+))?$/.exec(inner);
    if (m) return m[1] === 'no-preference';
    // Range syntax: (width <= 768px), (768px >= width), (400px <= width <= 768px).
    const parts = inner.split(/\s*(<=|>=|<|>)\s*/);
    if (parts.length === 3 || parts.length === 5) {
      const value = (word) => (word === 'width' || word === 'height' ? size[word] : px(word));
      const compare = { '<': (a, b) => a < b, '<=': (a, b) => a <= b, '>': (a, b) => a > b, '>=': (a, b) => a >= b };
      return parts.every((op, i) => i % 2 === 0 || compare[op](value(parts[i - 1]), value(parts[i + 1])));
    }
  }
  throw new Error(`a media query this test cannot read: ${text}`);
}

export function matchesQuery(query, size) {
  return splitList(query.toLowerCase()).some((one) => {
    const negated = one.startsWith('not ');
    const terms = one.replace(/^(not|only) /, '').split(/\s*\band\b\s*/).filter(Boolean);
    return terms.every((t) => term(t, size)) !== negated;
  });
}

// "800x360", or a width alone for a window 800 px high.
export function viewport(text) {
  const [width, height = 800] = String(text).split('x').map(Number);
  return { width, height };
}

// What `selector` is given in a window of that size.
export function style(file, selector, size) {
  const window = viewport(size);
  return Object.assign({}, ...rules(file)
    .filter((r) => r.selector === selector && r.queries.every((q) => matchesQuery(q, window)))
    .map((r) => r.decls));
}

export const atLeast = (length, pixels) => length !== undefined && px(length) >= pixels;
