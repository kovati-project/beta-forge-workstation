// Settings > Network (#682): what could not be determined is "unknown" with the
// reason, never "down", and a part the API could not read says so.
import { describe, expect, it } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { renderPage } from './helpers.jsx';

const NETWORK = 'GET /api/network';

const open = (answer) => renderPage('/settings', { overrides: { [NETWORK]: answer } });
const withNetwork = (patch) => () => ({ ...d.network(), ...patch });

const section = (container) => container.querySelector('.network-section');
const item = (container, label) => [...section(container).querySelectorAll('.config-item')]
  .find((el) => el.querySelector('.label').textContent === label);
const text = (el) => el.textContent.replace(/\s+/g, ' ').trim();
const dot = (el) => el.querySelector('.dot-status').className.replace('dot-status dot-', '');

describe('WireGuard', () => {
  it.each([
    ['connected', { wireguard_connected: true, wireguard_peers: 2, wireguard_reason: null },
      'connected · 2 peers', 'green'],
    ['not connected', { wireguard_connected: false, wireguard_peers: 1, wireguard_reason: null },
      'not connected · 1 peers', 'red'],
    ['without a peer count', { wireguard_connected: false, wireguard_peers: null },
      'not connected · 0 peers', 'red'],
    ['unknown', { wireguard_connected: null, wireguard_reason: 'wg is not available in this container' },
      'unknown (wg is not available in this container)', 'gray'],
    ['unknown with no reason', { wireguard_connected: null, wireguard_reason: null }, 'unknown', 'gray'],
  ])('%s', async (_, patch, shown, colour) => {
    const { container } = await open(withNetwork(patch));
    expect(text(item(container, 'WireGuard').querySelector('.status'))).toBe(shown);
    expect(dot(item(container, 'WireGuard'))).toBe(colour);
  });
});

describe('Caddy', () => {
  it.each([
    ['running', { caddy_running: true, caddy_status: 'running' }, 'running', 'green'],
    ['stopped', { caddy_running: false, caddy_status: 'exited' }, 'exited', 'red'],
    ['not deployed', { caddy_running: false, caddy_status: 'not_deployed' }, 'not deployed', 'red'],
    ['unknown', { caddy_running: null, caddy_status: 'unknown', caddy_reason: 'Docker is not reachable' },
      'unknown (Docker is not reachable)', 'gray'],
    ['unknown with no reason', { caddy_running: null, caddy_status: 'unknown', caddy_reason: null },
      'unknown', 'gray'],
  ])('%s', async (_, patch, shown, colour) => {
    const { container } = await open(withNetwork(patch));
    expect(text(item(container, 'Caddy Proxy').querySelector('.status'))).toBe(shown);
    expect(dot(item(container, 'Caddy Proxy'))).toBe(colour);
  });
});

describe('interfaces', () => {
  const interfaces = (patch) => withNetwork({ interfaces: { available: true, scope: 'host', items: [], ...patch } });
  const lines = (container) => [...item(container, 'Interfaces').querySelectorAll('.value > div')].map(text);

  it('shows the address, speed and whether each is down', async () => {
    const { container } = await open(interfaces({ items: [
      { name: 'eth0', ip: '10.0.0.5', is_up: true, speed_mbps: 1000 },
      { name: 'eth1', ip: null, is_up: false, speed_mbps: null },
      { name: 'wg0', ip: '10.8.0.1', is_up: null, speed_mbps: null },
    ] }));
    expect(lines(container)).toEqual([
      'eth0 · 10.0.0.5 · 1000 Mb/s',
      'eth1 · no IPv4 address · down',
      'wg0 · 10.8.0.1',
    ]);
  });

  it('says when they are the container\'s own, not the host\'s', async () => {
    const note = /inside the loadout-manager container/;
    const inside = await open(interfaces({ scope: 'container' }));
    expect(item(inside.container, 'Interfaces').textContent).toMatch(note);
    inside.unmount();
    const host = await open(interfaces({ scope: 'host' }));
    expect(item(host.container, 'Interfaces').textContent).not.toMatch(note);
  });

  it('says "none" for an empty list', async () => {
    const { container } = await open(interfaces({ items: [] }));
    expect(text(item(container, 'Interfaces').querySelector('.value'))).toBe('none');
  });

  it('that could not be read say why, not "none"; the rest still shows', async () => {
    const { container } = await open(interfaces({ available: false, reason: 'cannot read interfaces: PermissionError; see the loadout-manager log' }));
    const row = item(container, 'Interfaces');
    expect(row.querySelector('.unavailable').textContent).toContain('cannot read interfaces: PermissionError; see the loadout-manager log');
    expect(row.textContent).not.toContain('none');
    expect(item(container, 'Caddy Proxy')).toBeTruthy();
  });
});

describe('no network configuration', () => {
  it.each([
    ['403', () => reply(403, { detail: { message: 'Admin access required' } }), 'Admin access required'],
    ['500 with no readable body', () => ({ __reply: true, status: 500, body: 'oops' }), 'HTTP 500'],
    ['503', () => reply(503, { detail: { message: 'Docker is not reachable' } }), 'Docker is not reachable'],
    ['no connection', () => { throw new TypeError('Failed to fetch'); }, 'Failed to fetch'],
    ['an empty answer', () => null, 'no data returned'],
  ])('%s gives the reason, and no WireGuard or Caddy state', async (_, answer, reason) => {
    const { container } = await open(answer);
    expect(section(container).querySelector('.unavailable-reason').textContent).toBe(reason);
    expect(section(container).querySelectorAll('.config-item')).toHaveLength(0);
    expect(section(container).querySelectorAll('.dot-status')).toHaveLength(0);
  });
});
