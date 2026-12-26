// The values of the history graphs and of the per-core heatmap were in a tooltip
// that only a mouse could open. A graph is now one Tab stop (a slider over time),
// and the cores are also a list that opens from one.
import { act, fireEvent, render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HistoryChart } from '../../src/components/HistoryChart';
import { Hotspots } from '../../src/components/Hotspots';
import { formatTime } from '../../src/utils/historyChart';
import { rules } from '../cssRules.mjs';
import { renderPage } from './helpers.jsx';

const START = 1_800_000_000;
const STEP = 60;
const at = (i) => START + i * STEP;
const clock = (t) => formatTime(t, false);
// [[time, value], ...] for points 0..n-1, `shift` seconds later.
const points = (values, shift = 0) => values
  .map((v, i) => (v === null ? null : [at(i) + shift, v])).filter(Boolean);
const percent = (series) => ({ unit: '%', series, thresholds: [] });
const TWO = percent({ 0: points([10, 11, 12, 13, 14]), 1: points([20, 21, 22, 23, 24]) });

const chart = (metric = TWO, start = START, end = at(4)) => (
  <HistoryChart title="Load" metric={metric} start={start} end={end} step={STEP} labelFor={(k) => `GPU ${k}`} />
);

function setup(metric, start, end) {
  const view = render(chart(metric, start, end));
  const q = (sel) => view.container.querySelector(sel);
  const slider = () => q('[role="slider"]');
  return {
    ...view,
    q,
    slider,
    said: () => slider().getAttribute('aria-valuetext'),
    tooltip: () => q('.hc-tooltip')?.textContent ?? null,
    cursorX: () => Number(q('.hc-cursor')?.getAttribute('x1') ?? NaN),
    focus: () => act(() => { slider().focus(); }),
    key: (name, mods) => fireEvent.keyDown(slider(), { key: name, ...mods }),
    update: (next, s = START, e = at(4)) => view.rerender(chart(next, s, e)),
    // The pointer over the plot, `frac` of the way along it.
    point: (frac) => {
      q('.hc-hit').getBoundingClientRect = () => ({ left: 0, width: 100 });
      fireEvent.mouseMove(q('.hc-hit'), { clientX: frac * 100 });
    },
  };
}

const reading = (i) => `${clock(at(i))}: GPU 0 1${i}.0%, GPU 1 2${i}.0%`;

describe('history graph with the keyboard', () => {
  it('is one Tab stop, named, that says the newest values without opening anything', () => {
    const c = setup();
    const stops = c.container.querySelectorAll('[tabindex]');
    expect(stops).toHaveLength(1);
    expect(stops[0]).toBe(c.slider());
    expect(c.slider().getAttribute('tabindex')).toBe('0');
    expect(c.slider().getAttribute('aria-label')).toBe('Load history');
    expect(c.said()).toBe(reading(4));
    // Seconds into the first window: unix times would be rounded by the browser.
    expect(c.slider().getAttribute('aria-valuemin')).toBe('0');
    expect(c.slider().getAttribute('aria-valuemax')).toBe(String(4 * STEP));
    expect(c.slider().getAttribute('aria-valuenow')).toBe(String(4 * STEP));
    expect(c.tooltip()).toBeNull();
    // The picture keeps the name it had.
    expect(c.q('svg').getAttribute('aria-label')).toBe('Load: GPU 0 now 14.0%, GPU 1 now 24.0%');
  });

  it('shows the crosshair at the newest point on focus', async () => {
    const c = setup();
    await c.focus();
    expect(c.tooltip()).toBe(`${clock(at(4))}GPU 014.0%GPU 124.0%`);
    expect(c.cursorX()).toBe(470);
  });

  it('moves with the arrows, Home, End and the page keys, and stops at the ends', async () => {
    const c = setup();
    await c.focus();
    const steps = [
      ['ArrowRight', 4], ['ArrowLeft', 3], ['ArrowLeft', 2], ['ArrowRight', 3], ['ArrowDown', 2], ['ArrowUp', 3],
      ['Home', 0], ['ArrowLeft', 0], ['End', 4], ['PageDown', 0], ['PageUp', 4],
    ];
    for (const [name, i] of steps) {
      // false: the key was taken, so the page does not scroll.
      expect(c.key(name), name).toBe(false);
      expect(c.said(), name).toBe(reading(i));
      expect(c.slider().getAttribute('aria-valuenow'), name).toBe(String(i * STEP));
      expect(c.tooltip(), name).toContain(clock(at(i)));
      expect(c.cursorX(), name).toBeCloseTo(40 + (i / 4) * 430, 5);
    }
  });

  it('leaves other keys and modified arrows to the browser', async () => {
    const c = setup();
    await c.focus();
    expect(c.key('a')).toBe(true);
    for (const mod of ['altKey', 'ctrlKey', 'metaKey']) {
      expect(c.key('ArrowLeft', { [mod]: true }), mod).toBe(true);
    }
    expect(c.said()).toBe(reading(4));
  });

  it('hides the values on Escape, keeps the selection, and shows them on the next move', async () => {
    const c = setup();
    await c.focus();
    c.key('ArrowLeft');
    c.key('Escape');
    expect(c.tooltip()).toBeNull();
    expect(c.q('.hc-cursor')).toBeNull();
    expect(c.said()).toBe(reading(3));
    c.key('ArrowLeft');
    expect(c.said()).toBe(reading(2));
    expect(c.tooltip()).toContain('GPU 012.0%');
  });

  it('closes when focus leaves, but not when only the window loses it', async () => {
    const c = setup();
    await c.focus();
    c.key('ArrowLeft');
    fireEvent.blur(c.slider()); // another window: the slider is still the active element
    expect(c.said()).toBe(reading(3));
    expect(c.tooltip()).not.toBeNull();
    await act(() => { c.slider().blur(); });
    expect(c.tooltip()).toBeNull();
    expect(c.said()).toBe(reading(4));
  });

  it('keeps the selected reading when new data arrives', async () => {
    const c = setup();
    await c.focus();
    c.key('ArrowLeft');
    const before = { said: c.said(), tooltip: c.tooltip(), x: c.cursorX() };
    // A minute later: the window has moved, the steps fall 7 s differently and
    // every value is another.
    const next = percent({ 0: points([31, 32, 33, 34, 35], 67), 1: points([41, 42, 43, 44, 45], 67) });
    c.update(next, START + 67, at(4) + 67);
    expect(c.said()).toBe(before.said);
    expect(c.tooltip()).toBe(before.tooltip);
    expect(c.slider().getAttribute('aria-valuenow')).toBe(String(3 * STEP));
    // The crosshair stays with its time, which is now further left.
    expect(c.cursorX()).toBeLessThan(before.x);
    expect(c.cursorX()).toBeCloseTo(40 + ((at(3) - START - 67) / (at(4) - START)) * 430, 5);
    expect(c.container.querySelector('.hc-legend').textContent).toContain('GPU 035.0%');
    // The next move reads the new data, from the same place in time.
    c.key('ArrowLeft'); // nearest new point to at(3) is at(2) + 67
    expect(c.said()).toBe(`${clock(at(1) + 67)}: GPU 0 32.0%, GPU 1 42.0%`);
  });

  // The slider's numbers, checked to be in order: min <= now <= max.
  const numbers = (c) => {
    const [min, now, max] = ['aria-valuemin', 'aria-valuenow', 'aria-valuemax']
      .map((name) => Number(c.slider().getAttribute(name)));
    expect(min).toBeLessThanOrEqual(now);
    expect(now).toBeLessThanOrEqual(max);
    return { min, now, max };
  };
  const shifted = (by, one = [31, 32, 33, 34, 35], two = [41, 42, 43, 44, 45]) => (
    percent({ 0: points(one, by), 1: points(two, by) }));

  it('keeps the reading when its time has left the window', async () => {
    const c = setup();
    await c.focus();
    c.key('Home');
    const before = { said: c.said(), tooltip: c.tooltip() };
    for (const by of [67, 134]) {
      c.update(shifted(by), START + by, at(4) + by);
      expect(c.said(), by).toBe(before.said);
      expect(c.tooltip(), by).toBe(before.tooltip);
      expect(numbers(c), by).toEqual({ min: 0, now: 0, max: 4 * STEP + by });
      expect(c.cursorX(), by).toBe(40); // the left edge of the plot
    }
    // The next move is from the nearest point there is, the oldest.
    c.key('ArrowRight');
    expect(c.said()).toBe(`${clock(at(1) + 134)}: GPU 0 32.0%, GPU 1 42.0%`);
    expect(numbers(c)).toEqual({ min: 134, now: STEP + 134, max: 4 * STEP + 134 });
  });

  it('keeps the reading, within the range, when the newest points disappear', async () => {
    const c = setup();
    await c.focus();
    const before = { said: c.said(), tooltip: c.tooltip() };
    c.update(percent({ 0: points([10, 11, 12]), 1: points([20, 21, 22]) }));
    expect(c.said()).toBe(before.said);
    expect(c.tooltip()).toBe(before.tooltip);
    expect(numbers(c)).toEqual({ min: 0, now: 4 * STEP, max: 4 * STEP });
    // And when the window itself ends before the held time.
    c.update(shifted(-120), START - 120, at(4) - 120);
    expect(c.said()).toBe(before.said);
    expect(numbers(c)).toEqual({ min: -120, now: 4 * STEP, max: 4 * STEP });
    expect(c.cursorX()).toBe(470); // the right edge of the plot
    c.key('ArrowLeft');
    expect(c.said()).toBe(`${clock(at(3) - 120)}: GPU 0 34.0%, GPU 1 44.0%`);
    expect(numbers(c).max).toBe(4 * STEP - 120);
  });

  it('keeps a series in the reading when its line is gone from the chart', async () => {
    const c = setup();
    await c.focus();
    c.key('Home');
    const before = { said: c.said(), tooltip: c.tooltip() };
    c.update(percent({ 1: points([41, 42, 43, 44, 45], 67), 2: points([51, 52, 53, 54, 55], 67) }), START + 67, at(4) + 67);
    expect(c.said()).toBe(before.said);
    expect(c.tooltip()).toBe(before.tooltip);
    // GPU 1 is now the first line: its swatch has the colour the line has now.
    const swatch = [...c.container.querySelectorAll('.hc-tooltip-row')]
      .find((row) => row.textContent.startsWith('GPU 1')).querySelector('.hc-swatch');
    expect(swatch.className).toContain('hc-bg-s0');
  });

  it('adds no live region, so new data is not announced', async () => {
    const c = setup();
    await c.focus();
    expect(c.container.querySelector('[aria-live], [role="status"], [role="alert"]')).toBeNull();
  });

  it('says so when a series has no sample at the selected time', async () => {
    const c = setup(percent({ 0: points([10, 11, 12, 13, 14]), 1: points([20, 21, null, null, null]) }));
    await c.focus();
    expect(c.said()).toBe(`${clock(at(4))}: GPU 0 14.0%, GPU 1 no data`);
    expect(c.tooltip()).toBe(`${clock(at(4))}GPU 014.0%`);
    // A step only one series has is still a stop.
    c.key('Home');
    c.key('ArrowRight');
    c.key('ArrowRight');
    expect(c.said()).toBe(`${clock(at(2))}: GPU 0 12.0%, GPU 1 no data`);
  });

  it('works with a single point', async () => {
    const c = setup(percent({ 0: [[at(4), 7]] }));
    await c.focus();
    for (const name of ['ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageDown', 'PageUp']) {
      c.key(name);
      expect(c.said(), name).toBe(`${clock(at(4))}: GPU 0 7.0%`);
    }
    expect(c.tooltip()).toBe(`${clock(at(4))}GPU 07.0%`);
  });

  it('has no Tab stop without data', () => {
    for (const metric of [percent({}), percent({ 0: [] }), undefined]) {
      const c = setup(metric ?? null);
      expect(c.slider()).toBeNull();
      c.unmount();
    }
  });

  it('forgets the selection when the data goes away under the focus', async () => {
    for (const gone of [percent({}), percent({ 0: [] })]) {
      const c = setup();
      await c.focus();
      c.update(gone);
      expect(c.slider()).toBeNull();
      c.update(TWO);
      expect(c.tooltip()).toBeNull();
      expect(c.said()).toBe(reading(4));
      c.unmount();
    }
  });

  it('still follows the pointer, which goes through the slider', async () => {
    const c = setup();
    c.point(0.25);
    expect(c.tooltip()).toContain('GPU 011.0%');
    fireEvent.mouseLeave(c.q('.hc-hit'));
    expect(c.tooltip()).toBeNull();

    await c.focus();
    c.key('ArrowLeft');
    c.point(0); // the pointer is over the keyboard's selection while it is on the plot
    expect(c.tooltip()).toContain('GPU 010.0%');
    expect(c.said()).toBe(reading(3));
    fireEvent.mouseLeave(c.q('.hc-hit'));
    expect(c.tooltip()).toContain('GPU 013.0%');
    c.point(0);
    c.key('ArrowLeft'); // a key press wins over a pointer left on the plot
    expect(c.tooltip()).toContain('GPU 012.0%');

    const rule = rules('components/HistoryChart.css').find((r) => r.selector === '.hc-slider');
    expect(rule.decls['pointer-events']).toBe('none');
  });

  it('is there for every graph of the Monitor page', async () => {
    const { container } = await renderPage('/monitor');
    const charts = [...container.querySelectorAll('.hc')];
    expect(charts).toHaveLength(7);
    for (const c of charts) {
      expect(c.querySelectorAll('[role="slider"][tabindex="0"]')).toHaveLength(1);
    }
  });
});

describe('load per core', () => {
  const load = (n, f = (i) => i % 101) => ({ cpu_load_pct: 5, cpu_cores: Array.from({ length: n }, (_, i) => f(i)) });
  const hotspots = (system) => <Hotspots gpu={null} containers={null} system={system} />;
  const items = (container) => [...container.querySelectorAll('.hs-core-list li')].map((li) => li.textContent);

  it('is a text list behind one Tab stop, however many cores', () => {
    const { container } = render(hotspots(load(128)));
    const details = container.querySelector('details.hs-core-list');
    expect(details.open).toBe(false);
    expect(details.querySelector('summary').textContent).toBe('Load per core as a list');
    expect(items(container)).toHaveLength(128);
    expect(items(container).slice(0, 2)).toEqual(['CPU 0: 0%', 'CPU 1: 1%']);
    expect(items(container)[100]).toBe('CPU 100: 100%');
    expect(container.querySelectorAll('[tabindex]')).toHaveLength(0);
  });

  it('keeps the heatmap and its tooltips for the pointer, hidden from screen readers', () => {
    const { container } = render(hotspots(load(16)));
    const map = container.querySelector('.hs-heatmap');
    expect(map.getAttribute('aria-hidden')).toBe('true');
    expect(map.querySelectorAll('.hs-core')).toHaveLength(16);
    expect(map.querySelectorAll('.hs-core')[3].title).toBe('CPU 3: 3%');
  });

  it('stays open, with the new figures, when the next reading arrives', () => {
    const view = render(hotspots(load(4)));
    const details = view.container.querySelector('details.hs-core-list');
    details.open = true;
    view.rerender(hotspots(load(4, () => 42.4)));
    expect(view.container.querySelector('details.hs-core-list')).toBe(details);
    expect(details.open).toBe(true);
    expect(items(view.container)).toEqual([0, 1, 2, 3].map((i) => `CPU ${i}: 42%`));
  });

  it('has no list without per-core data', () => {
    for (const system of [null, {}, { cpu_cores: [] }]) {
      const { container, unmount } = render(hotspots(system));
      expect(container.querySelector('details')).toBeNull();
      unmount();
    }
  });
});
