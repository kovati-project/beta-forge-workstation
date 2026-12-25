// The log viewer's service dropdown comes from GET /api/services.
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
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

  it('lists the reported services that have a container, and the default selection', async () => {
    await open(() => LIST);
    // axolotl has no container but is the default, so it stays; vllm-pair-a does not.
    expect(options()).toEqual(['axolotl', 'comfyui', 'n8n']);
    expect(select().value).toBe('axolotl');
  });

  it('keeps the default selectable after another service is chosen', async () => {
    const { api } = await open(() => LIST);
    await act(async () => { fireEvent.change(select(), { target: { value: 'n8n' } }); });
    await settle(api);
    expect(options()).toContain('axolotl');
  });

  it('fetches the logs of a service chosen from that list', async () => {
    const { api } = await open(() => LIST);
    await act(async () => { fireEvent.change(select(), { target: { value: 'n8n' } }); });
    await settle(api);
    expect(select().value).toBe('n8n');
    expect(api.callsTo('/api/services/n8n/logs')).toHaveLength(1);
  });

  it('falls back to the built-in list when the request fails, and still shows logs', async () => {
    const { api } = await open(() => error(503, 'Docker is not available'));
    expect(options()).toContain('axolotl');
    expect(options()).toContain('whisper-stt');
    expect(options()).not.toContain('n8n');
    expect(select().value).toBe('axolotl');
    expect(api.callsTo('/api/services/axolotl/logs')).toHaveLength(1);
  });
});
