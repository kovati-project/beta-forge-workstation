// Services the backend marks log-only (log_only_reason in GET /api/services) get
// a badge instead of a start/stop toggle, and Dify is one card per container.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const row = (reason = null) => ({
  status: 'running', status_detail: null, port: null, image: 'img:1',
  uptime_seconds: 60, compose_file: 'compose.x.yml', gpus: [], log_only_reason: reason,
});
const LIST = {
  'dify-web': row('part of Dify'),
  'dify-db': row('part of Dify'),
  'node-exporter': row('monitoring depends on it'),
  openhands: row(),
};
const card = (container, name) => container.querySelector(`#svc-${name}`);
const open = () => renderPage('/tools', { overrides: { 'GET /api/services': () => LIST } });

describe('Log-only services on the Tools page', () => {
  it('shows a badge with the reason and no toggle', async () => {
    const { container } = await open();
    for (const name of ['dify-web', 'dify-db', 'node-exporter']) {
      const c = card(container, name);
      expect(c.querySelector('input[type="checkbox"]'), name).toBeNull();
      expect(c.textContent, name).toMatch(/LOGS ONLY/);
    }
    expect(card(container, 'dify-db').querySelector('[title="part of Dify"]')).toBeTruthy();
    // an ordinary app keeps its toggle
    expect(card(container, 'openhands').querySelector('input[type="checkbox"]')).toBeTruthy();
    expect(card(container, 'openhands').textContent).not.toMatch(/LOGS ONLY/);
  });

  it('says why in the expanded card', async () => {
    const { container, api } = await open();
    await act(async () => {
      fireEvent.click(card(container, 'node-exporter').querySelector('.service-expand-btn'));
    });
    await settle(api);
    expect(card(container, 'node-exporter').querySelector('.service-card-expanded').textContent)
      .toMatch(/monitoring depends on it/);
  });

  it('groups the Dify containers and links Dify from dify-web', async () => {
    const { container } = await open();
    const group = card(container, 'dify-web').closest('.service-group');
    expect(group.querySelector('.group-name').textContent).toBe('Dify');
    expect(card(container, 'dify-db').closest('.service-group')).toBe(group);
    expect(card(container, 'dify-web').textContent).toMatch(/Open/);
    expect(card(container, 'dify-db').textContent).not.toMatch(/Open ↗/);
  });
});
