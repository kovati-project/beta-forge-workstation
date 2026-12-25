// #246: a whisper that fails its functional probe is "degraded" with a reason in
// /api/services' status_detail (#403). The UI never showed that reason, and the
// Expose endpoint table showed a degraded service as "stopped".
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

const WHY = 'transcription probe failed: HTTP 500';

function degradedWhisper() {
  const services = d.services();
  services['whisper-stt'] = { ...services['whisper-stt'], status: 'degraded', status_detail: WHY };
  return { 'GET /api/services': () => services };
}

describe('degraded service with status_detail (#246)', () => {
  it('Tools shows the reason next to the Degraded tag', async () => {
    const { container } = await renderPage('/tools', { overrides: degradedWhisper() });
    const card = [...container.querySelectorAll('.service-card')]
      .find((c) => c.querySelector('.service-name')?.textContent === 'whisper-stt');
    expect(card).toBeTruthy();
    expect(card.querySelector('.service-card-row').textContent).toMatch(/Degraded/);
    const detail = card.querySelector('.service-status-detail');
    expect(detail.textContent).toBe(WHY);
    expect(detail.getAttribute('title')).toBe(WHY);
  });

  it('the Dashboard tile is amber and names the reason', async () => {
    const { container } = await renderPage('/dashboard', { overrides: degradedWhisper() });
    const tile = [...container.querySelectorAll('.service-tile')]
      .find((t) => t.querySelector('.service-tile-name')?.textContent === 'whisper-stt');
    expect(tile.querySelector('.dot-status').className).toMatch(/dot-amber/);
    expect(tile.querySelector('.service-tile-detail').textContent).toBe(WHY);
    expect(tile.getAttribute('aria-label')).toContain(`degraded (${WHY})`);
  });

  it('Expose shows degraded (not stopped) with the reason', async () => {
    const { container } = await renderPage('/expose', { overrides: degradedWhisper() });
    const row = [...container.querySelectorAll('.openai-section tr')]
      .find((r) => r.querySelector('.service-name')?.textContent === 'whisper-stt');
    const cell = row.querySelector('.status-cell');
    expect(cell.textContent).toMatch(/degraded/);
    expect(cell.textContent).not.toMatch(/stopped/);
    expect(cell.querySelector('.dot-status').className).toMatch(/dot-amber/);
    expect(cell.querySelector('.endpoint-status-detail').textContent).toBe(WHY);
  });

  it('a healthy service shows no reason anywhere', async () => {
    const { container } = await renderPage('/tools');
    expect(container.querySelector('.service-status-detail')).toBeNull();
  });
});
