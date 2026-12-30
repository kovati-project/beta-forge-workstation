// Figures the host reports (power limit, VRAM) are not fixed in the UI.
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { Hotspots } from '../../src/components/Hotspots';

const card = (over) => ({ vram_used_gb: 1, vram_total_gb: 24, utilization: 0, temp: 40,
  power_w: 150, power_limit_w: 230, active: false, ...over });
const hotspots = (...cards) => render(<Hotspots system={null} containers={null}
  gpu={{ available: true, ...Object.fromEntries(cards.map((c, i) => [`GPU${i}`, c])) }} />).container;

// Per GPU row: the power cell's text and its bar width (null: no bar).
const power = (container) => [...container.querySelectorAll('.hs-gpu')]
  .map((row) => [...row.querySelectorAll('.hs-cell')].find((c) => c.textContent.startsWith('Power')))
  .filter(Boolean)
  .map((cell) => [cell.querySelector('.hs-cell-value').textContent,
    cell.querySelector('.vbar-fill')?.style.width ?? null]);

describe('Hotspots power', () => {
  it('is drawn against the limit the card reports', () => {
    const c = hotspots(...[0, 1, 2, 3].map(() => card({ power_limit_w: 300 })));
    expect(power(c)).toEqual(Array(4).fill(['150 W', '50%']));
    expect(pageText(c)).toMatch(/red above \d+\), power against the 300 W limit, util/);
    expect(pageText(c)).not.toMatch(/230/);
  });

  it('uses each card\'s own limit when they differ', () => {
    const c = hotspots(card({ power_limit_w: 300 }), card({ power_limit_w: 600 }));
    expect(power(c)).toEqual([['150 / 300 W', '50%'], ['150 / 600 W', '25%']]);
    expect(pageText(c)).toMatch(/power against each GPU's own limit/);
  });

  it('has no bar for a card without a limit or a reading', () => {
    const c = hotspots(card({ power_limit_w: 300 }), card({ power_limit_w: null }),
      card({ power_w: null, power_limit_w: 300 }));
    expect(power(c)).toEqual([['150 / 300 W', '50%'], ['150 W', null], ['— / 300 W', null]]);
  });

  it('ignores a card without a reading when comparing limits', () => {
    const c = hotspots(card({ power_limit_w: 300 }), card({ vram_used_gb: null, temp: null, power_limit_w: null }));
    expect(power(c)).toEqual([['150 W', '50%']]);
    expect(pageText(c)).toMatch(/power against the 300 W limit/);
  });

  it('names no limit when none is reported', () => {
    const c = hotspots(card({ power_limit_w: null }), card({ power_limit_w: undefined }));
    expect(power(c)).toEqual([['150 W', null], ['150 W', null]]);
    expect(pageText(c)).toMatch(/no power bar \(no power limit reported\)/);
    expect(pageText(c)).not.toMatch(/230|W limit/);
  });
});

// The top label of the VRAM history graph's Y axis.
async function vramAxisTop(totals) {
  const live = { available: true,
    ...Object.fromEntries(totals.map((t, i) => [`GPU${i}`, card({ vram_total_gb: t })])) };
  const history = d.gpuHistory('1h');
  history.metrics.vram_used.series = { 0: [[history.start, 1], [history.end, 2]] };
  const { container } = await renderPage('/monitor', {
    overrides: { 'GET /api/metrics/gpu': () => live, 'GET /api/metrics/gpu/history': () => history },
  });
  const chart = [...container.querySelectorAll('.hc')]
    .find((el) => el.querySelector('.hc-title').textContent === 'VRAM used');
  return Math.max(...[...chart.querySelectorAll('text.hc-axis')].map((t) => Number(t.textContent)).filter(Number.isFinite));
}

describe('VRAM history axis', () => {
  it.each([
    [[24, 24, 24, 24], 25],
    [[48, 48], 50],
    [[16, 8], 20],
    [[null, null], 2], // unknown: the data alone
  ])('reaches the largest card of %j', async (totals, top) => {
    expect(await vramAxisTop(totals)).toBe(top);
  });
});
