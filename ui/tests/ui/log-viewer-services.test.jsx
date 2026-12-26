// The log viewer's service dropdown comes from GET /api/services.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const row = (image) => ({
  status: image ? 'running' : 'stopped', status_detail: null, port: null, image,
  uptime_seconds: 0, compose_file: 'compose.x.yml', gpus: [],
});
const LIST = { n8n: row('n8n:1'), comfyui: row('comfy:1'), 'vllm-pair-a': row(null), axolotl: row(null) };

const select = () => screen.getByRole('combobox', { name: 'Service' });
const options = () => [...select().options].map((o) => o.value);
const open = (services) => renderPage('/monitor/logs', { overrides: { 'GET /api/services': services } });

describe('Log viewer service list', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('lists the reported services that have a container', async () => {
    await open(() => LIST);
    // axolotl and vllm-pair-a have no container: no log to read, not offered.
    expect(options()).toEqual(['comfyui', 'n8n']);
  });

  it('opens on the first running service, never one without a container', async () => {
    const { api } = await open(() => ({ axolotl: row(null), n8n: row('n8n:1'), comfyui: row('comfy:1') }));
    expect(select().value).toBe('comfyui');
    expect(api.callsTo('/api/services/comfyui/logs')).toHaveLength(1);
    expect(api.callsTo('/api/services/axolotl/logs')).toHaveLength(0);
  });

  it('opens on the Loadout Manager when it is running', async () => {
    const { api } = await open(() => ({ ...LIST, 'loadout-manager': row('loadout-manager:latest') }));
    expect(select().value).toBe('loadout-manager');
    expect(api.callsTo('/api/services/loadout-manager/logs')).toHaveLength(1);
  });

  it('prefers a running service to a stopped one that still has its container', async () => {
    const stopped = { ...row('a:1'), status: 'stopped' };
    await open(() => ({ alpha: stopped, zulu: row('z:1'), axolotl: row(null) }));
    expect(select().value).toBe('zulu');
  });

  it('opens on a stopped service with a container when none is running', async () => {
    const stopped = { ...row('a:1'), status: 'stopped' };
    await open(() => ({ alpha: stopped, axolotl: row(null) }));
    expect(select().value).toBe('alpha');
  });

  it('keeps the service it opened on when a later poll reports another one running', async () => {
    let list = LIST;
    fakePollTimers();
    try {
      const { api } = await open(() => list);
      expect(select().value).toBe('comfyui');
      list = { ...LIST, 'loadout-manager': row('loadout-manager:latest') };
      const polls = api.callsTo('/api/services').length;
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
      await settle(api);
      expect(api.callsTo('/api/services').length).toBeGreaterThan(polls);
      expect(options()).toContain('loadout-manager');
      expect(select().value).toBe('comfyui');
    } finally {
      vi.useRealTimers();
    }
  });

  it('fetches the logs of a service chosen from that list', async () => {
    const { api } = await open(() => LIST);
    await act(async () => { fireEvent.change(select(), { target: { value: 'n8n' } }); });
    await settle(api);
    expect(select().value).toBe('n8n');
    expect(api.callsTo('/api/services/n8n/logs')).toHaveLength(1);
  });

  it('falls back to the built-in list when the request fails, and shows the Loadout Manager', async () => {
    const { api } = await open(() => error(503, 'Docker is not available'));
    expect(options()).toContain('whisper-stt');
    expect(options()).not.toContain('n8n');
    expect(select().value).toBe('loadout-manager');
    expect(api.callsTo('/api/services/loadout-manager/logs')).toHaveLength(1);
    expect(api.callsTo('/api/services/axolotl/logs')).toHaveLength(0);
  });
});
