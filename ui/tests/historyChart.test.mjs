// Run with `npm test` (node --test, no extra dependencies).
//
// The Monitor page's pure logic (#198): the remembered time range, the tab route,
// and the geometry behind the SVG history charts.

import process from 'node:process';
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  DEFAULT_RANGE,
  MONITOR_TABS,
  RANGES,
  RANGE_STORAGE_KEY,
  formatTime,
  formatValue,
  isolatedPoints,
  linePath,
  loadRange,
  nearestPoint,
  niceCeil,
  normalizeRange,
  saveRange,
  splitSegments,
  tabFromParam,
  tabPath,
  yDomain,
  yTicks,
} from '../src/utils/historyChart.js';
import { pageNameFor } from '../src/utils/pageName.js';

function fakeStorage(initial = {}) {
  const data = { ...initial };
  return { data, getItem: (k) => (k in data ? data[k] : null), setItem: (k, v) => { data[k] = String(v); } };
}

test('the selectable ranges are the five the API accepts', () => {
  assert.deepEqual(RANGES, ['1h', '4h', '8h', '12h', '24h']);
  assert.equal(DEFAULT_RANGE, '1h');
});

test('the range is remembered across reloads and bad values fall back', () => {
  const storage = fakeStorage();
  assert.equal(loadRange(storage), '1h');
  saveRange(storage, '8h');
  assert.equal(storage.data[RANGE_STORAGE_KEY], '8h');
  assert.equal(loadRange(storage), '8h');
  assert.equal(loadRange(fakeStorage({ [RANGE_STORAGE_KEY]: '48h' })), '1h');
  assert.equal(loadRange(fakeStorage({ [RANGE_STORAGE_KEY]: '' })), '1h');
  assert.equal(normalizeRange(undefined), '1h');
  saveRange(storage, 'junk');
  assert.equal(storage.data[RANGE_STORAGE_KEY], '1h');
});

test('a missing or throwing localStorage does not break the page', () => {
  assert.equal(loadRange(undefined), '1h');
  const broken = {
    getItem() { throw new Error('denied'); },
    setItem() { throw new Error('quota'); },
  };
  assert.equal(loadRange(broken), '1h');
  assert.doesNotThrow(() => saveRange(broken, '4h'));
  assert.doesNotThrow(() => saveRange(undefined, '4h'));
});

test('tabs map to routes and back (#/monitor, #/monitor/logs)', () => {
  assert.deepEqual(MONITOR_TABS.map((t) => t.id), ['overview', 'alerts', 'logs', 'traces']);
  assert.equal(tabPath('overview'), '/monitor');
  assert.equal(tabPath('logs'), '/monitor/logs');
  assert.equal(tabFromParam(undefined), 'overview');
  assert.equal(tabFromParam(''), 'overview');
  for (const t of ['alerts', 'logs', 'traces']) assert.equal(tabFromParam(t), t);
  // /monitor/overview is not a route of its own; unknown names are not tabs
  assert.equal(tabFromParam('overview'), null);
  assert.equal(tabFromParam('nope'), null);
  assert.equal(tabFromParam('Logs'), null);
});

test('niceCeil rounds up to a tidy axis end', () => {
  assert.equal(niceCeil(0), 1);
  assert.equal(niceCeil(NaN), 1);
  assert.equal(niceCeil(83), 100);
  assert.equal(niceCeil(100), 100);
  assert.equal(niceCeil(101), 200);
  assert.equal(niceCeil(230), 250);
  assert.equal(niceCeil(24), 25);
  assert.equal(niceCeil(0.3), 0.5);
});

test('the Y axis holds the data, the floor and the threshold lines', () => {
  const series = { 0: [[0, 40], [30, 61]], 1: [[0, 70]] };
  assert.deepEqual(yDomain(series, [{ value: 83 }, { value: 90 }]), [0, 100]);
  assert.deepEqual(yDomain({}, [], 100), [0, 100]);
  assert.deepEqual(yDomain(series, [{ value: 230 }]), [0, 250]);
  assert.deepEqual(yDomain({ 0: [[0, 130]] }, [], 100), [0, 200]);
  assert.deepEqual(yTicks(100, 4), [0, 25, 50, 75, 100]);
});

test('a hole in the data splits the line instead of bridging it', () => {
  const pts = [[0, 1], [30, 2], [60, 3], [180, 4], [210, 5]];
  const segs = splitSegments(pts, 30);
  assert.deepEqual(segs, [[[0, 1], [30, 2], [60, 3]], [[180, 4], [210, 5]]]);
  assert.deepEqual(splitSegments([], 30), []);
  assert.deepEqual(splitSegments(undefined, 30), []);
  // one missed sample (2 steps) is still a gap; normal spacing never is
  assert.equal(splitSegments([[0, 1], [60, 1]], 30).length, 2);
  assert.equal(splitSegments([[0, 1], [30, 1], [60, 1]], 30).length, 1);
});

test('line paths use one M per run', () => {
  const d = linePath([[[0, 0], [10, 10]], [[20, 5]]], (t) => t, (v) => 100 - v);
  assert.equal(d, 'M0,100L10,90');   // the one-point run is not a path
  assert.equal(linePath([], (t) => t, (v) => v), '');
  // a bare moveto paints nothing, so a one-sample run is drawn as a dot instead
  assert.equal(linePath([[[5, 5]]], (t) => t, (v) => v), '');
  const runs = splitSegments([[0, 1], [30, 2], [300, 9], [600, 4], [630, 5]], 30);
  assert.deepEqual(isolatedPoints(runs), [[300, 9]]);
  assert.deepEqual(isolatedPoints([]), []);
});

test('hovering finds the nearest sample, and nothing inside a gap', () => {
  const pts = [[0, 1], [30, 2], [60, 3], [300, 9]];
  assert.deepEqual(nearestPoint(pts, 29, 45), [30, 2]);
  assert.deepEqual(nearestPoint(pts, 46, 45), [60, 3]);
  assert.deepEqual(nearestPoint(pts, -100), [0, 1]);
  assert.equal(nearestPoint(pts, 180, 45), null);       // 120 s from either side
  assert.deepEqual(nearestPoint(pts, 290, 45), [300, 9]);
  assert.equal(nearestPoint([], 5), null);
  assert.equal(nearestPoint(undefined, 5), null);
});

test('values are formatted with their unit, and a missing value is a dash', () => {
  assert.equal(formatValue(53, '%'), '53.0%');
  assert.equal(formatValue(61.04, '°C'), '61.0°C');
  assert.equal(formatValue(122, 'W'), '122 W');
  assert.equal(formatValue(2, 'GB'), '2.0 GB');
  assert.equal(formatValue(null, 'W'), '—');
  assert.equal(formatValue(NaN, '%'), '—');
  assert.equal(formatValue(undefined, ''), '—');
});

test('times show HH:MM, with the date on windows that span days', () => {
  const ts = Date.UTC(2026, 10, 29, 13, 5) / 1000;
  assert.match(formatTime(ts), /^\d\d:\d\d$/);
  assert.match(formatTime(ts, true), /^\d\d-\d\d \d\d:\d\d$/);
});

test('the hour that comes twice in autumn has its UTC offset', () => {
  const zone = process.env.TZ;
  const at = (...utc) => formatTime(Date.UTC(...utc) / 1000);
  try {
    process.env.TZ = 'Europe/Berlin';       // back from 03:00 to 02:00 at 01:00 UTC
    assert.deepEqual([[23, 59], [24, 30], [25, 30], [26, 0]].map(([h, m]) => at(2026, 9, 24, h, m)),
      ['01:59', '02:30 UTC+2', '02:30 UTC+1', '03:00']);
    assert.deepEqual([[0, 30], [1, 30]].map(([h, m]) => at(2026, 2, 29, h, m)), ['01:30', '03:30']);
    process.env.TZ = 'America/St_Johns';    // back at 04:30 UTC
    assert.deepEqual([at(2026, 10, 1, 4, 0), at(2026, 10, 1, 5, 0)], ['01:30 UTC-2:30', '01:30 UTC-3:30']);
  } finally {
    if (zone === undefined) delete process.env.TZ;
    else process.env.TZ = zone;
  }
});

test('nested monitor routes keep the Monitor title in the top bar', () => {
  assert.equal(pageNameFor('/monitor'), 'Monitor');
  for (const tab of ['alerts', 'logs', 'traces']) assert.equal(pageNameFor(`/monitor/${tab}`), 'Monitor');
  assert.equal(pageNameFor('/resources'), 'Resources');
  for (const page of ['voice', 'operations', 'admin']) {
    assert.equal(pageNameFor(`/${page}`), page[0].toUpperCase() + page.slice(1));
  }
  assert.equal(pageNameFor('/'), 'Dashboard');
  assert.equal(pageNameFor('/nowhere'), 'Page not found');
  assert.equal(pageNameFor('/constructor'), 'Page not found');
  assert.equal(pageNameFor('/Loadout/'), 'Loadout');
  assert.equal(pageNameFor('/admin/users'), 'Admin');
  assert.equal(pageNameFor('/help/tools'), 'Help');
  assert.equal(pageNameFor('/dashboard/x'), 'Page not found');
  assert.equal(pageNameFor('/monitor/logs/x'), 'Page not found');
  assert.equal(pageNameFor(undefined), 'Dashboard');
});
