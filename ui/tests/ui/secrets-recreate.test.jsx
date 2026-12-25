// Settings -> Secrets: a rotation of a database superuser password says which
// database still has to be recreated (#379).
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { SecretsSection } from '../../src/components/SecretsSection';

const COMMAND = 'docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps postgres';
const KEYS = ['POSTGRES_ADMIN_PASSWORD', 'WEBUI_SECRET_KEY'];

const json = (body) => ({ ok: true, status: 200, json: async () => body });

function backend() {
  globalThis.fetch = window.fetch = vi.fn(async (url) => {
    const key = KEYS.find((k) => url === `/api/secrets/${k}/rotate`);
    if (key) {
      return json({
        status: 'rotated', key, services: [], not_deployed: [],
        recreate_by_hand: key === 'POSTGRES_ADMIN_PASSWORD'
          ? [{ container: 'postgres', command: COMMAND }] : [],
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

describe('secret rotation that leaves a database to recreate', () => {
  it('shows the command and keeps it through a later rotation', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(0);
    expect((await screen.findByRole('status')).textContent).toContain(COMMAND);
    globalThis.fetch.mockClear();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Rotate' }))[1]);
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalledWith('/api/secrets'));
    expect(screen.getByRole('status').textContent).toContain(COMMAND);
  });

  it('shows nothing for a secret no database holds', async () => {
    backend();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    await rotate(1);
    expect(screen.queryByRole('status')).toBeNull();
  });
});
