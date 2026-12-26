// Settings -> Secrets: a rotation of a database superuser password says which
// database still has to be recreated (#379).
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { SecretsSection } from '../../src/components/SecretsSection';

const COMMAND = 'docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps postgres';
const RECOVERY = 'If the recreate fails after the stop, `docker start postgres` brings the old container back.';
const KEYS = ['POSTGRES_ADMIN_PASSWORD', 'WEBUI_SECRET_KEY'];

const json = (body) => ({ ok: true, status: 200, json: async () => body });

function backend() {
  globalThis.fetch = window.fetch = vi.fn(async (url) => {
    const key = KEYS.find((k) => url === `/api/secrets/${k}/rotate`);
    if (key) {
      return json({
        status: 'rotated', key, services: [], not_deployed: [],
        recreate_by_hand: key === 'POSTGRES_ADMIN_PASSWORD'
          ? [{ container: 'postgres', command: COMMAND, recovery: RECOVERY }] : [],
      });
    }
    return json({ secrets: KEYS.map((k) => ({ key: k, affects: [], rotatable: true })) });
  });
}

async function rotate(index) {
  const buttons = await screen.findAllByRole('button', { name: 'Rotate' });
  fireEvent.click(buttons[index]);
  await vi.waitFor(() => expect(globalThis.fetch.mock.calls.filter(([u]) => u === '/api/secrets')
    .length).toBeGreaterThan(1));
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const byHand = () => document.querySelector('.secrets-by-hand[role="status"]');

describe('secret rotation that leaves a database to recreate', () => {
  it('shows the command and keeps it through a later rotation', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain(COMMAND));
    globalThis.fetch.mockClear();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Rotate' }))[1]);
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalledWith('/api/secrets'));
    expect(byHand().textContent).toContain(COMMAND);
    expect(byHand().textContent).toContain(RECOVERY);
    // the command stays on its own, so that selecting it copies nothing else
    expect(byHand().querySelector(':scope > code').textContent).toBe(COMMAND);
  });

  it('puts the command into a status region that was there before the rotation', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { container } = render(<SecretsSection />);
    await screen.findAllByRole('button', { name: 'Rotate' });
    const regions = [...container.querySelectorAll('[role="status"]')];
    expect(regions.map((r) => r.textContent)).toEqual(regions.map(() => ''));
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain(COMMAND));
    expect(regions).toContain(byHand());
  });

  it('says how to recover once for several databases', async () => {
    const entry = (container) => ({
      container, command: `recreate ${container}`,
      recovery: `Run \`docker start ${container}\`, then check \`docker logs ${container}\` and \`<hash>_${container}\`.`,
    });
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate') {
        return json({ status: 'rotated', recreate_by_hand: [entry('postgres'), entry('dify-db')] });
      }
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(0);
    await vi.waitFor(() => expect(byHand()?.textContent).toContain('recreate dify-db'));
    expect(byHand().textContent.split('docker start')).toHaveLength(2);
    expect(byHand().textContent).toContain(
      'Run `docker start <container>`, then check `docker logs <container>` and `<hash>_<container>`.');
  });

  it('shows nothing for a secret no database holds', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(1);
    expect(byHand()).toBeNull();
  });
});

describe('secret rotation that holds services back', () => {
  const held = {
    service: 'authentik',
    status: 'held back',
    detail: 'not recreated, because it depends on authentik-redis, not running and healthy.',
  };

  function partial(services) {
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate') {
        return json({ status: 'partial', key: 'WEBUI_SECRET_KEY', services });
      }
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
  }

  it('names each held-back service and why', async () => {
    partial([held]);
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain(`authentik: ${held.detail}`);
    expect(alert).not.toContain('failed');
  });

  it('names failed and held-back services together', async () => {
    partial([{ service: 'redis', status: 'error' }, held]);
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain('Recreating redis failed');
    expect(alert).toContain(`authentik: ${held.detail}`);
  });
});

describe('secret rotation of stopped services', () => {
  const failed = {
    service: 'authentik',
    status: 'error',
    detail: 'it is stopped, and docker compose up --no-start failed (exit 1). Check that it was recreated before starting it.',
  };

  function answer(body) {
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url === '/api/secrets/WEBUI_SECRET_KEY/rotate' || url === '/api/secrets/rotate-all') return json(body);
      return json({ secrets: [{ key: 'WEBUI_SECRET_KEY', affects: [], rotatable: true }] });
    });
    const asked = vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    return asked;
  }

  it('asks saying that stopped services are recreated too and lose their logs', async () => {
    const asked = answer({ status: 'rotated', services: [] });
    await rotate(0);
    expect(asked.mock.calls[0].join(' ')).toMatch(/a stopped one stays stopped\. Their old container logs are lost/);
  });

  it('says why a recreate failed, not only which', async () => {
    answer({ status: 'partial', services: [failed] });
    await rotate(0);
    const alert = (await screen.findByRole('alert')).textContent;
    expect(alert).toContain('Recreating authentik failed.');
    expect(alert).toContain(`authentik: ${failed.detail}`);
    expect(alert).not.toContain('manually');
  });

  it('says why in a rotate-all too', async () => {
    answer({ status: 'partial', failed: [], services: [failed] });
    const prompted = vi.spyOn(window, 'prompt').mockReturnValue('rotate all');
    fireEvent.click(await screen.findByRole('button', { name: /rotate all/i }));
    const alert = (await screen.findByRole('alert')).textContent;
    expect(prompted.mock.calls[0][0]).toMatch(/stopped ones stay stopped\. Their old container logs are lost/);
    expect(alert).toContain('recreate failed: authentik');
    expect(alert).toContain(`authentik: ${failed.detail}`);
  });
});
